from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import Base, create_db_engine
from app.main import create_app
from app.models import ApiGatewayMetric, NodeMetricSample, XuiNode
from app.services.server_monitor_service import (
    ApiGatewayTelemetryTracker,
    compute_node_diagnostics,
    prune_old_metrics,
    query_gateway_timeseries,
    query_node_timeseries,
)
from app.services.xui_client import BYTES_PER_GB, XUIClient


def _make_db():
    eng = create_db_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=eng)
    Session = sessionmaker(bind=eng, future=True)
    return Session()


def test_parse_xui_server_status_full_telemetry():
    raw_obj = {
        "cpu": 43.25,
        "cpuCores": 4,
        "cpuSpeedMhz": 3100.5,
        "mem": {"current": 4 * BYTES_PER_GB, "total": 8 * BYTES_PER_GB},
        "swap": {"current": 512 * 1024 * 1024, "total": 2 * BYTES_PER_GB},
        "disk": {"current": 30 * BYTES_PER_GB, "total": 100 * BYTES_PER_GB},
        "loads": [1.45, 1.12, 0.94],
        "netIO": {"up": 5_242_880, "down": 12_582_912},
        "netTraffic": {"sent": 900 * BYTES_PER_GB, "recv": 1500 * BYTES_PER_GB},
        "tcpCount": 612,
        "udpCount": 218,
        "xray": {"state": "running", "version": "25.3.6", "errorMsg": ""},
        "uptime": 864000,
        "publicIP": {"ipv4": "1.2.3.4", "ipv6": "2001:db8::1"},
        "appStats": {"threads": 24, "mem": 64 * 1024 * 1024, "uptime": 864000},
    }
    parsed = XUIClient.parse_server_status_obj(raw_obj, latency_ms=42.7)
    assert parsed["online"] is True
    assert parsed["cpu_percent"] == 43.2
    assert parsed["cpu_cores"] == 4
    assert parsed["load_1"] == 1.45
    assert parsed["load_5"] == 1.12
    assert parsed["load_15"] == 0.94
    assert parsed["mem_percent"] == 50.0
    assert parsed["swap_percent"] == 25.0
    assert parsed["disk_percent"] == 30.0
    assert parsed["net_up_bps"] == 5_242_880
    assert parsed["net_down_bps"] == 12_582_912
    assert parsed["tcp_count"] == 612
    assert parsed["udp_count"] == 218
    assert parsed["xray_state"] == "running"
    assert parsed["xray_version"] == "25.3.6"
    assert parsed["public_ipv4"] == "1.2.3.4"
    assert parsed["api_latency_ms"] == 42.7


def test_diagnostics_detects_critical_issues_and_healthy_state():
    node = XuiNode(id=1, name="US-01", base_url="https://us.example.com")

    healthy = NodeMetricSample(
        node_id=1,
        is_online=True,
        cpu_percent=28.0,
        cpu_cores=4,
        load_1=0.9,
        mem_percent=42.0,
        disk_percent=35.0,
        tcp_count=300,
        udp_count=90,
        xray_state="running",
        xray_version="25.3.6",
        api_latency_ms=45.0,
    )
    res_ok = compute_node_diagnostics(healthy, node)
    assert res_ok["health_level"] == "healthy"
    assert res_ok["health_score"] == 100

    broken = NodeMetricSample(
        node_id=1,
        is_online=True,
        cpu_percent=94.5,
        cpu_cores=2,
        load_1=3.8,
        mem_percent=92.0,
        disk_percent=93.0,
        tcp_count=400,
        udp_count=100,
        xray_state="error",
        xray_error="failed to start inbound 443",
        api_latency_ms=1800.0,
    )
    res_bad = compute_node_diagnostics(broken, node)
    assert res_bad["health_level"] == "critical"
    assert res_bad["health_score"] < 40
    codes = {i["code"] for i in res_bad["issues"]}
    assert {"xray_down", "cpu_critical", "load_critical", "ram_critical", "disk_critical", "latency_critical"} <= codes


def test_7day_downsampling_and_retention_pruning():
    db = _make_db()
    node = XuiNode(id=1, name="DE-01", base_url="https://de.example.com", is_active=True, is_default=True)
    db.add(node)
    db.commit()

    now = datetime.now(timezone.utc)
    # Add 1 stale sample (9 days old) + 12 samples spread across last 6 days
    db.add(NodeMetricSample(node_id=1, recorded_at=now - timedelta(days=9), is_online=True, cpu_percent=99.0))
    for i in range(12):
        ts = now - timedelta(hours=(11 - i) * 12)
        db.add(
            NodeMetricSample(
                node_id=1,
                recorded_at=ts,
                is_online=True,
                cpu_percent=20.0 + i * 2.0,
                cpu_cores=4,
                load_1=0.5 + i * 0.1,
                mem_percent=40.0 + i,
                net_up_bps=(5 + i) * 1024 * 1024,
                net_down_bps=(10 + i) * 1024 * 1024,
                net_sent_bytes=(100 + i * 10) * BYTES_PER_GB,
                net_recv_bytes=(200 + i * 20) * BYTES_PER_GB,
                tcp_count=200 + i * 15,
                udp_count=80 + i * 5,
                xray_state="running",
            )
        )
    db.commit()

    pruned = prune_old_metrics(db, retention_days=7)
    assert pruned["node_samples_deleted"] == 1

    res_7d = query_node_timeseries(db, node, range_key="7d")
    assert res_7d["sample_count"] == 12
    assert len(res_7d["series"]["labels"]) == 12
    assert res_7d["period_traffic"]["sent_bytes"] == 110 * BYTES_PER_GB
    assert res_7d["period_traffic"]["recv_bytes"] == 220 * BYTES_PER_GB
    assert res_7d["stats"]["cpu"]["max"] == 42.0


def test_gateway_tracker_and_server_monitor_api_endpoints(tmp_path, monkeypatch):
    db_path = tmp_path / "srv_mon.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("XUI_MOCK_MODE", "true")
    monkeypatch.setenv("SYNC_ENABLED", "false")
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "testpass123")
    monkeypatch.setenv("JWT_SECRET", "test-secret-srv-mon-1234567890")
    from app.config import get_settings

    get_settings.cache_clear()

    # Unit-test tracker flush
    db = _make_db()
    tracker = ApiGatewayTelemetryTracker()
    tracker.record("/api/dashboard/summary", 200, 15.0)
    tracker.record("/api/miniapp/bootstrap", 200, 25.0)
    tracker.record("/api/clients/123", 404, 12.0)
    tracker.record("/api/portal/abcdef1234567890", 500, 120.0)
    tracker.record("/static/app.js", 200, 2.0)  # ignored
    flushed = tracker.flush_to_db(db)
    assert flushed == 1
    gw_row = db.query(ApiGatewayMetric).first()
    assert gw_row is not None
    assert gw_row.total_requests == 4
    assert gw_row.status_2xx == 2
    assert gw_row.status_4xx == 1
    assert gw_row.status_5xx == 1
    assert gw_row.miniapp_requests == 1
    assert gw_row.portal_requests == 1

    # End-to-end API test via TestClient with isolated SQLite DB
    import app.database as db_mod
    import app.main as main_mod
    import app.services.xui_client as xui_mod

    new_engine = create_db_engine(f"sqlite:///{db_path}")
    db_mod.engine = new_engine
    db_mod.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=new_engine, future=True)
    main_mod.engine = new_engine
    main_mod.SessionLocal = db_mod.SessionLocal
    xui_mod._mock_singleton = None
    Base.metadata.create_all(bind=new_engine)

    app = main_mod.create_app()
    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"username": "admin", "password": "testpass123"})
        assert login.status_code == 200
        hdrs = {"Authorization": f"Bearer {login.json()['access_token']}"}

        # Collect live sample
        col = client.post("/api/server-monitor/collect-now", headers=hdrs)
        assert col.status_code == 200
        assert col.json()["collected"] >= 1

        ov = client.get("/api/server-monitor/overview?range=7d", headers=hdrs)
        assert ov.status_code == 200
        ov_data = ov.json()
        assert ov_data["fleet_summary"]["total_nodes"] >= 1
        assert ov_data["fleet_summary"]["online_nodes"] >= 1
        node_id = ov_data["nodes"][0]["id"]

        nm = client.get(f"/api/server-monitor/nodes/{node_id}/metrics?range=24h", headers=hdrs)
        assert nm.status_code == 200
        nm_data = nm.json()
        assert nm_data["latest"]["is_online"] is True
        assert nm_data["latest"]["tcp_count"] > 0
        assert nm_data["latest"]["udp_count"] > 0
        assert nm_data["diagnostics"]["health_score"] > 0

        gw = client.get("/api/server-monitor/gateway?range=1h", headers=hdrs)
        assert gw.status_code == 200
        assert gw.json()["summary"]["total_requests"] >= 3
