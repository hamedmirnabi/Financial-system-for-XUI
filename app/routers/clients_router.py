from __future__ import annotations

import json
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.auth import get_current_admin, is_super_admin
from app.config import get_settings
from app.database import get_db
from app.models import AdminUser, ClientSnapshot, GroupRule, Plan, RuntimeSetting, Transaction
from app.schemas import (
    ClientOut,
    ClientShareOut,
    CreateClientRequest,
    InboundOut,
    RenewClientRequest,
    TransactionOut,
)
from app.services.sync_engine import (
    MS_PER_DAY,
    _aggregate_expiry_ms,
    _resolve_client_group,
    _upsert_snapshot,
    get_sync_lock,
    normalize_email,
)
from app.services.xui_client import BYTES_PER_GB, XUIClientError, get_xui_client

router = APIRouter(prefix="/api/clients", tags=["clients"])


def _get_effective_sub_base(db: Session, fallback_from_xui: str = "") -> str:
    row = db.query(RuntimeSetting).filter(RuntimeSetting.key == "xui_sub_base_url").first()
    if row and row.value.strip():
        return row.value.strip().rstrip("/") + "/"
    cfg_url = get_settings().xui_sub_base_url.strip()
    if cfg_url:
        return cfg_url.rstrip("/") + "/"
    if fallback_from_xui:
        return fallback_from_xui.rstrip("/") + "/"
    return ""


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


@router.get("/inbounds", response_model=list[InboundOut])
async def list_available_inbounds(
    user: AdminUser = Depends(get_current_admin),
) -> list[InboundOut]:
    """Return available inbounds from 3x-ui (filtered to reseller's allowed_inbound_ids if configured)."""
    from app.routers.auth_router import parse_allowed_inbound_ids

    xui = get_xui_client()
    try:
        items = await xui.list_inbounds()
    except XUIClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    if not is_super_admin(user):
        allowed_ids = parse_allowed_inbound_ids(user.allowed_inbound_ids)
        if allowed_ids:
            allowed_set = set(allowed_ids)
            items = [item for item in items if int(item.get("id", 0)) in allowed_set]

    return [InboundOut(**item) for item in items]


@router.get("", response_model=list[ClientOut])
def list_clients(
    search: str = Query(default=""),
    group_name: str = Query(default=""),
    status_filter: str = Query(default="all"),  # all | active | expiring | expired | disabled
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[ClientOut]:
    query = db.query(ClientSnapshot)

    # RBAC: Reseller can ONLY see clients in their assigned group
    if not is_super_admin(user):
        query = query.filter(ClientSnapshot.group_name == (user.allowed_group or "__NONE__"))
    elif group_name:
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


@router.post("")
async def create_client_with_billing(
    payload: CreateClientRequest,
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> dict:
    """Create a new client on 3x-ui (matching 3x-ui v3.x Add Client), attach to selected inbounds,
    persist local snapshots atomically (Anti-Duplicate Guard), record a new_client Transaction,
    and return the created transaction + subscription share info for immediate QR display."""
    from app.routers.auth_router import parse_allowed_inbound_ids

    if not is_super_admin(user) and not user.can_create_clients:
        raise HTTPException(status_code=403, detail="شما دسترسی ساخت کاربر جدید را ندارید.")

    # RBAC: Validate reseller's allowed_inbound_ids if restricted
    if not is_super_admin(user):
        allowed_ids = parse_allowed_inbound_ids(user.allowed_inbound_ids)
        if allowed_ids:
            allowed_set = set(allowed_ids)
            disallowed = [i for i in payload.inbound_ids if int(i) not in allowed_set]
            if disallowed:
                raise HTTPException(status_code=403, detail="شما مجاز به استفاده از برخی اینباندهای انتخاب‌شده نیستید.")

    settings = get_settings()
    email = payload.email.strip()
    if not email:
        raise HTTPException(status_code=400, detail="ایمیل / نام کاربر الزامی است.")

    # Resolve group (strictly locked to allowed_group for resellers)
    if not is_super_admin(user):
        target_group = (user.allowed_group or "").strip()
        if not target_group:
            raise HTTPException(status_code=403, detail="گروهی برای حساب نماینده شما تعریف نشده است.")
    else:
        target_group = payload.group_name.strip()

    plan: Plan | None = None
    if payload.plan_id is not None:
        plan = db.query(Plan).filter(Plan.id == payload.plan_id).first()
        if not plan:
            raise HTTPException(status_code=404, detail="پلن انتخاب‌شده یافت نشد.")
        # RBAC: Reseller may only use plans of their group or global plans
        if not is_super_admin(user) and plan.group_id is not None:
            grp_obj = db.query(GroupRule).filter(GroupRule.id == plan.group_id).first()
            if not grp_obj or grp_obj.name != target_group:
                raise HTTPException(status_code=403, detail="دسترسی به این پلن برای گروه شما مجاز نیست.")

    days = payload.custom_days if payload.custom_days is not None else (plan.duration_days if plan else 0)
    traffic_gb = payload.custom_traffic_gb if payload.custom_traffic_gb is not None else (plan.traffic_gb if plan else 0.0)
    price = payload.custom_price if payload.custom_price is not None else (plan.price if plan else 0.0)
    currency = plan.currency if plan else settings.default_currency
    plan_name = plan.name if plan else "ساخت کاربر جدید"

    now_ms = int(time.time() * 1000)
    if days == 0:
        expiry_time_ms = 0
    elif payload.start_after_first_use:
        expiry_time_ms = -int(days * MS_PER_DAY)
    else:
        expiry_time_ms = now_ms + int(days * MS_PER_DAY)

    total_bytes = int(round(traffic_gb * BYTES_PER_GB)) if traffic_gb > 0 else 0

    xui = get_xui_client()
    async with get_sync_lock():
        try:
            created_rows, sub_id = await xui.create_client(
                email=email,
                inbound_ids=payload.inbound_ids,
                expiry_time_ms=expiry_time_ms,
                total_bytes=total_bytes,
                limit_ip=payload.limit_ip,
                hwid_limit=payload.hwid_limit,
                reset_days=payload.reset_days,
                group=target_group,
                comment=payload.comment,
                tg_id=payload.tg_id,
                enable=payload.enable,
                client_uuid=payload.uuid,
                password=payload.password,
                sub_id=payload.sub_id,
                hysteria_auth=payload.hysteria_auth,
            )
        except XUIClientError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        now_dt = datetime.now(timezone.utc)
        rules = db.query(GroupRule).all()
        group_match = _resolve_client_group(db, email, target_group, rules)

        # Anti-duplicate guard: persist snapshots immediately
        primary_uuid = payload.uuid.strip() or email
        primary_inbound = payload.inbound_ids[0]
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
            _upsert_snapshot(db, existing, remote, group_match, now_dt)

        payment_status = payload.payment_status
        if group_match.is_free and payload.custom_price is None:
            price = 0.0
            payment_status = "free"

        enable_auto_disable = bool(payload.auto_disable_if_unpaid and payment_status == "unpaid")
        tx = Transaction(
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
            amount=0.0 if payment_status == "free" else float(price),
            currency=currency,
            payment_status=payment_status,
            review_status="confirmed",
            note=payload.note or f"ساخت کاربر جدید توسط {user.username}",
            auto_disable_if_unpaid=enable_auto_disable,
            auto_disable_at=(now_dt + timedelta(days=payload.auto_disable_days)) if enable_auto_disable else None,
            created_at=now_dt,
            approved_at=now_dt,
        )
        db.add(tx)
        db.commit()
        db.refresh(tx)

    xui_sub_base = await xui.get_subscription_base_url()
    sub_base = _get_effective_sub_base(db, xui_sub_base)
    sub_url = f"{sub_base}{sub_id}" if (sub_base and sub_id) else ""

    return {
        "transaction": TransactionOut.model_validate(tx),
        "share": ClientShareOut(
            email=email,
            group_name=group_match.group_name,
            sub_id=sub_id,
            sub_url=sub_url,
            sub_base_url=sub_base,
            has_sub_url=bool(sub_url),
        ),
    }


@router.get("/{email}/share", response_model=ClientShareOut)
async def get_client_share(
    email: str,
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> ClientShareOut:
    """Return subscription link & subId for QR code modal."""
    norm = normalize_email(email)
    all_snaps = [s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm]
    if not all_snaps:
        raise HTTPException(status_code=404, detail="کاربر یافت نشد.")

    primary = all_snaps[0]
    if not is_super_admin(user) and primary.group_name != (user.allowed_group or "__NONE__"):
        raise HTTPException(status_code=403, detail="دسترسی به این کاربر برای گروه شما مجاز نیست.")

    # Extract subId from local snapshot first, then fall back to live 3x-ui query
    sub_id = ""
    for s in all_snaps:
        try:
            raw = json.loads(s.raw_client_json or "{}")
            sid = str(raw.get("subId") or raw.get("sub_id") or "").strip()
            if sid:
                sub_id = sid
                break
        except ValueError:
            pass

    xui = get_xui_client()
    if not sub_id:
        sub_id = await xui.get_client_sub_id(primary.email)

    xui_sub_base = await xui.get_subscription_base_url()
    sub_base = _get_effective_sub_base(db, xui_sub_base)
    sub_url = f"{sub_base}{sub_id}" if (sub_base and sub_id) else ""

    return ClientShareOut(
        email=primary.email,
        group_name=primary.group_name,
        sub_id=sub_id,
        sub_url=sub_url,
        sub_base_url=sub_base,
        has_sub_url=bool(sub_url),
    )


@router.post("/{client_uuid}/renew", response_model=TransactionOut)
async def renew_client(
    client_uuid: str,
    payload: RenewClientRequest,
    inbound_id: int | None = Query(default=None),
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> TransactionOut:
    """Billing-First 1-click renewal: updates ALL inbounds belonging to the user's email
    in 3x-ui, updates all local snapshots atomically (preventing Auto-Sync duplicates),
    and records ONE confirmed transaction."""
    if not is_super_admin(user) and not user.can_renew_clients:
        raise HTTPException(status_code=403, detail="شما دسترسی تمدید کاربران را ندارید.")

    settings = get_settings()
    q = db.query(ClientSnapshot).filter(ClientSnapshot.client_uuid == client_uuid)
    if inbound_id is not None:
        q = q.filter(ClientSnapshot.inbound_id == inbound_id)
    primary_snap = q.first()
    if not primary_snap:
        raise HTTPException(status_code=404, detail="کاربر در لیست همگام‌سازی‌شده یافت نشد.")

    # RBAC: Reseller can ONLY renew clients belonging to their allowed_group
    if not is_super_admin(user) and primary_snap.group_name != (user.allowed_group or "__NONE__"):
        raise HTTPException(status_code=403, detail="شما فقط مجاز به تمدید کاربران گروه خود هستید.")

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
        if not is_super_admin(user) and plan.group_id is not None:
            grp_obj = db.query(GroupRule).filter(GroupRule.id == plan.group_id).first()
            if not grp_obj or grp_obj.name != user.allowed_group:
                raise HTTPException(status_code=403, detail="دسترسی به این پلن برای گروه شما مجاز نیست.")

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

    targets: list[tuple[int, str, dict]] = []
    for snap in all_snaps:
        try:
            raw_client = json.loads(snap.raw_client_json or "{}")
        except ValueError:
            raw_client = {}
        targets.append((snap.inbound_id, snap.client_uuid, raw_client))

    async with get_sync_lock():
        try:
            updated_remotes = await xui.renew_user(
                email=primary_snap.email,
                targets=targets,
                new_expiry_ms=new_expiry_ms,
                new_total_bytes=new_total_bytes,
                reset_traffic=reset_traffic,
                enable=True,
            )
        except XUIClientError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc

        updated_by_key = {(r.inbound_id, r.client_uuid): r for r in updated_remotes}
        for snap in all_snaps:
            updated_remote = updated_by_key.get((snap.inbound_id, snap.client_uuid))
            if updated_remote is None:
                continue
            snap.expiry_time_ms = updated_remote.expiry_time_ms
            snap.total_bytes = updated_remote.total_bytes
            if reset_traffic:
                snap.used_bytes = 0
                snap.up_bytes = 0
                snap.down_bytes = 0
            elif updated_remote.used_bytes > 0:
                snap.used_bytes = updated_remote.used_bytes
                snap.up_bytes = updated_remote.up_bytes
                snap.down_bytes = updated_remote.down_bytes
            snap.enable = updated_remote.enable
            snap.raw_client_json = json.dumps(updated_remote.raw_client, ensure_ascii=False)
            snap.last_synced_at = now_dt

        inbounds_note = f" ({len(all_snaps)} اینباند)" if len(all_snaps) > 1 else ""
        enable_auto_disable = bool(payload.auto_disable_if_unpaid and payment_status == "unpaid")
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
            note=(payload.note or f"تمدید تک‌کلیکی توسط {user.username}") + inbounds_note,
            auto_disable_if_unpaid=enable_auto_disable,
            auto_disable_at=(now_dt + timedelta(days=payload.auto_disable_days)) if enable_auto_disable else None,
            created_at=now_dt,
            approved_at=now_dt,
        )
        db.add(tx)
        db.commit()
        db.refresh(tx)
    return TransactionOut.model_validate(tx)
