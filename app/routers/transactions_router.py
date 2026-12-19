from __future__ import annotations

import csv
import io
import json
import time
from collections import defaultdict
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy.orm import Session

from app.auth import get_current_admin, is_super_admin, require_super_admin
from app.config import get_settings
from app.database import get_db
from app.models import AdminUser, ClientSnapshot, GroupRule, Plan, Settlement, Transaction
from app.schemas import (
    ApproveTransactionRequest,
    ChangeTransactionPlanRequest,
    GroupDebtSummaryOut,
    ManualTransactionCreate,
    RejectTransactionRequest,
    SettlementCreate,
    SettlementOut,
    TransactionOut,
    UpdatePaymentStatusRequest,
)
from app.services.sync_engine import MS_PER_DAY, _aggregate_expiry_ms, get_sync_lock, normalize_email
from app.services.xui_client import BYTES_PER_GB, XUIClientError, get_xui_client

router = APIRouter(prefix="/api/transactions", tags=["transactions"])


def _parse_date_bound(raw: str, *, end_of_day: bool = False) -> datetime | None:
    if not raw or not raw.strip():
        return None
    val = raw.strip()
    try:
        dt = datetime.fromisoformat(val)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    # If caller passed YYYY-MM-DD (date only), include the entire end day
    if end_of_day and len(val) == 10:
        dt = dt.replace(hour=23, minute=59, second=59, microsecond=999999)
    return dt


def _apply_tx_filters(
    query,
    review_status: str = "",
    payment_status: str = "",
    group_name: str = "",
    plan_id: int | None = None,
    plan_name: str = "",
    source: str = "",
    search: str = "",
    date_from: str = "",
    date_to: str = "",
):
    if review_status:
        query = query.filter(Transaction.review_status == review_status)
    if payment_status:
        query = query.filter(Transaction.payment_status == payment_status)
    if group_name:
        query = query.filter(Transaction.group_name == group_name)
    if plan_id is not None:
        query = query.filter(Transaction.plan_id == plan_id)
    if plan_name.strip():
        query = query.filter(Transaction.plan_name.ilike(f"%{plan_name.strip()}%"))
    if source:
        query = query.filter(Transaction.source == source)
    if search.strip():
        like = f"%{search.strip()}%"
        query = query.filter(
            (Transaction.email.ilike(like))
            | (Transaction.plan_name.ilike(like))
            | (Transaction.note.ilike(like))
            | (Transaction.group_name.ilike(like))
        )
    dt_from = _parse_date_bound(date_from, end_of_day=False)
    if dt_from is not None:
        query = query.filter(Transaction.created_at >= dt_from)
    dt_to = _parse_date_bound(date_to, end_of_day=True)
    if dt_to is not None:
        query = query.filter(Transaction.created_at <= dt_to)
    return query


@router.get("", response_model=list[TransactionOut])
def list_transactions(
    review_status: str = Query(default=""),
    payment_status: str = Query(default=""),
    group_name: str = Query(default=""),
    plan_id: int | None = Query(default=None),
    plan_name: str = Query(default=""),
    source: str = Query(default=""),
    search: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    limit: int = Query(default=200, ge=1, le=2000),
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[TransactionOut]:
    effective_group = group_name if is_super_admin(user) else (user.allowed_group or "__NONE__")
    query = _apply_tx_filters(
        db.query(Transaction),
        review_status=review_status,
        payment_status=payment_status,
        group_name=effective_group,
        plan_id=plan_id,
        plan_name=plan_name,
        source=source,
        search=search,
        date_from=date_from,
        date_to=date_to,
    )
    rows = query.order_by(Transaction.created_at.desc(), Transaction.id.desc()).limit(limit).all()
    return [TransactionOut.model_validate(r) for r in rows]


@router.post("/manual", response_model=TransactionOut)
def create_manual_transaction(
    payload: ManualTransactionCreate,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> TransactionOut:
    plan_name = "ثبت دستی"
    if payload.plan_id:
        plan = db.query(Plan).filter(Plan.id == payload.plan_id).first()
        if plan:
            plan_name = plan.name
    now = datetime.now(timezone.utc)
    tx = Transaction(
        client_uuid=f"manual-{int(now.timestamp())}",
        inbound_id=0,
        email=payload.email.strip(),
        group_name=payload.group_name.strip() or "Ungrouped",
        plan_id=payload.plan_id,
        plan_name=plan_name,
        source="manual",
        event_type=payload.event_type,
        delta_days=payload.delta_days,
        delta_gb=payload.delta_gb,
        target_total_gb=payload.delta_gb,
        amount=0.0 if payload.payment_status == "free" else payload.amount,
        currency=payload.currency,
        payment_status=payload.payment_status,
        review_status="confirmed",
        note=payload.note or "ثبت دستی توسط مدیر",
        created_at=now,
        approved_at=now,
    )
    db.add(tx)
    db.commit()
    db.refresh(tx)
    return TransactionOut.model_validate(tx)


@router.post("/{tx_id}/approve", response_model=TransactionOut)
def approve_transaction(
    tx_id: int,
    payload: ApproveTransactionRequest,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> TransactionOut:
    tx = db.query(Transaction).filter(Transaction.id == tx_id).first()
    if not tx:
        raise HTTPException(status_code=404, detail="تراکنش یافت نشد.")

    if payload.plan_id is not None:
        plan = db.query(Plan).filter(Plan.id == payload.plan_id).first()
        if not plan:
            raise HTTPException(status_code=404, detail="پلن انتخاب‌شده یافت نشد.")
        tx.plan_id = plan.id
        tx.plan_name = plan.name
        tx.amount = plan.price if payload.amount is None else payload.amount
        tx.currency = plan.currency
    elif payload.amount is not None:
        tx.amount = payload.amount
        if tx.plan_name.startswith("نامشخص"):
            tx.plan_name = "تأیید دستی"

    tx.payment_status = payload.payment_status
    if payload.payment_status == "free":
        tx.amount = 0.0
    tx.review_status = "confirmed"
    tx.approved_at = datetime.now(timezone.utc)
    if payload.note is not None:
        tx.note = payload.note

    db.commit()
    db.refresh(tx)
    return TransactionOut.model_validate(tx)


@router.post("/{tx_id}/reject", response_model=TransactionOut)
def reject_transaction(
    tx_id: int,
    payload: RejectTransactionRequest,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> TransactionOut:
    tx = db.query(Transaction).filter(Transaction.id == tx_id).first()
    if not tx:
        raise HTTPException(status_code=404, detail="تراکنش یافت نشد.")
    tx.amount = 0.0
    tx.payment_status = "free"
    tx.review_status = "rejected"
    tx.note = payload.note or "رد شده (رایگان / هدیه)"
    tx.approved_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(tx)
    return TransactionOut.model_validate(tx)


@router.patch("/{tx_id}/payment-status", response_model=TransactionOut)
async def update_payment_status(
    tx_id: int,
    payload: UpdatePaymentStatusRequest,
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> TransactionOut:
    tx = db.query(Transaction).filter(Transaction.id == tx_id).first()
    if not tx:
        raise HTTPException(status_code=404, detail="تراکنش یافت نشد.")
    if not is_super_admin(user) and tx.group_name != (user.allowed_group or "__NONE__"):
        raise HTTPException(status_code=403, detail="دسترسی به تراکنش این گروه مجاز نیست.")

    was_auto_disabled = tx.auto_disabled_at is not None
    tx.payment_status = payload.payment_status
    if payload.payment_status == "free":
        tx.amount = 0.0

    if payload.payment_status in ("paid", "free"):
        tx.auto_disable_if_unpaid = False
        tx.auto_disable_at = None
        if was_auto_disabled:
            # Automatically re-enable user on 3x-ui once their overdue invoice is paid
            norm = normalize_email(tx.email)
            user_snaps = [s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm]
            targets: list[tuple[int, str, dict]] = []
            for snap in user_snaps:
                try:
                    raw_client = json.loads(snap.raw_client_json or "{}")
                except ValueError:
                    raw_client = {}
                targets.append((snap.inbound_id, snap.client_uuid, raw_client))
            try:
                async with get_sync_lock():
                    xui = get_xui_client()
                    await xui.set_client_enable(email=tx.email, targets=targets, enable=True)
                    now_dt = datetime.now(timezone.utc)
                    for snap in user_snaps:
                        snap.enable = True
                        snap.last_synced_at = now_dt
                    tx.auto_disabled_at = None
            except XUIClientError:
                # Payment status still updates even if 3x-ui re-enable fails transiently
                pass

    db.commit()
    db.refresh(tx)
    return TransactionOut.model_validate(tx)


@router.post("/{tx_id}/change-plan", response_model=TransactionOut)
async def change_transaction_plan(
    tx_id: int,
    payload: ChangeTransactionPlanRequest,
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> TransactionOut:
    """Change the plan of an existing transaction/invoice AND apply the new duration/quota
    to the user on 3x-ui, updating local snapshots atomically so Auto-Sync never duplicates it."""
    if not is_super_admin(user) and not user.can_change_plan:
        raise HTTPException(status_code=403, detail="شما دسترسی تغییر پلن را ندارید.")

    settings = get_settings()
    tx = db.query(Transaction).filter(Transaction.id == tx_id).first()
    if not tx:
        raise HTTPException(status_code=404, detail="تراکنش یافت نشد.")
    if not is_super_admin(user) and tx.group_name != (user.allowed_group or "__NONE__"):
        raise HTTPException(status_code=403, detail="دسترسی به تراکنش این گروه مجاز نیست.")

    plan: Plan | None = None
    if payload.plan_id is not None:
        plan = db.query(Plan).filter(Plan.id == payload.plan_id).first()
        if not plan:
            raise HTTPException(status_code=404, detail="پلن انتخاب‌شده یافت نشد.")

    new_days = payload.custom_days if payload.custom_days is not None else (plan.duration_days if plan else None)
    new_traffic_gb = payload.custom_traffic_gb if payload.custom_traffic_gb is not None else (plan.traffic_gb if plan else None)
    new_price = payload.custom_price if payload.custom_price is not None else (plan.price if plan else tx.amount)
    new_currency = plan.currency if plan else (tx.currency or settings.default_currency)
    new_plan_name = plan.name if plan else "پلن سفارشی"

    if new_days is None or new_traffic_gb is None:
        raise HTTPException(
            status_code=400,
            detail="باید یک پلن جدید انتخاب کنید یا مدت (روز) و حجم (GB) را مشخص نمایید.",
        )

    final_payment_status = payload.payment_status or tx.payment_status
    group_rule = db.query(GroupRule).filter(GroupRule.name == tx.group_name).first()
    if group_rule and group_rule.is_free and payload.custom_price is None:
        new_price = 0.0
        final_payment_status = "free"

    now_dt = datetime.now(timezone.utc)
    now_ms = int(time.time() * 1000)

    async with get_sync_lock():
        if payload.apply_to_xui:
            norm_email = normalize_email(tx.email)
            all_snaps = [
                s for s in db.query(ClientSnapshot).all() if normalize_email(s.email) == norm_email
            ]
            if all_snaps:
                current_expiry_ms = _aggregate_expiry_ms([s.expiry_time_ms for s in all_snaps])
                old_days = float(tx.delta_days or 0.0)
                if new_days == 0:
                    new_expiry_ms = 0
                elif current_expiry_ms > 0:
                    diff_days = float(new_days) - old_days
                    candidate_ms = current_expiry_ms + int(diff_days * MS_PER_DAY)
                    new_expiry_ms = candidate_ms if candidate_ms > now_ms else (now_ms + int(new_days * MS_PER_DAY))
                else:
                    new_expiry_ms = now_ms + int(new_days * MS_PER_DAY)

                new_total_bytes = int(round(new_traffic_gb * BYTES_PER_GB)) if new_traffic_gb > 0 else 0
                xui = get_xui_client()

                targets: list[tuple[int, str, dict]] = []
                for snap in all_snaps:
                    try:
                        raw_client = json.loads(snap.raw_client_json or "{}")
                    except ValueError:
                        raw_client = {}
                    targets.append((snap.inbound_id, snap.client_uuid, raw_client))

                try:
                    updated_remotes = await xui.renew_user(
                        email=all_snaps[0].email,
                        targets=targets,
                        new_expiry_ms=new_expiry_ms,
                        new_total_bytes=new_total_bytes,
                        reset_traffic=payload.reset_traffic,
                        enable=True,
                    )
                except XUIClientError as exc:
                    raise HTTPException(status_code=502, detail=str(exc)) from exc

                # Anti-duplicate guard: sync every local snapshot immediately
                updated_by_key = {(r.inbound_id, r.client_uuid): r for r in updated_remotes}
                for snap in all_snaps:
                    updated_remote = updated_by_key.get((snap.inbound_id, snap.client_uuid))
                    if updated_remote is None:
                        continue
                    snap.expiry_time_ms = updated_remote.expiry_time_ms
                    snap.total_bytes = updated_remote.total_bytes
                    if payload.reset_traffic:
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

        old_plan_name = tx.plan_name
        tx.plan_id = plan.id if plan else None
        tx.plan_name = new_plan_name
        tx.delta_days = float(new_days)
        tx.delta_gb = float(new_traffic_gb)
        tx.target_total_gb = float(new_traffic_gb)
        tx.amount = 0.0 if final_payment_status == "free" else float(new_price)
        tx.currency = new_currency
        tx.payment_status = final_payment_status
        tx.review_status = "confirmed"
        tx.approved_at = now_dt
        if payload.note is not None and payload.note.strip():
            tx.note = payload.note.strip()
        else:
            tx.note = f"تغییر پلن از «{old_plan_name}» به «{new_plan_name}»"

        db.commit()
        db.refresh(tx)
    return TransactionOut.model_validate(tx)


@router.delete("/{tx_id}")
def delete_transaction(
    tx_id: int,
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> dict:
    if not is_super_admin(user) and not user.can_delete_transactions:
        raise HTTPException(status_code=403, detail="شما دسترسی حذف فاکتور را ندارید.")
    tx = db.query(Transaction).filter(Transaction.id == tx_id).first()
    if not tx:
        raise HTTPException(status_code=404, detail="تراکنش یافت نشد.")
    if not is_super_admin(user) and tx.group_name != (user.allowed_group or "__NONE__"):
        raise HTTPException(status_code=403, detail="دسترسی به تراکنش این گروه مجاز نیست.")
    db.delete(tx)
    db.commit()
    return {"ok": True}


# --- Group Debt Summary & Settlements ---
@router.get("/groups-debt", response_model=list[GroupDebtSummaryOut])
def list_groups_debt_summary(
    group_name: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[GroupDebtSummaryOut]:
    """Return per-group unpaid invoice count, unpaid amount, settled amount, and net debt."""
    settings = get_settings()
    effective_group = group_name if is_super_admin(user) else (user.allowed_group or "__NONE__")

    tx_q = _apply_tx_filters(
        db.query(Transaction),
        review_status="confirmed",
        group_name=effective_group,
        date_from=date_from,
        date_to=date_to,
    )
    txs = tx_q.all()

    st_q = db.query(Settlement)
    if effective_group:
        st_q = st_q.filter(Settlement.group_name == effective_group)
    dt_from = _parse_date_bound(date_from, end_of_day=False)
    if dt_from is not None:
        st_q = st_q.filter(Settlement.settled_at >= dt_from)
    dt_to = _parse_date_bound(date_to, end_of_day=True)
    if dt_to is not None:
        st_q = st_q.filter(Settlement.settled_at <= dt_to)
    settlements = st_q.all()

    agg: dict[str, dict] = defaultdict(
        lambda: {
            "unpaid_count": 0,
            "unpaid_amount": 0.0,
            "paid_count": 0,
            "paid_amount": 0.0,
            "settled_amount": 0.0,
        }
    )

    for tx in txs:
        g = tx.group_name or "Ungrouped"
        if tx.payment_status == "unpaid":
            agg[g]["unpaid_count"] += 1
            agg[g]["unpaid_amount"] += float(tx.amount or 0.0)
        elif tx.payment_status == "paid":
            agg[g]["paid_count"] += 1
            agg[g]["paid_amount"] += float(tx.amount or 0.0)

    for st in settlements:
        g = st.group_name or "Ungrouped"
        agg[g]["settled_amount"] += float(st.amount or 0.0)

    results = [
        GroupDebtSummaryOut(
            group_name=g,
            unpaid_count=vals["unpaid_count"],
            unpaid_amount=vals["unpaid_amount"],
            paid_count=vals["paid_count"],
            paid_amount=vals["paid_amount"],
            settled_amount=vals["settled_amount"],
            net_debt=max(vals["unpaid_amount"] - vals["settled_amount"], 0.0),
            currency=settings.default_currency,
        )
        for g, vals in agg.items()
        if vals["unpaid_count"] > 0 or vals["settled_amount"] > 0 or vals["paid_count"] > 0
    ]
    results.sort(key=lambda r: (-r.unpaid_amount, -r.net_debt, r.group_name.lower()))
    return results


@router.get("/settlements", response_model=list[SettlementOut])
def list_settlements(
    group_name: str = Query(default=""),
    search: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[SettlementOut]:
    effective_group = group_name if is_super_admin(user) else (user.allowed_group or "__NONE__")
    q = db.query(Settlement)
    if effective_group:
        q = q.filter(Settlement.group_name == effective_group)
    if search.strip():
        like = f"%{search.strip()}%"
        q = q.filter((Settlement.group_name.ilike(like)) | (Settlement.note.ilike(like)))
    dt_from = _parse_date_bound(date_from, end_of_day=False)
    if dt_from is not None:
        q = q.filter(Settlement.settled_at >= dt_from)
    dt_to = _parse_date_bound(date_to, end_of_day=True)
    if dt_to is not None:
        q = q.filter(Settlement.settled_at <= dt_to)
    rows = q.order_by(Settlement.settled_at.desc(), Settlement.id.desc()).all()
    return [SettlementOut.model_validate(r) for r in rows]


@router.post("/settlements", response_model=SettlementOut)
def create_settlement(
    payload: SettlementCreate,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> SettlementOut:
    st = Settlement(
        group_name=payload.group_name.strip(),
        amount=payload.amount,
        currency=payload.currency,
        note=payload.note,
        settled_at=datetime.now(timezone.utc),
    )
    db.add(st)
    db.commit()
    db.refresh(st)
    return SettlementOut.model_validate(st)


@router.delete("/settlements/{settlement_id}")
def delete_settlement(
    settlement_id: int,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    st = db.query(Settlement).filter(Settlement.id == settlement_id).first()
    if not st:
        raise HTTPException(status_code=404, detail="رکورد تسویه یافت نشد.")
    db.delete(st)
    db.commit()
    return {"ok": True}


# --- Export CSV / Excel ---
@router.get("/export")
def export_transactions(
    format: str = Query(default="xlsx", pattern="^(xlsx|csv)$"),
    review_status: str = Query(default="confirmed"),
    payment_status: str = Query(default=""),
    group_name: str = Query(default=""),
    plan_id: int | None = Query(default=None),
    search: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    effective_group = group_name if is_super_admin(user) else (user.allowed_group or "__NONE__")
    query = _apply_tx_filters(
        db.query(Transaction),
        review_status=review_status,
        payment_status=payment_status,
        group_name=effective_group,
        plan_id=plan_id,
        search=search,
        date_from=date_from,
        date_to=date_to,
    )
    rows = query.order_by(Transaction.created_at.desc()).all()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M")

    headers = [
        "شناسه",
        "تاریخ (UTC)",
        "کاربر (Email)",
        "گروه / نماینده",
        "پلن",
        "منبع",
        "نوع رویداد",
        "تغییر روز",
        "حجم هدف (GB)",
        "مبلغ",
        "واحد",
        "وضعیت پرداخت",
        "وضعیت بررسی",
        "توضیحات",
    ]

    if format == "csv":
        buf = io.StringIO()
        # UTF-8 BOM for proper Persian rendering in Microsoft Excel
        buf.write("\ufeff")
        writer = csv.writer(buf)
        writer.writerow(headers)
        for tx in rows:
            writer.writerow(
                [
                    tx.id,
                    tx.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                    tx.email,
                    tx.group_name,
                    tx.plan_name,
                    tx.source,
                    tx.event_type,
                    tx.delta_days,
                    tx.target_total_gb,
                    tx.amount,
                    tx.currency,
                    tx.payment_status,
                    tx.review_status,
                    tx.note,
                ]
            )
        return StreamingResponse(
            iter([buf.getvalue().encode("utf-8")]),
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="xui_billing_{stamp}.csv"'},
        )

    wb = Workbook()
    ws = wb.active
    ws.title = "Transactions"
    ws.views.sheetView[0].rightToLeft = True

    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    header_font = Font(color="FFFFFF", bold=True)
    ws.append(headers)
    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center", vertical="center")

    total_amount = 0.0
    for tx in rows:
        if tx.review_status == "confirmed" and tx.payment_status != "free":
            total_amount += float(tx.amount or 0.0)
        ws.append(
            [
                tx.id,
                tx.created_at.strftime("%Y-%m-%d %H:%M:%S"),
                tx.email,
                tx.group_name,
                tx.plan_name,
                tx.source,
                tx.event_type,
                tx.delta_days,
                tx.target_total_gb,
                tx.amount,
                tx.currency,
                tx.payment_status,
                tx.review_status,
                tx.note,
            ]
        )

    ws.append([])
    ws.append(["", "", "", "", "", "", "", "", "جمع کل تأییدشده:", total_amount])

    for col in ws.columns:
        max_len = max((len(str(c.value or "")) for c in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_len + 4, 36)

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    return StreamingResponse(
        out,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f'attachment; filename="xui_billing_{stamp}.xlsx"'},
    )
