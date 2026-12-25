from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.bot.api import TelegramBotAPI
from app.bot.qr import generate_qr_png_bytes
from app.bot.state import (
    clear_session,
    ensure_bot_plans_group,
    ensure_bot_user,
    fmt_money,
    generate_bot_username,
    get_admin_chat_ids,
    get_miniapp_url,
    get_session,
    inline_kb,
    is_bot_admin,
    main_reply_keyboard,
    parse_inbound_ids_csv,
    set_session,
)
from app.config import get_settings
from app.models import BotOrder, BotUser, ClientSnapshot, DiscountCode, GroupRule, Plan, Transaction
from app.routers.finance_router import validate_and_compute_discount
from app.routers.nodes_router import build_client_for_node, select_least_loaded_node
from app.routers.portal_router import _effective_sub_base, build_portal_url, ensure_portal_token
from app.services.audit_service import record_audit
from app.services.notification_service import get_notification_config
from app.services.sync_engine import (
    MS_PER_DAY,
    _aggregate_expiry_ms,
    _resolve_client_group,
    _upsert_snapshot,
    get_sync_lock,
    normalize_email,
)
from app.services.xui_client import BYTES_PER_GB, XUIClientError

ORDER_STATUS_FA = {
    "awaiting_receipt": "⏳ در انتظار ارسال رسید",
    "pending_approval": "🕒 در انتظار تأیید مدیر",
    "approved": "✅ تأیید و تحویل‌شده",
    "rejected": "❌ رد شده",
}


async def check_force_join(db: Session, api: TelegramBotAPI, chat_id: str) -> bool:
    if is_bot_admin(db, chat_id):
        return True
    cfg = get_notification_config(db)
    channel = (cfg.get("bot_force_join_channel") or "").strip()
    if not channel:
        return True
    res = await api.get_chat_member(channel, chat_id)
    if res.get("ok"):
        status = str((res.get("result") or {}).get("status") or "")
        if status in ("member", "administrator", "creator"):
            return True
    ch_link = f"https://t.me/{channel.lstrip('@')}" if channel.startswith("@") else channel
    await api.send_message(
        chat_id,
        f"📢 برای استفاده از ربات، ابتدا در کانال زیر عضو شوید و سپس دکمه «بررسی عضویت» را بزنید:\n\n{ch_link}",
        reply_markup=inline_kb([[("✅ عضو شدم — بررسی عضویت", "cust_check_join")]]),
    )
    return False


async def _resolve_target_node_and_inbounds(db: Session, cfg: dict[str, Any]):
    node_id = int(cfg.get("bot_default_node_id") or 0)
    if node_id <= 0:
        node_id = select_least_loaded_node(db).id
    node_obj, xui = build_client_for_node(db, node_id)

    inbound_ids = parse_inbound_ids_csv(cfg.get("bot_default_inbound_ids", ""))
    if not inbound_ids:
        try:
            inbounds = await xui.list_inbounds()
            inbound_ids = [int(i["id"]) for i in inbounds if i.get("enable", True)]
            if not inbound_ids and inbounds:
                inbound_ids = [int(inbounds[0]["id"])]
        except Exception:
            inbound_ids = [1]
    if not inbound_ids:
        inbound_ids = [1]
    return node_obj, xui, inbound_ids


async def fulfill_bot_order(
    db: Session,
    api: TelegramBotAPI,
    order: BotOrder,
    admin_chat_id: str,
) -> tuple[bool, str]:
    """Approve a pending BotOrder, provision/renew on 3x-ui, record paid Transaction, and deliver to customer."""
    if order.status == "approved":
        return False, "این سفارش قبلاً تأیید و تحویل شده است."

    cfg = get_notification_config(db)
    settings = get_settings()
    plan = db.query(Plan).filter(Plan.id == order.plan_id).first() if order.plan_id else None
    days = plan.duration_days if plan else 30
    traffic_gb = plan.traffic_gb if plan else 30.0
    currency = plan.currency if plan else settings.default_currency
    plan_name = order.plan_name or (plan.name if plan else "سرویس ربات")
    sales_group = cfg.get("bot_sales_group") or "BotSales"
    now_dt = datetime.now(timezone.utc)
    now_ms = int(time.time() * 1000)

    if order.order_type == "renew" and order.target_email:
        norm = normalize_email(order.target_email)
        all_snaps = [s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm]
        if not all_snaps:
            return False, f"کاربر «{order.target_email}» برای تمدید یافت نشد."
        primary = sorted(all_snaps, key=lambda s: (s.inbound_id, s.id))[0]
        node_obj, xui = build_client_for_node(db, primary.node_id)
        cur_exp = _aggregate_expiry_ms([s.expiry_time_ms for s in all_snaps])
        new_exp = 0 if days == 0 else (max(cur_exp, now_ms) + int(days * MS_PER_DAY) if cur_exp > now_ms else now_ms + int(days * MS_PER_DAY))
        new_tot = int(round(traffic_gb * BYTES_PER_GB)) if traffic_gb > 0 else 0
        targets = [(s.inbound_id, s.client_uuid, json.loads(s.raw_client_json or "{}")) for s in all_snaps]

        async with get_sync_lock():
            try:
                updated = await xui.renew_user(
                    email=primary.email,
                    targets=targets,
                    new_expiry_ms=new_exp,
                    new_total_bytes=new_tot,
                    reset_traffic=True,
                    enable=True,
                )
            except XUIClientError as exc:
                return False, f"خطا در تمدید روی 3x-ui: {exc}"

            upd_map = {(r.inbound_id, r.client_uuid): r for r in updated}
            for s in all_snaps:
                ur = upd_map.get((s.inbound_id, s.client_uuid))
                if ur:
                    s.expiry_time_ms = ur.expiry_time_ms
                    s.total_bytes = ur.total_bytes
                    s.used_bytes = 0
                    s.enable = True
                    s.raw_client_json = json.dumps(ur.raw_client, ensure_ascii=False)
                    s.last_synced_at = now_dt
                s.tg_chat_id = order.tg_chat_id

            tx = Transaction(
                node_id=node_obj.id,
                client_uuid=primary.client_uuid,
                inbound_id=primary.inbound_id,
                email=primary.email,
                group_name=primary.group_name,
                plan_id=plan.id if plan else None,
                plan_name=plan_name,
                source="billing_panel",
                event_type="renewal",
                delta_days=float(days),
                delta_gb=float(traffic_gb),
                target_total_gb=float(traffic_gb),
                amount=float(order.final_amount),
                currency=currency,
                payment_status="paid",
                review_status="confirmed",
                discount_code=order.discount_code,
                discount_amount=order.discount_amount,
                note=f"تمدید از ربات تلگرام (سفارش #{order.id})",
                created_at=now_dt,
                approved_at=now_dt,
            )
            db.add(tx)
            db.flush()
            order.status = "approved"
            order.created_email = primary.email
            order.transaction_id = tx.id
            order.decided_at = now_dt
            if order.discount_code:
                dc = db.query(DiscountCode).filter(DiscountCode.code == order.discount_code).first()
                if dc:
                    dc.used_count = int(dc.used_count or 0) + 1
            record_audit(
                db,
                actor=f"tg_admin:{admin_chat_id}",
                actor_role="admin",
                action="bot_order_approve",
                target_type="order",
                target_id=order.id,
                summary=f"تأیید سفارش تمدید #{order.id} برای «{primary.email}» ({fmt_money(order.final_amount, currency)})",
            )
            db.commit()

        portal_token = ensure_portal_token(db, all_snaps)
        portal_url = build_portal_url(db, portal_token)
        await api.send_message(
            order.tg_chat_id,
            (
                f"✅ <b>سفارش تمدید #{order.id} تأیید شد!</b>\n\n"
                f"👤 اشتراک: <code>{primary.email}</code>\n"
                f"📦 پلن: <b>{plan_name}</b> ({days} روز / {traffic_gb if traffic_gb else 'نامحدود'} GB)\n"
                f"🌐 پنل مدیریت اشتراک: {portal_url}\n\n"
                f"اشتراک شما با موفقیت تمدید و فعال شد."
            ),
        )
        return True, f"تمدید «{primary.email}» با موفقیت انجام و به کاربر ارسال شد."

    # New account provisioning (country + service mode routing via sample users)
    from app.services.sales_routing import mode_display_label, resolve_order_provisioning_target

    node_obj, xui, inbound_ids, target_group_name = await resolve_order_provisioning_target(db, order, cfg)
    email = generate_bot_username(target_group_name)
    expiry_ms = 0 if days == 0 else -int(days * MS_PER_DAY)  # Start after first connect
    total_bytes = int(round(traffic_gb * BYTES_PER_GB)) if traffic_gb > 0 else 0

    async with get_sync_lock():
        try:
            created_rows, sub_id = await xui.create_client(
                email=email,
                inbound_ids=inbound_ids,
                expiry_time_ms=expiry_ms,
                total_bytes=total_bytes,
                group=target_group_name,
                tg_id=order.tg_chat_id,
                enable=True,
            )
        except XUIClientError as exc:
            return False, f"خطا در ساخت کاربر روی 3x-ui: {exc}"

        rules = db.query(GroupRule).all()
        group_match = _resolve_client_group(db, email, target_group_name, rules)
        saved_snaps: list[ClientSnapshot] = []
        primary_uuid = email
        primary_inbound = inbound_ids[0]
        for remote in created_rows:
            primary_uuid = remote.client_uuid
            primary_inbound = remote.inbound_id
            existing = (
                db.query(ClientSnapshot)
                .filter(
                    ClientSnapshot.inbound_id == remote.inbound_id,
                    ClientSnapshot.client_uuid == remote.client_uuid,
                )
                .first()
            )
            snap = _upsert_snapshot(db, existing, remote, group_match, now_dt)
            snap.node_id = node_obj.id
            snap.tg_chat_id = order.tg_chat_id
            saved_snaps.append(snap)

        extra_meta = ""
        if order.location_name or order.service_mode:
            parts = [p for p in [order.location_name, mode_display_label(order.service_mode) if order.service_mode else ""] if p]
            extra_meta = f" — {' | '.join(parts)}"

        tx = Transaction(
            node_id=node_obj.id,
            client_uuid=primary_uuid,
            inbound_id=primary_inbound,
            email=email,
            group_name=group_match.group_name,
            plan_id=plan.id if plan else None,
            plan_name=plan_name,
            source="billing_panel",
            event_type="new_client",
            delta_days=float(days),
            delta_gb=float(traffic_gb),
            target_total_gb=float(traffic_gb),
            amount=float(order.final_amount),
            currency=currency,
            payment_status="paid",
            review_status="confirmed",
            discount_code=order.discount_code,
            discount_amount=order.discount_amount,
            note=f"فروش خودکار ربات تلگرام (سفارش #{order.id}){extra_meta}",
            created_at=now_dt,
            approved_at=now_dt,
        )
        db.add(tx)
        db.flush()
        order.status = "approved"
        order.created_email = email
        order.transaction_id = tx.id
        order.target_node_id = node_obj.id
        order.resolved_inbound_ids = json.dumps(inbound_ids)
        order.decided_at = now_dt
        if order.discount_code:
            dc = db.query(DiscountCode).filter(DiscountCode.code == order.discount_code).first()
            if dc:
                dc.used_count = int(dc.used_count or 0) + 1

        record_audit(
            db,
            actor=f"tg_admin:{admin_chat_id}",
            actor_role="admin",
            action="bot_order_approve",
            target_type="order",
            target_id=order.id,
            summary=f"تأیید سفارش #{order.id} و ساخت اکانت «{email}» ({fmt_money(order.final_amount, currency)}){extra_meta}",
        )
        db.commit()

    portal_token = ensure_portal_token(db, saved_snaps)
    portal_url = build_portal_url(db, portal_token)
    xui_sub_base = ""
    try:
        xui_sub_base = await xui.get_subscription_base_url()
    except Exception:
        pass
    sub_base = _effective_sub_base(db, xui_sub_base)
    sub_url = f"{sub_base}{sub_id}" if (sub_base and sub_id) else ""

    await _deliver_new_order_message(
        api=api,
        chat_id=order.tg_chat_id,
        order_id=order.id,
        email=email,
        plan_name=plan_name,
        days=days,
        traffic_gb=traffic_gb,
        sub_url=sub_url,
        portal_url=portal_url,
        location_name=order.location_name,
        service_mode=order.service_mode,
    )
    return True, f"اکانت «{email}» با اینباندهای {inbound_ids} ساخته شد و لینک + QR کد برای مشتری ارسال گردید."


async def _send_account_with_qr(api: TelegramBotAPI, chat_id: str, caption: str, sub_url: str) -> None:
    if sub_url:
        try:
            qr_png = generate_qr_png_bytes(sub_url, scale=8, border=4)
            res = await api.send_photo_bytes(chat_id, qr_png, filename="subscription_qr.png", caption=caption)
            if res.get("ok"):
                return
        except Exception:
            pass
    await api.send_message(chat_id, caption)


async def _deliver_new_order_message(
    api: TelegramBotAPI,
    chat_id: str,
    order_id: int,
    email: str,
    plan_name: str,
    days: int,
    traffic_gb: float,
    sub_url: str,
    portal_url: str,
    location_name: str = "",
    service_mode: str = "",
) -> None:
    from app.services.sales_routing import mode_display_label

    gb_str = f"{int(traffic_gb) if float(traffic_gb).is_integer() else traffic_gb} GB" if traffic_gb else "نامحدود"
    lines = [
        f"🎉 <b>سفارش #{order_id} تأیید شد و سرویس شما آماده است!</b>\n",
        f"👤 نام کاربری: <code>{email}</code>",
    ]
    if location_name:
        lines.append(f"🌍 کشور: <b>{location_name}</b>")
    if service_mode:
        lines.append(f"🎯 نوع سرویس: <b>{mode_display_label(service_mode)}</b>")
    lines.append(f"📦 پلن: <b>{plan_name}</b> ({days} روز | {gb_str})")
    if sub_url:
        lines.append(f"\n🔗 <b>لینک اتصال (Subscription):</b>\n<code>{sub_url}</code>")
    if portal_url:
        lines.append(f"\n🌐 <b>پنل هوشمند مدیریت اشتراک (حجم، آموزش و ریست لینک):</b>\n{portal_url}")
    lines.append("\n📷 کد QR بالا را در برنامه VPN اسکن کنید یا لینک را کپی نمایید.")
    lines.append("برای مشاهده راهنمای اتصال، دکمه «📖 راهنمای اتصال» را بزنید.")
    await _send_account_with_qr(api, chat_id, "\n".join(lines), sub_url)


async def show_locations_menu(
    db: Session,
    api: TelegramBotAPI,
    chat_id: str,
    *,
    edit_msg_id: int | None = None,
) -> None:
    """Step 1 of new purchase: let customer choose country/location (falls back to plans if no locations configured)."""
    from app.models import BotSalesLocation
    from app.services.sales_routing import location_display_name

    locs = (
        db.query(BotSalesLocation)
        .filter(BotSalesLocation.is_active.is_(True))
        .order_by(BotSalesLocation.sort_order.asc(), BotSalesLocation.id.asc())
        .all()
    )
    if not locs:
        await show_plans_menu(db, api, chat_id, order_type="new", edit_msg_id=edit_msg_id)
        return

    btns = [(location_display_name(loc), f"buy_loc:{loc.id}") for loc in locs]
    rows = [btns[i : i + 2] for i in range(0, len(btns), 2)]
    title = (
        "🛒 <b>خرید سرویس جدید (مرحله ۱ از ۳)</b>\n\n"
        "🌍 لطفاً <b>کشور / لوکیشن</b> مورد نظر خود را انتخاب کنید:"
    )
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, title, reply_markup=inline_kb(rows))
    else:
        await api.send_message(chat_id, title, reply_markup=inline_kb(rows))


async def show_service_modes_menu(
    db: Session,
    api: TelegramBotAPI,
    chat_id: str,
    location_id: int,
    *,
    edit_msg_id: int | None = None,
) -> None:
    """Step 2 of new purchase: choose Social, AI, or Both for the selected country."""
    from app.models import SERVICE_MODE_ICONS, SERVICE_MODES, BotSalesLocation
    from app.services.sales_routing import location_display_name

    loc = db.query(BotSalesLocation).filter(BotSalesLocation.id == location_id).first()
    if not loc:
        await show_locations_menu(db, api, chat_id, edit_msg_id=edit_msg_id)
        return

    set_session(db, chat_id, "cust_buy_ctx", {"location_id": loc.id, "service_mode": ""})
    loc_lbl = location_display_name(loc)
    rows: list[list[tuple[str, str]]] = []
    for mode_key, mode_lbl in SERVICE_MODES:
        icon = SERVICE_MODE_ICONS.get(mode_key, "🎯")
        rows.append([(f"{icon} {mode_lbl}", f"buy_mode:{loc.id}:{mode_key}")])
    rows.append([("🔙 بازگشت به انتخاب کشور", "buy_locs_back")])

    title = (
        f"🛒 <b>خرید سرویس جدید (مرحله ۲ از ۳)</b>\n"
        f"🌍 کشور انتخاب‌شده: <b>{loc_lbl}</b>\n\n"
        f"🎯 سرویس را برای چه کاربری نیاز دارید؟"
    )
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, title, reply_markup=inline_kb(rows))
    else:
        await api.send_message(chat_id, title, reply_markup=inline_kb(rows))


async def show_plans_menu(
    db: Session,
    api: TelegramBotAPI,
    chat_id: str,
    *,
    order_type: str = "new",
    target_email: str = "",
    category: str = "",
    location_id: int | None = None,
    service_mode: str = "",
    edit_msg_id: int | None = None,
) -> None:
    from app.models import PLAN_CATEGORIES, PLAN_CATEGORY_LABELS, BotSalesLocation, infer_plan_category
    from app.services.sales_routing import (
        get_plans_for_location_and_mode,
        location_display_name,
        mode_display_label,
    )

    if order_type == "new" and (location_id or service_mode):
        plans = get_plans_for_location_and_mode(db, location_id, service_mode or "both", active_only=True)
    else:
        bot_grp = ensure_bot_plans_group(db)
        plans = (
            db.query(Plan)
            .filter(Plan.group_id == bot_grp.id, Plan.is_active.is_(True))
            .order_by(Plan.price.asc())
            .all()
        )

    loc = db.query(BotSalesLocation).filter(BotSalesLocation.id == location_id).first() if location_id else None
    header_meta = ""
    if loc or service_mode:
        parts = []
        if loc:
            parts.append(f"🌍 کشور: <b>{location_display_name(loc)}</b>")
        if service_mode:
            parts.append(f"🎯 کاربری: <b>{mode_display_label(service_mode)}</b>")
        header_meta = "\n" + " | ".join(parts)

    if not plans:
        back_rows: list[list[tuple[str, str]]] = []
        if order_type == "new" and location_id:
            back_rows.append([("🔙 بازگشت به نوع کاربری", f"buy_loc:{location_id}")])
        msg_txt = f"⚠️ در حال حاضر پلن فعالی برای این انتخاب تعریف نشده است.{header_meta}"
        if edit_msg_id:
            await api.edit_message_text(chat_id, edit_msg_id, msg_txt, reply_markup=inline_kb(back_rows) if back_rows else None)
        else:
            await api.send_message(chat_id, msg_txt, reply_markup=inline_kb(back_rows) if back_rows else None)
        return

    # Step 3a: Show categories menu
    if not category:
        counts: dict[str, int] = {}
        for p in plans:
            c = infer_plan_category(p.duration_days, p.traffic_gb, p.category)
            counts[c] = counts.get(c, 0) + 1

        cat_buttons: list[tuple[str, str]] = []
        for cat_key, cat_label in PLAN_CATEGORIES:
            icon = "♾️" if cat_key == "unlimited" else "📅"
            cnt = counts.get(cat_key, 0)
            lbl = f"{icon} {cat_label}" + (f" ({cnt})" if cnt > 0 else "")
            cat_buttons.append((lbl, f"buy_cat:{cat_key}:{order_type}:{target_email}"))

        rows: list[list[tuple[str, str]]] = [
            cat_buttons[i : i + 2] for i in range(0, len(cat_buttons), 2)
        ]
        if order_type == "new" and location_id:
            rows.append([("🔙 بازگشت به نوع کاربری", f"buy_loc:{location_id}")])
        title = (
            f"🔄 <b>تمدید سرویس {target_email}</b>\nلطفاً ابتدا دسته‌بندی پلن را انتخاب کنید:"
            if order_type == "renew"
            else f"🛒 <b>خرید سرویس جدید{' (مرحله ۳ از ۳)' if loc else ''}</b>{header_meta}\n\n📂 دسته‌بندی پلن را انتخاب کنید:"
        )
        if edit_msg_id:
            await api.edit_message_text(chat_id, edit_msg_id, title, reply_markup=inline_kb(rows))
        else:
            await api.send_message(chat_id, title, reply_markup=inline_kb(rows))
        return

    # Step 3b: Show plans inside the selected category
    cat_label = PLAN_CATEGORY_LABELS.get(category, category)
    cat_plans = [
        p for p in plans if infer_plan_category(p.duration_days, p.traffic_gb, p.category) == category
    ]
    rows = []
    for p in cat_plans[:20]:
        cb = f"buy_plan:{p.id}:{order_type}:{target_email}"
        rows.append([(f"📦 {p.name} — {fmt_money(p.price, p.currency)}", cb)])
    rows.append([("🔙 بازگشت به دسته‌بندی‌ها", f"buy_cats_back:{order_type}:{target_email}")])

    if not cat_plans:
        title = f"📂 <b>دسته «{cat_label}»</b>{header_meta}\n\nدر حال حاضر پلن فعالی در این دسته‌بندی تعریف نشده است."
    else:
        title = (
            f"🔄 <b>تمدید سرویس {target_email} — دسته {cat_label}</b>\nپلن مورد نظر را انتخاب کنید:"
            if order_type == "renew"
            else f"🛒 <b>پلن‌های دسته «{cat_label}»</b>{header_meta}\n\nپلن مورد نظر خود را انتخاب کنید:"
        )
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, title, reply_markup=inline_kb(rows))
    else:
        await api.send_message(chat_id, title, reply_markup=inline_kb(rows))


async def _send_checkout_card(
    db: Session,
    api: TelegramBotAPI,
    chat_id: str,
    plan: Plan,
    *,
    order_type: str = "new",
    target_email: str = "",
    discount_code: str = "",
    discount_amount: float = 0.0,
    location_id: int | None = None,
    service_mode: str = "",
) -> None:
    from app.models import BotSalesLocation
    from app.services.sales_routing import (
        get_location_mode_inbounds,
        location_display_name,
        mode_display_label,
    )

    cfg = get_notification_config(db)
    card_num = (cfg.get("bot_card_number") or "").strip()
    card_holder = (cfg.get("bot_card_holder") or "").strip()
    if not card_num:
        await api.send_message(chat_id, "⚠️ شماره کارت هنوز توسط مدیر تنظیم نشده است. لطفاً با پشتیبانی تماس بگیرید.")
        return

    loc = db.query(BotSalesLocation).filter(BotSalesLocation.id == location_id).first() if (order_type == "new" and location_id) else None
    loc_name = location_display_name(loc) if loc else ""
    mode_clean = (service_mode or "").strip().lower() if order_type == "new" else ""
    resolved_inbs = get_location_mode_inbounds(loc, mode_clean or "both") if loc else []

    final_amt = max(round(float(plan.price) - float(discount_amount), 2), 0.0)
    order = BotOrder(
        tg_chat_id=str(chat_id),
        order_type=order_type,
        target_email=target_email,
        location_id=loc.id if loc else None,
        location_name=loc_name,
        service_mode=mode_clean,
        target_node_id=int(loc.node_id or 0) if loc else 0,
        resolved_inbound_ids=json.dumps(resolved_inbs),
        plan_id=plan.id,
        plan_name=plan.name,
        base_amount=float(plan.price),
        discount_code=discount_code,
        discount_amount=float(discount_amount),
        final_amount=final_amt,
        status="awaiting_receipt",
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    set_session(db, chat_id, "cust_await_receipt", {"order_id": order.id})

    meta_lines = ""
    if loc_name:
        meta_lines += f"🌍 کشور: <b>{loc_name}</b>\n"
    if mode_clean:
        meta_lines += f"🎯 نوع اکانت: <b>{mode_display_label(mode_clean)}</b>\n"
    disc_line = f"🎟 تخفیف ({discount_code}): -{fmt_money(discount_amount, plan.currency)}\n" if discount_amount > 0 else ""
    text = (
        f"🧾 <b>پیش‌فاکتور سفارش #{order.id}</b>\n\n"
        f"{meta_lines}"
        f"📦 پلن: <b>{plan.name}</b>\n"
        f"{disc_line}"
        f"💰 مبلغ قابل پرداخت: <b>{fmt_money(final_amt, plan.currency)}</b>\n\n"
        f"💳 <b>شماره کارت جهت واریز:</b>\n"
        f"<code>{card_num}</code>\n"
        f"👤 به نام: <b>{card_holder or 'مدیریت'}</b>\n\n"
        f"📸 پس از واریز، <b>عکس رسید</b> یا <b>شماره پیگیری</b> را همینجا ارسال کنید تا مدیر تأیید کرده و اکانت شما فوراً تحویل داده شود."
    )
    await api.send_message(
        chat_id,
        text,
        reply_markup=inline_kb([[("❌ انصراف از سفارش", f"cust_cancel_ord:{order.id}")]]),
    )


async def handle_customer_message(db: Session, api: TelegramBotAPI, msg: dict[str, Any]) -> bool:
    """Handle customer /start, menu buttons, and customer FSM states. Returns True if handled."""
    chat_id = str((msg.get("chat") or {}).get("id") or "")
    tg_user = msg.get("from") or {"id": chat_id}
    bot_user = ensure_bot_user(db, tg_user)
    if bot_user.is_blocked:
        return True

    text = str(msg.get("text") or "").strip()
    caption = str(msg.get("caption") or "").strip()
    photos = msg.get("photo") or []
    cfg = get_notification_config(db)
    admin_flag = is_bot_admin(db, chat_id)

    if text == "/start" or text == "🏠 منوی اصلی":
        clear_session(db, chat_id)
        if not await check_force_join(db, api, chat_id):
            return True
        await api.send_message(
            chat_id,
            "سلام 👋 به ربات فروش و مدیریت اشتراک <b>WarpDrive</b> خوش آمدید.\nاز منوی زیر گزینه مورد نظر خود را انتخاب کنید:",
            reply_markup=main_reply_keyboard(
                admin_flag,
                test_enabled=bool(cfg.get("bot_test_enabled")),
            ),
        )
        from app.bot.state import miniapp_inline_kb

        ma_kb = miniapp_inline_kb(get_miniapp_url(db))
        if ma_kb:
            await api.send_message(
                chat_id,
                "✨ برای تجربه سریع‌تر و زیباتر خرید، مشاهده حجم و دریافت QR کد، وارد <b>مینی‌اپ فروشگاه</b> شوید:",
                reply_markup=ma_kb,
            )
        return True

    if not cfg.get("bot_enabled", True) and not admin_flag:
        await api.send_message(chat_id, "⛔ فروشگاه ربات در حال حاضر موقتاً غیرفعال است.")
        return True

    # Check FSM states first
    state, sdata = get_session(db, chat_id)

    if state == "cust_await_discount":
        if text.startswith("/"):
            clear_session(db, chat_id)
        else:
            plan = db.query(Plan).filter(Plan.id == int(sdata.get("plan_id") or 0)).first()
            if not plan:
                clear_session(db, chat_id)
                return True
            try:
                dc, disc_amt = validate_and_compute_discount(
                    db, code=text, base_price=float(plan.price), group_name=cfg.get("bot_sales_group", "")
                )
            except Exception as exc:
                detail = getattr(exc, "detail", str(exc))
                await api.send_message(
                    chat_id,
                    f"❌ {detail}\nکد دیگری وارد کنید یا بدون تخفیف ادامه دهید:",
                    reply_markup=inline_kb([[("💳 ادامه بدون تخفیف", f"buy_checkout:{plan.id}:{sdata.get('order_type','new')}:{sdata.get('target_email','')}")]]),
                )
                return True
            loc_id = sdata.get("location_id")
            srv_mode = sdata.get("service_mode", "")
            clear_session(db, chat_id)
            await _send_checkout_card(
                db,
                api,
                chat_id,
                plan,
                order_type=sdata.get("order_type", "new"),
                target_email=sdata.get("target_email", ""),
                discount_code=dc.code if dc else "",
                discount_amount=disc_amt,
                location_id=int(loc_id) if loc_id else None,
                service_mode=str(srv_mode or ""),
            )
            return True

    if state == "cust_await_receipt":
        order = db.query(BotOrder).filter(BotOrder.id == int(sdata.get("order_id") or 0)).first()
        if not order or order.status != "awaiting_receipt":
            clear_session(db, chat_id)
            return True
        file_id = photos[-1]["file_id"] if photos else ""
        ref_text = caption or text
        if not file_id and not ref_text:
            await api.send_message(chat_id, "لطفاً عکس رسید یا متن شماره پیگیری را ارسال کنید.")
            return True

        order.receipt_file_id = file_id
        order.receipt_text = ref_text
        order.status = "pending_approval"
        db.commit()
        clear_session(db, chat_id)

        await api.send_message(
            chat_id,
            f"✅ رسید سفارش <b>#{order.id}</b> دریافت شد و برای مدیر ارسال گردید.\nبه محض تأیید، اطلاعات سرویس همینجا برای شما ارسال می‌شود.",
        )

        # Notify all admins with Approve / Reject inline buttons
        from app.services.sales_routing import mode_display_label

        loc_line = f"🌍 کشور: <b>{order.location_name}</b>\n" if order.location_name else ""
        mode_line = f"🎯 کاربری: <b>{mode_display_label(order.service_mode)}</b>\n" if order.service_mode else ""
        admin_caption = (
            f"🔔 <b>سفارش جدید منتظر تأیید (#{order.id})</b>\n\n"
            f"👤 کاربر: {bot_user.full_name or '—'} (@{bot_user.username or 'ندارد'})\n"
            f"🆔 Chat ID: <code>{chat_id}</code>\n"
            f"📌 نوع: {'تمدید ' + order.target_email if order.order_type == 'renew' else 'خرید اکانت جدید'}\n"
            f"{loc_line}{mode_line}"
            f"📦 پلن: <b>{order.plan_name}</b>\n"
            f"💰 مبلغ: <b>{fmt_money(order.final_amount)}</b>\n"
            f"📝 توضیح/پیگیری: {ref_text or '—'}"
        )
        adm_kb = inline_kb(
            [
                [("✅ تأیید و تحویل خودکار", f"adm_ord_ok:{order.id}"), ("❌ رد سفارش", f"adm_ord_no:{order.id}")],
            ]
        )
        for aid in get_admin_chat_ids(db):
            if file_id:
                await api.send_photo(aid, file_id, admin_caption, reply_markup=adm_kb)
            else:
                await api.send_message(aid, admin_caption, reply_markup=adm_kb)
        return True

    # Main reply keyboard buttons
    if text == "🛒 خرید سرویس جدید":
        if not await check_force_join(db, api, chat_id):
            return True
        clear_session(db, chat_id)
        await show_locations_menu(db, api, chat_id)
        return True

    if text == "📦 سرویس‌های من":
        if not await check_force_join(db, api, chat_id):
            return True
        snaps = db.query(ClientSnapshot).filter(ClientSnapshot.tg_chat_id == chat_id).all()
        if not snaps:
            await api.send_message(chat_id, "شما هنوز سرویس فعالی متصل به این اکانت تلگرام ندارید.\nاز بخش «🛒 خرید سرویس جدید» اقدام کنید.")
            return True
        by_email: dict[str, list[ClientSnapshot]] = {}
        for s in snaps:
            by_email.setdefault(normalize_email(s.email), []).append(s)
        now_ms = int(time.time() * 1000)
        for group_snaps in by_email.values():
            p = group_snaps[0]
            exp_ms = _aggregate_expiry_ms([s.expiry_time_ms for s in group_snaps])
            tot_b = max(s.total_bytes for s in group_snaps)
            used_b = max(s.used_bytes for s in group_snaps)
            rem_gb = f"{round(max(tot_b - used_b, 0) / BYTES_PER_GB, 2)} GB از {round(tot_b / BYTES_PER_GB, 2)} GB" if tot_b > 0 else "نامحدود"
            days_txt = "نامحدود" if exp_ms == 0 else (f"{round(abs(exp_ms)/MS_PER_DAY,1)} روز (از اولین اتصال)" if exp_ms < 0 else f"{max(0, round((exp_ms - now_ms)/MS_PER_DAY, 1))} روز")
            tok = ensure_portal_token(db, group_snaps)
            purl = build_portal_url(db, tok)
            status_txt = "✅ فعال" if any(s.enable for s in group_snaps) else "⛔ غیرفعال"
            await api.send_message(
                chat_id,
                (
                    f"👤 <b>اشتراک:</b> <code>{p.email}</code> ({status_txt})\n"
                    f"📊 حجم باقی‌مانده: <b>{rem_gb}</b>\n"
                    f"⏳ زمان باقی‌مانده: <b>{days_txt}</b>\n"
                    f"🌐 پنل هوشمند: {purl}"
                ),
                reply_markup=inline_kb([[("🔄 تمدید این سرویس", f"cust_renew:{p.email}")]]),
            )
        return True

    if text == "🧾 سفارش‌های من":
        orders = db.query(BotOrder).filter(BotOrder.tg_chat_id == chat_id).order_by(BotOrder.id.desc()).limit(10).all()
        if not orders:
            await api.send_message(chat_id, "هنوز سفارشی ثبت نکرده‌اید.")
            return True
        lines = ["🧾 <b>۱۰ سفارش اخیر شما:</b>\n"]
        for o in orders:
            lines.append(
                f"• <b>#{o.id}</b> — {o.plan_name} ({fmt_money(o.final_amount)})\n  وضعیت: {ORDER_STATUS_FA.get(o.status, o.status)}"
            )
        await api.send_message(chat_id, "\n".join(lines))
        return True

    if text == "🧪 اکانت تست رایگان":
        if not cfg.get("bot_test_enabled"):
            await api.send_message(chat_id, "اکانت تست در حال حاضر غیرفعال است.")
            return True
        if not await check_force_join(db, api, chat_id):
            return True
        if bot_user.used_test_account and not admin_flag:
            await api.send_message(chat_id, "⚠️ شما قبلاً یک بار از اکانت تست رایگان استفاده کرده‌اید.")
            return True
        t_days = int(cfg.get("bot_test_days") or 1)
        t_gb = float(cfg.get("bot_test_gb") or 1.0)
        node_obj, xui, inbound_ids = await _resolve_target_node_and_inbounds(db, cfg)
        email = generate_bot_username("test")
        now_dt = datetime.now(timezone.utc)
        async with get_sync_lock():
            try:
                created_rows, sub_id = await xui.create_client(
                    email=email,
                    inbound_ids=inbound_ids,
                    expiry_time_ms=-int(t_days * MS_PER_DAY),
                    total_bytes=int(round(t_gb * BYTES_PER_GB)),
                    group="Test",
                    tg_id=chat_id,
                    enable=True,
                )
            except XUIClientError as exc:
                await api.send_message(chat_id, f"❌ خطا در ساخت اکانت تست: {exc}")
                return True
            rules = db.query(GroupRule).all()
            group_match = _resolve_client_group(db, email, "Test", rules)
            saved_snaps: list[ClientSnapshot] = []
            for remote in created_rows:
                snap = _upsert_snapshot(db, None, remote, group_match, now_dt)
                snap.node_id = node_obj.id
                snap.tg_chat_id = chat_id
                saved_snaps.append(snap)
            bot_user.used_test_account = True
            db.commit()
        tok = ensure_portal_token(db, saved_snaps)
        purl = build_portal_url(db, tok)
        xui_sub_base = ""
        try:
            xui_sub_base = await xui.get_subscription_base_url()
        except Exception:
            pass
        sub_base = _effective_sub_base(db, xui_sub_base)
        sub_url = f"{sub_base}{sub_id}" if (sub_base and sub_id) else ""
        caption = (
            f"🧪 <b>اکانت تست رایگان شما ساخته شد!</b>\n\n"
            f"👤 کاربر: <code>{email}</code>\n"
            f"⏳ اعتبار: {t_days} روز | {t_gb} GB\n"
            + (f"\n🔗 لینک اتصال:\n<code>{sub_url}</code>\n" if sub_url else "")
            + (f"\n🌐 پنل هوشمند: {purl}\n" if purl else "")
            + "\n📷 کد QR بالا را اسکن کنید یا لینک را در برنامه VPN کپی نمایید."
        )
        await _send_account_with_qr(api, chat_id, caption, sub_url)
        return True

    if text == "📖 راهنمای اتصال":
        await api.send_message(
            chat_id,
            "📖 <b>راهنمای اتصال</b>\nسیستم‌عامل دستگاه خود را انتخاب کنید:",
            reply_markup=inline_kb(
                [
                    [("🤖 اندروید (Android)", "guide:android"), ("🍎 آیفون (iOS)", "guide:ios")],
                    [("💻 ویندوز (Windows)", "guide:windows"), ("🖥 مک (macOS)", "guide:macos")],
                ]
            ),
        )
        return True

    if text == "💬 پشتیبانی":
        sup = (cfg.get("bot_support_username") or "").strip()
        await api.send_message(
            chat_id,
            f"💬 <b>پشتیبانی WarpDrive</b>\nبرای ارتباط با پشتیبانی پیام دهید: {sup or 'از طریق همین ربات با مدیر در ارتباط باشید.'}",
        )
        return True

    return False


async def handle_customer_callback(db: Session, api: TelegramBotAPI, cb: dict[str, Any]) -> bool:
    """Handle customer inline callbacks. Returns True if handled."""
    cb_id = cb["id"]
    data = str(cb.get("data") or "")
    msg = cb.get("message") or {}
    chat_id = str((msg.get("chat") or {}).get("id") or (cb.get("from") or {}).get("id") or "")

    if data == "cust_check_join":
        await api.answer_callback_query(cb_id)
        if await check_force_join(db, api, chat_id):
            cfg = get_notification_config(db)
            await api.send_message(
                chat_id,
                "✅ عضویت شما تأیید شد! اکنون می‌توانید از منوی اصلی استفاده کنید.",
                reply_markup=main_reply_keyboard(
                    is_bot_admin(db, chat_id),
                    test_enabled=bool(cfg.get("bot_test_enabled")),
                    miniapp_url=get_miniapp_url(db),
                ),
            )
        return True

    def _get_buy_ctx() -> tuple[int | None, str]:
        _st, _sd = get_session(db, chat_id)
        lid = _sd.get("location_id")
        smode = str(_sd.get("service_mode") or "").strip().lower()
        return (int(lid) if lid else None), smode

    if data == "buy_locs_back":
        await api.answer_callback_query(cb_id)
        clear_session(db, chat_id)
        await show_locations_menu(db, api, chat_id, edit_msg_id=msg.get("message_id"))
        return True

    if data.startswith("buy_loc:"):
        await api.answer_callback_query(cb_id)
        loc_id = int(data.split(":", 1)[1])
        await show_service_modes_menu(db, api, chat_id, loc_id, edit_msg_id=msg.get("message_id"))
        return True

    if data.startswith("buy_mode:"):
        await api.answer_callback_query(cb_id)
        parts = data.split(":", 2)
        loc_id = int(parts[1])
        srv_mode = parts[2] if len(parts) > 2 else "both"
        set_session(db, chat_id, "cust_buy_ctx", {"location_id": loc_id, "service_mode": srv_mode})
        await show_plans_menu(
            db,
            api,
            chat_id,
            order_type="new",
            location_id=loc_id,
            service_mode=srv_mode,
            edit_msg_id=msg.get("message_id"),
        )
        return True

    if data.startswith("cust_renew:"):
        await api.answer_callback_query(cb_id)
        email = data.split(":", 1)[1]
        clear_session(db, chat_id)
        await show_plans_menu(db, api, chat_id, order_type="renew", target_email=email)
        return True

    if data.startswith("buy_cat:"):
        await api.answer_callback_query(cb_id)
        parts = data.split(":", 3)
        cat_key = parts[1]
        order_type = parts[2] if len(parts) > 2 else "new"
        target_email = parts[3] if len(parts) > 3 else ""
        loc_id, srv_mode = _get_buy_ctx() if order_type == "new" else (None, "")
        await show_plans_menu(
            db,
            api,
            chat_id,
            order_type=order_type,
            target_email=target_email,
            category=cat_key,
            location_id=loc_id,
            service_mode=srv_mode,
            edit_msg_id=msg.get("message_id"),
        )
        return True

    if data.startswith("buy_cats_back:"):
        await api.answer_callback_query(cb_id)
        parts = data.split(":", 2)
        order_type = parts[1] if len(parts) > 1 else "new"
        target_email = parts[2] if len(parts) > 2 else ""
        loc_id, srv_mode = _get_buy_ctx() if order_type == "new" else (None, "")
        await show_plans_menu(
            db,
            api,
            chat_id,
            order_type=order_type,
            target_email=target_email,
            category="",
            location_id=loc_id,
            service_mode=srv_mode,
            edit_msg_id=msg.get("message_id"),
        )
        return True

    if data.startswith("buy_plan:"):
        await api.answer_callback_query(cb_id)
        parts = data.split(":", 3)
        plan_id = int(parts[1])
        order_type = parts[2] if len(parts) > 2 else "new"
        target_email = parts[3] if len(parts) > 3 else ""
        plan = db.query(Plan).filter(Plan.id == plan_id).first()
        if not plan:
            await api.send_message(chat_id, "پلن انتخاب‌شده یافت نشد.")
            return True
        loc_id, srv_mode = _get_buy_ctx() if order_type == "new" else (None, "")
        from app.models import BotSalesLocation
        from app.services.sales_routing import location_display_name, mode_display_label

        loc = db.query(BotSalesLocation).filter(BotSalesLocation.id == loc_id).first() if loc_id else None
        meta_lines = ""
        if loc:
            meta_lines += f"🌍 کشور: <b>{location_display_name(loc)}</b>\n"
        if srv_mode:
            meta_lines += f"🎯 نوع اکانت: <b>{mode_display_label(srv_mode)}</b>\n"
        gb_lbl = f"{plan.traffic_gb} GB" if plan.traffic_gb > 0 else "نامحدود"
        await api.send_message(
            chat_id,
            (
                f"{meta_lines}"
                f"📦 <b>{plan.name}</b>\n"
                f"⏳ مدت: <b>{plan.duration_days} روز</b>\n"
                f"📊 حجم: <b>{gb_lbl}</b>\n"
                f"💰 قیمت: <b>{fmt_money(plan.price, plan.currency)}</b>\n\n"
                f"اگر کد تخفیف دارید وارد کنید، در غیر این صورت ادامه دهید:"
            ),
            reply_markup=inline_kb(
                [
                    [("💳 ادامه و دریافت شماره کارت", f"buy_checkout:{plan.id}:{order_type}:{target_email}")],
                    [("🎟 کد تخفیف دارم", f"buy_discount:{plan.id}:{order_type}:{target_email}")],
                ]
            ),
        )
        return True

    if data.startswith("buy_discount:"):
        await api.answer_callback_query(cb_id)
        parts = data.split(":", 3)
        order_type = parts[2] if len(parts) > 2 else "new"
        loc_id, srv_mode = _get_buy_ctx() if order_type == "new" else (None, "")
        set_session(
            db,
            chat_id,
            "cust_await_discount",
            {
                "plan_id": int(parts[1]),
                "order_type": order_type,
                "target_email": parts[3] if len(parts) > 3 else "",
                "location_id": loc_id,
                "service_mode": srv_mode,
            },
        )
        await api.send_message(chat_id, "🎟 لطفاً <b>کد تخفیف</b> خود را ارسال کنید:")
        return True

    if data.startswith("buy_checkout:"):
        await api.answer_callback_query(cb_id)
        parts = data.split(":", 3)
        plan = db.query(Plan).filter(Plan.id == int(parts[1])).first()
        if not plan:
            await api.send_message(chat_id, "پلن یافت نشد.")
            return True
        order_type = parts[2] if len(parts) > 2 else "new"
        loc_id, srv_mode = _get_buy_ctx() if order_type == "new" else (None, "")
        await _send_checkout_card(
            db,
            api,
            chat_id,
            plan,
            order_type=order_type,
            target_email=parts[3] if len(parts) > 3 else "",
            location_id=loc_id,
            service_mode=srv_mode,
        )
        return True

    if data.startswith("cust_cancel_ord:"):
        await api.answer_callback_query(cb_id, "سفارش لغو شد")
        oid = int(data.split(":", 1)[1])
        order = db.query(BotOrder).filter(BotOrder.id == oid, BotOrder.tg_chat_id == chat_id).first()
        if order and order.status == "awaiting_receipt":
            order.status = "rejected"
            order.admin_note = "لغو توسط مشتری"
            db.commit()
        clear_session(db, chat_id)
        await api.send_message(chat_id, "❌ سفارش لغو شد.")
        return True

    if data.startswith("guide:"):
        await api.answer_callback_query(cb_id)
        os_key = data.split(":", 1)[1]
        guides = {
            "android": "🤖 <b>راهنمای اندروید:</b>\n۱. برنامه <b>v2rayNG</b> یا <b>Hiddify</b> را نصب کنید.\n۲. لینک اشتراک را کپی کرده و در برنامه گزینه <i>Import from Clipboard</i> را بزنید.\n۳. سرورها را آپدیت کرده و متصل شوید.",
            "ios": "🍎 <b>راهنمای آیفون (iOS):</b>\n۱. برنامه <b>Streisand</b> یا <b>V2Box</b> را از App Store نصب کنید.\n۲. لینک اشتراک را در بخش Subscriptions وارد و آپدیت کنید و متصل شوید.",
            "windows": "💻 <b>راهنمای ویندوز:</b>\n۱. برنامه <b>v2rayN</b> یا <b>Hiddify</b> را نصب کنید.\n۲. لینک اشتراک را کپی کرده و با <code>Ctrl+V</code> اضافه کنید و حالت System Proxy یا TUN را فعال نمایید.",
            "macos": "🖥 <b>راهنمای مک (macOS):</b>\n۱. برنامه <b>Hiddify</b> یا <b>V2Box</b> را نصب کنید.\n۲. لینک اشتراک را وارد کرده و دکمه اتصال را بزنید.",
        }
        await api.send_message(chat_id, guides.get(os_key, guides["android"]))
        return True

    return False
