from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import ClientSnapshot, GroupRule, Plan, SyncLog, Transaction
from app.services.group_matcher import GroupMatchResult, match_email_to_group
from app.services.xui_client import BYTES_PER_GB, BaseXUIClient, RemoteClient

MS_PER_DAY = 86_400_000
MIN_EXPIRY_INCREASE_MS = 12 * 3600 * 1000  # 12 hours threshold to ignore minor edits
MIN_TRAFFIC_RESET_BYTES = 100 * 1024 * 1024  # 100 MB
MIN_TOPUP_BYTES = 512 * 1024 * 1024  # 0.5 GB


def _compute_duration_days_for_new_client(expiry_time_ms: int, now_ms: int) -> float:
    if expiry_time_ms == 0:
        return 0.0
    if expiry_time_ms < 0:
        # 3x-ui negative expiry means "start countdown on first connect"
        return round(abs(expiry_time_ms) / MS_PER_DAY, 2)
    diff = expiry_time_ms - now_ms
    return round(max(diff, 0) / MS_PER_DAY, 2)


def _compute_renewal_delta_days(old_expiry_ms: int, new_expiry_ms: int, now_ms: int) -> float:
    if new_expiry_ms == old_expiry_ms:
        return 0.0
    if new_expiry_ms < 0:
        # Reset to a new relative "after first use" duration
        if old_expiry_ms < 0 and abs(new_expiry_ms) > abs(old_expiry_ms):
            return round((abs(new_expiry_ms) - abs(old_expiry_ms)) / MS_PER_DAY, 2)
        if old_expiry_ms >= 0:
            return round(abs(new_expiry_ms) / MS_PER_DAY, 2)
        return 0.0
    if new_expiry_ms > 0:
        base_ms = max(old_expiry_ms, now_ms) if old_expiry_ms > 0 else now_ms
        if new_expiry_ms - base_ms >= MIN_EXPIRY_INCREASE_MS:
            return round((new_expiry_ms - base_ms) / MS_PER_DAY, 2)
    return 0.0


def match_plan(
    plans: list[Plan],
    group_id: int | None,
    delta_days: float,
    target_total_gb: float,
) -> Plan | None:
    """Match detected (delta_days, target_total_gb) against active plans.

    Group-specific plans take precedence over global plans (`group_id is None`).
    """
    active_plans = [p for p in plans if p.is_active]
    group_plans = [p for p in active_plans if group_id is not None and p.group_id == group_id]
    global_plans = [p for p in active_plans if p.group_id is None]

    for candidate_pool in (group_plans, global_plans):
        best_plan: Plan | None = None
        best_score: float = float("inf")

        for plan in candidate_pool:
            days_ok = abs(delta_days - plan.duration_days) <= plan.tolerance_days
            # traffic_gb == 0 means unlimited
            if plan.traffic_gb == 0:
                gb_ok = target_total_gb == 0
                gb_diff = 0.0 if gb_ok else 9999.0
            else:
                gb_diff = abs(target_total_gb - plan.traffic_gb)
                gb_ok = target_total_gb > 0 and gb_diff <= plan.tolerance_gb

            if days_ok and gb_ok:
                score = abs(delta_days - plan.duration_days) + gb_diff
                if score < best_score:
                    best_score = score
                    best_plan = plan

        if best_plan is not None:
            return best_plan

    return None


def _upsert_snapshot(
    db: Session,
    existing: ClientSnapshot | None,
    remote: RemoteClient,
    group_match: GroupMatchResult,
    now_dt: datetime,
) -> ClientSnapshot:
    raw_json = json.dumps(remote.raw_client or {}, ensure_ascii=False)
    if existing is None:
        snap = ClientSnapshot(
            client_uuid=remote.client_uuid,
            inbound_id=remote.inbound_id,
            inbound_remark=remote.inbound_remark,
            email=remote.email,
            group_name=group_match.group_name,
            expiry_time_ms=remote.expiry_time_ms,
            total_bytes=remote.total_bytes,
            used_bytes=remote.used_bytes,
            up_bytes=remote.up_bytes,
            down_bytes=remote.down_bytes,
            enable=remote.enable,
            comment=remote.comment,
            raw_client_json=raw_json,
            first_seen_at=now_dt,
            last_synced_at=now_dt,
        )
        db.add(snap)
        return snap

    existing.inbound_remark = remote.inbound_remark
    existing.email = remote.email
    existing.group_name = group_match.group_name
    existing.expiry_time_ms = remote.expiry_time_ms
    existing.total_bytes = remote.total_bytes
    existing.used_bytes = remote.used_bytes
    existing.up_bytes = remote.up_bytes
    existing.down_bytes = remote.down_bytes
    existing.enable = remote.enable
    existing.comment = remote.comment
    existing.raw_client_json = raw_json
    existing.last_synced_at = now_dt
    return existing


async def run_sync_cycle(db: Session, xui_client: BaseXUIClient) -> SyncLog:
    """Execute one full Auto-Sync cycle against 3x-ui."""
    settings = get_settings()
    started_at = datetime.now(timezone.utc)
    log = SyncLog(started_at=started_at, status="running")
    db.add(log)
    db.flush()

    try:
        remote_clients = await xui_client.list_clients()
        now_dt = datetime.now(timezone.utc)
        now_ms = int(time.time() * 1000)

        rules = db.query(GroupRule).all()
        plans = db.query(Plan).all()
        snapshots = db.query(ClientSnapshot).all()
        is_baseline = len(snapshots) == 0

        snap_map: dict[tuple[int, str], ClientSnapshot] = {
            (s.inbound_id, s.client_uuid): s for s in snapshots
        }

        events_detected = 0
        pending_created = 0

        for remote in remote_clients:
            key = (remote.inbound_id, remote.client_uuid)
            old_snap = snap_map.get(key)
            group_match = match_email_to_group(remote.email, rules)

            if is_baseline:
                _upsert_snapshot(db, old_snap, remote, group_match, now_dt)
                continue

            event_type: str | None = None
            delta_days = 0.0
            delta_gb = 0.0
            target_total_gb = round(remote.total_bytes / BYTES_PER_GB, 2) if remote.total_bytes > 0 else 0.0

            if old_snap is None:
                event_type = "new_client"
                delta_days = _compute_duration_days_for_new_client(remote.expiry_time_ms, now_ms)
                delta_gb = target_total_gb
            else:
                # 1. Check expiry increase
                exp_delta = _compute_renewal_delta_days(old_snap.expiry_time_ms, remote.expiry_time_ms, now_ms)
                # 2. Check traffic reset
                traffic_reset = (
                    old_snap.used_bytes >= MIN_TRAFFIC_RESET_BYTES
                    and remote.used_bytes < old_snap.used_bytes * 0.25
                )
                # 3. Check totalGB topup
                bytes_added = remote.total_bytes - old_snap.total_bytes
                quota_increased = bytes_added >= MIN_TOPUP_BYTES

                if exp_delta > 0:
                    event_type = "renewal"
                    delta_days = exp_delta
                    delta_gb = round(max(bytes_added, 0) / BYTES_PER_GB, 2)
                elif traffic_reset:
                    event_type = "traffic_reset"
                    delta_days = 0.0
                    delta_gb = target_total_gb
                elif quota_increased:
                    event_type = "topup"
                    delta_days = 0.0
                    delta_gb = round(bytes_added / BYTES_PER_GB, 2)

            if event_type is not None:
                events_detected += 1
                if group_match.is_free:
                    # Free group: log as 0-amount confirmed free transaction for audit, excluded from revenue
                    tx = Transaction(
                        client_uuid=remote.client_uuid,
                        inbound_id=remote.inbound_id,
                        email=remote.email,
                        group_name=group_match.group_name,
                        plan_id=None,
                        plan_name="رایگان (گروه معاف)",
                        source="auto_sync",
                        event_type=event_type,
                        delta_days=delta_days,
                        delta_gb=delta_gb,
                        target_total_gb=target_total_gb,
                        amount=0.0,
                        currency=settings.default_currency,
                        payment_status="free",
                        review_status="confirmed",
                        note="گروه معاف از درآمد (Free)",
                        created_at=now_dt,
                        approved_at=now_dt,
                    )
                    db.add(tx)
                else:
                    matched = match_plan(plans, group_match.group_id, delta_days, target_total_gb)
                    if matched is not None:
                        tx = Transaction(
                            client_uuid=remote.client_uuid,
                            inbound_id=remote.inbound_id,
                            email=remote.email,
                            group_name=group_match.group_name,
                            plan_id=matched.id,
                            plan_name=matched.name,
                            source="auto_sync",
                            event_type=event_type,
                            delta_days=delta_days,
                            delta_gb=delta_gb,
                            target_total_gb=target_total_gb,
                            amount=matched.price,
                            currency=matched.currency,
                            payment_status="unpaid",
                            review_status="confirmed",
                            note="تطبیق خودکار با پلن ثابت",
                            created_at=now_dt,
                            approved_at=now_dt,
                        )
                        db.add(tx)
                    else:
                        pending_created += 1
                        tx = Transaction(
                            client_uuid=remote.client_uuid,
                            inbound_id=remote.inbound_id,
                            email=remote.email,
                            group_name=group_match.group_name,
                            plan_id=None,
                            plan_name="نامشخص (نیاز به بررسی)",
                            source="auto_sync",
                            event_type=event_type,
                            delta_days=delta_days,
                            delta_gb=delta_gb,
                            target_total_gb=target_total_gb,
                            amount=0.0,
                            currency=settings.default_currency,
                            payment_status="unpaid",
                            review_status="pending_review",
                            note=f"تغییر خودکار بدون تطبیق دقیق پلن (+{delta_days} روز / حجم هدف {target_total_gb} GB)",
                            created_at=now_dt,
                        )
                        db.add(tx)

            _upsert_snapshot(db, old_snap, remote, group_match, now_dt)

        log.finished_at = datetime.now(timezone.utc)
        log.status = "baseline" if is_baseline else "success"
        log.clients_scanned = len(remote_clients)
        log.events_detected = events_detected
        log.pending_created = pending_created
        db.commit()
        return log

    except Exception as exc:
        db.rollback()
        err_log = SyncLog(
            started_at=started_at,
            finished_at=datetime.now(timezone.utc),
            status="error",
            clients_scanned=0,
            events_detected=0,
            pending_created=0,
            error_message=str(exc)[:1000],
        )
        db.add(err_log)
        db.commit()
        return err_log


def reclassify_snapshots(db: Session) -> int:
    """Re-apply current GroupRules to all stored ClientSnapshots."""
    rules = db.query(GroupRule).all()
    snapshots = db.query(ClientSnapshot).all()
    updated = 0
    for snap in snapshots:
        res = match_email_to_group(snap.email, rules)
        if snap.group_name != res.group_name:
            snap.group_name = res.group_name
            updated += 1
    db.commit()
    return updated
