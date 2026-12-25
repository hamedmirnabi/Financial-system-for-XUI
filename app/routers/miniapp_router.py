from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl

from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.bot.api import TelegramBotAPI
from app.bot.customer_handlers import ORDER_STATUS_FA, _resolve_target_node_and_inbounds
from app.bot.state import (
    ensure_bot_plans_group,
    ensure_bot_user,
    fmt_money,
    generate_bot_username,
    get_admin_chat_ids,
    inline_kb,
    is_bot_admin,
)
from app.database import get_db
from app.models import (
    PLAN_CATEGORIES,
    PLAN_CATEGORY_LABELS,
    BotOrder,
    ClientSnapshot,
    GroupRule,
    Plan,
    infer_plan_category,
)
from app.routers.finance_router import validate_and_compute_discount
from app.routers.portal_router import _effective_sub_base, _extract_sub_id, build_portal_url, ensure_portal_token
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

logger = logging.getLogger("xui_billing.miniapp")

router = APIRouter(tags=["miniapp"])
STATIC_DIR = Path(__file__).resolve().parent.parent / "static"

INIT_DATA_MAX_AGE_SECONDS = 86400  # 24 hours


def verify_telegram_init_data(init_data: str, bot_token: str) -> dict[str, Any]:
    """Verify Telegram WebApp initData signature using official HMAC-SHA256 algorithm."""
    raw = (init_data or "").strip()
    token = (bot_token or "").strip()
    if not raw or not token:
        raise HTTPException(status_code=401, detail="احراز هویت تلگرام یافت نشد. لطفاً مینی‌اپ را از داخل ربات تلگرام باز کنید.")

    pairs = dict(parse_qsl(raw, keep_blank_values=True))
    received_hash = pairs.pop("hash", "")
    if not received_hash:
        raise HTTPException(status_code=401, detail="امضای احراز هویت تلگرام نامعتبر است.")

    data_check_string = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs.keys()))
    secret_key = hmac.new(b"WebAppData", token.encode("utf-8"), hashlib.sha256).digest()
    computed_hash = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(computed_hash, received_hash):
        raise HTTPException(status_code=401, detail="امضای نشست تلگرام معتبر نیست.")

    auth_date = int(pairs.get("auth_date") or 0)
    if auth_date > 0 and (time.time() - auth_date) > INIT_DATA_MAX_AGE_SECONDS:
        raise HTTPException(status_code=401, detail="نشست مینی‌اپ منقضی شده است. لطفاً دوباره از ربات باز کنید.")

    user_raw = pairs.get("user") or "{}"
    try:
        user_obj = json.loads(user_raw)
    except Exception as exc:
        raise HTTPException(status_code=401, detail="اطلاعات کاربر تلگرام نامعتبر است.") from exc

    if not isinstance(user_obj, dict) or not user_obj.get("id"):
        raise HTTPException(status_code=401, detail="شناسه کاربری تلگرام در نشست وجود ندارد.")

    return user_obj


def get_miniapp_user(
    x_telegram_init_data: str = Header(default="", alias="X-Telegram-Init-Data"),
    db: Session = Depends(get_db),
) -> tuple[dict[str, Any], Any]:
    cfg = get_notification_config(db)
    tg_user = verify_telegram_init_data(x_telegram_init_data, cfg.get("tg_bot_token", ""))
    bot_user = ensure_bot_user(db, tg_user)
    if bot_user.is_blocked:
        raise HTTPException(status_code=403, detail="دسترسی شما به فروشگاه مسدود شده است.")
    return tg_user, bot_user


@router.get("/miniapp")
def serve_miniapp_page():
    html_file = STATIC_DIR / "miniapp.html"
    if not html_file.exists():
        raise HTTPException(status_code=404, detail="صفحه مینی‌اپ یافت نشد.")
    return FileResponse(str(html_file))


@router.get("/api/miniapp/bootstrap")
def miniapp_bootstrap(
    request: Request,
    auth: tuple[dict[str, Any], Any] = Depends(get_miniapp_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    tg_user, bot_user = auth
    chat_id = str(bot_user.tg_chat_id)
    cfg = get_notification_config(db)
    from app.models import SERVICE_MODE_ICONS, SERVICE_MODES, BotSalesLocation
    from app.services.sales_routing import (
        ensure_bot_mode_groups,
        location_display_name,
        mode_display_label,
    )

    mode_groups = ensure_bot_mode_groups(db)
    gid_to_mode = {g.id: mk for mk, g in mode_groups.items()}

    plans = (
        db.query(Plan)
        .filter(Plan.group_id.in_(list(gid_to_mode.keys())), Plan.is_active.is_(True))
        .order_by(Plan.price.asc(), Plan.id.asc())
        .all()
    )

    plan_items: list[dict[str, Any]] = []
    cat_counts: dict[str, int] = {}
    for p in plans:
        cat = infer_plan_category(p.duration_days, p.traffic_gb, p.category)
        cat_counts[cat] = cat_counts.get(cat, 0) + 1
        smode = gid_to_mode.get(p.group_id, "both")
        plan_items.append(
            {
                "id": p.id,
                "name": p.name,
                "service_mode": smode,
                "service_mode_label": mode_display_label(smode),
                "location_id": p.location_id,
                "category": cat,
                "category_label": PLAN_CATEGORY_LABELS.get(cat, cat),
                "duration_days": p.duration_days,
                "traffic_gb": p.traffic_gb,
                "price": float(p.price),
                "currency": p.currency or "تومان",
            }
        )

    categories = [
        {"key": k, "label": lbl, "count": cat_counts.get(k, 0)}
        for k, lbl in PLAN_CATEGORIES
    ]

    locs = (
        db.query(BotSalesLocation)
        .filter(BotSalesLocation.is_active.is_(True))
        .order_by(BotSalesLocation.sort_order.asc(), BotSalesLocation.id.asc())
        .all()
    )
    location_items = [
        {
            "id": loc.id,
            "code": loc.code,
            "name": loc.name,
            "flag": loc.flag,
            "display_name": location_display_name(loc),
        }
        for loc in locs
    ]
    service_modes = [
        {"key": mk, "label": mlbl, "icon": SERVICE_MODE_ICONS.get(mk, "🎯")}
        for mk, mlbl in SERVICE_MODES
    ]

    # User's active services
    snaps = db.query(ClientSnapshot).filter(ClientSnapshot.tg_chat_id == chat_id).all()
    by_email: dict[str, list[ClientSnapshot]] = {}
    for s in snaps:
        by_email.setdefault(normalize_email(s.email), []).append(s)

    now_ms = int(time.time() * 1000)
    sub_base = _effective_sub_base(db, "")
    services: list[dict[str, Any]] = []
    for group_snaps in by_email.values():
        primary = sorted(group_snaps, key=lambda x: (x.inbound_id, x.id))[0]
        exp_ms = _aggregate_expiry_ms([s.expiry_time_ms for s in group_snaps])
        tot_b = max(s.total_bytes for s in group_snaps)
        used_b = max(s.used_bytes for s in group_snaps)
        total_gb = round(tot_b / BYTES_PER_GB, 2) if tot_b > 0 else 0.0
        used_gb = round(used_b / BYTES_PER_GB, 2)
        rem_gb = round(max(tot_b - used_b, 0) / BYTES_PER_GB, 2) if tot_b > 0 else None
        pct = min(100, round((used_b / tot_b) * 100)) if tot_b > 0 else 0

        if exp_ms == 0:
            days_left = None
            days_label = "نامحدود"
        elif exp_ms < 0:
            days_left = round(abs(exp_ms) / MS_PER_DAY, 1)
            days_label = f"{days_left:g} روز (از اولین اتصال)"
        else:
            rem_d = (exp_ms - now_ms) / MS_PER_DAY
            days_left = max(0.0, round(rem_d, 1))
            days_label = f"{days_left:g} روز" if rem_d > 0 else "منقضی‌شده"

        sub_id = _extract_sub_id(group_snaps)
        sub_url = f"{sub_base}{sub_id}" if (sub_base and sub_id) else ""
        portal_token = ensure_portal_token(db, group_snaps)
        portal_url = build_portal_url(db, portal_token, request)

        services.append(
            {
                "email": primary.email,
                "enable": any(s.enable for s in group_snaps),
                "total_gb": total_gb,
                "used_gb": used_gb,
                "remaining_gb": rem_gb,
                "usage_percent": pct,
                "days_left": days_left,
                "days_label": days_label,
                "sub_url": sub_url,
                "portal_url": portal_url,
            }
        )

    # User's recent orders
    orders_rows = (
        db.query(BotOrder)
        .filter(BotOrder.tg_chat_id == chat_id)
        .order_by(BotOrder.id.desc())
        .limit(15)
        .all()
    )
    orders = [
        {
            "id": o.id,
            "order_type": o.order_type,
            "target_email": o.target_email,
            "location_name": o.location_name,
            "service_mode": o.service_mode,
            "service_mode_label": mode_display_label(o.service_mode) if o.service_mode else "",
            "plan_name": o.plan_name,
            "base_amount": float(o.base_amount),
            "discount_code": o.discount_code,
            "discount_amount": float(o.discount_amount),
            "final_amount": float(o.final_amount),
            "status": o.status,
            "status_label": ORDER_STATUS_FA.get(o.status, o.status),
            "created_email": o.created_email,
            "created_at": o.created_at.isoformat() if o.created_at else "",
        }
        for o in orders_rows
    ]

    return {
        "user": {
            "chat_id": chat_id,
            "full_name": bot_user.full_name or tg_user.get("first_name") or "کاربر",
            "username": bot_user.username,
            "is_admin": is_bot_admin(db, chat_id),
            "used_test_account": bool(bot_user.used_test_account),
        },
        "store": {
            "enabled": bool(cfg.get("bot_enabled", True)),
            "card_number": cfg.get("bot_card_number") or "",
            "card_holder": cfg.get("bot_card_holder") or "",
            "support_username": cfg.get("bot_support_username") or "",
            "test_enabled": bool(cfg.get("bot_test_enabled", False)),
            "test_days": int(cfg.get("bot_test_days") or 1),
            "test_gb": float(cfg.get("bot_test_gb") or 1.0),
        },
        "locations": location_items,
        "service_modes": service_modes,
        "categories": categories,
        "plans": plan_items,
        "services": services,
        "orders": orders,
    }


@router.post("/api/miniapp/discount/check")
async def miniapp_check_discount(
    request: Request,
    _auth: tuple[dict[str, Any], Any] = Depends(get_miniapp_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    body = await request.json()
    plan_id = int(body.get("plan_id") or 0)
    code = str(body.get("code") or "").strip()
    plan = db.query(Plan).filter(Plan.id == plan_id, Plan.is_active.is_(True)).first()
    if not plan:
        raise HTTPException(status_code=404, detail="پلن انتخاب‌شده یافت نشد.")
    if not code:
        raise HTTPException(status_code=400, detail="کد تخفیف را وارد کنید.")

    cfg = get_notification_config(db)
    grp_name = cfg.get("bot_sales_group") or "BotSales"
    dc, disc_amt = validate_and_compute_discount(db, code=code, base_price=float(plan.price), group_name=grp_name)
    if not dc:
        raise HTTPException(status_code=400, detail="کد تخفیف نامعتبر است.")

    final_amount = max(round(float(plan.price) - float(disc_amt), 2), 0.0)
    return {
        "ok": True,
        "code": dc.code,
        "base_amount": float(plan.price),
        "discount_amount": float(disc_amt),
        "final_amount": final_amount,
        "currency": plan.currency or "تومان",
    }


@router.post("/api/miniapp/orders")
async def miniapp_create_order(
    plan_id: int = Form(...),
    order_type: str = Form(default="new"),
    target_email: str = Form(default=""),
    location_id: int = Form(default=0),
    service_mode: str = Form(default=""),
    discount_code: str = Form(default=""),
    receipt_text: str = Form(default=""),
    receipt_file: UploadFile | None = File(default=None),
    auth: tuple[dict[str, Any], Any] = Depends(get_miniapp_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    from app.models import BotSalesLocation
    from app.services.sales_routing import (
        get_location_mode_inbounds,
        location_display_name,
        mode_display_label,
    )

    _tg_user, bot_user = auth
    chat_id = str(bot_user.tg_chat_id)
    cfg = get_notification_config(db)

    if not cfg.get("bot_enabled", True):
        raise HTTPException(status_code=400, detail="فروشگاه در حال حاضر غیرفعال است.")

    plan = db.query(Plan).filter(Plan.id == plan_id, Plan.is_active.is_(True)).first()
    if not plan:
        raise HTTPException(status_code=404, detail="پلن انتخاب‌شده یافت نشد.")

    photo_bytes = await receipt_file.read() if receipt_file is not None else b""
    ref_text = receipt_text.strip()
    if not photo_bytes and not ref_text:
        raise HTTPException(status_code=400, detail="لطفاً تصویر رسید واریز را آپلود کنید یا شماره پیگیری را وارد نمایید.")

    disc_code_clean = ""
    disc_amt = 0.0
    if discount_code.strip():
        grp_name = cfg.get("bot_sales_group") or "BotSales"
        dc, amt = validate_and_compute_discount(
            db,
            code=discount_code.strip(),
            base_price=float(plan.price),
            group_name=grp_name,
        )
        if not dc:
            raise HTTPException(status_code=400, detail="کد تخفیف نامعتبر است.")
        disc_code_clean = dc.code
        disc_amt = float(amt)

    is_renew = order_type == "renew"
    loc = db.query(BotSalesLocation).filter(BotSalesLocation.id == location_id).first() if (not is_renew and location_id > 0) else None
    loc_name = location_display_name(loc) if loc else ""
    mode_clean = (service_mode or "").strip().lower() if not is_renew else ""
    if mode_clean not in ("social", "ai", "both"):
        mode_clean = "both" if loc else ""
    resolved_inbs = get_location_mode_inbounds(loc, mode_clean or "both") if loc else []

    final_amt = max(round(float(plan.price) - disc_amt, 2), 0.0)
    order = BotOrder(
        tg_chat_id=chat_id,
        order_type="renew" if is_renew else "new",
        target_email=target_email.strip() if is_renew else "",
        location_id=loc.id if loc else None,
        location_name=loc_name,
        service_mode=mode_clean,
        target_node_id=int(loc.node_id or 0) if loc else 0,
        resolved_inbound_ids=json.dumps(resolved_inbs),
        plan_id=plan.id,
        plan_name=plan.name,
        base_amount=float(plan.price),
        discount_code=disc_code_clean,
        discount_amount=disc_amt,
        final_amount=final_amt,
        status="pending_approval",
        receipt_text=ref_text,
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    # Notify all admins in Telegram with Approve / Reject inline buttons
    token = (cfg.get("tg_bot_token") or "").strip()
    proxy = (cfg.get("tg_proxy_url") or "").strip()
    if token:
        api = TelegramBotAPI(bot_token=token, proxy_url=proxy)
        loc_line = f"🌍 کشور: <b>{loc_name}</b>\n" if loc_name else ""
        mode_line = f"🎯 کاربری: <b>{mode_display_label(mode_clean)}</b>\n" if mode_clean else ""
        admin_caption = (
            f"🛍 <b>سفارش جدید از مینی‌اپ (#{order.id})</b>\n\n"
            f"👤 کاربر: {bot_user.full_name or '—'} (@{bot_user.username or 'ندارد'})\n"
            f"🆔 Chat ID: <code>{chat_id}</code>\n"
            f"📌 نوع: {'تمدید ' + order.target_email if order.order_type == 'renew' else 'خرید اکانت جدید'}\n"
            f"{loc_line}{mode_line}"
            f"📦 پلن: <b>{order.plan_name}</b>\n"
            f"💰 مبلغ: <b>{fmt_money(order.final_amount, plan.currency)}</b>"
            + (f" (تخفیف: {disc_code_clean})" if disc_code_clean else "")
            + f"\n📝 توضیح/پیگیری: {ref_text or '—'}"
        )
        adm_kb = inline_kb(
            [
                [("✅ تأیید و تحویل خودکار", f"adm_ord_ok:{order.id}"), ("❌ رد سفارش", f"adm_ord_no:{order.id}")],
            ]
        )
        fname = (receipt_file.filename if receipt_file and receipt_file.filename else "receipt.jpg")
        for aid in get_admin_chat_ids(db):
            try:
                if photo_bytes:
                    await api.send_photo_bytes(aid, photo_bytes, filename=fname, caption=admin_caption, reply_markup=adm_kb)
                else:
                    await api.send_message(aid, admin_caption, reply_markup=adm_kb)
            except Exception as exc:
                logger.warning("Failed to notify admin %s about miniapp order #%s: %s", aid, order.id, exc)

    return {
        "ok": True,
        "order_id": order.id,
        "status": order.status,
        "final_amount": float(order.final_amount),
        "message": f"سفارش #{order.id} با موفقیت ثبت شد و برای تأیید مدیر ارسال گردید.",
    }


@router.post("/api/miniapp/test-account")
async def miniapp_create_test_account(
    request: Request,
    auth: tuple[dict[str, Any], Any] = Depends(get_miniapp_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    _tg_user, bot_user = auth
    chat_id = str(bot_user.tg_chat_id)
    cfg = get_notification_config(db)

    if not cfg.get("bot_test_enabled"):
        raise HTTPException(status_code=400, detail="اکانت تست رایگان در حال حاضر غیرفعال است.")
    if bot_user.used_test_account and not is_bot_admin(db, chat_id):
        raise HTTPException(status_code=400, detail="شما قبلاً یک بار از اکانت تست رایگان استفاده کرده‌اید.")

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
            raise HTTPException(status_code=502, detail=f"خطا در ساخت اکانت تست: {exc}") from exc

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
    purl = build_portal_url(db, tok, request)
    xui_sub_base = ""
    try:
        xui_sub_base = await xui.get_subscription_base_url()
    except Exception:
        pass
    sub_base = _effective_sub_base(db, xui_sub_base)
    sub_url = f"{sub_base}{sub_id}" if (sub_base and sub_id) else ""

    return {
        "ok": True,
        "email": email,
        "days": t_days,
        "gb": t_gb,
        "sub_url": sub_url,
        "portal_url": purl,
    }
