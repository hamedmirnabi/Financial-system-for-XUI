from __future__ import annotations

import asyncio
import json
import logging
import re
import threading
import time
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.models import ApiGatewayMetric, NodeMetricSample, XuiNode
from app.routers.nodes_router import build_client_for_node, ensure_default_node
from app.services.jalali import JALALI_MONTH_NAMES, gregorian_to_jalali, to_tehran
from app.services.notification_service import get_notification_config, send_telegram_message_detailed

logger = logging.getLogger("xui_billing.server_monitor")

RETENTION_DAYS = 7
ALERT_COOLDOWN_SECONDS = 1800  # 30 minutes between repeated critical alerts per node+issue

RANGE_CONFIG: dict[str, tuple[int, int]] = {
    # range_key: (lookback_minutes, bucket_minutes)
    "1h": (60, 1),
    "6h": (360, 3),
    "24h": (1440, 10),
    "3d": (4320, 30),
    "7d": (10080, 60),
}

_NUMERIC_SEG_RE = re.compile(r"/\d+(?=/|$)")
_HEX_TOKEN_RE = re.compile(r"/[a-fA-F0-9]{12,}(?=/|$)")


def _normalize_path(path: str) -> str:
    p = (path or "/").split("?", 1)[0]
    p = _NUMERIC_SEG_RE.sub("/:id", p)
    p = _HEX_TOKEN_RE.sub("/:token", p)
    return p[:80]


def _classify_path(path: str) -> str:
    if path.startswith("/api/miniapp") or path.startswith("/miniapp"):
        return "miniapp"
    if path.startswith("/api/portal") or path.startswith("/portal"):
        return "portal"
    if path.startswith("/api/"):
        return "panel"
    return "other"


def _floor_minute_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    else:
        dt = dt.astimezone(timezone.utc)
    return dt.replace(second=0, microsecond=0)


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _format_tehran_label(dt_utc: datetime, range_key: str) -> str:
    tehran = to_tehran(_ensure_utc(dt_utc))
    if range_key in ("1h", "6h", "24h"):
        return tehran.strftime("%H:%M")
    _jy, jm, jd = gregorian_to_jalali(tehran.year, tehran.month, tehran.day)
    month_short = JALALI_MONTH_NAMES.get(jm, str(jm))
    return f"{jd} {month_short} {tehran.strftime('%H:%M')}"


def _percentile(sorted_vals: list[float], pct: float) -> float:
    if not sorted_vals:
        return 0.0
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    k = (len(sorted_vals) - 1) * (pct / 100.0)
    f = int(k)
    c = min(f + 1, len(sorted_vals) - 1)
    return sorted_vals[f] + (sorted_vals[c] - sorted_vals[f]) * (k - f)


class _MinuteBucket:
    __slots__ = (
        "bucket_at",
        "total",
        "s2xx",
        "s3xx",
        "s4xx",
        "s5xx",
        "panel",
        "miniapp",
        "portal",
        "other",
        "latencies",
        "paths",
    )

    def __init__(self, bucket_at: datetime) -> None:
        self.bucket_at = bucket_at
        self.total = 0
        self.s2xx = 0
        self.s3xx = 0
        self.s4xx = 0
        self.s5xx = 0
        self.panel = 0
        self.miniapp = 0
        self.portal = 0
        self.other = 0
        self.latencies: list[float] = []
        self.paths: Counter[str] = Counter()

    def to_summary(self) -> dict[str, Any]:
        lats = sorted(self.latencies)
        avg_ms = round(sum(lats) / len(lats), 1) if lats else 0.0
        max_ms = round(lats[-1], 1) if lats else 0.0
        p95_ms = round(_percentile(lats, 95.0), 1) if lats else 0.0
        return {
            "bucket_at": self.bucket_at,
            "total_requests": self.total,
            "status_2xx": self.s2xx,
            "status_3xx": self.s3xx,
            "status_4xx": self.s4xx,
            "status_5xx": self.s5xx,
            "avg_latency_ms": avg_ms,
            "max_latency_ms": max_ms,
            "p95_latency_ms": p95_ms,
            "panel_requests": self.panel,
            "miniapp_requests": self.miniapp,
            "portal_requests": self.portal,
            "other_requests": self.other,
            "top_paths": dict(self.paths.most_common(8)),
        }


class ApiGatewayTelemetryTracker:
    """Thread-safe in-memory per-minute HTTP gateway telemetry collector with periodic SQLite flush."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[datetime, _MinuteBucket] = {}

    def record(self, path: str, status_code: int, latency_ms: float) -> None:
        # Ignore static asset noise so API gateway metrics stay sharp & meaningful
        if path.startswith("/static/") or path in ("/favicon.ico",):
            return
        now_bucket = _floor_minute_utc(datetime.now(timezone.utc))
        norm = _normalize_path(path)
        cat = _classify_path(norm)
        with self._lock:
            b = self._buckets.get(now_bucket)
            if b is None:
                b = _MinuteBucket(now_bucket)
                self._buckets[now_bucket] = b
            b.total += 1
            if 200 <= status_code < 300:
                b.s2xx += 1
            elif 300 <= status_code < 400:
                b.s3xx += 1
            elif 400 <= status_code < 500:
                b.s4xx += 1
            elif status_code >= 500:
                b.s5xx += 1
            if cat == "panel":
                b.panel += 1
            elif cat == "miniapp":
                b.miniapp += 1
            elif cat == "portal":
                b.portal += 1
            else:
                b.other += 1
            if len(b.latencies) < 2000:
                b.latencies.append(max(0.0, float(latency_ms)))
            b.paths[norm] += 1

    def snapshot_live_buckets(self) -> list[dict[str, Any]]:
        with self._lock:
            return [b.to_summary() for _, b in sorted(self._buckets.items())]

    def flush_to_db(self, db: Session, *, include_current: bool = True) -> int:
        now_bucket = _floor_minute_utc(datetime.now(timezone.utc))
        to_flush: list[dict[str, Any]] = []
        with self._lock:
            keys = sorted(self._buckets.keys())
            for k in keys:
                if not include_current and k >= now_bucket:
                    continue
                b = self._buckets[k]
                to_flush.append(b.to_summary())
                if k < now_bucket:
                    del self._buckets[k]
                else:
                    # Reset current minute counters after snapshotting so we merge cleanly
                    self._buckets[k] = _MinuteBucket(k)

        if not to_flush:
            return 0

        flushed = 0
        for item in to_flush:
            if item["total_requests"] <= 0:
                continue
            row = db.query(ApiGatewayMetric).filter(ApiGatewayMetric.bucket_at == item["bucket_at"]).first()
            if row is None:
                db.add(
                    ApiGatewayMetric(
                        bucket_at=item["bucket_at"],
                        total_requests=item["total_requests"],
                        status_2xx=item["status_2xx"],
                        status_3xx=item["status_3xx"],
                        status_4xx=item["status_4xx"],
                        status_5xx=item["status_5xx"],
                        avg_latency_ms=item["avg_latency_ms"],
                        max_latency_ms=item["max_latency_ms"],
                        p95_latency_ms=item["p95_latency_ms"],
                        panel_requests=item["panel_requests"],
                        miniapp_requests=item["miniapp_requests"],
                        portal_requests=item["portal_requests"],
                        other_requests=item["other_requests"],
                        top_paths_json=json.dumps(item["top_paths"], ensure_ascii=False),
                    )
                )
            else:
                prev_tot = int(row.total_requests or 0)
                new_tot = prev_tot + int(item["total_requests"])
                row.avg_latency_ms = round(
                    ((float(row.avg_latency_ms or 0.0) * prev_tot) + (item["avg_latency_ms"] * item["total_requests"]))
                    / max(new_tot, 1),
                    1,
                )
                row.max_latency_ms = max(float(row.max_latency_ms or 0.0), item["max_latency_ms"])
                row.p95_latency_ms = max(float(row.p95_latency_ms or 0.0), item["p95_latency_ms"])
                row.total_requests = new_tot
                row.status_2xx = int(row.status_2xx or 0) + item["status_2xx"]
                row.status_3xx = int(row.status_3xx or 0) + item["status_3xx"]
                row.status_4xx = int(row.status_4xx or 0) + item["status_4xx"]
                row.status_5xx = int(row.status_5xx or 0) + item["status_5xx"]
                row.panel_requests = int(row.panel_requests or 0) + item["panel_requests"]
                row.miniapp_requests = int(row.miniapp_requests or 0) + item["miniapp_requests"]
                row.portal_requests = int(row.portal_requests or 0) + item["portal_requests"]
                row.other_requests = int(row.other_requests or 0) + item["other_requests"]
                try:
                    merged_paths = Counter(json.loads(row.top_paths_json or "{}"))
                except Exception:
                    merged_paths = Counter()
                merged_paths.update(item["top_paths"])
                row.top_paths_json = json.dumps(dict(merged_paths.most_common(10)), ensure_ascii=False)
            flushed += 1
        db.commit()
        return flushed


gateway_tracker = ApiGatewayTelemetryTracker()

# Cooldown map: (node_id, issue_code) -> last_sent_monotonic_ts
_alert_cooldowns: dict[tuple[int, str], float] = {}


def compute_node_diagnostics(
    latest: NodeMetricSample | None,
    node: XuiNode,
    recent_samples: list[NodeMetricSample] | None = None,
) -> dict[str, Any]:
    """Evaluate server health score (0-100) and generate actionable Persian diagnostic alerts."""
    issues: list[dict[str, Any]] = []
    score = 100

    if latest is None:
        return {
            "health_score": 0,
            "health_level": "unknown",
            "issues": [
                {
                    "code": "no_data",
                    "severity": "warning",
                    "title": "هنوز نمونه‌ای ثبت نشده است",
                    "detail": "روی دکمه «اسکن لحظه‌ای» کلیک کنید یا چند ثانیه صبر نمایید تا اولین متریک‌ها از 3x-ui دریافت شوند.",
                }
            ],
        }

    if not latest.is_online:
        return {
            "health_score": 0,
            "health_level": "critical",
            "issues": [
                {
                    "code": "node_offline",
                    "severity": "critical",
                    "title": f"سرور «{node.name}» در دسترس نیست (آفلاین)",
                    "detail": latest.error_message or "اتصال به API پنل 3x-ui برقرار نشد. وضعیت شبکه، فایروال یا سرویس x-ui را بررسی کنید.",
                }
            ],
        }

    # 1. Xray Core status
    xray_st = (latest.xray_state or "").lower()
    if xray_st not in ("running", "unknown", ""):
        score -= 45
        issues.append(
            {
                "code": "xray_down",
                "severity": "critical",
                "title": f"هسته Xray متوقف یا دچار خطا شده است ({xray_st})",
                "detail": latest.xray_error or "سرویس Xray در حال اجرا نیست و کاربران قادر به اتصال نخواهند بود.",
            }
        )

    # 2. CPU Utilization
    cpu_pct = float(latest.cpu_percent or 0.0)
    if cpu_pct >= 90.0:
        score -= 28
        issues.append(
            {
                "code": "cpu_critical",
                "severity": "critical",
                "title": f"مصرف بحرانی CPU ({cpu_pct:.1f}%)",
                "detail": "پردازنده به مرز اشباع رسیده است؛ احتمال افت سرعت، افزایش پینگ و قطع کانکشن‌ها وجود دارد.",
            }
        )
    elif cpu_pct >= 75.0:
        score -= 12
        issues.append(
            {
                "code": "cpu_high",
                "severity": "warning",
                "title": f"مصرف بالای CPU ({cpu_pct:.1f}%)",
                "detail": "بار پردازشی سرور زیاد است؛ توزیع کاربران جدید روی سرور کم‌بارتر پیشنهاد می‌شود.",
            }
        )

    # 3. Load Average relative to CPU cores
    cores = max(int(latest.cpu_cores or 1), 1)
    load1 = float(latest.load_1 or 0.0)
    load5 = float(latest.load_5 or 0.0)
    load15 = float(latest.load_15 or 0.0)
    load_ratio = load1 / cores
    if load_ratio >= 1.5:
        score -= 20
        issues.append(
            {
                "code": "load_critical",
                "severity": "critical",
                "title": f"اشباع صف پردازش — Load Average ({load1:.2f} روی {cores} هسته)",
                "detail": "میانگین بار سیستم بیش از ۱.۵ برابر تعداد هسته‌هاست (صف پردازش یا I/O Wait شدید).",
            }
        )
    elif load_ratio >= 1.0:
        score -= 10
        issues.append(
            {
                "code": "load_high",
                "severity": "warning",
                "title": f"Load Average بالا ({load1:.2f} / {load5:.2f} / {load15:.2f})",
                "detail": f"میانگین بار ۱ دقیقه‌ای از ظرفیت {cores} هسته سرور فراتر رفته است.",
            }
        )

    # 4. RAM & Swap Pressure
    mem_pct = float(latest.mem_percent or 0.0)
    if mem_pct >= 90.0:
        score -= 25
        issues.append(
            {
                "code": "ram_critical",
                "severity": "critical",
                "title": f"کمبود شدید حافظه رم ({mem_pct:.1f}%)",
                "detail": "خطر OOM Killer و بسته شدن ناگهانی Xray وجود دارد. ری‌استارت سرویس یا ارتقای رم توصیه می‌شود.",
            }
        )
    elif mem_pct >= 80.0:
        score -= 10
        issues.append(
            {
                "code": "ram_high",
                "severity": "warning",
                "title": f"مصرف بالای رم ({mem_pct:.1f}%)",
                "detail": "بیش از ۸۰٪ حافظه رم در حال استفاده است.",
            }
        )

    if int(latest.swap_total_bytes or 0) > 0 and float(latest.swap_percent or 0.0) >= 60.0:
        score -= 8
        issues.append(
            {
                "code": "swap_high",
                "severity": "warning",
                "title": f"استفاده زیاد از Swap ({float(latest.swap_percent or 0.0):.1f}%)",
                "detail": "سیستم به دلیل کمبود رم در حال نوشتن روی دیسک است که باعث کندی می‌شود.",
            }
        )

    # 5. Disk Space
    disk_pct = float(latest.disk_percent or 0.0)
    if disk_pct >= 90.0:
        score -= 25
        issues.append(
            {
                "code": "disk_critical",
                "severity": "critical",
                "title": f"فضای دیسک تقریباً پر است ({disk_pct:.1f}%)",
                "detail": "پر شدن دیسک باعث خرابی دیتابیس 3x-ui و توقف لاگ/Xray می‌شود. فوراً لاگ‌ها را پاکسازی کنید.",
            }
        )
    elif disk_pct >= 80.0:
        score -= 10
        issues.append(
            {
                "code": "disk_high",
                "severity": "warning",
                "title": f"مصرف بالای دیسک ({disk_pct:.1f}%)",
                "detail": "بیش از ۸۰٪ فضای دیسک اشغال شده است.",
            }
        )

    # 6. 3x-ui API Latency
    lat_ms = float(latest.api_latency_ms or 0.0)
    if lat_ms >= 1500.0:
        score -= 15
        issues.append(
            {
                "code": "latency_critical",
                "severity": "critical",
                "title": f"تأخیر بسیار بالای پاسخ API سرور ({lat_ms:.0f} ms)",
                "detail": "ارتباط شبکه بین پنل مالی و این سرور دچار اختلال، پکت‌لاس یا کندی شدید است.",
            }
        )
    elif lat_ms >= 700.0:
        score -= 7
        issues.append(
            {
                "code": "latency_high",
                "severity": "warning",
                "title": f"تأخیر بالای API سرور ({lat_ms:.0f} ms)",
                "detail": "زمان پاسخ‌گویی پنل 3x-ui بیش از حد معمول است.",
            }
        )

    # 7. Connection Surge Detection
    total_conns = int(latest.tcp_count or 0) + int(latest.udp_count or 0)
    if total_conns >= 8000:
        score -= 10
        issues.append(
            {
                "code": "conn_flood",
                "severity": "warning",
                "title": f"تعداد بسیار زیاد کانکشن همزمان (TCP: {latest.tcp_count:,} | UDP: {latest.udp_count:,})",
                "detail": "احتمال نشت کانکشن، اسکن پورت یا فشار بالای کاربران روی این نود وجود دارد.",
            }
        )
    elif recent_samples and len(recent_samples) >= 5:
        avg_prev = sum((s.tcp_count + s.udp_count) for s in recent_samples[:-1]) / max(len(recent_samples) - 1, 1)
        if avg_prev >= 100 and total_conns > avg_prev * 3.0:
            score -= 6
            issues.append(
                {
                    "code": "conn_spike",
                    "severity": "warning",
                    "title": f"جهش ناگهانی اتصالات شبکه ({total_conns:,} در برابر میانگین {int(avg_prev):,})",
                    "detail": "افزایش ناگهانی اتصالات TCP/UDP نسبت به میانگین اخیر مشاهده شد.",
                }
            )

    score = max(0, min(100, int(score)))
    if any(i["severity"] == "critical" for i in issues) or score < 55:
        level = "critical"
    elif issues or score < 80:
        level = "warning"
    else:
        level = "healthy"
        issues.append(
            {
                "code": "all_ok",
                "severity": "ok",
                "title": "تمامی سرویس‌ها و منابع سرور در وضعیت ایده‌آل هستند",
                "detail": f"هسته Xray ({latest.xray_version or 'فعال'}) پایدار است و گلوگاهی در CPU، رم، دیسک و شبکه دیده نمی‌شود.",
            }
        )

    return {
        "health_score": score,
        "health_level": level,
        "issues": issues,
    }


async def _maybe_send_server_alerts(
    db: Session,
    node: XuiNode,
    diagnostics: dict[str, Any],
) -> None:
    """Send Telegram critical server alert to admin with 30-min cooldown per (node, issue_code)."""
    criticals = [i for i in (diagnostics.get("issues") or []) if i.get("severity") == "critical"]
    if not criticals:
        return

    cfg = get_notification_config(db)
    token = (cfg.get("tg_bot_token") or "").strip()
    admin_chat = (cfg.get("tg_admin_chat_id") or "").strip()
    if not token or not admin_chat:
        return

    now_mono = time.monotonic()
    to_notify: list[dict[str, Any]] = []
    for issue in criticals:
        key = (node.id, str(issue.get("code") or "crit"))
        last_ts = _alert_cooldowns.get(key, 0.0)
        if now_mono - last_ts >= ALERT_COOLDOWN_SECONDS:
            _alert_cooldowns[key] = now_mono
            to_notify.append(issue)

    if not to_notify:
        return

    lines = [f"🚨 <b>هشدار بحرانی مانیتورینگ سرور — {node.name}</b>\n"]
    for issue in to_notify:
        lines.append(f"• <b>{issue['title']}</b>\n  {issue['detail']}")
    lines.append(f"\n🩺 امتیاز سلامت فعلی: <b>{diagnostics['health_score']}/100</b>")

    try:
        await send_telegram_message_detailed(
            token,
            admin_chat,
            "\n".join(lines),
            proxy_url=cfg.get("tg_proxy_url") or "",
        )
    except Exception as exc:
        logger.warning("Failed sending server health alert for node %s: %s", node.name, exc)


async def collect_single_node_metric(db: Session, node: XuiNode) -> NodeMetricSample:
    """Poll one 3x-ui node for full status + online count and persist a NodeMetricSample."""
    now = datetime.now(timezone.utc)
    _n, client = build_client_for_node(db, node.id)
    status = await client.get_server_status()
    is_online = bool(status.get("online", False))
    online_clients = 0
    if is_online:
        try:
            online_clients = await client.get_online_clients_count()
        except Exception:
            online_clients = 0

    sample = NodeMetricSample(
        node_id=node.id,
        recorded_at=now,
        is_online=is_online,
        cpu_percent=float(status.get("cpu_percent", 0.0)),
        cpu_cores=int(status.get("cpu_cores", 1) or 1),
        cpu_speed_mhz=float(status.get("cpu_speed_mhz", 0.0)),
        load_1=float(status.get("load_1", 0.0)),
        load_5=float(status.get("load_5", 0.0)),
        load_15=float(status.get("load_15", 0.0)),
        mem_percent=float(status.get("mem_percent", 0.0)),
        mem_used_bytes=int(status.get("mem_used_bytes", 0)),
        mem_total_bytes=int(status.get("mem_total_bytes", 0)),
        swap_percent=float(status.get("swap_percent", 0.0)),
        swap_used_bytes=int(status.get("swap_used_bytes", 0)),
        swap_total_bytes=int(status.get("swap_total_bytes", 0)),
        disk_percent=float(status.get("disk_percent", 0.0)),
        disk_used_bytes=int(status.get("disk_used_bytes", 0)),
        disk_total_bytes=int(status.get("disk_total_bytes", 0)),
        net_up_bps=int(status.get("net_up_bps", 0)),
        net_down_bps=int(status.get("net_down_bps", 0)),
        net_sent_bytes=int(status.get("net_sent_bytes", 0)),
        net_recv_bytes=int(status.get("net_recv_bytes", 0)),
        tcp_count=int(status.get("tcp_count", 0)),
        udp_count=int(status.get("udp_count", 0)),
        online_clients=int(online_clients),
        xray_state=str(status.get("xray_state") or ("running" if is_online else "offline")),
        xray_version=str(status.get("xray_version") or ""),
        xray_error=str(status.get("xray_error") or ""),
        uptime_seconds=int(status.get("uptime_seconds", 0)),
        app_threads=int(status.get("app_threads", 0)),
        app_mem_bytes=int(status.get("app_mem_bytes", 0)),
        public_ipv4=str(status.get("public_ipv4") or ""),
        public_ipv6=str(status.get("public_ipv6") or ""),
        api_latency_ms=float(status.get("api_latency_ms", 0.0)),
        error_message=str(status.get("error_message") or ""),
    )
    db.add(sample)

    # Keep XuiNode summary fields updated too
    node.last_cpu_percent = round(sample.cpu_percent, 1)
    node.last_mem_percent = round(sample.mem_percent, 1)
    node.last_status = "online" if is_online else "offline"
    node.last_checked_at = now
    db.commit()
    db.refresh(sample)

    diag = compute_node_diagnostics(sample, node)
    await _maybe_send_server_alerts(db, node, diag)
    return sample


def prune_old_metrics(db: Session, retention_days: int = RETENTION_DAYS) -> dict[str, int]:
    """Delete server & API gateway metrics older than retention_days (default 7 days)."""
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(int(retention_days), 1))
    del_nodes = (
        db.query(NodeMetricSample)
        .filter(NodeMetricSample.recorded_at < cutoff)
        .delete(synchronize_session=False)
    )
    del_gw = (
        db.query(ApiGatewayMetric)
        .filter(ApiGatewayMetric.bucket_at < cutoff)
        .delete(synchronize_session=False)
    )
    db.commit()
    return {"node_samples_deleted": int(del_nodes or 0), "gateway_buckets_deleted": int(del_gw or 0)}


async def collect_all_nodes_metrics(db: Session, *, prune: bool = True) -> list[NodeMetricSample]:
    """Collect live telemetry for every active XuiNode and flush API gateway metrics."""
    ensure_default_node(db)
    gateway_tracker.flush_to_db(db, include_current=True)
    nodes = db.query(XuiNode).filter(XuiNode.is_active.is_(True)).order_by(XuiNode.is_default.desc(), XuiNode.id.asc()).all()
    collected: list[NodeMetricSample] = []
    for node in nodes:
        try:
            s = await collect_single_node_metric(db, node)
            collected.append(s)
        except Exception as exc:
            logger.warning("Failed collecting metrics for node %s: %s", node.name, exc)
    if prune:
        prune_old_metrics(db)
    return collected


def _series_stats(vals: list[float]) -> dict[str, float]:
    if not vals:
        return {"current": 0.0, "avg": 0.0, "min": 0.0, "max": 0.0}
    return {
        "current": round(float(vals[-1]), 2),
        "avg": round(sum(vals) / len(vals), 2),
        "min": round(min(vals), 2),
        "max": round(max(vals), 2),
    }


def serialize_sample(s: NodeMetricSample | None) -> dict[str, Any] | None:
    if s is None:
        return None
    return {
        "recorded_at": _ensure_utc(s.recorded_at).isoformat(),
        "is_online": bool(s.is_online),
        "cpu_percent": round(float(s.cpu_percent), 1),
        "cpu_cores": int(s.cpu_cores or 1),
        "cpu_speed_mhz": round(float(s.cpu_speed_mhz or 0.0), 1),
        "load_1": round(float(s.load_1), 2),
        "load_5": round(float(s.load_5), 2),
        "load_15": round(float(s.load_15), 2),
        "mem_percent": round(float(s.mem_percent), 1),
        "mem_used_bytes": int(s.mem_used_bytes or 0),
        "mem_total_bytes": int(s.mem_total_bytes or 0),
        "swap_percent": round(float(s.swap_percent), 1),
        "swap_used_bytes": int(s.swap_used_bytes or 0),
        "swap_total_bytes": int(s.swap_total_bytes or 0),
        "disk_percent": round(float(s.disk_percent), 1),
        "disk_used_bytes": int(s.disk_used_bytes or 0),
        "disk_total_bytes": int(s.disk_total_bytes or 0),
        "net_up_bps": int(s.net_up_bps or 0),
        "net_down_bps": int(s.net_down_bps or 0),
        "net_sent_bytes": int(s.net_sent_bytes or 0),
        "net_recv_bytes": int(s.net_recv_bytes or 0),
        "tcp_count": int(s.tcp_count or 0),
        "udp_count": int(s.udp_count or 0),
        "online_clients": int(s.online_clients or 0),
        "xray_state": s.xray_state,
        "xray_version": s.xray_version,
        "xray_error": s.xray_error,
        "uptime_seconds": int(s.uptime_seconds or 0),
        "app_threads": int(s.app_threads or 0),
        "app_mem_bytes": int(s.app_mem_bytes or 0),
        "public_ipv4": s.public_ipv4,
        "public_ipv6": s.public_ipv6,
        "api_latency_ms": round(float(s.api_latency_ms or 0.0), 1),
        "error_message": s.error_message,
    }


def query_node_timeseries(db: Session, node: XuiNode, range_key: str = "24h") -> dict[str, Any]:
    """Return downsampled 7-day-capable telemetry series, Grafana summary stats, and smart diagnostics."""
    rk = range_key if range_key in RANGE_CONFIG else "24h"
    lookback_min, bucket_min = RANGE_CONFIG[rk]
    now = datetime.now(timezone.utc)
    since = now - timedelta(minutes=lookback_min)

    rows = (
        db.query(NodeMetricSample)
        .filter(NodeMetricSample.node_id == node.id, NodeMetricSample.recorded_at >= since)
        .order_by(NodeMetricSample.recorded_at.asc())
        .all()
    )
    latest = (
        rows[-1]
        if rows
        else db.query(NodeMetricSample)
        .filter(NodeMetricSample.node_id == node.id)
        .order_by(NodeMetricSample.recorded_at.desc())
        .first()
    )

    # Bucket samples for crisp fast charts (1m / 3m / 10m / 30m / 60m)
    bucket_sec = bucket_min * 60
    grouped: dict[int, list[NodeMetricSample]] = defaultdict(list)
    for r in rows:
        ts = int(_ensure_utc(r.recorded_at).timestamp())
        bkey = (ts // bucket_sec) * bucket_sec
        grouped[bkey].append(r)

    labels: list[str] = []
    cpu_s: list[float] = []
    load1_s: list[float] = []
    load5_s: list[float] = []
    load15_s: list[float] = []
    mem_s: list[float] = []
    swap_s: list[float] = []
    disk_s: list[float] = []
    net_up_mbps: list[float] = []
    net_down_mbps: list[float] = []
    tcp_s: list[float] = []
    udp_s: list[float] = []
    online_s: list[float] = []
    latency_s: list[float] = []

    for bkey in sorted(grouped.keys()):
        items = grouped[bkey]
        dt_b = datetime.fromtimestamp(bkey, tz=timezone.utc)
        labels.append(_format_tehran_label(dt_b, rk))
        n = len(items)
        cpu_s.append(round(sum(x.cpu_percent for x in items) / n, 1))
        load1_s.append(round(sum(x.load_1 for x in items) / n, 2))
        load5_s.append(round(sum(x.load_5 for x in items) / n, 2))
        load15_s.append(round(sum(x.load_15 for x in items) / n, 2))
        mem_s.append(round(sum(x.mem_percent for x in items) / n, 1))
        swap_s.append(round(sum(x.swap_percent for x in items) / n, 1))
        disk_s.append(round(sum(x.disk_percent for x in items) / n, 1))
        # Convert bytes/sec to MB/s (megabytes per second)
        net_up_mbps.append(round((sum(x.net_up_bps for x in items) / n) / (1024 * 1024), 2))
        net_down_mbps.append(round((sum(x.net_down_bps for x in items) / n) / (1024 * 1024), 2))
        tcp_s.append(round(sum(x.tcp_count for x in items) / n))
        udp_s.append(round(sum(x.udp_count for x in items) / n))
        online_s.append(round(sum(x.online_clients for x in items) / n))
        latency_s.append(round(sum(x.api_latency_ms for x in items) / n, 1))

    # Compute period transferred traffic delta (handles counter resets gracefully)
    sent_delta = 0
    recv_delta = 0
    online_rows = [r for r in rows if r.is_online]
    for prev, cur in zip(online_rows, online_rows[1:]):
        if cur.net_sent_bytes >= prev.net_sent_bytes:
            sent_delta += cur.net_sent_bytes - prev.net_sent_bytes
        if cur.net_recv_bytes >= prev.net_recv_bytes:
            recv_delta += cur.net_recv_bytes - prev.net_recv_bytes

    uptime_ratio = round((len(online_rows) / len(rows)) * 100.0, 2) if rows else (100.0 if (latest and latest.is_online) else 0.0)
    diagnostics = compute_node_diagnostics(latest, node, rows[-20:] if rows else [])

    return {
        "node": {
            "id": node.id,
            "name": node.name,
            "base_url": node.base_url,
            "is_default": node.is_default,
            "is_active": node.is_active,
            "last_status": node.last_status,
            "last_client_count": node.last_client_count,
        },
        "range": rk,
        "sample_count": len(rows),
        "uptime_percent": uptime_ratio,
        "latest": serialize_sample(latest),
        "diagnostics": diagnostics,
        "period_traffic": {
            "sent_bytes": sent_delta,
            "recv_bytes": recv_delta,
        },
        "series": {
            "labels": labels,
            "cpu": cpu_s,
            "load_1": load1_s,
            "load_5": load5_s,
            "load_15": load15_s,
            "mem": mem_s,
            "swap": swap_s,
            "disk": disk_s,
            "net_up_mbs": net_up_mbps,
            "net_down_mbs": net_down_mbps,
            "tcp": tcp_s,
            "udp": udp_s,
            "online_clients": online_s,
            "api_latency_ms": latency_s,
        },
        "stats": {
            "cpu": _series_stats(cpu_s),
            "load_1": _series_stats(load1_s),
            "mem": _series_stats(mem_s),
            "net_down_mbs": _series_stats(net_down_mbps),
            "net_up_mbs": _series_stats(net_up_mbps),
            "tcp": _series_stats(tcp_s),
            "udp": _series_stats(udp_s),
            "api_latency_ms": _series_stats(latency_s),
        },
    }


def query_gateway_timeseries(db: Session, range_key: str = "24h") -> dict[str, Any]:
    """Return 7-day-capable API Gateway traffic, status code breakdown, latency, and top endpoints."""
    rk = range_key if range_key in RANGE_CONFIG else "24h"
    lookback_min, bucket_min = RANGE_CONFIG[rk]
    now = datetime.now(timezone.utc)
    since = now - timedelta(minutes=lookback_min)

    db_rows = (
        db.query(ApiGatewayMetric)
        .filter(ApiGatewayMetric.bucket_at >= since)
        .order_by(ApiGatewayMetric.bucket_at.asc())
        .all()
    )

    # Merge persisted DB buckets with live in-memory current-minute counters
    merged_by_min: dict[int, dict[str, Any]] = {}
    for r in db_rows:
        ts = int(_ensure_utc(r.bucket_at).timestamp())
        try:
            tp = json.loads(r.top_paths_json or "{}")
        except Exception:
            tp = {}
        merged_by_min[ts] = {
            "total": int(r.total_requests or 0),
            "s2xx": int(r.status_2xx or 0),
            "s3xx": int(r.status_3xx or 0),
            "s4xx": int(r.status_4xx or 0),
            "s5xx": int(r.status_5xx or 0),
            "avg_ms": float(r.avg_latency_ms or 0.0),
            "p95_ms": float(r.p95_latency_ms or 0.0),
            "panel": int(r.panel_requests or 0),
            "miniapp": int(r.miniapp_requests or 0),
            "portal": int(r.portal_requests or 0),
            "other": int(r.other_requests or 0),
            "top_paths": tp if isinstance(tp, dict) else {},
        }

    for live in gateway_tracker.snapshot_live_buckets():
        if live["total_requests"] <= 0:
            continue
        ts = int(_ensure_utc(live["bucket_at"]).timestamp())
        if ts < int(since.timestamp()):
            continue
        existing = merged_by_min.get(ts)
        if existing is None:
            merged_by_min[ts] = {
                "total": live["total_requests"],
                "s2xx": live["status_2xx"],
                "s3xx": live["status_3xx"],
                "s4xx": live["status_4xx"],
                "s5xx": live["status_5xx"],
                "avg_ms": live["avg_latency_ms"],
                "p95_ms": live["p95_latency_ms"],
                "panel": live["panel_requests"],
                "miniapp": live["miniapp_requests"],
                "portal": live["portal_requests"],
                "other": live["other_requests"],
                "top_paths": live["top_paths"],
            }
        else:
            prev_t = existing["total"]
            new_t = prev_t + live["total_requests"]
            existing["avg_ms"] = round(((existing["avg_ms"] * prev_t) + (live["avg_latency_ms"] * live["total_requests"])) / max(new_t, 1), 1)
            existing["p95_ms"] = max(existing["p95_ms"], live["p95_latency_ms"])
            existing["total"] = new_t
            existing["s2xx"] += live["status_2xx"]
            existing["s3xx"] += live["status_3xx"]
            existing["s4xx"] += live["status_4xx"]
            existing["s5xx"] += live["status_5xx"]
            existing["panel"] += live["panel_requests"]
            existing["miniapp"] += live["miniapp_requests"]
            existing["portal"] += live["portal_requests"]
            existing["other"] += live["other_requests"]
            c = Counter(existing["top_paths"])
            c.update(live["top_paths"])
            existing["top_paths"] = dict(c.most_common(10))

    # Downsample to target bucket size
    bucket_sec = bucket_min * 60
    grouped: dict[int, list[dict[str, Any]]] = defaultdict(list)
    total_paths: Counter[str] = Counter()
    totals = {"total": 0, "s2xx": 0, "s3xx": 0, "s4xx": 0, "s5xx": 0, "panel": 0, "miniapp": 0, "portal": 0, "other": 0}
    lat_weighted = 0.0
    max_p95 = 0.0

    for ts, entry in sorted(merged_by_min.items()):
        bkey = (ts // bucket_sec) * bucket_sec
        grouped[bkey].append(entry)
        for k in totals:
            totals[k] += entry[k]
        lat_weighted += entry["avg_ms"] * entry["total"]
        max_p95 = max(max_p95, entry["p95_ms"])
        total_paths.update(entry["top_paths"])

    labels: list[str] = []
    req_s: list[int] = []
    ok_s: list[int] = []
    err4_s: list[int] = []
    err5_s: list[int] = []
    lat_s: list[float] = []

    for bkey in sorted(grouped.keys()):
        items = grouped[bkey]
        dt_b = datetime.fromtimestamp(bkey, tz=timezone.utc)
        labels.append(_format_tehran_label(dt_b, rk))
        b_tot = sum(x["total"] for x in items)
        req_s.append(b_tot)
        ok_s.append(sum(x["s2xx"] + x["s3xx"] for x in items))
        err4_s.append(sum(x["s4xx"] for x in items))
        err5_s.append(sum(x["s5xx"] for x in items))
        b_lat = sum(x["avg_ms"] * x["total"] for x in items) / max(b_tot, 1)
        lat_s.append(round(b_lat, 1))

    avg_latency = round(lat_weighted / max(totals["total"], 1), 1)
    error_rate = round(((totals["s5xx"] + totals["s4xx"]) / max(totals["total"], 1)) * 100.0, 2) if totals["total"] > 0 else 0.0
    err5_rate = round((totals["s5xx"] / max(totals["total"], 1)) * 100.0, 2) if totals["total"] > 0 else 0.0

    return {
        "range": rk,
        "summary": {
            "total_requests": totals["total"],
            "status_2xx": totals["s2xx"],
            "status_3xx": totals["s3xx"],
            "status_4xx": totals["s4xx"],
            "status_5xx": totals["s5xx"],
            "avg_latency_ms": avg_latency,
            "p95_latency_ms": round(max_p95, 1),
            "error_rate_percent": error_rate,
            "err5xx_rate_percent": err5_rate,
            "breakdown": {
                "panel": totals["panel"],
                "miniapp": totals["miniapp"],
                "portal": totals["portal"],
                "other": totals["other"],
            },
        },
        "top_paths": [{"path": p, "count": c} for p, c in total_paths.most_common(8)],
        "series": {
            "labels": labels,
            "requests": req_s,
            "ok": ok_s,
            "err4xx": err4_s,
            "err5xx": err5_s,
            "avg_latency_ms": lat_s,
        },
        "stats": {
            "requests": _series_stats([float(x) for x in req_s]),
            "avg_latency_ms": _series_stats(lat_s),
        },
    }
