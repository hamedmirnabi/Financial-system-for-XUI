from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy.orm import Session

from app.auth import get_current_admin, require_super_admin
from app.config import Settings, get_settings
from app.database import get_db
from app.models import AdminUser, XuiNode
from app.schemas import XuiNodeCreate, XuiNodeOut, XuiNodeUpdate
from app.services.audit_service import record_audit
from app.services.xui_client import BaseXUIClient, XUIClient, XUIClientError, get_xui_client

router = APIRouter(prefix="/api/nodes", tags=["nodes"])


def ensure_default_node(db: Session) -> XuiNode:
    """Ensure at least one default XuiNode exists (seeded from .env for 100% backward compatibility)."""
    node = db.query(XuiNode).filter(XuiNode.is_default.is_(True)).first()
    if node:
        return node
    first = db.query(XuiNode).order_by(XuiNode.id.asc()).first()
    if first:
        first.is_default = True
        db.commit()
        return first

    settings = get_settings()
    node = XuiNode(
        name="سرور اصلی (پیش‌فرض)",
        base_url="mock://3x-ui" if settings.xui_mock_mode else settings.xui_base_url,
        sub_base_url=settings.xui_sub_base_url,
        username=settings.xui_username,
        password=settings.xui_password,
        api_token=settings.xui_api_token,
        verify_ssl=settings.xui_verify_ssl,
        is_active=True,
        is_default=True,
        last_status="online" if settings.xui_mock_mode else "unknown",
    )
    db.add(node)
    db.commit()
    db.refresh(node)
    return node


def build_client_for_node(db: Session, node_id: int | None = None) -> tuple[XuiNode, BaseXUIClient]:
    """Return (XuiNode, BaseXUIClient) for a specific node_id, falling back to default / mock."""
    settings = get_settings()
    default_node = ensure_default_node(db)

    node = default_node
    if node_id is not None and node_id > 0:
        found = db.query(XuiNode).filter(XuiNode.id == node_id).first()
        if found:
            node = found

    if settings.xui_mock_mode or node.base_url.startswith("mock://"):
        return node, get_xui_client()

    # If this is the default node matching env, reuse singleton client to keep cookies/session warm
    if node.id == default_node.id and node.base_url.rstrip("/") == settings.xui_base_url.rstrip("/"):
        return node, get_xui_client()

    node_settings = Settings(
        xui_base_url=node.base_url,
        xui_sub_base_url=node.sub_base_url,
        xui_username=node.username,
        xui_password=node.password,
        xui_api_token=node.api_token,
        xui_verify_ssl=node.verify_ssl,
        xui_timeout_seconds=settings.xui_timeout_seconds,
        xui_mock_mode=False,
    )
    return node, XUIClient(node_settings)


def select_least_loaded_node(db: Session) -> XuiNode:
    """Pick the active XuiNode with the lowest composite load score (clients + CPU + RAM)."""
    default_node = ensure_default_node(db)
    active = db.query(XuiNode).filter(XuiNode.is_active.is_(True)).all()
    if not active:
        return default_node

    def load_score(n: XuiNode) -> tuple[int, float]:
        # Prefer online/unknown nodes over explicitly offline ones
        status_penalty = 1 if n.last_status == "offline" else 0
        score = float(n.last_client_count or 0) * 1.0 + float(n.last_cpu_percent or 0.0) * 0.6 + float(n.last_mem_percent or 0.0) * 0.4
        return (status_penalty, score)

    return min(active, key=load_score)


@router.get("", response_model=list[XuiNodeOut])
def list_nodes(
    _user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[XuiNodeOut]:
    ensure_default_node(db)
    rows = db.query(XuiNode).order_by(XuiNode.is_default.desc(), XuiNode.id.asc()).all()
    return [XuiNodeOut.model_validate(r) for r in rows]


@router.post("", response_model=XuiNodeOut)
def create_node(
    payload: XuiNodeCreate,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> XuiNodeOut:
    ensure_default_node(db)
    name = payload.name.strip()
    if db.query(XuiNode).filter(XuiNode.name == name).first():
        raise HTTPException(status_code=400, detail="سروری با این نام قبلاً ثبت شده است.")

    if payload.is_default:
        db.query(XuiNode).update({XuiNode.is_default: False})

    node = XuiNode(
        name=name,
        base_url=payload.base_url.strip().rstrip("/"),
        sub_base_url=payload.sub_base_url.strip(),
        username=payload.username.strip(),
        password=payload.password,
        api_token=payload.api_token.strip(),
        verify_ssl=payload.verify_ssl,
        is_active=payload.is_active,
        is_default=payload.is_default,
    )
    db.add(node)
    db.flush()
    record_audit(
        db,
        actor=admin,
        action="node_create",
        target_type="node",
        target_id=node.id,
        summary=f"افزودن سرور 3x-ui «{node.name}» ({node.base_url})",
        request=request,
    )
    db.commit()
    db.refresh(node)
    return XuiNodeOut.model_validate(node)


@router.put("/{node_id}", response_model=XuiNodeOut)
def update_node(
    node_id: int,
    payload: XuiNodeUpdate,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> XuiNodeOut:
    node = db.query(XuiNode).filter(XuiNode.id == node_id).first()
    if not node:
        raise HTTPException(status_code=404, detail="سرور یافت نشد.")

    data = payload.model_dump(exclude_unset=True)
    if data.get("is_default"):
        db.query(XuiNode).update({XuiNode.is_default: False})
    for k, v in data.items():
        if k in ("password", "api_token") and v == "":
            continue
        if k == "base_url" and isinstance(v, str):
            v = v.strip().rstrip("/")
        setattr(node, k, v)

    record_audit(
        db,
        actor=admin,
        action="node_update",
        target_type="node",
        target_id=node.id,
        summary=f"ویرایش تنظیمات سرور «{node.name}»",
        request=request,
    )
    db.commit()
    db.refresh(node)
    return XuiNodeOut.model_validate(node)


@router.delete("/{node_id}")
def delete_node(
    node_id: int,
    request: Request,
    admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    node = db.query(XuiNode).filter(XuiNode.id == node_id).first()
    if not node:
        raise HTTPException(status_code=404, detail="سرور یافت نشد.")
    if node.is_default:
        raise HTTPException(status_code=400, detail="نمی‌توانید سرور پیش‌فرض را حذف کنید.")
    name = node.name
    db.delete(node)
    record_audit(
        db,
        actor=admin,
        action="node_delete",
        target_type="node",
        target_id=node_id,
        summary=f"حذف سرور «{name}»",
        request=request,
    )
    db.commit()
    return {"ok": True}


@router.post("/{node_id}/check", response_model=XuiNodeOut)
async def check_node_health(
    node_id: int,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> XuiNodeOut:
    node, client = build_client_for_node(db, node_id)
    now = datetime.now(timezone.utc)
    try:
        status_info = await client.get_server_status()
        clients = await client.list_clients()
        unique_clients = len({c.email.strip().lower() for c in clients})
        node.last_cpu_percent = round(float(status_info.get("cpu_percent", 0.0)), 1)
        node.last_mem_percent = round(float(status_info.get("mem_percent", 0.0)), 1)
        node.last_client_count = unique_clients
        node.last_status = "online"
        node.last_checked_at = now
    except XUIClientError:
        node.last_status = "offline"
        node.last_checked_at = now
    db.commit()
    db.refresh(node)
    return XuiNodeOut.model_validate(node)


@router.get("/recommended", response_model=XuiNodeOut)
def get_recommended_node(
    _user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> XuiNodeOut:
    node = select_least_loaded_node(db)
    return XuiNodeOut.model_validate(node)
