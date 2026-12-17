from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.auth import get_current_admin
from app.config import get_settings
from app.database import get_db
from app.models import AdminUser, ClientSnapshot, GroupRule, Plan, Transaction
from app.schemas import ClientOut, RenewClientRequest, TransactionOut
from app.services.sync_engine import MS_PER_DAY, _aggregate_expiry_ms, normalize_email
from app.services.xui_client import BYTES_PER_GB, XUIClientError, get_xui_client

router = APIRouter(prefix="/api/clients", tags=["clients"])


def _group_snapshots_to_out(group_snaps: list[ClientSnapshot], now_ms: int) -> ClientOut:
    primary = sorted(group_snaps, key=lambda s: (s.inbound_id, s.id))[0]
    inbounds = sorted({s.inbound_remark or f"Inbound-{s.inbound_id}" for s in group_snaps})

    total_bytes = max((s.total_bytes for s in group_snaps), default=0)
    used_bytes = max((s.used_bytes for s in group_snaps), default=0)
    expiry_time_ms = _aggregate_expiry_ms([s.expiry_time_ms for s in group_snaps])
    enable = any(s.enable for s in group_snaps)
    comment = next((s.comment for s in group_snaps if s.comment), "")
    last_synced_at = max((s.last_synced_at for s in group_snaps), default=primary.last_synced_at)

    total_gb = round(total_bytes / BYTES_PER_GB, 2) if total_bytes > 0 else 0.0
    used_gb = round(used_bytes / BYTES_PER_GB, 2)
    remaining_gb = round(max(total_gb - used_gb, 0.0), 2) if total_gb > 0 else None

    days_remaining: float | None = None
    is_expired = False
    if expiry_time_ms > 0:
        days_remaining = round((expiry_time_ms - now_ms) / MS_PER_DAY, 1)
        is_expired = expiry_time_ms < now_ms
    elif expiry_time_ms < 0:
        days_remaining = round(abs(expiry_time_ms) / MS_PER_DAY, 1)

    is_depleted = total_gb > 0 and used_bytes >= total_bytes

    return ClientOut(
        client_uuid=primary.client_uuid,
        inbound_id=primary.inbound_id,
        inbound_remark=", ".join(inbounds),
        inbounds=inbounds,
        inbound_count=len(inbounds),
        email=primary.email,
        group_name=primary.group_name,
        expiry_time_ms=expiry_time_ms,
        days_remaining=days_remaining,
        total_gb=total_gb,
        used_gb=used_gb,
        remaining_gb=remaining_gb,
        enable=enable,
        is_expired=is_expired,
        is_depleted=is_depleted,
        comment=comment,
        last_synced_at=last_synced_at,
    )


@router.get("", response_model=list[ClientOut])
def list_clients(
    search: str = Query(default=""),
    group_name: str = Query(default=""),
    status_filter: str = Query(default="all"),  # all | active | expiring | expired | disabled
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[ClientOut]:
    query = db.query(ClientSnapshot)
    if group_name:
        query = query.filter(ClientSnapshot.group_name == group_name)
    if search.strip():
        like = f"%{search.strip()}%"
        query = query.filter(
            (ClientSnapshot.email.ilike(like))
            | (ClientSnapshot.group_name.ilike(like))
            | (ClientSnapshot.inbound_remark.ilike(like))
            | (ClientSnapshot.comment.ilike(like))
        )

    snaps = query.order_by(ClientSnapshot.email.asc(), ClientSnapshot.inbound_id.asc()).all()

    grouped: dict[str, list[ClientSnapshot]] = defaultdict(list)
    for s in snaps:
        grouped[normalize_email(s.email)].append(s)

    now_ms = int(time.time() * 1000)
    results = [_group_snapshots_to_out(group_snaps, now_ms) for _, group_snaps in sorted(grouped.items())]

    if status_filter == "active":
        results = [c for c in results if c.enable and not c.is_expired and not c.is_depleted]
    elif status_filter == "expiring":
        results = [c for c in results if c.days_remaining is not None and 0 <= c.days_remaining <= 7]
    elif status_filter == "expired":
        results = [c for c in results if c.is_expired or c.is_depleted]
    elif status_filter == "disabled":
        results = [c for c in results if not c.enable]

    return results


@router.post("/{client_uuid}/renew", response_model=TransactionOut)
async def renew_client(
    client_uuid: str,
    payload: RenewClientRequest,
    inbound_id: int | None = Query(default=None),
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> TransactionOut:
    """Billing-First 1-click renewal: updates ALL inbounds belonging to the user's email
    in 3x-ui, updates all local snapshots atomically (preventing Auto-Sync duplicates),
    and records ONE confirmed transaction."""
    settings = get_settings()
    q = db.query(ClientSnapshot).filter(ClientSnapshot.client_uuid == client_uuid)
    if inbound_id is not None:
        q = q.filter(ClientSnapshot.inbound_id == inbound_id)
    primary_snap = q.first()
    if not primary_snap:
        raise HTTPException(status_code=404, detail="کاربر در لیست همگام‌سازی‌شده یافت نشد.")

    # Gather all inbound snapshots belonging to this same user email
    norm_email = normalize_email(primary_snap.email)
    all_snaps = [
        s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm_email
    ]
    if not all_snaps:
        all_snaps = [primary_snap]

    plan: Plan | None = None
    if payload.plan_id is not None:
        plan = db.query(Plan).filter(Plan.id == payload.plan_id).first()
        if not plan:
            raise HTTPException(status_code=404, detail="پلن انتخاب‌شده یافت نشد.")

    days = payload.custom_days if payload.custom_days is not None else (plan.duration_days if plan else None)
    traffic_gb = payload.custom_traffic_gb if payload.custom_traffic_gb is not None else (plan.traffic_gb if plan else None)
    price = payload.custom_price if payload.custom_price is not None else (plan.price if plan else 0.0)
    currency = plan.currency if plan else settings.default_currency
    plan_name = plan.name if plan else "تمدید سفارشی"

    if days is None or traffic_gb is None:
        raise HTTPException(
            status_code=400,
            detail="باید یک پلن انتخاب کنید یا مدت (روز) و حجم (GB) دلخواه را وارد نمایید.",
        )

    group_rule = db.query(GroupRule).filter(GroupRule.name == primary_snap.group_name).first()
    payment_status = payload.payment_status
    if group_rule and group_rule.is_free and payload.custom_price is None:
        price = 0.0
        payment_status = "free"

    current_expiry_ms = _aggregate_expiry_ms([s.expiry_time_ms for s in all_snaps])
    now_ms = int(time.time() * 1000)
    if days == 0:
        new_expiry_ms = 0
    else:
        if payload.extend_from_existing and current_expiry_ms > now_ms:
            new_expiry_ms = current_expiry_ms + int(days * MS_PER_DAY)
        else:
            new_expiry_ms = now_ms + int(days * MS_PER_DAY)

    new_total_bytes = int(round(traffic_gb * BYTES_PER_GB)) if traffic_gb > 0 else 0
    reset_traffic = payload.reset_traffic

    xui = get_xui_client()
    now_dt = datetime.now(timezone.utc)

    for snap in all_snaps:
        raw_client = {}
        try:
            raw_client = json.loads(snap.raw_client_json or "{}")
        except ValueError:
            raw_client = {}

        try:
            updated_remote = await xui.renew_client(
                inbound_id=snap.inbound_id,
                client_uuid=snap.client_uuid,
                email=snap.email,
                new_expiry_ms=new_expiry_ms,
                new_total_bytes=new_total_bytes,
                reset_traffic=reset_traffic,
                enable=True,
                raw_client=raw_client,
            )
        except XUIClientError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        # Anti-duplicate guard: sync every inbound snapshot immediately
        snap.expiry_time_ms = updated_remote.expiry_time_ms
        snap.total_bytes = updated_remote.total_bytes
        snap.used_bytes = updated_remote.used_bytes
        snap.up_bytes = updated_remote.up_bytes
        snap.down_bytes = updated_remote.down_bytes
        snap.enable = updated_remote.enable
        snap.raw_client_json = json.dumps(updated_remote.raw_client, ensure_ascii=False)
        snap.last_synced_at = now_dt

    inbounds_note = f" ({len(all_snaps)} اینباند)" if len(all_snaps) > 1 else ""
    tx = Transaction(
        client_uuid=primary_snap.client_uuid,
        inbound_id=primary_snap.inbound_id,
        email=primary_snap.email,
        group_name=primary_snap.group_name,
        plan_id=plan.id if plan else None,
        plan_name=plan_name,
        source="billing_panel",
        event_type="renewal",
        delta_days=float(days),
        delta_gb=float(traffic_gb),
        target_total_gb=float(traffic_gb),
        amount=0.0 if payment_status == "free" else float(price),
        currency=currency,
        payment_status=payment_status,
        review_status="confirmed",
        note=(payload.note or "تمدید تک‌کلیکی از پنل مالی") + inbounds_note,
        created_at=now_dt,
        approved_at=now_dt,
    )
    db.add(tx)
    db.commit()
    db.refresh(tx)
    return TransactionOut.model_validate(tx)
