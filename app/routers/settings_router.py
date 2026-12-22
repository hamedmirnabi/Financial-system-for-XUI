from __future__ import annotations

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.auth import get_current_admin, is_super_admin, require_super_admin
from app.config import get_settings
from app.database import get_db
from app.models import AdminUser, ClientSnapshot, GroupRule, Plan, RuntimeSetting, SyncLog
from app.schemas import (
    GroupRuleCreate,
    GroupRuleOut,
    GroupRuleUpdate,
    PlanCreate,
    PlanOut,
    PlanUpdate,
    SyncLogOut,
    SyncSettingsUpdate,
)
from app.services.group_matcher import match_email_to_group
from app.services.sync_engine import reclassify_snapshots, run_sync_cycle
from app.services.xui_client import XUIClientError, get_xui_client

router = APIRouter(prefix="/api", tags=["settings"])


# --- Groups ---
@router.get("/groups", response_model=list[GroupRuleOut])
def list_groups(
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[GroupRuleOut]:
    q = db.query(GroupRule)
    if not is_super_admin(user):
        q = q.filter(GroupRule.name == (user.allowed_group or "__NONE__"))
    rows = q.order_by(GroupRule.priority.asc(), GroupRule.id.asc()).all()
    return [GroupRuleOut.model_validate(r) for r in rows]


@router.post("/groups", response_model=GroupRuleOut)
def create_group(
    payload: GroupRuleCreate,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> GroupRuleOut:
    exists = db.query(GroupRule).filter(GroupRule.name == payload.name.strip()).first()
    if exists:
        raise HTTPException(status_code=400, detail="گروهی با این نام قبلاً ثبت شده است.")
    rule = GroupRule(
        name=payload.name.strip(),
        match_type=payload.match_type,
        pattern=payload.pattern.strip(),
        priority=payload.priority,
        is_free=payload.is_free,
        notes=payload.notes,
    )
    db.add(rule)
    db.commit()
    db.refresh(rule)
    reclassify_snapshots(db)
    return GroupRuleOut.model_validate(rule)


@router.put("/groups/{group_id}", response_model=GroupRuleOut)
def update_group(
    group_id: int,
    payload: GroupRuleUpdate,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> GroupRuleOut:
    rule = db.query(GroupRule).filter(GroupRule.id == group_id).first()
    if not rule:
        raise HTTPException(status_code=404, detail="گروه یافت نشد.")
    data = payload.model_dump(exclude_unset=True)
    for k, v in data.items():
        setattr(rule, k, v.strip() if isinstance(v, str) and k in ("name", "pattern") else v)
    db.commit()
    db.refresh(rule)
    reclassify_snapshots(db)
    return GroupRuleOut.model_validate(rule)


@router.delete("/groups/{group_id}")
def delete_group(
    group_id: int,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    rule = db.query(GroupRule).filter(GroupRule.id == group_id).first()
    if not rule:
        raise HTTPException(status_code=404, detail="گروه یافت نشد.")
    db.delete(rule)
    db.commit()
    reclassify_snapshots(db)
    return {"ok": True}


@router.get("/groups/preview")
def preview_group_matching(
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    rules = db.query(GroupRule).all()
    snaps = db.query(ClientSnapshot).order_by(ClientSnapshot.email.asc()).limit(100).all()
    preview = []
    for s in snaps:
        res = match_email_to_group(s.email, rules)
        preview.append({"email": s.email, "matched_group": res.group_name, "is_free": res.is_free})
    return {"items": preview}


# --- Plans ---
def _plan_to_out(plan: Plan) -> PlanOut:
    from app.models import infer_plan_category

    out = PlanOut.model_validate(plan)
    out.group_name = plan.group.name if plan.group else None
    out.category = infer_plan_category(plan.duration_days, plan.traffic_gb, plan.category)
    return out


@router.get("/plans", response_model=list[PlanOut])
def list_plans(
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> list[PlanOut]:
    if is_super_admin(user):
        rows = db.query(Plan).order_by(Plan.group_id.asc().nullsfirst(), Plan.duration_days.asc(), Plan.traffic_gb.asc()).all()
        return [_plan_to_out(r) for r in rows]

    # Reseller: see dedicated active plans for their group; if none defined, fall back to active global plans
    grp = db.query(GroupRule).filter(GroupRule.name == (user.allowed_group or "__NONE__")).first()
    if grp:
        grp_plans = (
            db.query(Plan)
            .filter(Plan.group_id == grp.id, Plan.is_active.is_(True))
            .order_by(Plan.duration_days.asc(), Plan.traffic_gb.asc())
            .all()
        )
        if grp_plans:
            return [_plan_to_out(r) for r in grp_plans]

    global_plans = (
        db.query(Plan)
        .filter(Plan.group_id.is_(None), Plan.is_active.is_(True))
        .order_by(Plan.duration_days.asc(), Plan.traffic_gb.asc())
        .all()
    )
    return [_plan_to_out(r) for r in global_plans]


@router.post("/plans", response_model=PlanOut)
def create_plan(
    payload: PlanCreate,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> PlanOut:
    from app.models import infer_plan_category

    if payload.group_id is not None:
        if not db.query(GroupRule).filter(GroupRule.id == payload.group_id).first():
            raise HTTPException(status_code=404, detail="گروه انتخاب‌شده وجود ندارد.")
    data = payload.model_dump()
    data["category"] = infer_plan_category(data["duration_days"], data["traffic_gb"], data.get("category", ""))
    plan = Plan(**data)
    db.add(plan)
    db.commit()
    db.refresh(plan)
    return _plan_to_out(plan)


@router.put("/plans/{plan_id}", response_model=PlanOut)
def update_plan(
    plan_id: int,
    payload: PlanUpdate,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> PlanOut:
    from app.models import infer_plan_category

    plan = db.query(Plan).filter(Plan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="پلن یافت نشد.")
    data = payload.model_dump(exclude_unset=True)
    if data.get("group_id") is not None:
        if not db.query(GroupRule).filter(GroupRule.id == data["group_id"]).first():
            raise HTTPException(status_code=404, detail="گروه انتخاب‌شده وجود ندارد.")
    for k, v in data.items():
        setattr(plan, k, v)
    plan.category = infer_plan_category(plan.duration_days, plan.traffic_gb, plan.category)
    db.commit()
    db.refresh(plan)
    return _plan_to_out(plan)


@router.delete("/plans/{plan_id}")
def delete_plan(
    plan_id: int,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    plan = db.query(Plan).filter(Plan.id == plan_id).first()
    if not plan:
        raise HTTPException(status_code=404, detail="پلن یافت نشد.")
    db.delete(plan)
    db.commit()
    return {"ok": True}


# --- Sync & XUI Connection ---
def get_runtime_sync_config(db: Session) -> dict:
    settings = get_settings()
    enabled_row = db.query(RuntimeSetting).filter(RuntimeSetting.key == "sync_enabled").first()
    interval_row = db.query(RuntimeSetting).filter(RuntimeSetting.key == "sync_interval_seconds").first()
    sub_base_row = db.query(RuntimeSetting).filter(RuntimeSetting.key == "xui_sub_base_url").first()
    return {
        "sync_enabled": (enabled_row.value.lower() == "true") if enabled_row else settings.sync_enabled,
        "sync_interval_seconds": int(interval_row.value) if interval_row else settings.sync_interval_seconds,
        "xui_sub_base_url": sub_base_row.value if sub_base_row else settings.xui_sub_base_url,
        "xui_base_url": "mock://3x-ui" if settings.xui_mock_mode else settings.xui_base_url,
        "xui_mock_mode": settings.xui_mock_mode,
        "auth_mode": "mock" if settings.xui_mock_mode else ("bearer_token" if settings.xui_api_token else "cookie_login"),
    }


@router.get("/sync/status")
def sync_status(
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    cfg = get_runtime_sync_config(db)
    logs = db.query(SyncLog).order_by(SyncLog.id.desc()).limit(25).all()
    return {
        "config": cfg,
        "logs": [SyncLogOut.model_validate(l) for l in logs],
    }


def _upsert_runtime_setting(db: Session, key: str, val: str, now: datetime) -> None:
    row = db.query(RuntimeSetting).filter(RuntimeSetting.key == key).first()
    if row:
        row.value = val
        row.updated_at = now
    else:
        db.add(RuntimeSetting(key=key, value=val, updated_at=now))


@router.put("/sync/settings")
def update_sync_settings(
    payload: SyncSettingsUpdate,
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict:
    now = datetime.now(timezone.utc)
    if payload.sync_enabled is not None:
        _upsert_runtime_setting(db, "sync_enabled", "true" if payload.sync_enabled else "false", now)
    if payload.sync_interval_seconds is not None:
        _upsert_runtime_setting(db, "sync_interval_seconds", str(payload.sync_interval_seconds), now)
    if payload.xui_sub_base_url is not None:
        _upsert_runtime_setting(db, "xui_sub_base_url", payload.xui_sub_base_url.strip(), now)
    db.commit()
    return {"ok": True, "config": get_runtime_sync_config(db)}


@router.post("/sync/run", response_model=SyncLogOut)
async def trigger_sync(
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> SyncLogOut:
    xui = get_xui_client()
    log = await run_sync_cycle(db, xui)
    return SyncLogOut.model_validate(log)


@router.post("/sync/test-connection")
async def test_xui_connection(
    _admin: AdminUser = Depends(require_super_admin),
) -> dict:
    xui = get_xui_client()
    try:
        return await xui.test_connection()
    except XUIClientError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc
