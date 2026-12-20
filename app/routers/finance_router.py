from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from sqlalchemy.orm import Session

from app.auth import get_current_admin, is_super_admin, require_super_admin
from app.config import get_settings
from app.database import get_db
from app.models import (
    AdminUser,
    DiscountCode,
    Expense,
    ReferralRecord,
    Transaction,
    WalletTransaction,
)
from app.schemas import (
    DiscountCodeCreate,
    DiscountCodeOut,
    DiscountCodeUpdate,
    ExpenseCreate,
    ExpenseOut,
    ExpenseUpdate,
    ReferralOut,
    WalletTopupRequest,
    WalletTransactionOut,
)
from app.services.audit_service import record_audit

router = APIRouter(prefix="/api/finance", tags=["finance"])


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


# --- Helper Functions (Shared with clients_router) ---
def validate_and_compute_discount(
    db: Session,
    *,
    code: str | None,
    base_price: float,
    group_name: str = "",
) -> tuple[DiscountCode | None, float]:
    """Validate a discount code and return (DiscountCode | None, discount_amount)."""
    clean = (code or "").strip().upper()
    if not clean or base_price <= 0:
        return None, 0.0

    dc = db.query(DiscountCode).filter(DiscountCode.code == clean).first()
    if not dc or not dc.is_active:
        raise HTTPException(status_code=400, detail="کد تخفیف نامعتبر یا غیرفعال است.")

    now = datetime.now(timezone.utc)
    exp = _ensure_utc(dc.expires_at)
    if exp is not None and exp < now:
        raise HTTPException(status_code=400, detail="مهلت استفاده از کد تخفیف به پایان رسیده است.")

    if dc.max_uses > 0 and dc.used_count >= dc.max_uses:
        raise HTTPException(status_code=400, detail="سقف استفاده از این کد تخفیف تکمیل شده است.")

    if dc.group_name and group_name and dc.group_name.strip().lower() != group_name.strip().lower():
        raise HTTPException(status_code=400, detail=f"این کد تخفیف فقط برای گروه «{dc.group_name}» معتبر است.")

    if dc.discount_type == "percent":
        pct = max(0.0, min(float(dc.value), 100.0))
        disc = round(base_price * (pct / 100.0), 2)
    else:
        disc = round(min(max(0.0, float(dc.value)), base_price), 2)
    return dc, disc


def charge_reseller_wallet_if_enabled(
    db: Session,
    *,
    user: AdminUser,
    amount: float,
    note: str,
    related_tx_id: int | None = None,
) -> WalletTransaction | None:
    """If the acting reseller has prepaid wallet enabled, verify balance + credit_limit and deduct."""
    if is_super_admin(user) or not user.wallet_enabled or amount <= 0:
        return None

    available = float(user.wallet_balance or 0.0) + float(user.credit_limit or 0.0)
    if amount > available + 1e-6:
        raise HTTPException(
            status_code=402,
            detail=(
                f"موجودی کیف پول شما کافی نیست. موجودی فعلی: {int(user.wallet_balance):,} "
                f"(سقف اعتبار: {int(user.credit_limit):,})، مبلغ مورد نیاز: {int(amount):,}"
            ),
        )

    user.wallet_balance = round(float(user.wallet_balance or 0.0) - float(amount), 2)
    wt = WalletTransaction(
        user_id=user.id,
        amount=-round(float(amount), 2),
        balance_after=user.wallet_balance,
        tx_type="charge",
        related_transaction_id=related_tx_id,
        note=note,
        created_by=user.username,
    )
    db.add(wt)
    return wt


# --- 1. Expenses & Net Profit ---
@router.get("/expenses", response_model=list[ExpenseOut])
def list_expenses(
    category: str | None = Query(default=None),
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> list[ExpenseOut]:
    q = db.query(Expense)
    if category:
        q = q.filter(Expense.category == category)
    rows = q.order_by(Expense.incurred_at.desc(), Expense.id.desc()).all()
    return [ExpenseOut.model_validate(r) for r in rows]


@router.post("/expenses", response_model=ExpenseOut)
def create_expense(
    payload: ExpenseCreate,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> ExpenseOut:
    now = datetime.now(timezone.utc)
    exp = Expense(
        title=payload.title.strip(),
        category=payload.category,
        amount=round(float(payload.amount), 2),
        currency=payload.currency or get_settings().default_currency,
        billing_cycle=payload.billing_cycle,
        incurred_at=payload.incurred_at or now,
        note=payload.note.strip(),
    )
    db.add(exp)
    db.flush()
    record_audit(
        db,
        actor=admin,
        action="expense_create",
        target_type="expense",
        target_id=exp.id,
        summary=f"ثبت هزینه «{exp.title}» به مبلغ {int(exp.amount):,} {exp.currency}",
        details={"category": exp.category, "amount": exp.amount, "cycle": exp.billing_cycle},
        request=request,
    )
    db.commit()
    db.refresh(exp)
    return ExpenseOut.model_validate(exp)


@router.put("/expenses/{expense_id}", response_model=ExpenseOut)
def update_expense(
    expense_id: int,
    payload: ExpenseUpdate,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> ExpenseOut:
    exp = db.query(Expense).filter(Expense.id == expense_id).first()
    if not exp:
        raise HTTPException(status_code=404, detail="هزینه یافت نشد.")
    for k, v in payload.model_dump(exclude_unset=True).items():
        setattr(exp, k, v)
    record_audit(
        db,
        actor=admin,
        action="expense_update",
        target_type="expense",
        target_id=exp.id,
        summary=f"ویرایش هزینه «{exp.title}»",
        request=request,
    )
    db.commit()
    db.refresh(exp)
    return ExpenseOut.model_validate(exp)


@router.delete("/expenses/{expense_id}")
def delete_expense(
    expense_id: int,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    exp = db.query(Expense).filter(Expense.id == expense_id).first()
    if not exp:
        raise HTTPException(status_code=404, detail="هزینه یافت نشد.")
    title = exp.title
    db.delete(exp)
    record_audit(
        db,
        actor=admin,
        action="expense_delete",
        target_type="expense",
        target_id=expense_id,
        summary=f"حذف هزینه «{title}»",
        request=request,
    )
    db.commit()
    return {"ok": True}


@router.get("/profit-summary")
def get_profit_summary(
    days: int = Query(default=30, ge=1, le=365),
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    since = now - timedelta(days=days)

    paid_txs = (
        db.query(Transaction)
        .filter(
            Transaction.review_status == "confirmed",
            Transaction.payment_status == "paid",
            Transaction.created_at >= since,
        )
        .all()
    )
    revenue = sum(float(t.amount or 0.0) for t in paid_txs)
    gb_sold = sum(float(t.target_total_gb or t.delta_gb or 0.0) for t in paid_txs if (t.target_total_gb or t.delta_gb or 0) > 0)

    all_expenses = db.query(Expense).all()
    period_expenses = 0.0
    by_category: dict[str, float] = {}
    for exp in all_expenses:
        inc = _ensure_utc(exp.incurred_at) or now
        if exp.billing_cycle == "monthly":
            # Prorate monthly recurring cost across the requested window
            amt = float(exp.amount or 0.0) * (days / 30.0)
            period_expenses += amt
            by_category[exp.category] = round(by_category.get(exp.category, 0.0) + amt, 2)
        elif inc >= since:
            amt = float(exp.amount or 0.0)
            period_expenses += amt
            by_category[exp.category] = round(by_category.get(exp.category, 0.0) + amt, 2)

    net_profit = round(revenue - period_expenses, 2)
    cost_per_gb = round(period_expenses / gb_sold, 2) if gb_sold > 0 else 0.0
    revenue_per_gb = round(revenue / gb_sold, 2) if gb_sold > 0 else 0.0
    margin_pct = round((net_profit / revenue) * 100.0, 1) if revenue > 0 else 0.0

    return {
        "days": days,
        "currency": settings.default_currency,
        "revenue": round(revenue, 2),
        "expenses": round(period_expenses, 2),
        "net_profit": net_profit,
        "profit_margin_pct": margin_pct,
        "gb_sold": round(gb_sold, 2),
        "cost_per_gb": cost_per_gb,
        "revenue_per_gb": revenue_per_gb,
        "expenses_by_category": by_category,
    }


# --- 2. Reseller Wallets ---
@router.get("/wallets")
def list_wallets(
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[dict]:
    q = db.query(AdminUser)
    if not is_super_admin(user):
        q = q.filter(AdminUser.id == user.id)
    else:
        q = q.filter(AdminUser.role == "reseller")
    rows = q.order_by(AdminUser.id.asc()).all()
    return [
        {
            "user_id": u.id,
            "username": u.username,
            "allowed_group": u.allowed_group,
            "wallet_enabled": u.wallet_enabled,
            "wallet_balance": round(float(u.wallet_balance or 0.0), 2),
            "credit_limit": round(float(u.credit_limit or 0.0), 2),
            "available_credit": round(float(u.wallet_balance or 0.0) + float(u.credit_limit or 0.0), 2),
            "is_active": u.is_active,
        }
        for u in rows
    ]


@router.post("/wallets/{user_id}/topup", response_model=WalletTransactionOut)
def topup_reseller_wallet(
    user_id: int,
    payload: WalletTopupRequest,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> WalletTransactionOut:
    target = db.query(AdminUser).filter(AdminUser.id == user_id).first()
    if not target:
        raise HTTPException(status_code=404, detail="نماینده یافت نشد.")

    delta = round(float(payload.amount), 2)
    if payload.tx_type == "charge" and delta > 0:
        delta = -delta
    target.wallet_balance = round(float(target.wallet_balance or 0.0) + delta, 2)
    if payload.enable_wallet is not None:
        target.wallet_enabled = payload.enable_wallet
    if payload.credit_limit is not None:
        target.credit_limit = round(float(payload.credit_limit), 2)

    wt = WalletTransaction(
        user_id=target.id,
        amount=delta,
        balance_after=target.wallet_balance,
        tx_type=payload.tx_type,
        note=payload.note.strip() or f"شارژ کیف پول توسط {admin.username}",
        created_by=admin.username,
    )
    db.add(wt)
    record_audit(
        db,
        actor=admin,
        action="wallet_topup",
        target_type="user",
        target_id=target.id,
        summary=f"تغییر کیف پول نماینده «{target.username}» به میزان {int(delta):,} (موجودی جدید: {int(target.wallet_balance):,})",
        details={"amount": delta, "balance_after": target.wallet_balance, "tx_type": payload.tx_type},
        request=request,
    )
    db.commit()
    db.refresh(wt)
    return WalletTransactionOut.model_validate(wt)


@router.get("/wallets/{user_id}/ledger", response_model=list[WalletTransactionOut])
def get_wallet_ledger(
    user_id: int,
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[WalletTransactionOut]:
    if not is_super_admin(user) and user.id != user_id:
        raise HTTPException(status_code=403, detail="دسترسی به گردش کیف پول سایر کاربران مجاز نیست.")
    rows = (
        db.query(WalletTransaction)
        .filter(WalletTransaction.user_id == user_id)
        .order_by(WalletTransaction.id.desc())
        .limit(100)
        .all()
    )
    return [WalletTransactionOut.model_validate(r) for r in rows]


# --- 3. Discount Codes & Referrals ---
@router.get("/discounts", response_model=list[DiscountCodeOut])
def list_discounts(
    _user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[DiscountCodeOut]:
    rows = db.query(DiscountCode).order_by(DiscountCode.id.desc()).all()
    return [DiscountCodeOut.model_validate(r) for r in rows]


@router.post("/discounts", response_model=DiscountCodeOut)
def create_discount(
    payload: DiscountCodeCreate,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> DiscountCodeOut:
    code_norm = payload.code.strip().upper()
    if db.query(DiscountCode).filter(DiscountCode.code == code_norm).first():
        raise HTTPException(status_code=400, detail="این کد تخفیف قبلاً ثبت شده است.")
    dc = DiscountCode(
        code=code_norm,
        discount_type=payload.discount_type,
        value=float(payload.value),
        max_uses=payload.max_uses,
        expires_at=payload.expires_at,
        group_name=(payload.group_name or "").strip() or None,
        is_active=payload.is_active,
    )
    db.add(dc)
    db.flush()
    record_audit(
        db,
        actor=admin,
        action="discount_create",
        target_type="discount",
        target_id=dc.code,
        summary=f"ساخت کد تخفیف «{dc.code}» ({dc.value} {'٪' if dc.discount_type == 'percent' else 'تومان'})",
        request=request,
    )
    db.commit()
    db.refresh(dc)
    return DiscountCodeOut.model_validate(dc)


@router.put("/discounts/{discount_id}", response_model=DiscountCodeOut)
def update_discount(
    discount_id: int,
    payload: DiscountCodeUpdate,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> DiscountCodeOut:
    dc = db.query(DiscountCode).filter(DiscountCode.id == discount_id).first()
    if not dc:
        raise HTTPException(status_code=404, detail="کد تخفیف یافت نشد.")
    for k, v in payload.model_dump(exclude_unset=True).items():
        if k == "code" and v:
            v = v.strip().upper()
        setattr(dc, k, v)
    db.commit()
    db.refresh(dc)
    return DiscountCodeOut.model_validate(dc)


@router.delete("/discounts/{discount_id}")
def delete_discount(
    discount_id: int,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    dc = db.query(DiscountCode).filter(DiscountCode.id == discount_id).first()
    if not dc:
        raise HTTPException(status_code=404, detail="کد تخفیف یافت نشد.")
    code = dc.code
    db.delete(dc)
    record_audit(
        db,
        actor=admin,
        action="discount_delete",
        target_type="discount",
        target_id=code,
        summary=f"حذف کد تخفیف «{code}»",
        request=request,
    )
    db.commit()
    return {"ok": True}


@router.get("/discounts/validate")
def validate_discount_endpoint(
    code: str = Query(min_length=1),
    price: float = Query(ge=0),
    group_name: str = Query(default=""),
    _user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> dict:
    dc, disc_amt = validate_and_compute_discount(db, code=code, base_price=price, group_name=group_name)
    final_price = max(round(price - disc_amt, 2), 0.0)
    return {
        "valid": dc is not None,
        "code": dc.code if dc else "",
        "discount_amount": disc_amt,
        "final_price": final_price,
    }


@router.get("/referrals", response_model=list[ReferralOut])
def list_referrals(
    _user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[ReferralOut]:
    rows = db.query(ReferralRecord).order_by(ReferralRecord.id.desc()).limit(200).all()
    return [ReferralOut.model_validate(r) for r in rows]
