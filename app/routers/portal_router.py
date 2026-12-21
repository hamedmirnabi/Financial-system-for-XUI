from __future__ import annotations

import json
import secrets
import time
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.config import get_settings
from app.database import get_db
from app.models import ClientSnapshot, RuntimeSetting
from app.routers.nodes_router import build_client_for_node
from app.services.audit_service import record_audit
from app.services.sync_engine import MS_PER_DAY, _aggregate_expiry_ms, get_sync_lock, normalize_email
from app.services.xui_client import BYTES_PER_GB, XUIClientError

router = APIRouter(tags=["portal"])

STATIC_DIR = Path(__file__).resolve().parent.parent / "static"
_REVOKE_RATE_LIMIT: dict[str, float] = {}
REVOKE_COOLDOWN_SECONDS = 300  # 5 minutes


def ensure_portal_token(db: Session, snaps: list[ClientSnapshot]) -> str:
    """Ensure all snapshots for a user share one non-empty portal_token."""
    if not snaps:
        return ""
    existing = next((s.portal_token for s in snaps if (s.portal_token or "").strip()), "")
    token = existing or secrets.token_urlsafe(18)
    dirty = False
    for s in snaps:
        if s.portal_token != token:
            s.portal_token = token
            dirty = True
    if dirty:
        db.commit()
    return token


DEFAULT_PORTAL_BASE_URL = "https://acc.sadraguard.ir"


def build_portal_url(db: Session, token: str, request: Request | None = None) -> str:
    if not token:
        return ""
    row = db.query(RuntimeSetting).filter(RuntimeSetting.key == "portal_base_url").first()
    base = (row.value.strip().rstrip("/") if (row and row.value.strip()) else "")
    if not base and request is not None:
        base = str(request.base_url).rstrip("/")
    if not base:
        base = DEFAULT_PORTAL_BASE_URL
    if base and not base.startswith(("http://", "https://")):
        base = f"https://{base}"
    return f"{base}/portal/{token}"


def _effective_sub_base(db: Session, xui_sub_base: str) -> str:
    row = db.query(RuntimeSetting).filter(RuntimeSetting.key == "xui_sub_base_url").first()
    if row and row.value.strip():
        return row.value.strip().rstrip("/") + "/"
    settings = get_settings()
    if settings.xui_sub_base_url.strip():
        return settings.xui_sub_base_url.strip().rstrip("/") + "/"
    if xui_sub_base:
        return xui_sub_base.rstrip("/") + "/"
    return ""


def _extract_sub_id(snaps: list[ClientSnapshot]) -> str:
    for s in snaps:
        try:
            raw = json.loads(s.raw_client_json or "{}")
            sid = str(raw.get("subId") or raw.get("sub_id") or "").strip()
            if sid:
                return sid
        except Exception:
            continue
    return ""


@router.get("/portal/{token}")
def serve_portal_page(token: str):
    portal_file = STATIC_DIR / "portal.html"
    if not portal_file.exists():
        raise HTTPException(status_code=404, detail="صفحه پورتال یافت نشد.")
    return FileResponse(str(portal_file))


@router.get("/api/portal/{token}")
async def get_portal_status(token: str, db: Session = Depends(get_db)) -> dict:
    clean = (token or "").strip()
    if not clean:
        raise HTTPException(status_code=404, detail="لینک نامعتبر است.")

    snaps = db.query(ClientSnapshot).filter(ClientSnapshot.portal_token == clean).all()
    if not snaps:
        raise HTTPException(status_code=404, detail="اشتراکی با این لینک یافت نشد.")

    primary = sorted(snaps, key=lambda s: (s.inbound_id, s.id))[0]
    norm = normalize_email(primary.email)
    all_snaps = [s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm]
    if not all_snaps:
        all_snaps = snaps

    now_ms = int(time.time() * 1000)
    expiry_ms = _aggregate_expiry_ms([s.expiry_time_ms for s in all_snaps])
    total_bytes = max(s.total_bytes for s in all_snaps)
    used_bytes = max(s.used_bytes for s in all_snaps)
    enabled = any(s.enable for s in all_snaps)

    days_remaining: float | None = None
    is_expired = False
    starts_on_first_use = False
    if expiry_ms > 0:
        days_remaining = round((expiry_ms - now_ms) / MS_PER_DAY, 1)
        is_expired = expiry_ms <= now_ms
    elif expiry_ms < 0:
        days_remaining = round(abs(expiry_ms) / MS_PER_DAY, 1)
        starts_on_first_use = True

    total_gb = round(total_bytes / BYTES_PER_GB, 2) if total_bytes > 0 else 0.0
    used_gb = round(used_bytes / BYTES_PER_GB, 2)
    remaining_gb = round(max(total_bytes - used_bytes, 0) / BYTES_PER_GB, 2) if total_bytes > 0 else None
    is_depleted = total_bytes > 0 and used_bytes >= total_bytes

    _node, xui = build_client_for_node(db, primary.node_id)
    sub_id = _extract_sub_id(all_snaps)
    if not sub_id:
        try:
            sub_id = await xui.get_client_sub_id(primary.email)
        except Exception:
            sub_id = ""
    xui_sub_base = ""
    try:
        xui_sub_base = await xui.get_subscription_base_url()
    except Exception:
        pass
    sub_base = _effective_sub_base(db, xui_sub_base)
    sub_url = f"{sub_base}{sub_id}" if (sub_base and sub_id) else ""

    return {
        "email": primary.email,
        "group_name": primary.group_name,
        "enable": enabled,
        "is_expired": is_expired,
        "is_depleted": is_depleted,
        "starts_on_first_use": starts_on_first_use,
        "expiry_time_ms": expiry_ms,
        "days_remaining": days_remaining,
        "total_gb": total_gb,
        "used_gb": used_gb,
        "remaining_gb": remaining_gb,
        "sub_id": sub_id,
        "sub_url": sub_url,
        "last_synced_at": primary.last_synced_at.isoformat() if primary.last_synced_at else None,
    }


@router.post("/api/portal/{token}/revoke")
async def revoke_portal_subscription(
    token: str,
    request: Request,
    db: Session = Depends(get_db),
) -> dict:
    clean = (token or "").strip()
    snaps = db.query(ClientSnapshot).filter(ClientSnapshot.portal_token == clean).all()
    if not snaps:
        raise HTTPException(status_code=404, detail="اشتراکی با این لینک یافت نشد.")

    now_ts = time.time()
    last_ts = _REVOKE_RATE_LIMIT.get(clean, 0.0)
    if (now_ts - last_ts) < REVOKE_COOLDOWN_SECONDS:
        wait_min = max(1, int((REVOKE_COOLDOWN_SECONDS - (now_ts - last_ts)) // 60) + 1)
        raise HTTPException(
            status_code=429,
            detail=f"برای امنیت بیشتر، لطفاً {wait_min} دقیقه دیگر برای بازنشانی مجدد تلاش کنید.",
        )

    primary = sorted(snaps, key=lambda s: (s.inbound_id, s.id))[0]
    norm = normalize_email(primary.email)
    all_snaps = [s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm]
    targets = []
    for s in all_snaps:
        try:
            raw = json.loads(s.raw_client_json or "{}")
        except Exception:
            raw = {}
        targets.append((s.inbound_id, s.client_uuid, raw))

    _node, xui = build_client_for_node(db, primary.node_id)
    async with get_sync_lock():
        try:
            result = await xui.revoke_client_uuid(email=primary.email, targets=targets)
        except XUIClientError as exc:
            raise HTTPException(status_code=502, detail=f"خطا در بازنشانی لینک روی سرور: {exc}") from exc

        new_uuid = result["uuid"]
        new_sub_id = result["sub_id"]
        for s in all_snaps:
            s.client_uuid = new_uuid
            try:
                raw = json.loads(s.raw_client_json or "{}")
            except Exception:
                raw = {}
            raw["id"] = new_uuid
            raw["subId"] = new_sub_id
            s.raw_client_json = json.dumps(raw, ensure_ascii=False)

        record_audit(
            db,
            actor=f"client:{primary.email}",
            actor_role="client",
            action="client_self_revoke",
            target_type="client",
            target_id=primary.email,
            summary=f"بازنشانی خودکار UUID و لینک اشتراک توسط کاربر «{primary.email}» از طریق پورتال",
            details={"new_sub_id": new_sub_id},
            request=request,
        )
        db.commit()

    _REVOKE_RATE_LIMIT[clean] = now_ts
    xui_sub_base = ""
    try:
        xui_sub_base = await xui.get_subscription_base_url()
    except Exception:
        pass
    sub_base = _effective_sub_base(db, xui_sub_base)
    sub_url = f"{sub_base}{new_sub_id}" if (sub_base and new_sub_id) else ""

    return {
        "ok": True,
        "sub_id": new_sub_id,
        "sub_url": sub_url,
        "message": "لینک اشتراک شما با موفقیت بازنشانی شد. لینک قبلی دیگر کار نمی‌کند.",
    }
