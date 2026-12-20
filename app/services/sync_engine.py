from __future__ import annotations

import asyncio
import json
import time
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from weakref import WeakKeyDictionary
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import ClientSnapshot, ClientUsageDaily, GroupRule, Plan, SyncLog, Transaction
from app.services.group_matcher import GroupMatchResult, match_email_to_group
from app.services.xui_client import BYTES_PER_GB, BaseXUIClient, RemoteClient

MS_PER_DAY = 86_400_000
MIN_EXPIRY_INCREASE_MS = 12 * 3600 * 1000  # 12 hours threshold to ignore minor edits
MIN_TRAFFIC_RESET_BYTES = 100 * 1024 * 1024  # 100 MB
MIN_TOPUP_BYTES = 512 * 1024 * 1024  # 0.5 GB
RECENT_BILLING_GUARD_SECONDS = 90

_loop_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = WeakKeyDictionary()


def get_sync_lock() -> asyncio.Lock:
    """Return an asyncio.Lock bound to the currently running event loop.

    Serializes Auto-Sync cycles with panel-initiated renew/create/change-plan
    operations so background sync never races with an in-flight 3x-ui write.
    """
    loop = asyncio.get_running_loop()
    lock = _loop_locks.get(loop)
    if lock is None:
        lock = asyncio.Lock()
        _loop_locks[loop] = lock
    return lock


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def _aggregate_expiry_ms(values: list[int]) -> int:
    if not values:
        return 0
    if any(v == 0 for v in values):
        # If all are 0 -> unlimited; otherwise prefer max positive expiry
        positives = [v for v in values if v > 0]
        if positives:
            return max(positives)
        negatives = [v for v in values if v < 0]
        if negatives:
            return min(negatives)  # largest magnitude negative duration
        return 0
    positives = [v for v in values if v > 0]
    if positives:
        return max(positives)
    return min(values)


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
        if old_expiry_ms < 0 and abs(new_expiry_ms) > abs(old_expiry_ms):
            return round((abs(new_expiry_ms) - abs(old_expiry_ms)) / MS_PER_DAY, 2)
        if old_expiry_ms > 0:
            return round(abs(new_expiry_ms) / MS_PER_DAY, 2)
        return 0.0
    if new_expiry_ms > 0:
        if old_expiry_ms < 0:
            # 3x-ui converts negative "start after first connect" (-D) into (now + D)
            # automatically when the user connects for the first time. That is NOT a renewal
            # unless the new expiry significantly exceeds (now + D).
            expected_activation_ms = now_ms + abs(old_expiry_ms)
            if new_expiry_ms - expected_activation_ms >= MIN_EXPIRY_INCREASE_MS:
                return round((new_expiry_ms - expected_activation_ms) / MS_PER_DAY, 2)
            return 0.0
        if old_expiry_ms == 0:
            # Changing from unlimited (0) to a finite expiry is a restriction, not a renewal.
            return 0.0
        base_ms = max(old_expiry_ms, now_ms)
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


def _resolve_client_group(
    db: Session,
    email: str,
    native_group: str,
    rules: list[GroupRule],
) -> GroupMatchResult:
    """Resolve group with priority:
    1. Native 3x-ui group field (from /panel/api/clients/list or client JSON).
       Auto-registers a GroupRule if this group does not exist yet.
    2. Configured email prefix/suffix/regex GroupRules.
    """
    clean_native = (native_group or "").strip()
    if clean_native:
        existing_rule = next(
            (r for r in rules if r.name.strip().lower() == clean_native.lower()),
            None,
        )
        if existing_rule is not None:
            return GroupMatchResult(
                group_id=existing_rule.id,
                group_name=existing_rule.name,
                is_free=existing_rule.is_free,
            )
        # Auto-register newly discovered native 3x-ui group so it appears in filters & plan overrides
        is_free = clean_native.lower() in ("free", "test", "رایگان")
        new_rule = GroupRule(
            name=clean_native,
            match_type="prefix",
            pattern=clean_native,
            priority=50,
            is_free=is_free,
            notes="همگام‌سازی خودکار از گروه بومی 3x-ui",
        )
        db.add(new_rule)
        db.flush()
        rules.append(new_rule)
        return GroupMatchResult(
            group_id=new_rule.id,
            group_name=new_rule.name,
            is_free=new_rule.is_free,
        )

    return match_email_to_group(email, rules)


def _upsert_snapshot(
    db: Session,
    existing: ClientSnapshot | None,
    remote: RemoteClient,
    group_match: GroupMatchResult,
    now_dt: datetime,
) -> ClientSnapshot:
    raw_json = json.dumps(remote.raw_client or {}, ensure_ascii=False)
    clean_native = (remote.native_group or "").strip()
    if existing is None:
        snap = ClientSnapshot(
            client_uuid=remote.client_uuid,
            inbound_id=remote.inbound_id,
            inbound_remark=remote.inbound_remark,
            email=remote.email,
            group_name=group_match.group_name,
            native_group=clean_native,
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
    existing.native_group = clean_native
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


def _has_auto_reset(remote_group: list[RemoteClient]) -> bool:
    for r in remote_group:
        try:
            if int((r.raw_client or {}).get("reset", 0) or 0) > 0:
                return True
        except (TypeError, ValueError):
            pass
    return False


async def run_sync_cycle(db: Session, xui_client: BaseXUIClient) -> SyncLog:
    """Execute one full Auto-Sync cycle against 3x-ui.

    Multi-inbound clients sharing the same `email` are aggregated into a single
    logical user for billing & change detection so renewals across N inbounds
    create exactly ONE transaction, while every `(inbound_id, client_uuid)`
    snapshot is still persisted for 1-click renewal across all inbounds.
    """
    async with get_sync_lock():
        return await _run_sync_cycle_locked(db, xui_client)


async def _run_sync_cycle_locked(db: Session, xui_client: BaseXUIClient) -> SyncLog:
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

        # Build set of emails that had a billing_panel transaction within the last 90 seconds
        recent_cutoff = now_dt - timedelta(seconds=RECENT_BILLING_GUARD_SECONDS)
        recent_panel_emails: set[str] = {
            normalize_email(row[0])
            for row in db.query(Transaction.email)
            .filter(
                Transaction.source == "billing_panel",
                Transaction.created_at >= recent_cutoff,
            )
            .all()
        }

        snap_map: dict[tuple[int, str], ClientSnapshot] = {
            (s.inbound_id, s.client_uuid): s for s in snapshots
        }
        old_by_email: dict[str, list[ClientSnapshot]] = defaultdict(list)
        for s in snapshots:
            old_by_email[normalize_email(s.email)].append(s)

        remote_by_email: dict[str, list[RemoteClient]] = defaultdict(list)
        for r in remote_clients:
            remote_by_email[normalize_email(r.email)].append(r)

        events_detected = 0
        pending_created = 0

        for norm_email, remote_group in remote_by_email.items():
            primary = remote_group[0]
            native_grp = next((r.native_group for r in remote_group if r.native_group), "")
            group_match = _resolve_client_group(db, primary.email, native_grp, rules)

            if not is_baseline and norm_email not in recent_panel_emails:
                old_group = old_by_email.get(norm_email)
                new_expiry_ms = _aggregate_expiry_ms([r.expiry_time_ms for r in remote_group])
                new_total_bytes = max((r.total_bytes for r in remote_group), default=0)
                new_used_bytes = max((r.used_bytes for r in remote_group), default=0)
                target_total_gb = round(new_total_bytes / BYTES_PER_GB, 2) if new_total_bytes > 0 else 0.0

                event_type: str | None = None
                delta_days = 0.0
                delta_gb = 0.0

                if not old_group:
                    event_type = "new_client"
                    delta_days = _compute_duration_days_for_new_client(new_expiry_ms, now_ms)
                    delta_gb = target_total_gb
                else:
                    old_expiry_ms = _aggregate_expiry_ms([s.expiry_time_ms for s in old_group])
                    old_total_bytes = max((s.total_bytes for s in old_group), default=0)
                    old_used_bytes = max((s.used_bytes for s in old_group), default=0)

                    exp_delta = _compute_renewal_delta_days(old_expiry_ms, new_expiry_ms, now_ms)

                    # Only flag a standalone traffic_reset when:
                    # - client does NOT have automatic periodic reset enabled in 3x-ui
                    # - inbound count did not shrink (removing an inbound drops max used_bytes)
                    # - client had a finite quota and had used >= 50% (and >= 100 MB)
                    # - traffic dropped to near-zero (<= 5% or <= 10 MB)
                    inbounds_shrank = len(remote_group) < len(old_group)
                    traffic_reset = (
                        not _has_auto_reset(remote_group)
                        and not inbounds_shrank
                        and old_total_bytes > 0
                        and old_used_bytes >= max(MIN_TRAFFIC_RESET_BYTES, int(old_total_bytes * 0.5))
                        and new_used_bytes <= max(10 * 1024 * 1024, int(old_used_bytes * 0.05))
                    )
                    bytes_added = new_total_bytes - old_total_bytes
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
                        db.add(
                            Transaction(
                                client_uuid=primary.client_uuid,
                                inbound_id=primary.inbound_id,
                                email=primary.email,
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
                        )
                    else:
                        matched = match_plan(plans, group_match.group_id, delta_days, target_total_gb)
                        if matched is not None:
                            db.add(
                                Transaction(
                                    client_uuid=primary.client_uuid,
                                    inbound_id=primary.inbound_id,
                                    email=primary.email,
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
                            )
                        else:
                            pending_created += 1
                            db.add(
                                Transaction(
                                    client_uuid=primary.client_uuid,
                                    inbound_id=primary.inbound_id,
                                    email=primary.email,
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
                            )

            # Record daily usage delta for Abuse / Heavy-Usage monitoring
            if not is_baseline and old_group:
                prev_used = max(s.used_bytes for s in old_group)
                curr_used = max(r.used_bytes for r in remote_group)
                delta_bytes = max(curr_used - prev_used, 0)
                if delta_bytes > 0:
                    today_str = now_dt.strftime("%Y-%m-%d")
                    usage_row = (
                        db.query(ClientUsageDaily)
                        .filter(
                            ClientUsageDaily.email == primary_remote.email,
                            ClientUsageDaily.date_str == today_str,
                        )
                        .first()
                    )
                    ips: list[str] = []
                    try:
                        ips = await xui_client.get_client_ips(primary_remote.email)
                    except Exception:
                        ips = []
                    if usage_row is None:
                        usage_row = ClientUsageDaily(
                            email=primary_remote.email,
                            date_str=today_str,
                            used_bytes_delta=delta_bytes,
                            distinct_ips_count=len(set(ips)),
                            ips_json=json.dumps(sorted(set(ips)), ensure_ascii=False),
                            updated_at=now_dt,
                        )
                        db.add(usage_row)
                    else:
                        usage_row.used_bytes_delta = int(usage_row.used_bytes_delta or 0) + delta_bytes
                        try:
                            existing_ips = set(json.loads(usage_row.ips_json or "[]"))
                        except Exception:
                            existing_ips = set()
                        merged_ips = sorted(existing_ips | set(ips))
                        usage_row.distinct_ips_count = len(merged_ips)
                        usage_row.ips_json = json.dumps(merged_ips, ensure_ascii=False)
                        usage_row.updated_at = now_dt

            # Persist/update every inbound snapshot for this user
            for remote in remote_group:
                key = (remote.inbound_id, remote.client_uuid)
                _upsert_snapshot(db, snap_map.get(key), remote, group_match, now_dt)

        # Prune stale snapshots for clients/inbounds deleted from 3x-ui
        # (Historical Transaction rows are preserved for financial integrity)
        seen_keys = {(r.inbound_id, r.client_uuid) for r in remote_clients}
        for old_key, old_snap in snap_map.items():
            if old_key not in seen_keys:
                db.delete(old_snap)

        # Enforce 7-day unpaid auto-disable policy
        await _enforce_overdue_unpaid_disables_locked(db, xui_client, now_dt)

        log.finished_at = datetime.now(timezone.utc)
        log.status = "baseline" if is_baseline else "success"
        log.clients_scanned = len(remote_by_email)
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


async def _enforce_overdue_unpaid_disables_locked(
    db: Session,
    xui_client: BaseXUIClient,
    now_dt: datetime,
) -> int:
    """Disable any 3x-ui clients whose unpaid transaction passed `auto_disable_at`."""
    candidates = (
        db.query(Transaction)
        .filter(
            Transaction.auto_disable_if_unpaid.is_(True),
            Transaction.payment_status == "unpaid",
            Transaction.review_status == "confirmed",
            Transaction.auto_disabled_at.is_(None),
            Transaction.auto_disable_at.is_not(None),
        )
        .all()
    )
    if not candidates:
        return 0

    disabled_count = 0
    all_snaps = db.query(ClientSnapshot).all()
    snaps_by_email: dict[str, list[ClientSnapshot]] = defaultdict(list)
    for s in all_snaps:
        snaps_by_email[normalize_email(s.email)].append(s)

    for tx in candidates:
        due_dt = tx.auto_disable_at
        if due_dt is None:
            continue
        if due_dt.tzinfo is None:
            due_dt = due_dt.replace(tzinfo=timezone.utc)
        if due_dt > now_dt:
            continue

        norm = normalize_email(tx.email)
        user_snaps = snaps_by_email.get(norm, [])
        targets: list[tuple[int, str, dict]] = []
        for snap in user_snaps:
            try:
                raw_client = json.loads(snap.raw_client_json or "{}")
            except ValueError:
                raw_client = {}
            targets.append((snap.inbound_id, snap.client_uuid, raw_client))

        try:
            await xui_client.set_client_enable(
                email=tx.email,
                targets=targets,
                enable=False,
            )
        except Exception:
            # Keep auto_disabled_at as None so next sync cycle retries cleanly
            continue

        for snap in user_snaps:
            snap.enable = False
            snap.last_synced_at = now_dt
        tx.auto_disabled_at = now_dt
        suffix = "[غیرفعال خودکار پس از ۷ روز عدم پرداخت]"
        if suffix not in (tx.note or ""):
            tx.note = f"{tx.note} {suffix}".strip()
        disabled_count += 1

    return disabled_count


async def enforce_overdue_unpaid_disables(db: Session, xui_client: BaseXUIClient) -> int:
    async with get_sync_lock():
        count = await _enforce_overdue_unpaid_disables_locked(db, xui_client, datetime.now(timezone.utc))
        if count:
            db.commit()
        return count


def reclassify_snapshots(db: Session) -> int:
    """Re-apply native 3x-ui groups and current GroupRules to all stored ClientSnapshots."""
    rules = db.query(GroupRule).all()
    snapshots = db.query(ClientSnapshot).all()
    updated = 0
    for snap in snapshots:
        res = _resolve_client_group(db, snap.email, snap.native_group, rules)
        if snap.group_name != res.group_name:
            snap.group_name = res.group_name
            updated += 1
    db.commit()
    return updated
