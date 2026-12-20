from __future__ import annotations

import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.auth import get_current_admin, is_super_admin
from app.config import get_settings
from app.database import get_db
from app.models import AdminUser, ClientSnapshot, GroupRule, Plan, Settlement, SyncLog, Transaction
from app.services.sync_engine import MS_PER_DAY, _aggregate_expiry_ms, match_plan, normalize_email
from app.services.xui_client import BYTES_PER_GB

router = APIRouter(prefix="/api/dashboard", tags=["dashboard"])


def _start_of_month(dt: datetime) -> datetime:
    return dt.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _prev_month_bounds(now: datetime) -> tuple[datetime, datetime]:
    cur_start = _start_of_month(now)
    prev_end = cur_start
    prev_start = (cur_start - timedelta(days=1)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    return prev_start, prev_end


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


@router.get("/summary")
def get_dashboard_summary(
    forecast_days: int = Query(default=14, ge=1, le=90),
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> dict:
    settings = get_settings()
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = _start_of_month(now)
    prev_month_start, prev_month_end = _prev_month_bounds(now)

    scoped_group = None if is_super_admin(user) else (user.allowed_group or "__NONE__")

    tx_q = db.query(Transaction).filter(
        Transaction.review_status == "confirmed", Transaction.payment_status != "free"
    )
    pending_q = db.query(Transaction).filter(Transaction.review_status == "pending_review")
    st_q = db.query(Settlement)
    snap_q = db.query(ClientSnapshot)
    rule_q = db.query(GroupRule)

    if scoped_group is not None:
        tx_q = tx_q.filter(Transaction.group_name == scoped_group)
        pending_q = pending_q.filter(Transaction.group_name == scoped_group)
        st_q = st_q.filter(Settlement.group_name == scoped_group)
        snap_q = snap_q.filter(ClientSnapshot.group_name == scoped_group)
        rule_q = rule_q.filter(GroupRule.name == scoped_group)

    confirmed_txs = tx_q.all()
    pending_count = pending_q.count()

    today_revenue = 0.0
    this_month_revenue = 0.0
    prev_month_revenue = 0.0
    total_revenue = 0.0
    total_unpaid_tx = 0.0

    # Last 6 months series (paid revenue only)
    monthly_map: dict[str, float] = {}
    monthly_count: dict[str, int] = defaultdict(int)
    cursor = month_start
    month_keys: list[str] = []
    for _ in range(6):
        key = cursor.strftime("%Y-%m")
        monthly_map[key] = 0.0
        month_keys.append(key)
        cursor = (cursor - timedelta(days=1)).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    month_keys.reverse()

    # Last 14 days series (daily paid revenue)
    daily_map: dict[str, float] = {}
    daily_count: dict[str, int] = defaultdict(int)
    daily_keys: list[str] = []
    for offset in range(13, -1, -1):
        d = (today_start - timedelta(days=offset)).strftime("%Y-%m-%d")
        daily_map[d] = 0.0
        daily_keys.append(d)

    # Last 8 weeks series (ISO week start Monday)
    week_start_today = today_start - timedelta(days=today_start.weekday())
    weekly_map: dict[str, float] = {}
    weekly_count: dict[str, int] = defaultdict(int)
    weekly_keys: list[str] = []
    for offset in range(7, -1, -1):
        w = (week_start_today - timedelta(weeks=offset)).strftime("%Y-%m-%d")
        weekly_map[w] = 0.0
        weekly_keys.append(w)

    group_paid_revenue: dict[str, float] = defaultdict(float)
    group_total_sales: dict[str, float] = defaultdict(float)
    group_tx_count: dict[str, int] = defaultdict(int)
    group_unpaid_tx: dict[str, float] = defaultdict(float)

    for tx in confirmed_txs:
        tx_dt = _ensure_utc(tx.created_at)
        amt = float(tx.amount or 0.0)
        group_total_sales[tx.group_name] += amt
        group_tx_count[tx.group_name] += 1

        if tx.payment_status == "paid":
            total_revenue += amt
            group_paid_revenue[tx.group_name] += amt
            if tx_dt >= today_start:
                today_revenue += amt
            if tx_dt >= month_start:
                this_month_revenue += amt
            elif prev_month_start <= tx_dt < prev_month_end:
                prev_month_revenue += amt

            mkey = tx_dt.strftime("%Y-%m")
            if mkey in monthly_map:
                monthly_map[mkey] += amt
                monthly_count[mkey] += 1

            dkey = tx_dt.strftime("%Y-%m-%d")
            if dkey in daily_map:
                daily_map[dkey] += amt
                daily_count[dkey] += 1

            tx_week_start = (tx_dt.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=tx_dt.weekday())).strftime("%Y-%m-%d")
            if tx_week_start in weekly_map:
                weekly_map[tx_week_start] += amt
                weekly_count[tx_week_start] += 1
        elif tx.payment_status == "unpaid":
            total_unpaid_tx += amt
            group_unpaid_tx[tx.group_name] += amt

    # Settlements by group
    settlements = st_q.all()
    group_settled: dict[str, float] = defaultdict(float)
    for st in settlements:
        group_settled[st.group_name] += float(st.amount or 0.0)

    # Group client counts & free flags (deduplicated by unique email)
    rules = {r.name: r for r in rule_q.all()}
    snapshots = snap_q.all()
    snaps_by_email: dict[str, list[ClientSnapshot]] = defaultdict(list)
    for snap in snapshots:
        snaps_by_email[normalize_email(snap.email)].append(snap)

    group_clients: dict[str, int] = defaultdict(int)
    for group_snaps in snaps_by_email.values():
        group_clients[group_snaps[0].group_name] += 1

    all_group_names = sorted(
        set(group_total_sales.keys()) | set(group_settled.keys()) | set(group_clients.keys()) | set(rules.keys())
    )
    groups_breakdown = []
    total_outstanding_balance = 0.0
    for gname in all_group_names:
        paid_rev = round(group_paid_revenue.get(gname, 0.0), 2)
        unpaid_amt = round(group_unpaid_tx.get(gname, 0.0), 2)
        total_sales = round(group_total_sales.get(gname, 0.0), 2)
        settled = round(group_settled.get(gname, 0.0), 2)
        # Outstanding reseller balance = unpaid transactions + (paid revenue not yet settled) = total_sales - settled
        balance = round(max(total_sales - settled, 0.0), 2)
        rule = rules.get(gname)
        is_free = rule.is_free if rule else False
        if not is_free:
            total_outstanding_balance += balance
        groups_breakdown.append(
            {
                "group_name": gname,
                "is_free": is_free,
                "clients_count": group_clients.get(gname, 0),
                "transactions_count": group_tx_count.get(gname, 0),
                "total_revenue": paid_rev,
                "unpaid_transactions": unpaid_amt,
                "settled_amount": settled,
                "outstanding_balance": balance,
            }
        )

    # Expiring soon clients & estimated renewal revenue (unique users)
    plans = db.query(Plan).filter(Plan.is_active.is_(True)).all()
    now_ms = int(time.time() * 1000)
    horizon_ms = now_ms + forecast_days * MS_PER_DAY
    expiring_clients = []
    estimated_renewal_revenue = 0.0

    for group_snaps in snaps_by_email.values():
        primary = sorted(group_snaps, key=lambda s: (s.inbound_id, s.id))[0]
        if not any(s.enable for s in group_snaps):
            continue
        expiry_ms = _aggregate_expiry_ms([s.expiry_time_ms for s in group_snaps])
        if expiry_ms <= 0:
            continue
        if now_ms - 3 * MS_PER_DAY <= expiry_ms <= horizon_ms:
            days_left = round((expiry_ms - now_ms) / MS_PER_DAY, 1)
            rule = rules.get(primary.group_name)
            is_free = rule.is_free if rule else False
            total_bytes = max((s.total_bytes for s in group_snaps), default=0)
            used_bytes = max((s.used_bytes for s in group_snaps), default=0)
            total_gb = round(total_bytes / BYTES_PER_GB, 2) if total_bytes > 0 else 0.0
            est_price = 0.0
            est_plan_name = "—"
            if not is_free:
                matched = match_plan(plans, rule.id if rule else None, 30.0, total_gb)
                if matched:
                    est_price = matched.price
                    est_plan_name = matched.name
                    estimated_renewal_revenue += est_price

            expiring_clients.append(
                {
                    "client_uuid": primary.client_uuid,
                    "inbound_id": primary.inbound_id,
                    "inbound_count": len({s.inbound_id for s in group_snaps}),
                    "email": primary.email,
                    "group_name": primary.group_name,
                    "expiry_time_ms": expiry_ms,
                    "days_remaining": days_left,
                    "total_gb": total_gb,
                    "used_gb": round(used_bytes / BYTES_PER_GB, 2),
                    "estimated_plan": est_plan_name,
                    "estimated_price": est_price,
                }
            )

    expiring_clients.sort(key=lambda x: x["days_remaining"])

    # Phase 1 Analytics: Expenses, Net Profit, Cost/GB, Top-Selling Plans & Retention Rate
    this_month_expenses = 0.0
    if is_super_admin(user):
        from app.models import Expense

        for exp in db.query(Expense).all():
            inc = _ensure_utc(exp.incurred_at)
            if exp.billing_cycle == "monthly":
                this_month_expenses += float(exp.amount or 0.0)
            elif inc >= month_start:
                this_month_expenses += float(exp.amount or 0.0)

    this_month_gb_sold = 0.0
    plan_stats: dict[str, dict[str, float | int]] = {}
    user_tx_counts: dict[str, int] = defaultdict(int)
    user_renew_set: set[str] = set()

    for tx in confirmed_txs:
        tx_dt = _ensure_utc(tx.created_at)
        email_key = normalize_email(tx.email)
        user_tx_counts[email_key] += 1
        if tx.event_type == "renewal":
            user_renew_set.add(email_key)
        if tx.payment_status == "paid":
            if tx_dt >= month_start:
                gb = float(tx.target_total_gb or tx.delta_gb or 0.0)
                if gb > 0:
                    this_month_gb_sold += gb
            pname = (tx.plan_name or "سایر").strip()
            if pname not in plan_stats:
                plan_stats[pname] = {"plan_name": pname, "count": 0, "revenue": 0.0}
            plan_stats[pname]["count"] += 1
            plan_stats[pname]["revenue"] = round(float(plan_stats[pname]["revenue"]) + float(tx.amount or 0.0), 2)

    top_plans = sorted(plan_stats.values(), key=lambda x: (x["revenue"], x["count"]), reverse=True)[:8]
    unique_buyers = len(user_tx_counts)
    retained_buyers = sum(1 for e, cnt in user_tx_counts.items() if cnt >= 2 or e in user_renew_set)
    retention_rate_pct = round((retained_buyers / unique_buyers) * 100.0, 1) if unique_buyers > 0 else 0.0
    net_profit_month = round(this_month_revenue - this_month_expenses, 2)
    cost_per_gb_sold = round(this_month_expenses / this_month_gb_sold, 2) if this_month_gb_sold > 0 else 0.0

    growth_pct = 0.0
    if prev_month_revenue > 0:
        growth_pct = round(((this_month_revenue - prev_month_revenue) / prev_month_revenue) * 100, 1)
    elif this_month_revenue > 0:
        growth_pct = 100.0

    last_sync = db.query(SyncLog).order_by(SyncLog.id.desc()).first()

    return {
        "currency": settings.default_currency,
        "kpis": {
            "today_revenue": round(today_revenue, 2),
            "this_month_revenue": round(this_month_revenue, 2),
            "prev_month_revenue": round(prev_month_revenue, 2),
            "month_growth_pct": growth_pct,
            "total_revenue": round(total_revenue, 2),
            "total_unpaid_transactions": round(total_unpaid_tx, 2),
            "total_outstanding_balance": round(total_outstanding_balance, 2),
            "pending_review_count": pending_count,
            "total_clients": len(snaps_by_email),
            "expiring_soon_count": len(expiring_clients),
            "estimated_renewal_revenue": round(estimated_renewal_revenue, 2),
            "this_month_expenses": round(this_month_expenses, 2),
            "net_profit_month": net_profit_month,
            "this_month_gb_sold": round(this_month_gb_sold, 2),
            "cost_per_gb_sold": cost_per_gb_sold,
            "retention_rate_pct": retention_rate_pct,
            "retained_buyers": retained_buyers,
            "unique_buyers": unique_buyers,
        },
        "daily_series": [
            {"date": d, "revenue": round(daily_map[d], 2), "count": daily_count[d]} for d in daily_keys
        ],
        "weekly_series": [
            {"week": w, "revenue": round(weekly_map[w], 2), "count": weekly_count[w]} for w in weekly_keys
        ],
        "monthly_series": [
            {"month": m, "revenue": round(monthly_map[m], 2), "count": monthly_count[m]} for m in month_keys
        ],
        "top_plans": top_plans,
        "groups_breakdown": groups_breakdown,
        "expiring_clients": expiring_clients[:50],
        "last_sync": {
            "status": last_sync.status,
            "finished_at": last_sync.finished_at,
            "clients_scanned": last_sync.clients_scanned,
            "events_detected": last_sync.events_detected,
            "error_message": last_sync.error_message,
        }
        if last_sync
        else None,
    }


@router.get("/drilldown")
def get_dashboard_drilldown(
    bucket: str = Query(pattern="^(today|this_month|prev_month|unpaid|pending)$"),
    user: AdminUser = Depends(get_current_admin),
    db: Session = Depends(get_db),
) -> dict:
    """Return exact transaction rows backing each clickable Dashboard KPI box."""
    settings = get_settings()
    now = datetime.now(timezone.utc)
    today_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    month_start = _start_of_month(now)
    prev_month_start, prev_month_end = _prev_month_bounds(now)

    q = db.query(Transaction)
    if not is_super_admin(user):
        q = q.filter(Transaction.group_name == (user.allowed_group or "__NONE__"))
    rows = q.order_by(Transaction.created_at.desc(), Transaction.id.desc()).all()
    items = []
    total_amount = 0.0

    for tx in rows:
        tx_dt = _ensure_utc(tx.created_at)
        include = False
        if bucket == "today":
            include = tx.review_status == "confirmed" and tx.payment_status == "paid" and tx_dt >= today_start
        elif bucket == "this_month":
            include = tx.review_status == "confirmed" and tx.payment_status == "paid" and tx_dt >= month_start
        elif bucket == "prev_month":
            include = (
                tx.review_status == "confirmed"
                and tx.payment_status == "paid"
                and prev_month_start <= tx_dt < prev_month_end
            )
        elif bucket == "unpaid":
            include = tx.review_status == "confirmed" and tx.payment_status == "unpaid"
        elif bucket == "pending":
            include = tx.review_status == "pending_review"

        if include:
            amt = float(tx.amount or 0.0)
            total_amount += amt
            items.append(
                {
                    "id": tx.id,
                    "email": tx.email,
                    "group_name": tx.group_name,
                    "event_type": tx.event_type,
                    "plan_id": tx.plan_id,
                    "plan_name": tx.plan_name,
                    "delta_days": tx.delta_days,
                    "target_total_gb": tx.target_total_gb,
                    "amount": amt,
                    "currency": tx.currency,
                    "payment_status": tx.payment_status,
                    "source": tx.source,
                    "note": tx.note,
                    "created_at": tx.created_at,
                }
            )

    return {
        "bucket": bucket,
        "currency": settings.default_currency,
        "count": len(items),
        "total_amount": round(total_amount, 2),
        "items": items,
    }
