from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.models import ClientSnapshot, RuntimeSetting, Transaction
from app.services.xui_client import BYTES_PER_GB

logger = logging.getLogger("xui_billing.notifications")

MS_PER_DAY = 86_400_000
LOW_TRAFFIC_RATIO = 0.10
LOW_TRAFFIC_MIN_BYTES = 200 * 1024 * 1024  # 200 MB
ALERT_COOLDOWN_HOURS = 24


def normalize_proxy_url(raw: str) -> str:
    """Safely normalize an HTTP/SOCKS5 proxy URL, encoding special chars like '@' in passwords."""
    from urllib.parse import quote

    s = (raw or "").strip()
    if not s:
        return ""
    if "://" not in s:
        s = f"http://{s}"
    scheme, rest = s.split("://", 1)
    scheme = scheme.lower()
    if "@" in rest:
        auth_part, host_part = rest.rsplit("@", 1)
        if ":" in auth_part:
            user, pwd = auth_part.split(":", 1)
            # Only encode if not already percent-encoded
            if "%" not in user:
                user = quote(user, safe="")
            if "%" not in pwd:
                pwd = quote(pwd, safe="")
            return f"{scheme}://{user}:{pwd}@{host_part}"
        return f"{scheme}://{quote(auth_part, safe='')}@{host_part}"
    return f"{scheme}://{rest}"


def get_notification_config(db: Session) -> dict[str, Any]:
    from app.config import get_settings

    settings = get_settings()
    keys = [
        "tg_bot_token",
        "tg_admin_chat_id",
        "tg_backup_chat_id",
        "tg_proxy_url",
        "tg_extra_admin_ids",
        "tg_alerts_enabled",
        "tg_welcome_enabled",
        "webhook_url",
        "auto_backup_enabled",
        "auto_backup_interval_hours",
        "auto_backup_last_run",
        "abuse_daily_gb_threshold",
        "abuse_max_ips_threshold",
        "portal_base_url",
        "bot_enabled",
        "bot_card_number",
        "bot_card_holder",
        "bot_sales_group",
        "bot_default_inbound_ids",
        "bot_default_node_id",
        "bot_support_username",
        "bot_force_join_channel",
        "bot_test_enabled",
        "bot_test_days",
        "bot_test_gb",
    ]
    rows = {
        r.key: r.value
        for r in db.query(RuntimeSetting).filter(RuntimeSetting.key.in_(keys)).all()
    }
    def _as_bool(key: str, default: str = "false") -> bool:
        return str(rows.get(key, default) or "").strip().lower() in ("true", "1", "yes", "on")

    return {
        "tg_bot_token": rows.get("tg_bot_token", ""),
        "tg_admin_chat_id": rows.get("tg_admin_chat_id", ""),
        "tg_backup_chat_id": rows.get("tg_backup_chat_id", ""),
        "tg_proxy_url": rows.get("tg_proxy_url", "") or settings.tg_proxy_url,
        "tg_extra_admin_ids": rows.get("tg_extra_admin_ids", ""),
        "tg_alerts_enabled": _as_bool("tg_alerts_enabled", "false"),
        "tg_welcome_enabled": _as_bool("tg_welcome_enabled", "true"),
        "webhook_url": rows.get("webhook_url", ""),
        "auto_backup_enabled": _as_bool("auto_backup_enabled", "false"),
        "auto_backup_interval_hours": max(int(rows.get("auto_backup_interval_hours", "24") or 24), 1),
        "auto_backup_last_run": rows.get("auto_backup_last_run", ""),
        "abuse_daily_gb_threshold": float(rows.get("abuse_daily_gb_threshold", "15") or 15.0),
        "abuse_max_ips_threshold": int(rows.get("abuse_max_ips_threshold", "3") or 3),
        "portal_base_url": rows.get("portal_base_url", "") or "https://acc.sadraguard.ir",
        "bot_enabled": _as_bool("bot_enabled", "true"),
        "bot_card_number": rows.get("bot_card_number", ""),
        "bot_card_holder": rows.get("bot_card_holder", ""),
        "bot_sales_group": rows.get("bot_sales_group", "BotSales") or "BotSales",
        "bot_default_inbound_ids": rows.get("bot_default_inbound_ids", ""),
        "bot_default_node_id": int(rows.get("bot_default_node_id", "0") or 0),
        "bot_support_username": rows.get("bot_support_username", ""),
        "bot_force_join_channel": rows.get("bot_force_join_channel", ""),
        "bot_test_enabled": _as_bool("bot_test_enabled", "false"),
        "bot_test_days": max(int(rows.get("bot_test_days", "1") or 1), 1),
        "bot_test_gb": max(float(rows.get("bot_test_gb", "1") or 1.0), 0.1),
    }


async def send_telegram_message_detailed(
    bot_token: str,
    chat_id: str,
    text: str,
    *,
    parse_mode: str = "HTML",
    proxy_url: str = "",
) -> tuple[bool, str]:
    token = (bot_token or "").strip()
    cid = str(chat_id or "").strip()
    if not token:
        return False, "توکن ربات تلگرام وارد نشده است."
    if not cid:
        return False, "شناسه چت (Chat ID) وارد نشده است."
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    norm_proxy = normalize_proxy_url(proxy_url)

    # Build candidate proxy list (auto-fallback between http and socks5 if first transport fails)
    candidates: list[str | None] = [norm_proxy] if norm_proxy else [None]
    if norm_proxy.startswith("http://"):
        candidates.append("socks5://" + norm_proxy[len("http://"):])
    elif norm_proxy.startswith("socks5://"):
        candidates.append("http://" + norm_proxy[len("socks5://"):])

    last_err = "خطای ناشناخته در اتصال به تلگرام"
    for pxy in candidates:
        try:
            client_kwargs: dict[str, Any] = {"timeout": 15.0}
            if pxy:
                client_kwargs["proxy"] = pxy
            async with httpx.AsyncClient(**client_kwargs) as client:
                resp = await client.post(
                    url,
                    json={
                        "chat_id": cid,
                        "text": text,
                        "parse_mode": parse_mode,
                        "disable_web_page_preview": True,
                    },
                )
                try:
                    body = resp.json()
                except Exception:
                    body = {}
                if resp.status_code == 200 and body.get("ok"):
                    return True, "ok"
                desc = body.get("description") or resp.text[:200] or f"HTTP {resp.status_code}"
                logger.warning("Telegram sendMessage failed (%s): %s", resp.status_code, desc)
                if "chat not found" in desc.lower():
                    return False, f"تلگرام: چت یافت نشد ({desc}). ابتدا به ربات /start بفرستید یا ربات را ادمین کانال کنید و Chat ID عددی صحیح وارد کنید."
                if "unauthorized" in desc.lower():
                    return False, f"تلگرام: توکن ربات نامعتبر است ({desc})."
                if "blocked" in desc.lower():
                    return False, f"تلگرام: ربات توسط کاربر بلاک شده است ({desc})."
                return False, f"خطای تلگرام ({resp.status_code}): {desc}"
        except httpx.TimeoutException:
            last_err = "اتصال به api.telegram.org تایم‌اوت شد (پروکسی تلگرام یا دسترسی شبکه را بررسی کنید)."
            logger.warning("Telegram sendMessage timeout (proxy=%s)", bool(pxy))
        except Exception as exc:
            last_err = f"خطای شبکه در اتصال به تلگرام: {exc}"
            logger.warning("Telegram sendMessage error (proxy=%s): %s", bool(pxy), exc)
    return False, last_err


async def send_telegram_message(
    bot_token: str,
    chat_id: str,
    text: str,
    *,
    parse_mode: str = "HTML",
    proxy_url: str = "",
) -> bool:
    ok, _detail = await send_telegram_message_detailed(
        bot_token, chat_id, text, parse_mode=parse_mode, proxy_url=proxy_url
    )
    return ok


async def send_webhook_event(webhook_url: str, event: str, payload: dict[str, Any]) -> bool:
    url = (webhook_url or "").strip()
    if not url:
        return False
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(url, json={"event": event, "payload": payload})
            return 200 <= resp.status_code < 300
    except Exception as exc:
        logger.warning("Webhook send error (%s): %s", event, exc)
        return False


async def notify_client_welcome(
    db: Session,
    *,
    email: str,
    group_name: str,
    plan_name: str,
    portal_url: str,
    sub_url: str,
    tg_chat_id: str = "",
) -> bool:
    cfg = get_notification_config(db)
    if not cfg["tg_welcome_enabled"]:
        return False
    target_chat = (tg_chat_id or "").strip() or cfg["tg_admin_chat_id"]
    lines = [
        "<b>اشتراک جدید فعال شد</b>",
        f"کاربر: <code>{email}</code>",
        f"گروه: {group_name} | پلن: {plan_name}",
    ]
    if portal_url:
        lines.append(f"پنل هوشمند اشتراک: {portal_url}")
    if sub_url:
        lines.append(f"لینک اتصال: <code>{sub_url}</code>")
    text = "\n".join(lines)

    sent = False
    if cfg["tg_bot_token"] and target_chat:
        sent = await send_telegram_message(
            cfg["tg_bot_token"], target_chat, text, proxy_url=cfg["tg_proxy_url"]
        )
    if cfg["webhook_url"]:
        await send_webhook_event(
            cfg["webhook_url"],
            "client_welcome",
            {"email": email, "group_name": group_name, "plan_name": plan_name, "portal_url": portal_url},
        )
    return sent


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


async def run_alert_checks(db: Session) -> dict[str, int]:
    """Check low traffic (<=10% or <=200MB), 24h pre-expiry, and upcoming unpaid disable alerts."""
    cfg = get_notification_config(db)
    if not cfg["tg_alerts_enabled"] or (not cfg["tg_bot_token"] and not cfg["webhook_url"]):
        return {"low_traffic": 0, "expiring_24h": 0, "unpaid_reminder": 0}

    now = datetime.now(timezone.utc)
    now_ms = int(now.timestamp() * 1000)
    cooldown = timedelta(hours=ALERT_COOLDOWN_HOURS)
    counts = {"low_traffic": 0, "expiring_24h": 0, "unpaid_reminder": 0}

    # Deduplicate snapshots by email
    seen_emails: set[str] = set()
    snaps = db.query(ClientSnapshot).filter(ClientSnapshot.enable.is_(True)).all()
    for snap in snaps:
        key = snap.email.strip().lower()
        if key in seen_emails:
            continue
        seen_emails.add(key)

        target_chat = (snap.tg_chat_id or "").strip() or cfg["tg_admin_chat_id"]

        # 1. Low traffic alert (<= 10% or <= 200 MB remaining)
        if snap.total_bytes > 0:
            remaining = max(snap.total_bytes - snap.used_bytes, 0)
            ratio = remaining / snap.total_bytes
            last_lt = _ensure_utc(snap.last_low_traffic_alert_at)
            if (ratio <= LOW_TRAFFIC_RATIO or remaining <= LOW_TRAFFIC_MIN_BYTES) and (
                last_lt is None or (now - last_lt) >= cooldown
            ):
                rem_mb = round(remaining / (1024 * 1024), 1)
                tot_gb = round(snap.total_bytes / BYTES_PER_GB, 2)
                msg = (
                    f"⚠️ <b>هشدار اتمام حجم</b>\n"
                    f"کاربر: <code>{snap.email}</code> ({snap.group_name})\n"
                    f"حجم باقی‌مانده: <b>{rem_mb} MB</b> از {tot_gb} GB"
                )
                if cfg["tg_bot_token"] and target_chat:
                    await send_telegram_message(
                        cfg["tg_bot_token"], target_chat, msg, proxy_url=cfg["tg_proxy_url"]
                    )
                if cfg["webhook_url"]:
                    await send_webhook_event(
                        cfg["webhook_url"], "low_traffic", {"email": snap.email, "remaining_mb": rem_mb}
                    )
                snap.last_low_traffic_alert_at = now
                counts["low_traffic"] += 1

        # 2. 24-hour pre-expiry warning
        if snap.expiry_time_ms > now_ms:
            ms_left = snap.expiry_time_ms - now_ms
            last_exp = _ensure_utc(snap.last_expiry_alert_at)
            if ms_left <= MS_PER_DAY and (last_exp is None or (now - last_exp) >= cooldown):
                hrs = max(int(ms_left // 3_600_000), 1)
                msg = (
                    f"⏳ <b>هشدار ۲۴ ساعته انقضا</b>\n"
                    f"کاربر: <code>{snap.email}</code> ({snap.group_name})\n"
                    f"کمتر از <b>{hrs} ساعت</b> تا پایان اشتراک باقی مانده است."
                )
                if cfg["tg_bot_token"] and target_chat:
                    await send_telegram_message(
                        cfg["tg_bot_token"], target_chat, msg, proxy_url=cfg["tg_proxy_url"]
                    )
                if cfg["webhook_url"]:
                    await send_webhook_event(
                        cfg["webhook_url"], "expiring_24h", {"email": snap.email, "hours_left": hrs}
                    )
                snap.last_expiry_alert_at = now
                counts["expiring_24h"] += 1

    # 3. Unpaid invoice reminder (24h before auto_disable_at)
    upcoming_unpaid = (
        db.query(Transaction)
        .filter(
            Transaction.payment_status == "unpaid",
            Transaction.review_status == "confirmed",
            Transaction.auto_disable_if_unpaid.is_(True),
            Transaction.auto_disabled_at.is_(None),
            Transaction.auto_disable_at.is_not(None),
        )
        .all()
    )
    for tx in upcoming_unpaid:
        disable_at = _ensure_utc(tx.auto_disable_at)
        if disable_at and now < disable_at <= now + timedelta(hours=24):
            if "[یادآوری پرداخت ارسال شد]" in (tx.note or ""):
                continue
            msg = (
                f"💳 <b>یادآوری سررسید پرداخت</b>\n"
                f"کاربر: <code>{tx.email}</code> ({tx.group_name})\n"
                f"مبلغ بدهی: <b>{int(tx.amount):,} {tx.currency}</b>\n"
                f"در صورت عدم تسویه، سرویس ظرف ۲۴ ساعت آینده به صورت خودکار غیرفعال می‌شود."
            )
            if cfg["tg_bot_token"] and cfg["tg_admin_chat_id"]:
                await send_telegram_message(
                    cfg["tg_bot_token"], cfg["tg_admin_chat_id"], msg, proxy_url=cfg["tg_proxy_url"]
                )
            tx.note = f"{tx.note} [یادآوری پرداخت ارسال شد]".strip()
            counts["unpaid_reminder"] += 1

    if any(counts.values()):
        db.commit()
    return counts
