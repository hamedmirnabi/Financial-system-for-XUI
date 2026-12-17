from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.auth import create_access_token, get_current_admin, hash_password, verify_password
from app.database import get_db
from app.models import AdminUser
from app.schemas import ChangePasswordRequest, LoginRequest, LoginResponse

router = APIRouter(prefix="/api/auth", tags=["auth"])


@router.post("/login", response_model=LoginResponse)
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
    return LoginResponse(access_token=token, username=user.username)


@router.get("/me")
def me(admin: AdminUser = Depends(get_current_admin)) -> dict:
    return {"id": admin.id, "username": admin.username, "created_at": admin.created_at}


@router.post("/change-password")
def change_password(
    payload: ChangePasswordRequest,
    admin: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> dict:
    if not verify_password(payload.current_password, admin.password_hash):
        raise HTTPException(status_code=400, detail="رمز عبور فعلی صحیح نیست.")
    admin.password_hash = hash_password(payload.new_password)
    db.commit()
    return {"ok": True, "message": "رمز عبور با موفقیت تغییر یافت."}
