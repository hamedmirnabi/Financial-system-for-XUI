from __future__ import annotations

import json
import secrets
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.auth import hash_password
from app.bot.api import TelegramBotAPI
from app.bot.customer_handlers import ORDER_STATUS_FA, fulfill_bot_order
from app.bot.state import (
    clear_session,
    ensure_bot_plans_group,
    fmt_money,
    get_session,
    inline_kb,
    is_bot_admin,
    parse_inbound_ids_csv,
    set_session,
    upsert_runtime_setting,
)
from app.config import get_settings
from app.models import (
    AdminUser,
    BotOrder,
    ClientSnapshot,
    DiscountCode,
    Expense,
    GroupRule,
    Plan,
    Settlement,
    Transaction,
    WalletTransaction,
    XuiNode,
)
from app.routers.nodes_router import build_client_for_node, ensure_default_node, select_least_loaded_node
from app.routers.portal_router import build_portal_url, ensure_portal_token
from app.services.audit_service import record_audit
from app.services.backup_service import create_sqlite_backup, restore_sqlite_backup_bytes
from app.services.notification_service import get_notification_config
from app.services.sync_engine import (
    MS_PER_DAY,
    _aggregate_expiry_ms,
    _resolve_client_group,
    _upsert_snapshot,
    get_sync_lock,
    normalize_email,
    run_sync_cycle,
)
from app.services.xui_client import BYTES_PER_GB, XUIClientError


def _admin_menu_kb() -> dict[str, Any]:
    return inline_kb([
        [("📊 داشبورد، سود و هزینه", "adm_dash"), ("💳 بدهکاران و سفارش‌ها", "adm_finance_hub")],
        [("👥 کاربران و تمدید", "adm_clients"), ("🏷 پلن‌ها و تخفیف", "adm_plans")],
        [("🌍 کشورها و الگوهای اینباند", "adm_locations"), ("🖥 سرورهای 3x-ui", "adm_nodes")],
        [("🤝 نمایندگان و کیف پول", "adm_resellers"), ("⚙️ تنظیمات فروشگاه و بکاپ", "adm_store")],
    ])


async def show_admin_menu(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    pending_orders = db.query(func.count(BotOrder.id)).filter(BotOrder.status == "pending_approval").scalar() or 0
    unpaid_cnt = (
        db.query(func.count(Transaction.id))
        .filter(Transaction.review_status == "confirmed", Transaction.payment_status == "unpaid")
        .scalar()
        or 0
    )
    text = (
        "🛠 <b>پنل مدیریت جامع WarpDrive</b>\n\n"
        f"🕒 سفارش‌های در انتظار تأیید: <b>{pending_orders}</b>\n"
        f"💳 فاکتورهای پرداخت‌نشده: <b>{unpaid_cnt}</b>\n\n"
        "بخش مورد نظر را انتخاب کنید:"
    )
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=_admin_menu_kb())
    else:
        await api.send_message(chat_id, text, reply_markup=_admin_menu_kb())


# ─────────────────────────── 1. Dashboard / Profit / Expenses ───────────────────────────

async def _show_dashboard(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    from app.services.jalali import (
        current_jalali_month_bounds_utc,
        jalali_month_label,
        tehran_today_start_utc,
        to_tehran,
    )

    db.expire_all()
    now = datetime.now(timezone.utc)
    today_start = tehran_today_start_utc(now)
    month_start, _month_end, cur_jy, cur_jm = current_jalali_month_bounds_utc(now)
    cur_month_lbl = jalali_month_label(cur_jy, cur_jm, with_year=True)
    currency = get_settings().default_currency

    today_rev = (
        db.query(func.coalesce(func.sum(Transaction.amount), 0.0))
        .filter(
            Transaction.review_status == "confirmed",
            Transaction.payment_status == "paid",
            Transaction.created_at >= today_start,
        )
        .scalar()
        or 0.0
    )
    month_rev = (
        db.query(func.coalesce(func.sum(Transaction.amount), 0.0))
        .filter(
            Transaction.review_status == "confirmed",
            Transaction.payment_status == "paid",
            Transaction.created_at >= month_start,
        )
        .scalar()
        or 0.0
    )
    month_gb = (
        db.query(func.coalesce(func.sum(Transaction.delta_gb), 0.0))
        .filter(Transaction.review_status == "confirmed", Transaction.created_at >= month_start)
        .scalar()
        or 0.0
    )
    month_exp = (
        db.query(func.coalesce(func.sum(Expense.amount), 0.0))
        .filter(Expense.incurred_at >= month_start)
        .scalar()
        or 0.0
    )
    unpaid_total = (
        db.query(func.coalesce(func.sum(Transaction.amount), 0.0))
        .filter(Transaction.review_status == "confirmed", Transaction.payment_status == "unpaid")
        .scalar()
        or 0.0
    )
    total_clients = db.query(func.count(func.distinct(ClientSnapshot.email))).scalar() or 0
    net_profit = float(month_rev) - float(month_exp)
    cost_per_gb = (float(month_exp) / float(month_gb)) if month_gb > 0 else 0.0

    recent_exps = db.query(Expense).order_by(Expense.incurred_at.desc(), Expense.id.desc()).limit(5).all()
    exp_lines = "\n".join(
        f"  • {e.title}: <b>{fmt_money(e.amount, e.currency)}</b>" for e in recent_exps
    ) or "  <i>هزینه‌ای ثبت نشده است.</i>"

    tehran_time = to_tehran(now).strftime("%H:%M:%S")
    text = (
        f"📊 <b>داشبورد مالی و سود خالص ({cur_month_lbl})</b>\n\n"
        f"💰 درآمد پرداخت‌شده امروز: <b>{fmt_money(today_rev, currency)}</b>\n"
        f"📈 درآمد پرداخت‌شده {cur_month_lbl}: <b>{fmt_money(month_rev, currency)}</b>\n"
        f"🧾 هزینه‌های این ماه: <b>{fmt_money(month_exp, currency)}</b>\n"
        f"🏆 سود خالص این ماه: <b>{fmt_money(net_profit, currency)}</b>\n"
        f"📦 هزینه هر GB فروخته‌شده: <b>{fmt_money(cost_per_gb, currency)}</b>\n"
        f"💳 مجموع پرداخت‌نشده (بدهی): <b>{fmt_money(unpaid_total, currency)}</b>\n"
        f"👥 کل اشتراک‌های ثبت‌شده: <b>{total_clients}</b>\n\n"
        f"<b>آخرین هزینه‌ها:</b>\n{exp_lines}\n\n"
        f"🕒 <i>آخرین بروزرسانی: {tehran_time}</i>"
    )
    kb = inline_kb([
        [("➕ ثبت هزینه جدید", "adm_exp_new"), ("🔄 بروزرسانی", "adm_dash")],
        [("🔙 بازگشت به پنل مدیریت", "adm_menu")],
    ])
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=kb)
    else:
        await api.send_message(chat_id, text, reply_markup=kb)


# ─────────────────────────── 2. Unpaid Debts & Bot Orders ───────────────────────────

async def _show_finance_hub(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    pending_orders = db.query(func.count(BotOrder.id)).filter(BotOrder.status == "pending_approval").scalar() or 0
    unpaid_cnt = (
        db.query(func.count(Transaction.id))
        .filter(Transaction.review_status == "confirmed", Transaction.payment_status == "unpaid")
        .scalar()
        or 0
    )
    text = (
        "💳 <b>مدیریت بدهکاران و سفارش‌های ربات</b>\n\n"
        f"🕒 سفارش‌های کارت‌به‌کارت در انتظار تأیید: <b>{pending_orders}</b>\n"
        f"🧾 فاکتورهای پرداخت‌نشده (نسیه): <b>{unpaid_cnt}</b>"
    )
    kb = inline_kb([
        [(f"🕒 سفارش‌های در انتظار ({pending_orders})", "adm_orders")],
        [(f"💳 لیست پرداخت‌نشده‌ها ({unpaid_cnt})", "adm_unpaid")],
        [("🔙 بازگشت", "adm_menu")],
    ])
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=kb)
    else:
        await api.send_message(chat_id, text, reply_markup=kb)


async def _show_pending_orders(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    orders = (
        db.query(BotOrder)
        .filter(BotOrder.status == "pending_approval")
        .order_by(BotOrder.id.desc())
        .limit(10)
        .all()
    )
    if not orders:
        text = "🕒 <b>سفارش‌های در انتظار تأیید</b>\n\nهیچ سفارش در انتظاری وجود ندارد."
        kb = inline_kb([[("🔙 بازگشت", "adm_finance_hub")]])
    else:
        lines = ["🕒 <b>سفارش‌های کارت‌به‌کارت در انتظار تأیید:</b>\n"]
        rows: list[list[tuple[str, str]]] = []
        for o in orders:
            kind = f"تمدید {o.target_email}" if o.order_type == "renew" else "سرویس جدید"
            lines.append(
                f"#{o.id} | {kind} | <b>{o.plan_name}</b> | {fmt_money(o.final_amount)} | کاربر <code>{o.tg_chat_id}</code>"
            )
            rows.append([
                (f"✅ تأیید #{o.id}", f"adm_ord_ok:{o.id}"),
                (f"❌ رد #{o.id}", f"adm_ord_no:{o.id}"),
            ])
        rows.append([("🔙 بازگشت", "adm_finance_hub")])
        text = "\n".join(lines)
        kb = inline_kb(rows)

    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=kb)
    else:
        await api.send_message(chat_id, text, reply_markup=kb)


async def _show_unpaid_list(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    txs = (
        db.query(Transaction)
        .filter(Transaction.review_status == "confirmed", Transaction.payment_status == "unpaid")
        .order_by(Transaction.created_at.desc())
        .limit(12)
        .all()
    )
    if not txs:
        text = "💳 <b>لیست فاکتورهای پرداخت‌نشده</b>\n\nهیچ فاکتور پرداخت‌نشده‌ای وجود ندارد. 🎉"
        kb = inline_kb([[("🔙 بازگشت", "adm_finance_hub")]])
    else:
        lines = ["💳 <b>فاکتورهای پرداخت‌نشده (تأیید پرداخت تک‌کلیکی):</b>\n"]
        rows: list[list[tuple[str, str]]] = []
        for t in txs:
            lines.append(
                f"#{t.id} | <code>{t.email}</code> ({t.group_name}) — <b>{fmt_money(t.amount, t.currency)}</b>"
            )
            rows.append([(f"✅ تأیید پرداخت #{t.id} ({t.email[:18]})", f"adm_pay_ok:{t.id}")])
        rows.append([("🔙 بازگشت", "adm_finance_hub")])
        text = "\n".join(lines)
        kb = inline_kb(rows)

    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=kb)
    else:
        await api.send_message(chat_id, text, reply_markup=kb)


async def _confirm_unpaid_tx(db: Session, api: TelegramBotAPI, chat_id: str, tx_id: int) -> tuple[bool, str]:
    tx = db.query(Transaction).filter(Transaction.id == tx_id).first()
    if not tx:
        return False, "تراکنش یافت نشد."
    if tx.payment_status == "paid":
        return False, "این تراکنش قبلاً پرداخت شده است."

    tx.payment_status = "paid"
    tx.approved_at = datetime.now(timezone.utc)

    # Re-enable client on 3x-ui if it was auto-disabled due to unpaid debt
    if tx.auto_disabled_at is not None:
        norm = normalize_email(tx.email)
        snaps = [s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm]
        if snaps:
            primary = sorted(snaps, key=lambda s: (s.inbound_id, s.id))[0]
            _node, xui = build_client_for_node(db, primary.node_id)
            targets = [(s.inbound_id, s.client_uuid, json.loads(s.raw_client_json or "{}")) for s in snaps]
            async with get_sync_lock():
                try:
                    await xui.set_client_enable(primary.email, targets, enable=True)
                    for s in snaps:
                        s.enable = True
                except XUIClientError:
                    pass
        tx.auto_disabled_at = None

    record_audit(
        db,
        actor=f"tg_admin:{chat_id}",
        actor_role="admin",
        action="mark_paid_tg",
        target_type="transaction",
        target_id=tx.id,
        summary=f"تأیید پرداخت تراکنش #{tx.id} برای «{tx.email}» از ربات تلگرام ({fmt_money(tx.amount, tx.currency)})",
    )
    db.commit()
    return True, f"پرداخت فاکتور #{tx.id} ({tx.email}) با موفقیت ثبت شد."


# ─────────────────────────── 3. Clients & Renewal ───────────────────────────

async def _show_clients_menu(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    recent = db.query(ClientSnapshot).order_by(ClientSnapshot.last_synced_at.desc()).limit(30).all()
    seen: list[str] = []
    for s in recent:
        n = normalize_email(s.email)
        if n not in seen:
            seen.append(n)
        if len(seen) >= 8:
            break

    rows: list[list[tuple[str, str]]] = [
        [("🔍 جستجوی کاربر", "adm_cli_search"), ("➕ ساخت کاربر جدید", "adm_cli_new")],
    ]
    for email in seen:
        rows.append([(f"👤 {email}", f"adm_cli_view:{email[:45]}")])
    rows.append([("🔙 بازگشت", "adm_menu")])

    text = "👥 <b>مدیریت کاربران و تمدید</b>\n\nکاربر مورد نظر را انتخاب کنید یا جستجو بزنید:"
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=inline_kb(rows))
    else:
        await api.send_message(chat_id, text, reply_markup=inline_kb(rows))


async def _show_client_detail(db: Session, api: TelegramBotAPI, chat_id: str, email_query: str, edit_msg_id: int | None = None) -> None:
    norm = normalize_email(email_query)
    snaps = [s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm]
    if not snaps:
        await api.send_message(chat_id, f"کاربری با نام «{email_query}» یافت نشد.", reply_markup=inline_kb([[("🔙 کاربران", "adm_clients")]]))
        return

    primary = sorted(snaps, key=lambda s: (s.inbound_id, s.id))[0]
    now_ms = int(time.time() * 1000)
    exp_ms = _aggregate_expiry_ms([s.expiry_time_ms for s in snaps])
    if exp_ms == 0:
        days_str = "نامحدود"
    elif exp_ms < 0:
        days_str = f"{round(abs(exp_ms) / MS_PER_DAY, 1)} روز (شروع پس از اتصال)"
    else:
        rem = (exp_ms - now_ms) / MS_PER_DAY
        days_str = f"{max(0.0, round(rem, 1))} روز" if rem > 0 else "منقضی‌شده"

    total_b = sum(s.total_bytes for s in snaps)
    used_b = sum(s.used_bytes for s in snaps)
    gb_str = f"{round(used_b / BYTES_PER_GB, 2)} / {round(total_b / BYTES_PER_GB, 2)} GB" if total_b > 0 else f"{round(used_b / BYTES_PER_GB, 2)} GB / نامحدود"
    enabled = any(s.enable for s in snaps)
    portal_url = build_portal_url(db, ensure_portal_token(db, snaps))

    text = (
        f"👤 <b>مشخصات کاربر:</b> <code>{primary.email}</code>\n\n"
        f"🏷 گروه: <b>{primary.group_name}</b>\n"
        f"🔌 وضعیت: {'🟢 فعال' if enabled else '🔴 غیرفعال'}\n"
        f"📊 مصرف حجم: <b>{gb_str}</b>\n"
        f"⏳ زمان باقیمانده: <b>{days_str}</b>\n"
        f"🌐 پورتال مشتری: {portal_url}"
    )
    em = primary.email[:40]
    kb = inline_kb([
        [("🔄 تمدید اشتراک", f"adm_cli_renew:{em}")],
        [
            ("🔴 غیرفعال‌سازی" if enabled else "🟢 فعال‌سازی", f"adm_cli_toggle:{em}"),
            ("🔑 ریست لینک (UUID)", f"adm_cli_revoke:{em}"),
        ],
        [("🔙 لیست کاربران", "adm_clients")],
    ])
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=kb)
    else:
        await api.send_message(chat_id, text, reply_markup=kb)


# ─────────────────────────── 4. Plans & Discount Codes ───────────────────────────

async def _show_plans_admin(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    from app.models import PLAN_CATEGORY_LABELS, BotSalesLocation, infer_plan_category
    from app.services.sales_routing import ensure_bot_mode_groups, location_display_name, mode_display_label

    mode_groups = ensure_bot_mode_groups(db)
    group_id_to_mode = {g.id: mk for mk, g in mode_groups.items()}
    loc_map = {
        loc.id: location_display_name(loc)
        for loc in db.query(BotSalesLocation).all()
    }
    plans = (
        db.query(Plan)
        .filter(Plan.group_id.in_(list(group_id_to_mode.keys())))
        .order_by(Plan.group_id.asc(), Plan.is_active.desc(), Plan.price.asc(), Plan.id.asc())
        .all()
    )
    dcs = db.query(DiscountCode).order_by(DiscountCode.id.desc()).limit(8).all()

    lines = [
        "🏷 <b>پلن‌های فروشگاه (Social / AI / BotSales) و تخفیف‌ها</b>\n",
    ]
    rows: list[list[tuple[str, str]]] = [
        [("➕ پلن جدید فروشگاه", "adm_bot_plan_new"), ("🎟 کد تخفیف جدید", "adm_dc_new")],
    ]
    if not plans:
        lines.append("هنوز پلنی برای فروشگاه ربات تعریف نشده است.")
    else:
        for p in plans[:25]:
            st = "🟢" if p.is_active else "⚪"
            cat_key = infer_plan_category(p.duration_days, p.traffic_gb, p.category)
            cat_lbl = PLAN_CATEGORY_LABELS.get(cat_key, cat_key)
            mk = group_id_to_mode.get(p.group_id, "both")
            mode_lbl = mode_display_label(mk)
            loc_badge = f" | {loc_map.get(p.location_id, '')}" if p.location_id and p.location_id in loc_map else ""
            lines.append(f"{st} <b>{p.name}</b> ({mode_lbl}{loc_badge} • {cat_lbl}) — <b>{fmt_money(p.price, p.currency)}</b>")
            rows.append([
                (f"{'🔴 غیرفعال' if p.is_active else '🟢 فعال'} «{p.name[:16]}»", f"adm_bplan_tog:{p.id}"),
                ("🗑 حذف", f"adm_bplan_del:{p.id}"),
            ])

    if dcs:
        lines.append("\n<b>کدهای تخفیف:</b>")
        for d in dcs:
            val = f"{d.value:g}%" if d.discount_type == "percent" else fmt_money(d.value)
            lines.append(f"  • <code>{d.code}</code> ({val}) — مصرف: {d.used_count}/{d.max_uses or '∞'}")

    rows.append([("🔙 بازگشت", "adm_menu")])
    text = "\n".join(lines)
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=inline_kb(rows))
    else:
        await api.send_message(chat_id, text, reply_markup=inline_kb(rows))


async def _show_bot_plans_admin(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    await _show_plans_admin(db, api, chat_id, edit_msg_id=edit_msg_id)


# ─────────────────────────── 4b. Countries & Sample-User Inbound Routing ───────────────────────────

async def _show_locations_admin(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    from app.models import BotSalesLocation
    from app.services.sales_routing import get_location_mode_inbounds, location_display_name

    locs = (
        db.query(BotSalesLocation)
        .order_by(BotSalesLocation.sort_order.asc(), BotSalesLocation.id.asc())
        .all()
    )
    lines = [
        "🌍 <b>مدیریت کشورها و الگوهای اینباند (از روی کاربر نمونه 3x-ui)</b>\n",
        "<i>برای هر کشور می‌توانید کاربر نمونه Social، AI و هر دو را مشخص کنید تا API اینباندها را خودکار تشخیص دهد:</i>\n",
    ]
    rows: list[list[tuple[str, str]]] = [
        [("➕ افزودن کشور جدید", "adm_loc_new")],
    ]
    if not locs:
        lines.append("هنوز کشوری تعریف نشده است. روی «➕ افزودن کشور جدید» بزنید.")
    else:
        for loc in locs:
            st = "🟢" if loc.is_active else "⚪"
            soc_ids = get_location_mode_inbounds(loc, "social")
            ai_ids = get_location_mode_inbounds(loc, "ai")
            both_ids = get_location_mode_inbounds(loc, "both")
            lines.append(
                f"{st} <b>{location_display_name(loc)}</b>\n"
                f"   📱 Social: <code>{loc.sample_social_email or '—'}</code> → {soc_ids or '—'}\n"
                f"   🤖 AI: <code>{loc.sample_ai_email or '—'}</code> → {ai_ids or '—'}\n"
                f"   ✨ هر دو: <code>{loc.sample_both_email or 'خودکار'}</code> → {both_ids or '—'}"
            )
            rows.append([
                (f"⚙️ مدیریت {location_display_name(loc)}", f"adm_loc_view:{loc.id}"),
                ("🔄 همگام‌سازی", f"adm_loc_sync:{loc.id}"),
            ])

    rows.append([("🔙 بازگشت به پنل مدیریت", "adm_menu")])
    text = "\n".join(lines)
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=inline_kb(rows))
    else:
        await api.send_message(chat_id, text, reply_markup=inline_kb(rows))


async def _show_location_detail(
    db: Session,
    api: TelegramBotAPI,
    chat_id: str,
    loc_id: int,
    edit_msg_id: int | None = None,
) -> None:
    from app.models import BotSalesLocation
    from app.services.sales_routing import get_location_mode_inbounds, location_display_name

    loc = db.query(BotSalesLocation).filter(BotSalesLocation.id == loc_id).first()
    if not loc:
        await _show_locations_admin(db, api, chat_id, edit_msg_id=edit_msg_id)
        return

    try:
        meta = json.loads(loc.resolved_meta_json or "{}")
    except Exception:
        meta = {}

    def _fmt_mode(mk: str, sample_email: str) -> str:
        ids = get_location_mode_inbounds(loc, mk)
        inbs = (meta.get(mk) or {}).get("inbounds") or []
        if inbs:
            rem_str = "، ".join(f"#{i['id']} ({i['remark']})" for i in inbs)
        elif ids:
            rem_str = ", ".join(f"#{i}" for i in ids)
        else:
            rem_str = "تنظیم نشده"
        return f"نمونه: <code>{sample_email or ('خودکار' if mk == 'both' else '—')}</code>\n   اینباندها: {rem_str}"

    text = (
        f"🌍 <b>جزئیات کشور {location_display_name(loc)}</b>\n"
        f"وضعیت: <b>{'🟢 فعال' if loc.is_active else '🔴 غیرفعال'}</b> | نود 3x-ui: <b>#{loc.node_id or 'خودکار'}</b>\n\n"
        f"📱 <b>شبکه‌های اجتماعی (Social):</b>\n   {_fmt_mode('social', loc.sample_social_email)}\n\n"
        f"🤖 <b>هوش مصنوعی (AI):</b>\n   {_fmt_mode('ai', loc.sample_ai_email)}\n\n"
        f"✨ <b>هر دو (Social + AI):</b>\n   {_fmt_mode('both', loc.sample_both_email)}"
    )
    kb = inline_kb([
        [("✏️ نمونه Social", f"adm_loc_edit:{loc.id}:social"), ("✏️ نمونه AI", f"adm_loc_edit:{loc.id}:ai")],
        [("✏️ نمونه هر دو (Both)", f"adm_loc_edit:{loc.id}:both"), ("🔄 رفرش از 3x-ui", f"adm_loc_sync:{loc.id}")],
        [
            ("🔴 غیرفعال کردن" if loc.is_active else "🟢 فعال کردن", f"adm_loc_tog:{loc.id}"),
            ("🗑 حذف کشور", f"adm_loc_del:{loc.id}"),
        ],
        [("🔙 بازگشت به لیست کشورها", "adm_locations")],
    ])
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=kb)
    else:
        await api.send_message(chat_id, text, reply_markup=kb)


# ─────────────────────────── 5. Resellers & Allowed Inbounds ───────────────────────────

async def _fetch_available_inbounds(db: Session) -> list[tuple[int, str]]:
    try:
        _node, xui = build_client_for_node(db, None)
        inbounds = await xui.list_inbounds()
        out = [(int(i["id"]), str(i.get("remark") or f"Inbound #{i['id']}")) for i in inbounds]
        if out:
            return out
    except Exception:
        pass
    # Fallback to unique inbounds in ClientSnapshot
    snaps = db.query(ClientSnapshot.inbound_id, ClientSnapshot.inbound_remark).distinct().all()
    return [(int(r[0]), str(r[1] or f"Inbound #{r[0]}")) for r in snaps] or [(1, "Inbound #1")]


def _build_inbound_picker_kb(
    inbounds: list[tuple[int, str]],
    selected: set[int],
    toggle_prefix: str,
    save_cb: str,
    back_cb: str,
) -> dict[str, Any]:
    rows: list[list[tuple[str, str]]] = []
    for inb_id, remark in inbounds[:16]:
        mark = "✅" if inb_id in selected else "⬜"
        rows.append([(f"{mark} #{inb_id} — {remark[:24]}", f"{toggle_prefix}:{inb_id}")])
    rows.append([("💾 ذخیره اینباندهای انتخاب‌شده", save_cb)])
    rows.append([("🔙 انصراف", back_cb)])
    return inline_kb(rows)


async def _show_resellers_admin(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    resellers = db.query(AdminUser).filter(AdminUser.role == "reseller").order_by(AdminUser.id.desc()).all()
    lines = ["🤝 <b>مدیریت نمایندگان، کیف پول و اینباندها</b>\n"]
    rows: list[list[tuple[str, str]]] = [[("➕ تعریف نماینده جدید", "adm_res_new")]]

    if not resellers:
        lines.append("هنوز نماینده‌ای تعریف نشده است.")
    else:
        for r in resellers:
            grp = r.allowed_group or "—"
            grp_sales = (
                db.query(func.coalesce(func.sum(Transaction.amount), 0.0))
                .filter(
                    Transaction.group_name == grp,
                    Transaction.review_status == "confirmed",
                    Transaction.payment_status != "free",
                )
                .scalar()
                or 0.0
            )
            grp_settled = (
                db.query(func.coalesce(func.sum(Settlement.amount), 0.0))
                .filter(Settlement.group_name == grp)
                .scalar()
                or 0.0
            )
            debt = max(0.0, float(grp_sales) - float(grp_settled))
            try:
                inb_ids = json.loads(r.allowed_inbound_ids or "[]")
            except Exception:
                inb_ids = []
            inb_str = ",".join(str(x) for x in inb_ids) if inb_ids else "همه"
            lines.append(
                f"👤 <b>{r.username}</b> | گروه: <code>{grp}</code>\n"
                f"   💳 کیف پول: <b>{fmt_money(r.wallet_balance)}</b> | بدهی گروه: <b>{fmt_money(debt)}</b>\n"
                f"   🔌 اینباند مجاز: <code>{inb_str}</code>"
            )
            rows.append([
                (f"💰 شارژ {r.username}", f"adm_res_topup:{r.id}"),
                (f"🧾 تسویه {grp[:10]}", f"adm_res_settle:{grp[:24]}"),
                ("🔌 اینباند", f"adm_res_edit_inb:{r.id}"),
            ])

    rows.append([("🔙 بازگشت", "adm_menu")])
    text = "\n".join(lines)
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=inline_kb(rows))
    else:
        await api.send_message(chat_id, text, reply_markup=inline_kb(rows))


# ─────────────────────────── 6. Multi-Node 3x-ui ───────────────────────────

async def _show_nodes_admin(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    ensure_default_node(db)
    nodes = db.query(XuiNode).order_by(XuiNode.is_default.desc(), XuiNode.id.asc()).all()
    lines = ["🖥 <b>مدیریت سرورها (پنل‌های 3x-ui)</b>\n"]
    rows: list[list[tuple[str, str]]] = [
        [("➕ افزودن سرور جدید", "adm_node_new"), ("🔄 همگام‌سازی فوری", "adm_sync_now")],
    ]
    for n in nodes:
        st = "🟢" if n.last_status == "online" else ("🔴" if n.last_status == "offline" else "🟡")
        star = " ⭐" if n.is_default else ""
        lines.append(
            f"{st} <b>{n.name}</b>{star}\n"
            f"   🌐 <code>{n.base_url}</code>\n"
            f"   📊 CPU: {n.last_cpu_percent:.0f}% | RAM: {n.last_mem_percent:.0f}% | کاربران: {n.last_client_count}"
        )
        rows.append([(f"🩺 تست و بروزرسانی بار «{n.name[:20]}»", f"adm_node_chk:{n.id}")])
    rows.append([("🔙 بازگشت", "adm_menu")])
    text = "\n".join(lines)
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=inline_kb(rows))
    else:
        await api.send_message(chat_id, text, reply_markup=inline_kb(rows))


# ─────────────────────────── 7. Storefront Settings & Backup ───────────────────────────

async def _show_store_settings(db: Session, api: TelegramBotAPI, chat_id: str, edit_msg_id: int | None = None) -> None:
    cfg = get_notification_config(db)
    text = (
        "⚙️ <b>تنظیمات فروشگاه ربات و بکاپ دیتابیس</b>\n\n"
        f"🛒 وضعیت فروشگاه ربات: <b>{'🟢 فعال' if cfg.get('bot_enabled') else '🔴 غیرفعال'}</b>\n"
        f"💳 شماره کارت: <code>{cfg.get('bot_card_number') or 'ثبت نشده'}</code>\n"
        f"👤 نام صاحب کارت: <b>{cfg.get('bot_card_holder') or 'ثبت نشده'}</b>\n"
        f"🏷 گروه فروش ربات: <code>{cfg.get('bot_sales_group') or 'BotSales'}</code>\n"
        f"🔌 اینباند پیش‌فرض فروش: <code>{cfg.get('bot_default_inbound_ids') or 'خودکار (همه فعال‌ها)'}</code>\n"
        f"🧪 اکانت تست رایگان: <b>{'🟢 فعال' if cfg.get('bot_test_enabled') else '🔴 غیرفعال'}</b> ({cfg.get('bot_test_days')} روز / {cfg.get('bot_test_gb')} GB)"
    )
    kb = inline_kb([
        [("💳 تغییر شماره کارت", "adm_set_card"), ("👤 تغییر صاحب کارت", "adm_set_holder")],
        [("🏷 تغییر گروه فروش", "adm_set_group"), ("🔌 اینباند فروش", "adm_set_inbounds")],
        [
            ("🔴 خاموش کردن فروشگاه" if cfg.get("bot_enabled") else "🟢 روشن کردن فروشگاه", "adm_tog_store"),
            ("🧪 تغییر وضعیت تست", "adm_tog_test"),
        ],
        [("🗄 دریافت بکاپ فوری", "adm_backup_now"), ("♻️ بازیابی بکاپ", "adm_restore_start")],
        [("🔙 بازگشت", "adm_menu")],
    ])
    if edit_msg_id:
        await api.edit_message_text(chat_id, edit_msg_id, text, reply_markup=kb)
    else:
        await api.send_message(chat_id, text, reply_markup=kb)


# ─────────────────────────── Callback Router ───────────────────────────

async def handle_admin_callback(db: Session, api: TelegramBotAPI, callback: dict[str, Any]) -> bool:
    cb_id = str(callback.get("id") or "")
    data = str(callback.get("data") or "")
    if not data.startswith("adm_"):
        return False

    msg = callback.get("message") or {}
    chat_id = str((msg.get("chat") or {}).get("id") or (callback.get("from") or {}).get("id") or "")
    msg_id = msg.get("message_id")

    if not is_bot_admin(db, chat_id):
        await api.answer_callback_query(cb_id, "⛔ دسترسی مدیریت ندارید.", show_alert=True)
        return True

    await api.answer_callback_query(cb_id)

    if data == "adm_menu":
        clear_session(db, chat_id)
        await show_admin_menu(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_dash":
        await _show_dashboard(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_exp_new":
        set_session(db, chat_id, "adm_exp_title", {})
        await api.send_message(chat_id, "🧾 <b>ثبت هزینه جدید</b>\n\nعنوان هزینه را وارد کنید (مثلاً: سرور هتزنر ماهانه):")
        return True

    if data == "adm_finance_hub":
        await _show_finance_hub(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_orders":
        await _show_pending_orders(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_unpaid":
        await _show_unpaid_list(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data.startswith("adm_pay_ok:"):
        tx_id = int(data.split(":", 1)[1])
        ok, message = await _confirm_unpaid_tx(db, api, chat_id, tx_id)
        await api.send_message(chat_id, ("✅ " if ok else "⚠️ ") + message)
        await _show_unpaid_list(db, api, chat_id)
        return True

    if data.startswith("adm_ord_ok:"):
        order_id = int(data.split(":", 1)[1])
        order = db.query(BotOrder).filter(BotOrder.id == order_id).first()
        if not order:
            await api.send_message(chat_id, "سفارش یافت نشد.")
            return True
        ok, message = await fulfill_bot_order(db, api, order, admin_chat_id=chat_id)
        await api.send_message(chat_id, ("✅ " if ok else "❌ ") + message)
        return True

    if data.startswith("adm_ord_no:"):
        order_id = int(data.split(":", 1)[1])
        order = db.query(BotOrder).filter(BotOrder.id == order_id).first()
        if not order:
            await api.send_message(chat_id, "سفارش یافت نشد.")
            return True
        if order.status == "approved":
            await api.send_message(chat_id, "این سفارش قبلاً تأیید شده و قابل رد نیست.")
            return True
        order.status = "rejected"
        order.decided_at = datetime.now(timezone.utc)
        record_audit(
            db,
            actor=f"tg_admin:{chat_id}",
            actor_role="admin",
            action="bot_order_reject",
            target_type="order",
            target_id=order.id,
            summary=f"رد سفارش #{order.id} از ربات تلگرام",
        )
        db.commit()
        await api.send_message(
            order.tg_chat_id,
            f"❌ متأسفانه سفارش <b>#{order.id}</b> شما توسط مدیریت رد شد. در صورت نیاز با پشتیبانی تماس بگیرید.",
        )
        await api.send_message(chat_id, f"❌ سفارش #{order.id} رد شد و به مشتری اطلاع داده شد.")
        return True

    # Clients
    if data == "adm_clients":
        await _show_clients_menu(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_cli_search":
        set_session(db, chat_id, "adm_cli_search", {})
        await api.send_message(chat_id, "🔍 بخشی از نام کاربری (ایمیل) اشتراک را ارسال کنید:")
        return True

    if data == "adm_cli_new":
        set_session(db, chat_id, "adm_cli_new", {})
        await api.send_message(
            chat_id,
            "➕ <b>ساخت کاربر جدید</b>\n\n"
            "اطلاعات را در یک خط با خط عمودی <code>|</code> ارسال کنید:\n"
            "<code>نام_کاربری | گروه | روز | حجمGB | مبلغ</code>\n\n"
            "مثال:\n<code>ali_vip | VIP | 30 | 50 | 150000</code>",
        )
        return True

    if data.startswith("adm_cli_view:"):
        email = data.split(":", 1)[1]
        await _show_client_detail(db, api, chat_id, email, edit_msg_id=msg_id)
        return True

    if data.startswith("adm_cli_toggle:"):
        email = data.split(":", 1)[1]
        norm = normalize_email(email)
        snaps = [s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm]
        if not snaps:
            await api.send_message(chat_id, "کاربر یافت نشد.")
            return True
        primary = sorted(snaps, key=lambda s: (s.inbound_id, s.id))[0]
        new_enable = not any(s.enable for s in snaps)
        _node, xui = build_client_for_node(db, primary.node_id)
        targets = [(s.inbound_id, s.client_uuid, json.loads(s.raw_client_json or "{}")) for s in snaps]
        async with get_sync_lock():
            try:
                await xui.set_client_enable(primary.email, targets, enable=new_enable)
            except XUIClientError as exc:
                await api.send_message(chat_id, f"❌ خطای 3x-ui: {exc}")
                return True
            for s in snaps:
                s.enable = new_enable
            record_audit(
                db,
                actor=f"tg_admin:{chat_id}",
                actor_role="admin",
                action="toggle_client_tg",
                target_type="client",
                target_id=primary.email,
                summary=f"{'فعال‌سازی' if new_enable else 'غیرفعال‌سازی'} کاربر «{primary.email}» از تلگرام",
            )
            db.commit()
        await _show_client_detail(db, api, chat_id, primary.email, edit_msg_id=msg_id)
        return True

    if data.startswith("adm_cli_revoke:"):
        email = data.split(":", 1)[1]
        norm = normalize_email(email)
        snaps = [s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm]
        if not snaps:
            await api.send_message(chat_id, "کاربر یافت نشد.")
            return True
        primary = sorted(snaps, key=lambda s: (s.inbound_id, s.id))[0]
        _node, xui = build_client_for_node(db, primary.node_id)
        targets = [(s.inbound_id, s.client_uuid, json.loads(s.raw_client_json or "{}")) for s in snaps]
        async with get_sync_lock():
            try:
                updated, new_sub = await xui.revoke_client_uuid(primary.email, targets)
            except XUIClientError as exc:
                await api.send_message(chat_id, f"❌ خطا در ریست لینک: {exc}")
                return True
            for s, ur in zip(snaps, updated):
                s.client_uuid = ur.client_uuid
                s.raw_client_json = json.dumps(ur.raw_client, ensure_ascii=False)
            record_audit(
                db,
                actor=f"tg_admin:{chat_id}",
                actor_role="admin",
                action="revoke_uuid_tg",
                target_type="client",
                target_id=primary.email,
                summary=f"ریست UUID/لینک کاربر «{primary.email}» از تلگرام",
            )
            db.commit()
        await api.send_message(chat_id, f"🔑 لینک اشتراک <code>{primary.email}</code> با موفقیت ریست شد. (subId جدید: <code>{new_sub}</code>)")
        return True

    if data.startswith("adm_cli_renew:"):
        email = data.split(":", 1)[1]
        plans = db.query(Plan).filter(Plan.is_active.is_(True)).order_by(Plan.price.asc()).limit(12).all()
        if not plans:
            await api.send_message(chat_id, "هیچ پلن فعالی تعریف نشده است.")
            return True
        rows = [
            [(f"📦 {p.name} ({fmt_money(p.price, p.currency)})", f"adm_crp:{p.id}:{email[:36]}")]
            for p in plans
        ]
        rows.append([("🔙 بازگشت", f"adm_cli_view:{email[:40]}")])
        await api.edit_message_text(
            chat_id,
            msg_id,
            f"🔄 <b>تمدید اشتراک:</b> <code>{email}</code>\n\nپلن تمدید را انتخاب کنید:",
            reply_markup=inline_kb(rows),
        )
        return True

    if data.startswith("adm_crp:"):
        parts = data.split(":", 2)
        plan_id = int(parts[1])
        email = parts[2]
        plan = db.query(Plan).filter(Plan.id == plan_id).first()
        if not plan:
            await api.send_message(chat_id, "پلن یافت نشد.")
            return True
        kb = inline_kb([
            [("✅ ثبت به عنوان پرداخت‌شده", f"adm_crdo:paid:{plan.id}:{email[:32]}")],
            [("⏳ ثبت به عنوان پرداخت‌نشده (نسیه)", f"adm_crdo:unpaid:{plan.id}:{email[:32]}")],
            [("🔙 انصراف", f"adm_cli_view:{email[:40]}")],
        ])
        await api.edit_message_text(
            chat_id,
            msg_id,
            f"🔄 تأیید تمدید <code>{email}</code> با پلن <b>{plan.name}</b> ({fmt_money(plan.price, plan.currency)}):\n\nوضعیت پرداخت را انتخاب کنید:",
            reply_markup=kb,
        )
        return True

    if data.startswith("adm_crdo:"):
        parts = data.split(":", 3)
        pay_status = parts[1]
        plan_id = int(parts[2])
        email = parts[3]
        plan = db.query(Plan).filter(Plan.id == plan_id).first()
        norm = normalize_email(email)
        snaps = [s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm]
        if not plan or not snaps:
            await api.send_message(chat_id, "کاربر یا پلن یافت نشد.")
            return True
        primary = sorted(snaps, key=lambda s: (s.inbound_id, s.id))[0]
        node_obj, xui = build_client_for_node(db, primary.node_id)
        now_ms = int(time.time() * 1000)
        cur_exp = _aggregate_expiry_ms([s.expiry_time_ms for s in snaps])
        new_exp = 0 if plan.duration_days == 0 else (
            max(cur_exp, now_ms) + int(plan.duration_days * MS_PER_DAY) if cur_exp > now_ms else now_ms + int(plan.duration_days * MS_PER_DAY)
        )
        new_tot = int(round(plan.traffic_gb * BYTES_PER_GB)) if plan.traffic_gb > 0 else 0
        targets = [(s.inbound_id, s.client_uuid, json.loads(s.raw_client_json or "{}")) for s in snaps]
        async with get_sync_lock():
            try:
                updated = await xui.renew_user(
                    email=primary.email,
                    targets=targets,
                    new_expiry_ms=new_exp,
                    new_total_bytes=new_tot,
                    reset_traffic=plan.reset_traffic_on_renew,
                    enable=True,
                )
            except XUIClientError as exc:
                await api.send_message(chat_id, f"❌ خطای 3x-ui: {exc}")
                return True
            upd_map = {(r.inbound_id, r.client_uuid): r for r in updated}
            now_dt = datetime.now(timezone.utc)
            for s in snaps:
                ur = upd_map.get((s.inbound_id, s.client_uuid))
                if ur:
                    s.expiry_time_ms = ur.expiry_time_ms
                    s.total_bytes = ur.total_bytes
                    if plan.reset_traffic_on_renew:
                        s.used_bytes = 0
                    s.enable = True
                    s.raw_client_json = json.dumps(ur.raw_client, ensure_ascii=False)
                    s.last_synced_at = now_dt
            tx = Transaction(
                node_id=node_obj.id,
                client_uuid=primary.client_uuid,
                inbound_id=primary.inbound_id,
                email=primary.email,
                group_name=primary.group_name,
                plan_id=plan.id,
                plan_name=plan.name,
                source="billing_panel",
                event_type="renewal",
                delta_days=float(plan.duration_days),
                delta_gb=float(plan.traffic_gb),
                target_total_gb=float(plan.traffic_gb),
                amount=float(plan.price),
                currency=plan.currency,
                payment_status=pay_status,
                review_status="confirmed",
                note="تمدید از پنل مدیریت ربات تلگرام",
                created_at=now_dt,
                approved_at=now_dt if pay_status == "paid" else None,
            )
            db.add(tx)
            record_audit(
                db,
                actor=f"tg_admin:{chat_id}",
                actor_role="admin",
                action="renew_client_tg",
                target_type="client",
                target_id=primary.email,
                summary=f"تمدید «{primary.email}» با پلن «{plan.name}» ({pay_status}) از تلگرام",
            )
            db.commit()
        await api.send_message(
            chat_id,
            f"✅ اشتراک <code>{primary.email}</code> با پلن <b>{plan.name}</b> تمدید شد ({'پرداخت‌شده' if pay_status == 'paid' else 'پرداخت‌نشده'}).",
        )
        return True

    # Plans & Discounts
    if data == "adm_plans":
        await _show_plans_admin(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_bot_plans":
        await _show_bot_plans_admin(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_bot_plan_new":
        from app.models import SERVICE_MODE_ICONS, SERVICE_MODES

        rows = [
            [(f"{SERVICE_MODE_ICONS.get(mk, '🎯')} {mlbl}", f"adm_bp_mode:{mk}")]
            for mk, mlbl in SERVICE_MODES
        ]
        rows.append([("🔙 بازگشت", "adm_plans")])
        await api.edit_message_text(
            chat_id,
            msg_id,
            "🛒 <b>تعریف پلن فروشگاه (مرحله ۱ از ۴)</b>\n\nابتدا <b>نوع اکانت / گروه پلن</b> را انتخاب کنید:",
            reply_markup=inline_kb(rows),
        )
        return True

    if data.startswith("adm_bp_mode:"):
        from app.models import BotSalesLocation
        from app.services.sales_routing import location_display_name, mode_display_label

        mode_key = data.split(":", 1)[1]
        locs = (
            db.query(BotSalesLocation)
            .filter(BotSalesLocation.is_active.is_(True))
            .order_by(BotSalesLocation.sort_order.asc(), BotSalesLocation.id.asc())
            .all()
        )
        rows = [[("🌐 همه کشورها (مشترک)", f"adm_bp_loc:{mode_key}:0")]]
        loc_btns = [(location_display_name(loc), f"adm_bp_loc:{mode_key}:{loc.id}") for loc in locs]
        for i in range(0, len(loc_btns), 2):
            rows.append(loc_btns[i : i + 2])
        rows.append([("🔙 بازگشت", "adm_bot_plan_new")])
        await api.edit_message_text(
            chat_id,
            msg_id,
            f"🛒 <b>تعریف پلن ({mode_display_label(mode_key)}) — مرحله ۲ از ۴</b>\n\nاین پلن برای کدام کشور باشد؟",
            reply_markup=inline_kb(rows),
        )
        return True

    if data.startswith("adm_bp_loc:"):
        from app.models import PLAN_CATEGORIES
        from app.services.sales_routing import mode_display_label

        parts = data.split(":", 2)
        mode_key = parts[1]
        loc_id = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 0
        btns = [
            (f"{'♾️' if k == 'unlimited' else '📅'} {lbl}", f"adm_bp_cat:{mode_key}:{loc_id}:{k}")
            for k, lbl in PLAN_CATEGORIES
        ]
        rows = [btns[i : i + 2] for i in range(0, len(btns), 2)]
        rows.append([("🔙 بازگشت", f"adm_bp_mode:{mode_key}")])
        await api.edit_message_text(
            chat_id,
            msg_id,
            f"🛒 <b>تعریف پلن ({mode_display_label(mode_key)}) — مرحله ۳ از ۴</b>\n\nدسته‌بندی پلن را انتخاب کنید:",
            reply_markup=inline_kb(rows),
        )
        return True

    if data.startswith("adm_bp_cat:"):
        from app.models import PLAN_CATEGORY_LABELS
        from app.services.sales_routing import mode_display_label

        parts = data.split(":", 3)
        if len(parts) == 4:
            mode_key, loc_id, cat_key = parts[1], int(parts[2] or 0), parts[3]
        else:
            mode_key, loc_id, cat_key = "both", 0, parts[1]
        cat_lbl = PLAN_CATEGORY_LABELS.get(cat_key, cat_key)
        set_session(db, chat_id, "adm_bot_plan_new", {"service_mode": mode_key, "location_id": loc_id, "category": cat_key})
        await api.send_message(
            chat_id,
            f"🛒 <b>تعریف پلن ({mode_display_label(mode_key)} • {cat_lbl}) — مرحله ۴ از ۴</b>\n\n"
            "اطلاعات پلن را در یک خط با <code>|</code> ارسال کنید:\n"
            "<code>نام پلن | روز | حجمGB | قیمت</code>\n\n"
            "مثال:\n<code>یک ماهه 30 گیگ | 30 | 30 | 250000</code>",
        )
        return True

    # Countries & Sample-User Inbound Routing
    if data == "adm_locations":
        clear_session(db, chat_id)
        await _show_locations_admin(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_loc_new":
        set_session(db, chat_id, "adm_loc_name", {})
        await api.send_message(
            chat_id,
            "🌍 <b>افزودن کشور جدید (مرحله ۱ از ۴)</b>\n\n"
            "نام کشور را وارد کنید (پرچم به صورت خودکار تشخیص داده می‌شود یا می‌توانید خودتان بزنید):\n"
            "مثال: <code>آمریکا</code> یا <code>🇳🇱 هلند</code>\n\n"
            "<i>برای لغو، «انصراف» بفرستید.</i>",
        )
        return True

    if data.startswith("adm_loc_view:"):
        loc_id = int(data.split(":", 1)[1])
        await _show_location_detail(db, api, chat_id, loc_id, edit_msg_id=msg_id)
        return True

    if data.startswith("adm_loc_sync:"):
        from app.models import BotSalesLocation
        from app.services.sales_routing import sync_location_samples

        loc_id = int(data.split(":", 1)[1])
        loc = db.query(BotSalesLocation).filter(BotSalesLocation.id == loc_id).first()
        if loc:
            await sync_location_samples(db, loc)
            await api.send_message(chat_id, f"🔄 الگوهای کشور <b>{loc.flag} {loc.name}</b> از 3x-ui بروزرسانی شد.")
            await _show_location_detail(db, api, chat_id, loc_id)
        return True

    if data.startswith("adm_loc_edit:"):
        from app.services.sales_routing import mode_display_label

        parts = data.split(":", 2)
        loc_id = int(parts[1])
        mk = parts[2]
        set_session(db, chat_id, "adm_loc_edit_sample", {"loc_id": loc_id, "mode": mk})
        extra_hint = "\nیا <code>auto</code> بفرستید تا خودکار از ترکیب Social + AI ساخته شود." if mk == "both" else ""
        await api.send_message(
            chat_id,
            f"✏️ <b>ویرایش کاربر نمونه برای {mode_display_label(mk)}</b>\n\n"
            f"نام کاربری (email) یک یوزر نمونه موجود در 3x-ui را ارسال کنید (یا <code>-</code> برای پاک کردن):{extra_hint}",
        )
        return True

    if data.startswith("adm_loc_tog:"):
        from app.models import BotSalesLocation

        loc_id = int(data.split(":", 1)[1])
        loc = db.query(BotSalesLocation).filter(BotSalesLocation.id == loc_id).first()
        if loc:
            loc.is_active = not loc.is_active
            db.commit()
        await _show_location_detail(db, api, chat_id, loc_id, edit_msg_id=msg_id)
        return True

    if data.startswith("adm_loc_del:"):
        from app.models import BotSalesLocation

        loc_id = int(data.split(":", 1)[1])
        loc = db.query(BotSalesLocation).filter(BotSalesLocation.id == loc_id).first()
        if loc:
            db.delete(loc)
            db.commit()
        await _show_locations_admin(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data.startswith("adm_bplan_tog:"):
        pid = int(data.split(":", 1)[1])
        plan = db.query(Plan).filter(Plan.id == pid).first()
        if plan:
            plan.is_active = not plan.is_active
            db.commit()
        await _show_bot_plans_admin(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data.startswith("adm_bplan_del:"):
        pid = int(data.split(":", 1)[1])
        plan = db.query(Plan).filter(Plan.id == pid).first()
        if plan:
            db.delete(plan)
            db.commit()
        await _show_bot_plans_admin(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_plan_new":
        set_session(db, chat_id, "adm_plan_new", {})
        await api.send_message(
            chat_id,
            "➕ <b>تعریف پلن جدید</b>\n\n"
            "در یک خط با <code>|</code> ارسال کنید:\n"
            "<code>نام پلن | روز | حجمGB | قیمت</code>\n\n"
            "مثال:\n<code>یک‌ماهه ۵۰ گیگ | 30 | 50 | 150000</code>",
        )
        return True

    if data.startswith("adm_plan_tog:"):
        pid = int(data.split(":", 1)[1])
        plan = db.query(Plan).filter(Plan.id == pid).first()
        if plan:
            plan.is_active = not plan.is_active
            db.commit()
        await _show_plans_admin(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_dc_new":
        set_session(db, chat_id, "adm_dc_new", {})
        await api.send_message(
            chat_id,
            "🎟 <b>ساخت کد تخفیف جدید</b>\n\n"
            "در یک خط با <code>|</code> ارسال کنید:\n"
            "<code>کد | درصد_تخفیف | سقف_استفاده</code>\n\n"
            "مثال:\n<code>OFF20 | 20 | 50</code>",
        )
        return True

    # Resellers
    if data == "adm_resellers":
        clear_session(db, chat_id)
        await _show_resellers_admin(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_res_new":
        set_session(db, chat_id, "adm_res_username", {})
        await api.send_message(chat_id, "🤝 <b>تعریف نماینده جدید (مرحله ۱ از ۴)</b>\n\nنام کاربری نماینده را وارد کنید (انگلیسی):")
        return True

    if data.startswith("adm_res_inb:"):
        inb_id = int(data.split(":", 1)[1])
        state, sdata = get_session(db, chat_id)
        if state != "adm_res_inbounds":
            return True
        selected = set(int(x) for x in sdata.get("selected_inbounds", []))
        if inb_id in selected:
            selected.remove(inb_id)
        else:
            selected.add(inb_id)
        sdata["selected_inbounds"] = sorted(selected)
        set_session(db, chat_id, "adm_res_inbounds", sdata)
        inbounds = [(int(x[0]), str(x[1])) for x in sdata.get("available_inbounds", [])]
        await api.edit_message_text(
            chat_id,
            msg_id,
            f"🔌 <b>انتخاب اینباندهای مجاز برای نماینده «{sdata.get('username')}»</b>\n"
            f"(در صورت انتخاب نکردن هیچ موردی، دسترسی به همه اینباندها باز خواهد بود)",
            reply_markup=_build_inbound_picker_kb(inbounds, selected, "adm_res_inb", "adm_res_save", "adm_resellers"),
        )
        return True

    if data == "adm_res_save":
        state, sdata = get_session(db, chat_id)
        if state != "adm_res_inbounds":
            return True
        uname = sdata["username"]
        pwd = sdata["password"]
        grp = sdata["group"]
        inb_ids = sorted(set(int(x) for x in sdata.get("selected_inbounds", [])))
        if db.query(AdminUser).filter(AdminUser.username == uname).first():
            clear_session(db, chat_id)
            await api.send_message(chat_id, f"❌ نام کاربری «{uname}» قبلاً ثبت شده است.")
            return True
        # Ensure GroupRule exists
        if not db.query(GroupRule).filter(GroupRule.name == grp).first():
            db.add(GroupRule(name=grp, match_type="prefix", pattern=f"{grp}_", priority=100))
        reseller = AdminUser(
            username=uname,
            password_hash=hash_password(pwd),
            role="reseller",
            allowed_group=grp,
            allowed_inbound_ids=json.dumps(inb_ids),
            wallet_enabled=True,
            wallet_balance=0.0,
            credit_limit=0.0,
            is_active=True,
        )
        db.add(reseller)
        record_audit(
            db,
            actor=f"tg_admin:{chat_id}",
            actor_role="admin",
            action="create_reseller_tg",
            target_type="reseller",
            target_id=uname,
            summary=f"تعریف نماینده «{uname}» (گروه {grp}، اینباندها: {inb_ids or 'همه'}) از تلگرام",
        )
        db.commit()
        clear_session(db, chat_id)
        await api.send_message(
            chat_id,
            f"✅ نماینده <b>{uname}</b> با موفقیت ایجاد شد!\n"
            f"🏷 گروه: <code>{grp}</code>\n"
            f"🔌 اینباندهای مجاز: <code>{inb_ids or 'همه'}</code>",
        )
        await _show_resellers_admin(db, api, chat_id)
        return True

    if data.startswith("adm_res_edit_inb:"):
        uid = int(data.split(":", 1)[1])
        user = db.query(AdminUser).filter(AdminUser.id == uid).first()
        if not user:
            await api.send_message(chat_id, "نماینده یافت نشد.")
            return True
        inbounds = await _fetch_available_inbounds(db)
        try:
            current = set(int(x) for x in json.loads(user.allowed_inbound_ids or "[]"))
        except Exception:
            current = set()
        set_session(
            db,
            chat_id,
            "adm_res_edit_inb",
            {"uid": uid, "selected_inbounds": sorted(current), "available_inbounds": inbounds},
        )
        await api.edit_message_text(
            chat_id,
            msg_id,
            f"🔌 <b>ویرایش اینباندهای مجاز برای «{user.username}»</b>",
            reply_markup=_build_inbound_picker_kb(
                inbounds, current, f"adm_res_einb:{uid}", f"adm_res_esave:{uid}", "adm_resellers"
            ),
        )
        return True

    if data.startswith("adm_res_einb:"):
        parts = data.split(":")
        uid, inb_id = int(parts[1]), int(parts[2])
        state, sdata = get_session(db, chat_id)
        if state != "adm_res_edit_inb" or sdata.get("uid") != uid:
            return True
        selected = set(int(x) for x in sdata.get("selected_inbounds", []))
        if inb_id in selected:
            selected.remove(inb_id)
        else:
            selected.add(inb_id)
        sdata["selected_inbounds"] = sorted(selected)
        set_session(db, chat_id, "adm_res_edit_inb", sdata)
        inbounds = [(int(x[0]), str(x[1])) for x in sdata.get("available_inbounds", [])]
        await api.edit_message_text(
            chat_id,
            msg_id,
            "🔌 <b>ویرایش اینباندهای مجاز نماینده</b>",
            reply_markup=_build_inbound_picker_kb(
                inbounds, selected, f"adm_res_einb:{uid}", f"adm_res_esave:{uid}", "adm_resellers"
            ),
        )
        return True

    if data.startswith("adm_res_esave:"):
        uid = int(data.split(":", 1)[1])
        state, sdata = get_session(db, chat_id)
        user = db.query(AdminUser).filter(AdminUser.id == uid).first()
        if user and state == "adm_res_edit_inb":
            inb_ids = sorted(set(int(x) for x in sdata.get("selected_inbounds", [])))
            user.allowed_inbound_ids = json.dumps(inb_ids)
            db.commit()
        clear_session(db, chat_id)
        await api.send_message(chat_id, "✅ اینباندهای مجاز نماینده بروزرسانی شد.")
        await _show_resellers_admin(db, api, chat_id)
        return True

    if data.startswith("adm_res_topup:"):
        uid = int(data.split(":", 1)[1])
        set_session(db, chat_id, "adm_res_topup_amt", {"uid": uid})
        await api.send_message(chat_id, "💰 مبلغ شارژ کیف پول نماینده را به عدد وارد کنید (مثلاً <code>500000</code>):")
        return True

    if data.startswith("adm_res_settle:"):
        grp = data.split(":", 1)[1]
        set_session(db, chat_id, "adm_res_settle_amt", {"group": grp})
        await api.send_message(chat_id, f"🧾 مبلغ تسویه گروه <code>{grp}</code> را به عدد وارد کنید:")
        return True

    # Multi-Node 3x-ui
    if data == "adm_nodes":
        await _show_nodes_admin(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_node_new":
        set_session(db, chat_id, "adm_node_name", {})
        await api.send_message(
            chat_id,
            "➕ <b>افزودن پنل 3x-ui جدید (مرحله ۱ از ۴)</b>\n\n"
            "نام دلخواه این سرور را وارد کنید (مثلاً <code>آلمان ۲</code>):\n\n"
            "<i>برای لغو، <code>انصراف</code> را ارسال کنید.</i>",
        )
        return True

    if data.startswith("adm_node_chk:"):
        nid = int(data.split(":", 1)[1])
        node, xui = build_client_for_node(db, nid)
        now_dt = datetime.now(timezone.utc)
        try:
            live_clients = await xui.list_clients()
            clients_cnt = len({normalize_email(c.email) for c in live_clients})
            status = await xui.get_server_status()
            node.last_client_count = clients_cnt
            node.last_cpu_percent = float(status.get("cpu") or 0.0)
            node.last_mem_percent = float(status.get("mem_percent") or 0.0)
            node.last_status = "online"
            node.last_checked_at = now_dt
            db.commit()
            await api.send_message(
                chat_id,
                f"🟢 سرور <b>{node.name}</b> آنلاین است!\n"
                f"CPU: {node.last_cpu_percent:.1f}% | RAM: {node.last_mem_percent:.1f}% | کاربران: {clients_cnt}",
            )
        except Exception as exc:
            node.last_status = "offline"
            node.last_checked_at = now_dt
            db.commit()
            await api.send_message(chat_id, f"🔴 خطا در اتصال به سرور <b>{node.name}</b>:\n<code>{exc}</code>")
        await _show_nodes_admin(db, api, chat_id)
        return True

    if data == "adm_sync_now":
        _node, xui = build_client_for_node(db, None)
        log = await run_sync_cycle(db, xui)
        await api.send_message(
            chat_id,
            f"🔄 همگام‌سازی انجام شد!\nوضعیت: <b>{log.status}</b> | کاربران اسکن‌شده: <b>{log.clients_scanned}</b> | رویدادها: <b>{log.events_detected}</b>",
        )
        return True

    # Storefront Settings & Backup
    if data == "adm_store":
        await _show_store_settings(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_set_card":
        set_session(db, chat_id, "adm_set_card", {})
        await api.send_message(chat_id, "💳 شماره کارت جدید (۱۶ رقمی) را ارسال کنید:")
        return True

    if data == "adm_set_holder":
        set_session(db, chat_id, "adm_set_holder", {})
        await api.send_message(chat_id, "👤 نام و نام خانوادگی صاحب کارت را ارسال کنید:")
        return True

    if data == "adm_set_group":
        set_session(db, chat_id, "adm_set_group", {})
        await api.send_message(chat_id, "🏷 نام گروه پیش‌فرض فروش ربات را ارسال کنید (مثلاً <code>BotSales</code>):")
        return True

    if data == "adm_set_inbounds":
        set_session(db, chat_id, "adm_set_inbounds", {})
        await api.send_message(chat_id, "🔌 شناسه اینباندهای فروش را با کاما ارسال کنید (مثلاً <code>1,2</code> یا <code>0</code> برای خودکار):")
        return True

    if data == "adm_tog_store":
        cfg = get_notification_config(db)
        upsert_runtime_setting(db, "bot_enabled", "false" if cfg.get("bot_enabled") else "true")
        await _show_store_settings(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_tog_test":
        cfg = get_notification_config(db)
        upsert_runtime_setting(db, "bot_test_enabled", "false" if cfg.get("bot_test_enabled") else "true")
        await _show_store_settings(db, api, chat_id, edit_msg_id=msg_id)
        return True

    if data == "adm_backup_now":
        try:
            info = create_sqlite_backup()
            res = await api.send_document(
                chat_id,
                Path(info["path"]),
                caption=f"🗄 بکاپ دیتابیس WarpDrive\n📦 {info['filename']} ({round(info['size_bytes'] / 1024, 1)} KB)",
            )
            if not res.get("ok"):
                await api.send_message(chat_id, f"⚠️ بکاپ ساخته شد اما ارسال به تلگرام خطا داد: {res.get('description')}")
        except Exception as exc:
            await api.send_message(chat_id, f"❌ خطا در ساخت بکاپ: {exc}")
        return True

    if data == "adm_restore_start":
        set_session(db, chat_id, "adm_restore_wait_file", {})
        await api.send_message(
            chat_id,
            "♻️ <b>بازیابی دیتابیس از فایل بکاپ</b>\n\n"
            "فایل بکاپ <code>.db.gz</code> یا <code>.db</code> خود را همینجا <b>فوروارد یا ارسال</b> کنید.\n"
            "⚠️ قبل از جایگزینی، یک بکاپ امنیتی از دیتابیس فعلی گرفته می‌شود و سلامت فایل بررسی می‌گردد.\n\n"
            "برای لغو، <code>انصراف</code> را ارسال کنید.",
        )
        return True

    return True


# ─────────────────────────── Message & FSM Handler ───────────────────────────

async def handle_admin_message(db: Session, api: TelegramBotAPI, message: dict[str, Any]) -> bool:
    chat_id = str((message.get("chat") or {}).get("id") or "")
    text = str(message.get("text") or "").strip()

    if not is_bot_admin(db, chat_id):
        return False

    if text in ("🛠 پنل مدیریت", "/admin"):
        clear_session(db, chat_id)
        await show_admin_menu(db, api, chat_id)
        return True

    state, sdata = get_session(db, chat_id)
    if not state.startswith("adm_"):
        return False

    # Cancel shortcut
    if text in ("/cancel", "انصراف"):
        clear_session(db, chat_id)
        await show_admin_menu(db, api, chat_id)
        return True

    # Restore backup document FSM
    if state == "adm_restore_wait_file":
        doc = message.get("document")
        if not doc or not doc.get("file_id"):
            await api.send_message(chat_id, "⚠️ لطفاً فایل بکاپ (<code>.db.gz</code> یا <code>.db</code>) را به صورت فایل (Document) ارسال یا فوروارد کنید (یا <code>انصراف</code> بزنید).")
            return True
        fname = str(doc.get("file_name") or "telegram_backup.db.gz")
        await api.send_message(chat_id, f"⏳ در حال دریافت و اعتبارسنجی فایل <code>{fname}</code> ...")
        try:
            raw = await api.download_file_bytes(str(doc["file_id"]))
            result = restore_sqlite_backup_bytes(raw, filename=fname)
            clear_session(db, chat_id)
            st = result.get("stats") or {}
            await api.send_message(
                chat_id,
                (
                    f"✅ <b>بازیابی دیتابیس با موفقیت انجام شد!</b>\n\n"
                    f"📦 فایل: <code>{fname}</code>\n"
                    f"👥 کاربران: <b>{st.get('clients', 0)}</b>\n"
                    f"💳 تراکنش‌ها: <b>{st.get('transactions', 0)}</b>\n"
                    f"🏷 پلن‌ها: <b>{st.get('plans', 0)}</b>\n"
                    f"🤝 نمایندگان: <b>{st.get('resellers', 0)}</b>\n"
                    f"🛡 بکاپ امنیتی قبلی: <code>{result.get('safety_backup') or '—'}</code>"
                ),
            )
        except Exception as exc:
            await api.send_message(chat_id, f"❌ خطا در بازیابی بکاپ:\n<code>{exc}</code>")
        return True

    # Expense FSM
    if state == "adm_exp_title":
        set_session(db, chat_id, "adm_exp_amount", {"title": text})
        await api.send_message(chat_id, "💵 مبلغ هزینه را به عدد وارد کنید (مثلاً <code>1500000</code>):")
        return True

    if state == "adm_exp_amount":
        try:
            amount = float(text.replace(",", "").strip())
            if amount <= 0:
                raise ValueError
        except ValueError:
            await api.send_message(chat_id, "⚠️ لطفاً یک عدد معتبر وارد کنید:")
            return True
        exp = Expense(
            title=sdata.get("title", "هزینه سرور"),
            category="server",
            amount=amount,
            currency=get_settings().default_currency,
            billing_cycle="monthly",
            note="ثبت‌شده از ربات تلگرام",
        )
        db.add(exp)
        record_audit(
            db,
            actor=f"tg_admin:{chat_id}",
            actor_role="admin",
            action="create_expense_tg",
            target_type="expense",
            target_id=exp.title,
            summary=f"ثبت هزینه «{exp.title}» به مبلغ {fmt_money(amount)} از تلگرام",
        )
        db.commit()
        clear_session(db, chat_id)
        await api.send_message(chat_id, f"✅ هزینه <b>{exp.title}</b> ({fmt_money(amount)}) ثبت شد.")
        await _show_dashboard(db, api, chat_id)
        return True

    # Client search FSM
    if state == "adm_cli_search":
        clear_session(db, chat_id)
        q = text.lower()
        matches = []
        seen = set()
        for s in db.query(ClientSnapshot).all():
            if q in s.email.lower() and normalize_email(s.email) not in seen:
                seen.add(normalize_email(s.email))
                matches.append(s.email)
                if len(matches) >= 10:
                    break
        if not matches:
            await api.send_message(chat_id, "کاربری با این عبارت یافت نشد.", reply_markup=inline_kb([[("🔙 کاربران", "adm_clients")]]))
            return True
        if len(matches) == 1:
            await _show_client_detail(db, api, chat_id, matches[0])
            return True
        rows = [[(f"👤 {em}", f"adm_cli_view:{em[:45]}")] for em in matches]
        rows.append([("🔙 کاربران", "adm_clients")])
        await api.send_message(chat_id, f"🔍 <b>نتایج جستجو برای «{text}»:</b>", reply_markup=inline_kb(rows))
        return True

    # Create Client FSM
    if state == "adm_cli_new":
        parts = [p.strip() for p in text.split("|")]
        if len(parts) < 5:
            await api.send_message(chat_id, "⚠️ فرمت صحیح: <code>نام_کاربری | گروه | روز | حجمGB | مبلغ</code>")
            return True
        email, grp, days_s, gb_s, price_s = parts[0], parts[1], parts[2], parts[3], parts[4]
        try:
            days = int(days_s)
            gb = float(gb_s)
            price = float(price_s.replace(",", ""))
        except ValueError:
            await api.send_message(chat_id, "⚠️ روز، حجم و مبلغ باید عدد باشند.")
            return True
        clear_session(db, chat_id)
        node_obj = select_least_loaded_node(db)
        _n, xui = build_client_for_node(db, node_obj.id)
        cfg = get_notification_config(db)
        inbound_ids = parse_inbound_ids_csv(cfg.get("bot_default_inbound_ids", ""))
        if not inbound_ids:
            try:
                inbs = await xui.list_inbounds()
                inbound_ids = [int(i["id"]) for i in inbs if i.get("enable", True)] or [1]
            except Exception:
                inbound_ids = [1]
        expiry_ms = 0 if days == 0 else -int(days * MS_PER_DAY)
        total_bytes = int(round(gb * BYTES_PER_GB)) if gb > 0 else 0
        now_dt = datetime.now(timezone.utc)
        async with get_sync_lock():
            try:
                created_rows, _sub_id = await xui.create_client(
                    email=email,
                    inbound_ids=inbound_ids,
                    expiry_time_ms=expiry_ms,
                    total_bytes=total_bytes,
                    group=grp,
                    enable=True,
                )
            except XUIClientError as exc:
                await api.send_message(chat_id, f"❌ خطای 3x-ui: {exc}")
                return True
            rules = db.query(GroupRule).all()
            gm = _resolve_client_group(db, email, grp, rules)
            snaps = []
            for r in created_rows:
                snap = _upsert_snapshot(db, None, r, gm, now_dt)
                snap.node_id = node_obj.id
                snaps.append(snap)
            tx = Transaction(
                node_id=node_obj.id,
                client_uuid=created_rows[0].client_uuid if created_rows else email,
                inbound_id=created_rows[0].inbound_id if created_rows else inbound_ids[0],
                email=email,
                group_name=gm.group_name,
                plan_name=f"{days} روز / {gb:g} GB",
                source="billing_panel",
                event_type="new_client",
                delta_days=float(days),
                delta_gb=float(gb),
                target_total_gb=float(gb),
                amount=price,
                currency=get_settings().default_currency,
                payment_status="unpaid" if price > 0 else "free",
                review_status="confirmed",
                note="ساخت کاربر از پنل مدیریت ربات تلگرام",
                created_at=now_dt,
                approved_at=None if price > 0 else now_dt,
            )
            db.add(tx)
            db.commit()
        portal_url = build_portal_url(db, ensure_portal_token(db, snaps))
        await api.send_message(
            chat_id,
            f"✅ کاربر <code>{email}</code> با موفقیت ساخته شد!\n🌐 پورتال اشتراک: {portal_url}",
        )
        return True

    # Bot Storefront Plan creation FSM (supports Social / AI / BotSales + optional country)
    if state == "adm_bot_plan_new":
        parts = [p.strip() for p in text.split("|")]
        if len(parts) < 4:
            await api.send_message(chat_id, "⚠️ فرمت صحیح: <code>نام پلن | روز | حجمGB | قیمت</code>")
            return True
        try:
            name, days, gb, price = parts[0], int(parts[1]), float(parts[2]), float(parts[3].replace(",", ""))
        except ValueError:
            await api.send_message(chat_id, "⚠️ روز، حجم و قیمت باید عدد باشند.")
            return True
        from app.models import infer_plan_category
        from app.services.sales_routing import get_group_for_mode, mode_display_label

        srv_mode = str(sdata.get("service_mode") or "both").strip().lower()
        loc_id = int(sdata.get("location_id") or 0) or None
        grp = get_group_for_mode(db, srv_mode)
        cat = infer_plan_category(days, gb, str(sdata.get("category") or ""))
        db.add(
            Plan(
                name=name,
                category=cat,
                duration_days=days,
                traffic_gb=gb,
                price=price,
                currency=get_settings().default_currency,
                group_id=grp.id,
                location_id=loc_id,
                reset_traffic_on_renew=True,
                is_active=True,
            )
        )
        db.commit()
        clear_session(db, chat_id)
        await api.send_message(
            chat_id,
            f"✅ پلن <b>{name}</b> ({mode_display_label(srv_mode)} • گروه <code>{grp.name}</code>) با قیمت <b>{fmt_money(price)}</b> ایجاد شد.",
        )
        await _show_bot_plans_admin(db, api, chat_id)
        return True

    # Country + 3 Sample Users Wizard FSM
    if state == "adm_loc_name":
        from app.services.sales_routing import detect_flag_for_country

        raw_name = text.strip()
        if not raw_name:
            await api.send_message(chat_id, "⚠️ نام کشور نمی‌تواند خالی باشد:")
            return True
        flag = detect_flag_for_country(raw_name)
        clean_name = raw_name[len(flag):].strip() if raw_name.startswith(flag) else raw_name
        set_session(db, chat_id, "adm_loc_social", {"name": clean_name or raw_name, "flag": flag})
        await api.send_message(
            chat_id,
            f"🌍 کشور: <b>{flag} {clean_name or raw_name}</b>\n\n"
            "📱 <b>مرحله ۲ از ۴ — کاربر نمونه شبکه‌های اجتماعی (Social):</b>\n"
            "نام کاربری (email) یک یوزر نمونه در 3x-ui که اینباندهای Social این کشور را دارد ارسال کنید\n"
            "(یا <code>-</code> بفرستید برای رد کردن):",
        )
        return True

    if state == "adm_loc_social":
        from app.services.sales_routing import inspect_sample_client

        raw = text.strip()
        sample_soc = "" if raw in ("-", "ندارد", "skip") else raw
        info_txt = ""
        if sample_soc:
            res = await inspect_sample_client(db, sample_soc)
            if res["found"]:
                rem = "، ".join(f"#{i['id']} ({i['remark']})" for i in res["inbounds"])
                info_txt = f"✅ الگوی <code>{res['email']}</code> شناسایی شد: {rem}\n\n"
            else:
                info_txt = f"⚠️ کاربر <code>{sample_soc}</code> فعلاً در 3x-ui پیدا نشد (ذخیره شد؛ بعداً با همگام‌سازی خوانده می‌شود).\n\n"
        sdata["sample_social_email"] = sample_soc
        set_session(db, chat_id, "adm_loc_ai", sdata)
        await api.send_message(
            chat_id,
            f"{info_txt}🤖 <b>مرحله ۳ از ۴ — کاربر نمونه هوش مصنوعی (AI):</b>\n"
            "نام کاربری (email) یک یوزر نمونه در 3x-ui که اینباندهای AI این کشور را دارد ارسال کنید\n"
            "(یا <code>-</code> بفرستید برای رد کردن):",
        )
        return True

    if state == "adm_loc_ai":
        from app.services.sales_routing import inspect_sample_client

        raw = text.strip()
        sample_ai = "" if raw in ("-", "ندارد", "skip") else raw
        info_txt = ""
        if sample_ai:
            res = await inspect_sample_client(db, sample_ai)
            if res["found"]:
                rem = "، ".join(f"#{i['id']} ({i['remark']})" for i in res["inbounds"])
                info_txt = f"✅ الگوی <code>{res['email']}</code> شناسایی شد: {rem}\n\n"
            else:
                info_txt = f"⚠️ کاربر <code>{sample_ai}</code> فعلاً در 3x-ui پیدا نشد (ذخیره شد؛ بعداً قابل همگام‌سازی است).\n\n"
        sdata["sample_ai_email"] = sample_ai
        set_session(db, chat_id, "adm_loc_both", sdata)
        await api.send_message(
            chat_id,
            f"{info_txt}✨ <b>مرحله ۴ از ۴ — کاربر نمونه هر دو (Social + AI):</b>\n"
            "نام کاربری (email) یک یوزر نمونه در 3x-ui برای حالت «هر دو» ارسال کنید\n"
            "(یا <code>auto</code> بفرستید تا خودکار از ترکیب اینباندهای Social و AI ساخته شود):",
        )
        return True

    if state == "adm_loc_both":
        from app.models import BotSalesLocation
        from app.services.sales_routing import slugify_location_code, sync_location_samples

        raw = text.strip()
        sample_both = "" if raw.lower() in ("-", "auto", "خودکار", "ندارد", "skip") else raw
        existing_codes = {r[0] for r in db.query(BotSalesLocation.code).all()}
        loc_name = str(sdata.get("name") or "کشور")
        loc_flag = str(sdata.get("flag") or "🌐")
        loc = BotSalesLocation(
            code=slugify_location_code(loc_name, existing_codes),
            name=loc_name,
            flag=loc_flag,
            is_active=True,
            sample_social_email=str(sdata.get("sample_social_email") or ""),
            sample_ai_email=str(sdata.get("sample_ai_email") or ""),
            sample_both_email=sample_both,
        )
        db.add(loc)
        db.commit()
        db.refresh(loc)
        await sync_location_samples(db, loc)
        clear_session(db, chat_id)
        await api.send_message(chat_id, f"✅ کشور <b>{loc.flag} {loc.name}</b> با موفقیت ثبت و الگوهای اینباند آن استخراج شد!")
        await _show_location_detail(db, api, chat_id, loc.id)
        return True

    if state == "adm_loc_edit_sample":
        from app.models import BotSalesLocation
        from app.services.sales_routing import sync_location_samples

        loc_id = int(sdata.get("loc_id") or 0)
        mk = str(sdata.get("mode") or "both")
        loc = db.query(BotSalesLocation).filter(BotSalesLocation.id == loc_id).first()
        if not loc:
            clear_session(db, chat_id)
            await _show_locations_admin(db, api, chat_id)
            return True
        raw = text.strip()
        val = "" if raw.lower() in ("-", "auto", "خودکار", "ندارد", "clear") else raw
        if mk == "social":
            loc.sample_social_email = val
            if not val:
                loc.social_inbound_ids = "[]"
        elif mk == "ai":
            loc.sample_ai_email = val
            if not val:
                loc.ai_inbound_ids = "[]"
        else:
            loc.sample_both_email = val
            if not val:
                loc.both_inbound_ids = "[]"
        db.commit()
        await sync_location_samples(db, loc)
        clear_session(db, chat_id)
        await api.send_message(chat_id, f"✅ کاربر نمونه ذخیره و الگوهای کشور <b>{loc.flag} {loc.name}</b> بروزرسانی شد.")
        await _show_location_detail(db, api, chat_id, loc.id)
        return True

    # Plan creation FSM
    if state == "adm_plan_new":
        parts = [p.strip() for p in text.split("|")]
        if len(parts) < 4:
            await api.send_message(chat_id, "⚠️ فرمت صحیح: <code>نام پلن | روز | حجمGB | قیمت</code>")
            return True
        try:
            name, days, gb, price = parts[0], int(parts[1]), float(parts[2]), float(parts[3].replace(",", ""))
        except ValueError:
            await api.send_message(chat_id, "⚠️ روز، حجم و قیمت باید عدد باشند.")
            return True
        db.add(Plan(name=name, duration_days=days, traffic_gb=gb, price=price, currency=get_settings().default_currency, is_active=True))
        db.commit()
        clear_session(db, chat_id)
        await api.send_message(chat_id, f"✅ پلن <b>{name}</b> ({fmt_money(price)}) ایجاد شد.")
        await _show_plans_admin(db, api, chat_id)
        return True

    # Discount creation FSM
    if state == "adm_dc_new":
        parts = [p.strip() for p in text.split("|")]
        if len(parts) < 3:
            await api.send_message(chat_id, "⚠️ فرمت صحیح: <code>کد | درصد | سقف</code>")
            return True
        try:
            code, pct, max_uses = parts[0].upper(), float(parts[1]), int(parts[2])
        except ValueError:
            await api.send_message(chat_id, "⚠️ درصد و سقف استفاده باید عدد باشند.")
            return True
        if db.query(DiscountCode).filter(DiscountCode.code == code).first():
            await api.send_message(chat_id, "⚠️ این کد تخفیف قبلاً وجود دارد.")
            return True
        db.add(DiscountCode(code=code, discount_type="percent", value=pct, max_uses=max_uses, is_active=True))
        db.commit()
        clear_session(db, chat_id)
        await api.send_message(chat_id, f"✅ کد تخفیف <code>{code}</code> ({pct:g}%) ساخته شد.")
        await _show_plans_admin(db, api, chat_id)
        return True

    # Reseller creation FSM
    if state == "adm_res_username":
        uname = text.strip()
        if db.query(AdminUser).filter(AdminUser.username == uname).first():
            await api.send_message(chat_id, "⚠️ این نام کاربری قبلاً ثبت شده است. نام دیگری وارد کنید:")
            return True
        set_session(db, chat_id, "adm_res_password", {"username": uname})
        await api.send_message(chat_id, "🔑 <b>مرحله ۲ از ۴:</b> رمز عبور ورود نماینده به پنل وب را وارد کنید:")
        return True

    if state == "adm_res_password":
        sdata["password"] = text.strip()
        set_session(db, chat_id, "adm_res_group", sdata)
        await api.send_message(chat_id, "🏷 <b>مرحله ۳ از ۴:</b> نام گروه اختصاصی این نماینده را وارد کنید (مثلاً <code>AliReseller</code>):")
        return True

    if state == "adm_res_group":
        sdata["group"] = text.strip()
        inbounds = await _fetch_available_inbounds(db)
        sdata["available_inbounds"] = inbounds
        sdata["selected_inbounds"] = []
        set_session(db, chat_id, "adm_res_inbounds", sdata)
        await api.send_message(
            chat_id,
            f"🔌 <b>مرحله ۴ از ۴:</b> اینباندهای مجاز برای نماینده <b>{sdata['username']}</b> را انتخاب کنید و سپس «ذخیره» را بزنید:",
            reply_markup=_build_inbound_picker_kb(inbounds, set(), "adm_res_inb", "adm_res_save", "adm_resellers"),
        )
        return True

    if state == "adm_res_topup_amt":
        try:
            amount = float(text.replace(",", "").strip())
            if amount == 0:
                raise ValueError
        except ValueError:
            await api.send_message(chat_id, "⚠️ مبلغ معتبر وارد کنید:")
            return True
        user = db.query(AdminUser).filter(AdminUser.id == int(sdata["uid"])).first()
        if not user:
            clear_session(db, chat_id)
            await api.send_message(chat_id, "نماینده یافت نشد.")
            return True
        user.wallet_enabled = True
        user.wallet_balance = float(user.wallet_balance or 0.0) + amount
        db.add(
            WalletTransaction(
                user_id=user.id,
                amount=amount,
                balance_after=user.wallet_balance,
                tx_type="topup" if amount > 0 else "adjustment",
                note="شارژ کیف پول از ربات تلگرام",
                created_by=f"tg_admin:{chat_id}",
            )
        )
        db.commit()
        clear_session(db, chat_id)
        await api.send_message(
            chat_id,
            f"✅ کیف پول نماینده <b>{user.username}</b> به مبلغ <b>{fmt_money(amount)}</b> شارژ شد.\n"
            f"موجودی جدید: <b>{fmt_money(user.wallet_balance)}</b>",
        )
        return True

    if state == "adm_res_settle_amt":
        try:
            amount = float(text.replace(",", "").strip())
            if amount <= 0:
                raise ValueError
        except ValueError:
            await api.send_message(chat_id, "⚠️ مبلغ معتبر وارد کنید:")
            return True
        grp = sdata["group"]
        db.add(Settlement(group_name=grp, amount=amount, currency=get_settings().default_currency, note="ثبت تسویه از ربات تلگرام"))
        db.commit()
        clear_session(db, chat_id)
        await api.send_message(chat_id, f"✅ تسویه گروه <code>{grp}</code> به مبلغ <b>{fmt_money(amount)}</b> ثبت شد.")
        return True

    # Add Node FSM (Step-by-step 4-stage wizard)
    if state == "adm_node_name":
        name = text.strip()
        if db.query(XuiNode).filter(XuiNode.name == name).first():
            await api.send_message(chat_id, "⚠️ سروری با این نام قبلاً ثبت شده است. نام دیگری وارد کنید:")
            return True
        set_session(db, chat_id, "adm_node_url", {"name": name})
        await api.send_message(
            chat_id,
            "🌐 <b>مرحله ۲ از ۴:</b> آدرس کامل پنل 3x-ui را ارسال کنید:\n"
            "مثال:\n<code>https://de2.example.com:2053/panel</code>",
        )
        return True

    if state == "adm_node_url":
        base_url = text.strip().rstrip("/")
        if not base_url.startswith(("http://", "https://", "mock://")):
            base_url = f"https://{base_url}"
        sdata["base_url"] = base_url
        set_session(db, chat_id, "adm_node_user", sdata)
        await api.send_message(chat_id, "👤 <b>مرحله ۳ از ۴:</b> نام کاربری (Username) ورود به پنل 3x-ui را وارد کنید:")
        return True

    if state == "adm_node_user":
        sdata["username"] = text.strip()
        set_session(db, chat_id, "adm_node_pass", sdata)
        await api.send_message(chat_id, "🔑 <b>مرحله ۴ از ۴:</b> رمز عبور (Password) ورود به پنل 3x-ui را وارد کنید:")
        return True

    if state == "adm_node_pass":
        name = sdata["name"]
        base_url = sdata["base_url"]
        uname = sdata["username"]
        pwd = text.strip()
        db.add(XuiNode(name=name, base_url=base_url, username=uname, password=pwd, is_active=True, is_default=False))
        db.commit()
        clear_session(db, chat_id)
        await api.send_message(chat_id, f"✅ سرور <b>{name}</b> (<code>{base_url}</code>) با موفقیت اضافه شد.")
        await _show_nodes_admin(db, api, chat_id)
        return True

    # Storefront Settings FSM
    if state == "adm_set_card":
        upsert_runtime_setting(db, "bot_card_number", text)
        clear_session(db, chat_id)
        await api.send_message(chat_id, f"✅ شماره کارت به <code>{text}</code> تغییر یافت.")
        await _show_store_settings(db, api, chat_id)
        return True

    if state == "adm_set_holder":
        upsert_runtime_setting(db, "bot_card_holder", text)
        clear_session(db, chat_id)
        await api.send_message(chat_id, f"✅ نام صاحب کارت به <b>{text}</b> تغییر یافت.")
        await _show_store_settings(db, api, chat_id)
        return True

    if state == "adm_set_group":
        upsert_runtime_setting(db, "bot_sales_group", text)
        clear_session(db, chat_id)
        await api.send_message(chat_id, f"✅ گروه فروش ربات به <code>{text}</code> تغییر یافت.")
        await _show_store_settings(db, api, chat_id)
        return True

    if state == "adm_set_inbounds":
        val = "" if text in ("0", "auto", "خودکار") else text
        upsert_runtime_setting(db, "bot_default_inbound_ids", val)
        clear_session(db, chat_id)
        await api.send_message(chat_id, f"✅ اینباندهای پیش‌فرض فروش به <code>{val or 'خودکار'}</code> تغییر یافت.")
        await _show_store_settings(db, api, chat_id)
        return True

    return False
