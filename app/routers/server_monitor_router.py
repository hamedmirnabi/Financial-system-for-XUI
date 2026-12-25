from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy.orm import Session

from app.auth import require_super_admin
from app.database import get_db
from app.models import AdminUser, NodeMetricSample, XuiNode
from app.routers.nodes_router import ensure_default_node
from app.services.server_monitor_service import (
    RANGE_CONFIG,
    collect_all_nodes_metrics,
    collect_single_node_metric,
    compute_node_diagnostics,
    query_gateway_timeseries,
    query_node_timeseries,
    serialize_sample,
)

router = APIRouter(prefix="/api/server-monitor", tags=["server-monitor"])


@router.get("/overview")
async def server_monitor_overview(
    range_key: str = Query(default="24h", alias="range"),
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    ensure_default_node(db)
    rk = range_key if range_key in RANGE_CONFIG else "24h"
    nodes = db.query(XuiNode).order_by(XuiNode.is_default.desc(), XuiNode.id.asc()).all()

    # If brand-new installation has zero metric samples yet, perform one fast initial collection
    has_any = db.query(NodeMetricSample.id).first() is not None
    if not has_any and nodes:
        await collect_all_nodes_metrics(db, prune=False)

    fleet: list[dict[str, Any]] = []
    online_count = 0
    critical_nodes = 0
    warning_nodes = 0

    for node in nodes:
        latest = (
            db.query(NodeMetricSample)
            .filter(NodeMetricSample.node_id == node.id)
            .order_by(NodeMetricSample.recorded_at.desc())
            .first()
        )
        diag = compute_node_diagnostics(latest, node)
        if latest and latest.is_online:
            online_count += 1
        if diag["health_level"] == "critical":
            critical_nodes += 1
        elif diag["health_level"] == "warning":
            warning_nodes += 1

        fleet.append(
            {
                "id": node.id,
                "name": node.name,
                "base_url": node.base_url,
                "is_default": node.is_default,
                "is_active": node.is_active,
                "last_client_count": int(node.last_client_count or 0),
                "latest": serialize_sample(latest),
                "health_score": diag["health_score"],
                "health_level": diag["health_level"],
                "issues_count": len([i for i in diag["issues"] if i["severity"] in ("critical", "warning")]),
                "top_issue": next(
                    (i["title"] for i in diag["issues"] if i["severity"] in ("critical", "warning")),
                    "سالم و پایدار",
                ),
            }
        )

    gw = query_gateway_timeseries(db, rk)
    return {
        "range": rk,
        "fleet_summary": {
            "total_nodes": len(nodes),
            "online_nodes": online_count,
            "offline_nodes": max(len(nodes) - online_count, 0),
            "critical_nodes": critical_nodes,
            "warning_nodes": warning_nodes,
        },
        "nodes": fleet,
        "gateway_summary": gw["summary"],
    }


@router.get("/nodes/{node_id}/metrics")
def get_node_metrics(
    node_id: int,
    range_key: str = Query(default="24h", alias="range"),
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    node = db.query(XuiNode).filter(XuiNode.id == node_id).first()
    if not node:
        raise HTTPException(status_code=404, detail="سرور مورد نظر یافت نشد.")
    return query_node_timeseries(db, node, range_key)


@router.get("/gateway")
def get_gateway_metrics(
    range_key: str = Query(default="24h", alias="range"),
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    return query_gateway_timeseries(db, range_key)


@router.post("/collect-now")
async def trigger_metrics_collection(
    node_id: int | None = Query(default=None),
    _admin: AdminUser = Depends(require_super_admin),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    if node_id is not None and node_id > 0:
        node = db.query(XuiNode).filter(XuiNode.id == node_id).first()
        if not node:
            raise HTTPException(status_code=404, detail="سرور یافت نشد.")
        sample = await collect_single_node_metric(db, node)
        return {"ok": True, "collected": 1, "latest": serialize_sample(sample)}

    samples = await collect_all_nodes_metrics(db, prune=True)
    return {"ok": True, "collected": len(samples)}
