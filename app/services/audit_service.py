from __future__ import annotations

import json
from typing import Any

from fastapi import Request
from sqlalchemy.orm import Session

from app.models import AdminUser, AuditLog


def record_audit(
    db: Session,
    *,
    actor: AdminUser | str,
    action: str,
    summary: str,
    target_type: str = "",
    target_id: str | int = "",
    details: dict[str, Any] | None = None,
    request: Request | None = None,
    actor_role: str | None = None,
    commit: bool = False,
) -> AuditLog:
    """Append an immutable operational audit trail entry."""
    if isinstance(actor, AdminUser):
        username = actor.username
        role = actor_role or actor.role
    else:
        username = str(actor or "system")
        role = actor_role or "system"

    ip_addr = ""
    if request is not None:
        xff = request.headers.get("x-forwarded-for", "").strip()
        if xff:
            ip_addr = xff.split(",")[0].strip()
        elif request.client:
            ip_addr = request.client.host or ""

    entry = AuditLog(
        actor_username=username,
        actor_role=role,
        action=action,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else "",
        summary=summary,
        details_json=json.dumps(details or {}, ensure_ascii=False, default=str),
        ip_address=ip_addr,
    )
    db.add(entry)
    if commit:
        db.commit()
    return entry
