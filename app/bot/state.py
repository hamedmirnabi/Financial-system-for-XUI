from __future__ import annotations

import json
import secrets
from datetime import datetime, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.models import BotSession, BotUser, RuntimeSetting
from app.services.notification_service import get_notification_config


def fmt_money(amount: float, currency: str = "تومان") -> str:
    return f"{int(round(float(amount or 0))):,} {currency}"


def get_admin_chat_ids(db: Session) -> set[str]:
    cfg = get_notification_config(db)
    ids: set[str] = set()
    main_id = str(cfg.get("tg_admin_chat_id") or "").strip()
    if main_id:
        ids.add(main_id)
    extra = str(cfg.get("tg_extra_admin_ids") or "").strip()
    for part in extra.replace("،", ",").split(","):
        p = part.strip()
        if p:
            ids.add(p)
    return ids


def is_bot_admin(db: Session, chat_id: str | int) -> bool:
    return str(chat_id).strip() in get_admin_chat_ids(db)


def ensure_bot_user(db: Session, tg_user: dict[str, Any]) -> BotUser:
    cid = str(tg_user.get("id") or "")
    user = db.query(BotUser).filter(BotUser.tg_chat_id == cid).first()
    uname = str(tg_user.get("username") or "").strip()
    full_name = " ".join(
        p for p in [str(tg_user.get("first_name") or "").strip(), str(tg_user.get("last_name") or "").strip()] if p
    )
    if user is None:
        user = BotUser(tg_chat_id=cid, username=uname, full_name=full_name)
        db.add(user)
        db.commit()
        db.refresh(user)
    else:
        dirty = False
        if uname and user.username != uname:
            user.username = uname
            dirty = True
        if full_name and user.full_name != full_name:
            user.full_name = full_name
            dirty = True
        if dirty:
            db.commit()
    return user


def get_session(db: Session, chat_id: str | int) -> tuple[str, dict[str, Any]]:
    cid = str(chat_id)
    row = db.query(BotSession).filter(BotSession.tg_chat_id == cid).first()
    if not row:
        return "", {}
    try:
        data = json.loads(row.data_json or "{}")
        if not isinstance(data, dict):
            data = {}
    except Exception:
        data = {}
    return row.state or "", data


def set_session(db: Session, chat_id: str | int, state: str, data: dict[str, Any] | None = None) -> None:
    cid = str(chat_id)
    now = datetime.now(timezone.utc)
    payload = json.dumps(data or {}, ensure_ascii=False, default=str)
    row = db.query(BotSession).filter(BotSession.tg_chat_id == cid).first()
    if row is None:
        db.add(BotSession(tg_chat_id=cid, state=state, data_json=payload, updated_at=now))
    else:
        row.state = state
        row.data_json = payload
        row.updated_at = now
    db.commit()


def clear_session(db: Session, chat_id: str | int) -> None:
    set_session(db, chat_id, "", {})


def upsert_runtime_setting(db: Session, key: str, value: str) -> None:
    now = datetime.now(timezone.utc)
    row = db.query(RuntimeSetting).filter(RuntimeSetting.key == key).first()
    if row:
        row.value = value
        row.updated_at = now
    else:
        db.add(RuntimeSetting(key=key, value=value, updated_at=now))
    db.commit()


def parse_inbound_ids_csv(raw: str) -> list[int]:
    out: list[int] = []
    for part in str(raw or "").replace("،", ",").split(","):
        p = part.strip()
        if p.isdigit():
            out.append(int(p))
    return sorted(set(out))


def generate_bot_username(prefix: str = "wd") -> str:
    clean = "".join(ch for ch in (prefix or "wd").lower() if ch.isalnum())[:8] or "wd"
    return f"{clean}_{secrets.token_hex(3)}"


def get_miniapp_url(db: Session) -> str:
    cfg = get_notification_config(db)
    base = (cfg.get("portal_base_url") or "https://acc.sadraguard.ir").strip().rstrip("/")
    if base and not base.startswith(("http://", "https://")):
        base = f"https://{base}"
    return f"{base}/miniapp"


def main_reply_keyboard(
    is_admin: bool,
    test_enabled: bool = False,
    miniapp_url: str = "",
) -> dict[str, Any]:
    rows: list[list[dict[str, Any]]] = [
        [{"text": "🛒 خرید سرویس جدید"}, {"text": "📦 سرویس‌های من"}],
        [{"text": "🧾 سفارش‌های من"}, {"text": "📖 راهنمای اتصال"}],
    ]
    row3: list[dict[str, Any]] = [{"text": "💬 پشتیبانی"}]
    if test_enabled:
        row3.insert(0, {"text": "🧪 اکانت تست رایگان"})
    rows.append(row3)
    if is_admin:
        rows.append([{"text": "🛠 پنل مدیریت"}])
    return {"keyboard": rows, "resize_keyboard": True}


def miniapp_inline_kb(miniapp_url: str) -> dict[str, Any] | None:
    if not (miniapp_url or "").startswith("https://"):
        return None
    return {
        "inline_keyboard": [
            [{"text": "🛍 ورود به فروشگاه مینی‌اپ (خرید سریع)", "web_app": {"url": miniapp_url}}]
        ]
    }


def inline_kb(rows: list[list[tuple[str, str]]]) -> dict[str, Any]:
    return {
        "inline_keyboard": [
            [{"text": label, "callback_data": cb} for (label, cb) in row]
            for row in rows
            if row
        ]
    }


def ensure_bot_plans_group(db: Session):
    """Ensure the dedicated GroupRule for Telegram Bot storefront plans exists and seed a default plan if empty."""
    from app.config import get_settings
    from app.models import GroupRule, Plan

    cfg = get_notification_config(db)
    grp_name = (cfg.get("bot_sales_group") or "BotSales").strip() or "BotSales"

    grp = db.query(GroupRule).filter(GroupRule.name == grp_name).first()
    if grp is None:
        grp = GroupRule(
            name=grp_name,
            match_type="prefix",
            pattern=f"{grp_name.lower()}_",
            priority=50,
            is_free=False,
            notes="گروه اختصاصی پلن‌ها و فروش ربات تلگرام",
        )
        db.add(grp)
        db.flush()

    existing_count = db.query(Plan).filter(Plan.group_id == grp.id).count()
    if existing_count == 0:
        db.add(
            Plan(
                name="یک ماهه 30 گیگ",
                category="1m",
                duration_days=30,
                traffic_gb=30.0,
                price=120000.0,
                currency=get_settings().default_currency,
                group_id=grp.id,
                reset_traffic_on_renew=True,
                is_active=True,
            )
        )
    db.commit()
    db.refresh(grp)
    return grp

