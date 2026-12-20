from __future__ import annotations

import json

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.auth import (
    create_access_token,
    get_current_admin,
    hash_password,
    is_super_admin,
    require_super_admin,
    verify_password,
)
from app.database import get_db
from app.models import AdminUser
from app.schemas import (
    ChangePasswordRequest,
    LoginRequest,
    LoginResponse,
    PanelUserCreate,
    PanelUserOut,
    PanelUserUpdate,
)

router = APIRouter(tags=["auth"])


def parse_allowed_inbound_ids(raw: str | None) -> list[int]:
    if not raw:
        return []
    try:
        vals = json.loads(raw)
        if isinstance(vals, list):
            return [int(x) for x in vals]
    except Exception:
        pass
    return []


def _user_to_out(user: AdminUser) -> PanelUserOut:
    return PanelUserOut(
        id=user.id,
        username=user.username,
        role=user.role or "admin",
        allowed_group=user.allowed_group,
        allowed_inbound_ids=parse_allowed_inbound_ids(user.allowed_inbound_ids),
        can_create_clients=user.can_create_clients,
        can_renew_clients=user.can_renew_clients,
        can_change_plan=user.can_change_plan,
        can_delete_transactions=user.can_delete_transactions,
        is_active=user.is_active,
        wallet_enabled=bool(getattr(user, "wallet_enabled", False)),
        wallet_balance=round(float(getattr(user, "wallet_balance", 0.0) or 0.0), 2),
        credit_limit=round(float(getattr(user, "credit_limit", 0.0) or 0.0), 2),
        created_at=user.created_at,
    )


@router.post("/api/auth/login", response_model=LoginResponse)
def login(payload: LoginRequest, db: Session = Depends(get_db)) -> LoginResponse:
    user = (
        db.query(AdminUser)
        .filter(AdminUser.username == payload.username.strip(), AdminUser.is_active.is_(True))
        .first()
    )
    if not user or not verify_password(payload.password, user.password_hash):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="نام کاربری یا رمز عبور اشتباه است.",
        )
    token = create_access_token(user.username)
    return LoginResponse(
        access_token=token,
        username=user.username,
        role=user.role or "admin",
        allowed_group=user.allowed_group,
    )


@router.get("/api/auth/me", response_model=PanelUserOut)
def me(user: AdminUser = Depends(get_current_admin)) -> PanelUserOut:
    return _user_to_out(user)


@router.post("/api/auth/change-password")
def change_password(
    payload: ChangePasswordRequest,
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> dict:
    if not verify_password(payload.current_password, user.password_hash):
        raise HTTPException(status_code=400, detail="رمز عبور فعلی صحیح نیست.")
    user.password_hash = hash_password(payload.new_password)
    db.commit()
    return {"ok": True, "message": "رمز عبور با موفقیت تغییر یافت."}


# --- Super Admin: Panel Users / Resellers Management ---
@router.get("/api/users", response_model=list[PanelUserOut])
def list_panel_users(
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> list[PanelUserOut]:
    rows = db.query(AdminUser).order_by(AdminUser.id.asc()).all()
    return [_user_to_out(r) for r in rows]


@router.post("/api/users", response_model=PanelUserOut)
def create_panel_user(
    payload: PanelUserCreate,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> PanelUserOut:
    username = payload.username.strip()
    if db.query(AdminUser).filter(AdminUser.username == username).first():
        raise HTTPException(status_code=400, detail="کاربری با این نام کاربری قبلاً وجود دارد.")

    allowed_group = (payload.allowed_group or "").strip() or None
    if payload.role == "reseller" and not allowed_group:
        raise HTTPException(status_code=400, detail="برای نماینده (Reseller) انتخاب گروه مجاز الزامی است.")
    if payload.role == "admin":
        allowed_group = None

    inb_ids = [] if payload.role == "admin" else sorted({int(i) for i in payload.allowed_inbound_ids})

    user = AdminUser(
        username=username,
        password_hash=hash_password(payload.password),
        role=payload.role,
        allowed_group=allowed_group,
        allowed_inbound_ids=json.dumps(inb_ids),
        can_create_clients=True if payload.role == "admin" else payload.can_create_clients,
        can_renew_clients=True if payload.role == "admin" else payload.can_renew_clients,
        can_change_plan=True if payload.role == "admin" else payload.can_change_plan,
        can_delete_transactions=True if payload.role == "admin" else payload.can_delete_transactions,
        is_active=payload.is_active,
        wallet_enabled=False if payload.role == "admin" else payload.wallet_enabled,
        wallet_balance=0.0 if payload.role == "admin" else round(float(payload.wallet_balance), 2),
        credit_limit=0.0 if payload.role == "admin" else round(float(payload.credit_limit), 2),
    )
    db.add(user)
    db.commit()
    db.refresh(user)
    return _user_to_out(user)


@router.put("/api/users/{user_id}", response_model=PanelUserOut)
def update_panel_user(
    user_id: int,
    payload: PanelUserUpdate,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> PanelUserOut:
    user = db.query(AdminUser).filter(AdminUser.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="کاربر پنل یافت نشد.")

    data = payload.model_dump(exclude_unset=True)
    if "password" in data:
        new_pw = data.pop("password")
        if new_pw:
            user.password_hash = hash_password(new_pw)
    if "allowed_inbound_ids" in data:
        inb_list = data.pop("allowed_inbound_ids")
        user.allowed_inbound_ids = json.dumps(sorted({int(i) for i in (inb_list or [])}))

    if "role" in data and user.id == admin.id and data["role"] != "admin":
        raise HTTPException(status_code=400, detail="نمی‌توانید نقش مدیر کل خودتان را کاهش دهید.")
    if "is_active" in data and user.id == admin.id and not data["is_active"]:
        raise HTTPException(status_code=400, detail="نمی‌توانید حساب خودتان را غیرفعال کنید.")

    for k, v in data.items():
        if k == "allowed_group":
            v = (v or "").strip() or None
        setattr(user, k, v)

    if user.role == "admin":
        user.allowed_group = None
        user.allowed_inbound_ids = "[]"
    elif not user.allowed_group:
        raise HTTPException(status_code=400, detail="برای نماینده انتخاب گروه مجاز الزامی است.")

    db.commit()
    db.refresh(user)
    return _user_to_out(user)


@router.delete("/api/users/{user_id}")
def delete_panel_user(
    user_id: int,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    if user_id == admin.id:
        raise HTTPException(status_code=400, detail="نمی‌توانید حساب کاربری خودتان را حذف کنید.")
    user = db.query(AdminUser).filter(AdminUser.id == user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="کاربر پنل یافت نشد.")
    if is_super_admin(user):
        other_admins = db.query(AdminUser).filter(AdminUser.role == "admin", AdminUser.id != user.id).count()
        if other_admins == 0:
            raise HTTPException(status_code=400, detail="حداقل یک مدیر کل باید در سیستم باقی بماند.")
    db.delete(user)
    db.commit()
    return {"ok": True}
