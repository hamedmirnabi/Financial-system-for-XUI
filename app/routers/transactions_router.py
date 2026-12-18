from __future__ import annotations

import csv
import io
from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from sqlalchemy.orm import Session

from app.auth import get_current_admin
from app.database import get_db
from app.models import AdminUser, Plan, Settlement, Transaction
from app.schemas import (
    ApproveTransactionRequest,
    ManualTransactionCreate,
    RejectTransactionRequest,
    SettlementCreate,
    SettlementOut,
    TransactionOut,
    UpdatePaymentStatusRequest,
)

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
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[TransactionOut]:
    query = _apply_tx_filters(
        db.query(Transaction),
        review_status=review_status,
        payment_status=payment_status,
        group_name=group_name,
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
    _admin: AdminUser = Depends(get_current_admin),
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
    _admin: AdminUser = Depends(get_current_admin),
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
    _admin: AdminUser = Depends(get_current_admin),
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
def update_payment_status(
    tx_id: int,
    payload: UpdatePaymentStatusRequest,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> TransactionOut:
    tx = db.query(Transaction).filter(Transaction.id == tx_id).first()
    if not tx:
        raise HTTPException(status_code=404, detail="تراکنش یافت نشد.")
    tx.payment_status = payload.payment_status
    if payload.payment_status == "free":
        tx.amount = 0.0
    db.commit()
    db.refresh(tx)
    return TransactionOut.model_validate(tx)


@router.delete("/{tx_id}")
def delete_transaction(
    tx_id: int,
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> dict:
    tx = db.query(Transaction).filter(Transaction.id == tx_id).first()
    if not tx:
        raise HTTPException(status_code=404, detail="تراکنش یافت نشد.")
    db.delete(tx)
    db.commit()
    return {"ok": True}


# --- Settlements ---
@router.get("/settlements", response_model=list[SettlementOut])
def list_settlements(
    group_name: str = Query(default=""),
    search: str = Query(default=""),
    date_from: str = Query(default=""),
    date_to: str = Query(default=""),
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[SettlementOut]:
    q = db.query(Settlement)
    if group_name:
        q = q.filter(Settlement.group_name == group_name)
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
    _admin: AdminUser = Depends(get_current_admin),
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
    _admin: AdminUser = Depends(get_current_admin),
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
    _admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
):
    query = _apply_tx_filters(
        db.query(Transaction),
        review_status=review_status,
        payment_status=payment_status,
        group_name=group_name,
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
