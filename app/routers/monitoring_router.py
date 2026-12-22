from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.auth import require_super_admin
from app.database import get_db
from app.models import AdminUser, AuditLog, ClientSnapshot, ClientUsageDaily, RuntimeSetting
from app.schemas import AuditLogOut, NotificationSettingsUpdate
from app.services.audit_service import record_audit
from app.services.backup_service import (
    BACKUP_DIR,
    create_sqlite_backup,
    list_local_backups,
    restore_local_backup,
    restore_sqlite_backup_bytes,
    upload_backup_to_telegram,
)
from app.services.notification_service import (
    get_notification_config,
    run_alert_checks,
    send_telegram_message,
)
from app.services.xui_client import BYTES_PER_GB

router = APIRouter(tags=["monitoring"])


def _upsert_setting(db: Session, key: str, value: str, now: datetime) -> None:
    row = db.query(RuntimeSetting).filter(RuntimeSetting.key == key).first()
    if row:
        row.value = value
        row.updated_at = now
    else:
        db.add(RuntimeSetting(key=key, value=value, updated_at=now))


# --- 1. Audit Log ---
@router.get("/api/audit-logs", response_model=list[AuditLogOut])
def list_audit_logs(
    search: str = Query(default=""),
    actor: str = Query(default=""),
    action: str = Query(default=""),
    limit: int = Query(default=100, ge=1, le=500),
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> list[AuditLogOut]:
    q = db.query(AuditLog)
    if actor.strip():
        q = q.filter(AuditLog.actor_username == actor.strip())
    if action.strip():
        q = q.filter(AuditLog.action == action.strip())
    if search.strip():
        like = f"%{search.strip()}%"
        q = q.filter(
            (AuditLog.summary.ilike(like))
            | (AuditLog.target_id.ilike(like))
            | (AuditLog.actor_username.ilike(like))
        )
    rows = q.order_by(AuditLog.id.desc()).limit(limit).all()
    return [AuditLogOut.model_validate(r) for r in rows]


# --- 2. Abuse / Heavy Usage & Multi-IP Monitor ---
@router.get("/api/monitoring/abuse")
def get_abuse_monitor(
    date_str: str = Query(default=""),
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    cfg = get_notification_config(db)
    gb_threshold = cfg["abuse_daily_gb_threshold"]
    ip_threshold = cfg["abuse_max_ips_threshold"]
    target_date = date_str.strip() or datetime.now(timezone.utc).strftime("%Y-%m-%d")

    usage_rows = (
        db.query(ClientUsageDaily)
        .filter(ClientUsageDaily.date_str == target_date)
        .order_by(ClientUsageDaily.used_bytes_delta.desc())
        .all()
    )

    # Index snapshots by lowercase email for group/enable info
    snap_by_email: dict[str, ClientSnapshot] = {}
    for s in db.query(ClientSnapshot).all():
        snap_by_email[s.email.strip().lower()] = s

    flagged: list[dict] = []
    top_consumers: list[dict] = []
    for row in usage_rows:
        daily_gb = round(float(row.used_bytes_delta or 0) / BYTES_PER_GB, 2)
        try:
            ips = json.loads(row.ips_json or "[]")
            if not isinstance(ips, list):
                ips = []
        except Exception:
            ips = []
        ip_count = max(int(row.distinct_ips_count or 0), len(ips))
        snap = snap_by_email.get(row.email.strip().lower())
        reasons: list[str] = []
        if daily_gb >= gb_threshold:
            reasons.append(f"مصرف بالا ({daily_gb} GB)")
        if ip_count >= ip_threshold:
            reasons.append(f"اتصال چندگانه ({ip_count} IP)")

        item = {
            "email": row.email,
            "group_name": snap.group_name if snap else "Ungrouped",
            "enable": snap.enable if snap else True,
            "date": row.date_str,
            "daily_gb": daily_gb,
            "distinct_ips_count": ip_count,
            "ips": ips[:10],
            "reasons": reasons,
            "flagged": bool(reasons),
        }
        top_consumers.append(item)
        if reasons:
            flagged.append(item)

    return {
        "date": target_date,
        "daily_gb_threshold": gb_threshold,
        "max_ips_threshold": ip_threshold,
        "flagged_count": len(flagged),
        "flagged": flagged[:50],
        "top_consumers": top_consumers[:30],
    }


# --- 3. Automated & Manual SQLite Backups ---
@router.get("/api/backups")
def list_backups(
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    cfg = get_notification_config(db)
    return {
        "auto_backup_enabled": cfg["auto_backup_enabled"],
        "auto_backup_interval_hours": cfg["auto_backup_interval_hours"],
        "auto_backup_last_run": cfg["auto_backup_last_run"],
        "files": list_local_backups(),
    }


@router.post("/api/backups/run")
async def run_manual_backup(
    request: Request,
    send_telegram: bool = Query(default=True),
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    try:
        info = create_sqlite_backup()
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    tg_sent = False
    if send_telegram:
        cfg = get_notification_config(db)
        tg_chat = cfg["tg_backup_chat_id"] or cfg["tg_admin_chat_id"]
        if cfg["tg_bot_token"] and tg_chat:
            tg_sent = await upload_backup_to_telegram(
                cfg["tg_bot_token"],
                tg_chat,
                Path(info["path"]),
                caption=f"🗄 بکاپ دستی دیتابیس WarpDrive توسط {admin.username}\nفایل: {info['filename']}",
                proxy_url=cfg["tg_proxy_url"],
            )
    info["telegram_sent"] = tg_sent
    _upsert_setting(db, "auto_backup_last_run", datetime.now(timezone.utc).isoformat(), datetime.now(timezone.utc))
    record_audit(
        db,
        actor=admin,
        action="backup_run",
        target_type="backup",
        target_id=info["filename"],
        summary=f"تهیه بکاپ دستی دیتابیس ({info['filename']})",
        details={"size_bytes": info["size_bytes"], "telegram_sent": tg_sent},
        request=request,
    )
    db.commit()
    return info


@router.get("/api/backups/download/{filename}")
def download_backup(
    filename: str,
    _admin: AdminUser = Depends(require_super_admin),
):
    safe_name = Path(filename).name
    if not safe_name.startswith("warpdrive_backup_") or not safe_name.endswith(".db.gz"):
        raise HTTPException(status_code=400, detail="نام فایل بکاپ نامعتبر است.")
    file_path = (BACKUP_DIR / safe_name).resolve()
    if not file_path.exists():
        raise HTTPException(status_code=404, detail="فایل بکاپ یافت نشد.")
    return FileResponse(str(file_path), media_type="application/gzip", filename=safe_name)


@router.post("/api/backups/restore")
async def upload_and_restore_backup(
    file: UploadFile = File(...),
    _admin: AdminUser = Depends(require_super_admin),
) -> dict:
    raw = await file.read()
    try:
        return restore_sqlite_backup_bytes(raw, filename=file.filename or "uploaded.db.gz")
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.post("/api/backups/restore/{filename}")
def restore_existing_local_backup(
    filename: str,
    _admin: AdminUser = Depends(require_super_admin),
) -> dict:
    try:
        return restore_local_backup(filename)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# --- 4. Notification, Backup & Abuse Threshold Settings ---
@router.get("/api/settings/automation")
def get_automation_settings(
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    cfg = get_notification_config(db)
    masked = dict(cfg)
    tok = cfg.get("tg_bot_token", "")
    masked["tg_bot_token_set"] = bool(tok)
    masked["tg_bot_token"] = (tok[:8] + "..." + tok[-4:]) if len(tok) > 14 else ("***" if tok else "")
    return masked


@router.put("/api/settings/automation")
def update_automation_settings(
    payload: NotificationSettingsUpdate,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    now = datetime.now(timezone.utc)
    data = payload.model_dump(exclude_unset=True)
    for key, val in data.items():
        if key == "tg_bot_token" and isinstance(val, str) and ("..." in val or val == "***"):
            continue
        if isinstance(val, bool):
            _upsert_setting(db, key, "true" if val else "false", now)
        elif val is not None:
            _upsert_setting(db, key, str(val).strip(), now)

    record_audit(
        db,
        actor=admin,
        action="automation_settings_update",
        target_type="settings",
        target_id="automation",
        summary="به‌روزرسانی تنظیمات اعلان‌های تلگرام، بکاپ خودکار و آستانه ردیابی سوءاستفاده",
        request=request,
    )
    db.commit()
    return {"ok": True, "config": get_notification_config(db)}


@router.post("/api/settings/automation/test-telegram")
async def test_telegram_alert(
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    from app.services.notification_service import send_telegram_message_detailed

    cfg = get_notification_config(db)
    token = cfg["tg_bot_token"]
    chat_id = cfg["tg_admin_chat_id"]
    proxy_url = cfg["tg_proxy_url"]

    # Allow testing directly with unsaved form values if provided
    try:
        body = await request.json()
        if isinstance(body, dict):
            req_tok = str(body.get("tg_bot_token") or "").strip()
            req_cid = str(body.get("tg_admin_chat_id") or "").strip()
            req_pxy = body.get("tg_proxy_url")
            if req_tok and "..." not in req_tok and req_tok != "***":
                token = req_tok
            if req_cid:
                chat_id = req_cid
            if req_pxy is not None:
                proxy_url = str(req_pxy).strip()
    except Exception:
        pass

    if not token or not chat_id:
        raise HTTPException(status_code=400, detail="ابتدا توکن ربات تلگرام و شناسه چت ادمین را وارد و ذخیره کنید.")
    ok, detail = await send_telegram_message_detailed(
        token,
        chat_id,
        f"✅ اتصال ربات تلگرام <b>WarpDrive</b> با موفقیت تست شد (توسط {admin.username}).",
        proxy_url=proxy_url,
    )
    if not ok:
        raise HTTPException(status_code=502, detail=detail)
    return {"ok": True}


@router.post("/api/settings/automation/run-alerts")
async def trigger_alerts_now(
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    counts = await run_alert_checks(db)
    return {"ok": True, "counts": counts}


# --- 5. Dedicated Telegram Bot Storefront Plans ---
@router.get("/api/bot/plans")
def list_bot_store_plans(
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    from app.bot.state import ensure_bot_plans_group
    from app.models import Plan, infer_plan_category

    grp = ensure_bot_plans_group(db)
    plans = (
        db.query(Plan)
        .filter(Plan.group_id == grp.id)
        .order_by(Plan.is_active.desc(), Plan.price.asc(), Plan.id.asc())
        .all()
    )
    return {
        "group_id": grp.id,
        "group_name": grp.name,
        "plans": [
            {
                "id": p.id,
                "name": p.name,
                "category": infer_plan_category(p.duration_days, p.traffic_gb, p.category),
                "duration_days": p.duration_days,
                "traffic_gb": p.traffic_gb,
                "price": p.price,
                "currency": p.currency,
                "is_active": p.is_active,
            }
            for p in plans
        ],
    }


@router.post("/api/bot/plans")
async def create_bot_store_plan(
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    from app.bot.state import ensure_bot_plans_group
    from app.config import get_settings
    from app.models import Plan, infer_plan_category

    body = await request.json()
    name = str(body.get("name") or "").strip()
    if not name:
        raise HTTPException(status_code=400, detail="نام پلن الزامی است.")
    try:
        days = int(body.get("duration_days", 30))
        gb = float(body.get("traffic_gb", 0))
        price = float(body.get("price", 0))
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="مدت، حجم و قیمت باید عددی باشند.") from exc

    grp = ensure_bot_plans_group(db)
    cat = infer_plan_category(max(days, 0), max(gb, 0.0), str(body.get("category") or ""))
    plan = Plan(
        name=name,
        category=cat,
        duration_days=max(days, 0),
        traffic_gb=max(gb, 0.0),
        price=max(price, 0.0),
        currency=str(body.get("currency") or get_settings().default_currency).strip() or "تومان",
        group_id=grp.id,
        reset_traffic_on_renew=True,
        is_active=bool(body.get("is_active", True)),
    )
    db.add(plan)
    db.flush()
    record_audit(
        db,
        actor=admin,
        action="bot_plan_create",
        target_type="plan",
        target_id=plan.id,
        summary=f"ایجاد پلن فروشگاه ربات «{plan.name}» ({plan.duration_days} روز / {plan.traffic_gb:g} GB)",
        request=request,
    )
    db.commit()
    db.refresh(plan)
    return {
        "ok": True,
        "plan": {
            "id": plan.id,
            "name": plan.name,
            "category": plan.category,
            "duration_days": plan.duration_days,
            "traffic_gb": plan.traffic_gb,
            "price": plan.price,
            "currency": plan.currency,
            "is_active": plan.is_active,
        },
    }


@router.patch("/api/bot/plans/{plan_id}/toggle")
def toggle_bot_store_plan(
    plan_id: int,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    from app.bot.state import ensure_bot_plans_group
    from app.models import Plan

    grp = ensure_bot_plans_group(db)
    plan = db.query(Plan).filter(Plan.id == plan_id, Plan.group_id == grp.id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="پلن ربات یافت نشد.")
    plan.is_active = not plan.is_active
    db.commit()
    return {"ok": True, "is_active": plan.is_active}


@router.delete("/api/bot/plans/{plan_id}")
def delete_bot_store_plan(
    plan_id: int,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    from app.bot.state import ensure_bot_plans_group
    from app.models import Plan

    grp = ensure_bot_plans_group(db)
    plan = db.query(Plan).filter(Plan.id == plan_id, Plan.group_id == grp.id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="پلن ربات یافت نشد.")
    db.delete(plan)
    db.commit()
    return {"ok": True}

