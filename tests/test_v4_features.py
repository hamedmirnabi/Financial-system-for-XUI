from __future__ import annotations

import os
from datetime import datetime, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient


@pytest.fixture()
def v4_client(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "test_v4.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("XUI_MOCK_MODE", "true")
    monkeypatch.setenv("SYNC_ENABLED", "false")
    monkeypatch.setenv("ADMIN_USERNAME", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", "testpass123")
    monkeypatch.setenv("JWT_SECRET", "test-secret-v4-key-1234567890")

    from app.config import get_settings

    get_settings.cache_clear()

    import app.database as db_mod
    from app.database import Base, create_db_engine, ensure_sqlite_migrations
    from sqlalchemy.orm import sessionmaker

    new_engine = create_db_engine(f"sqlite:///{db_file}")
    db_mod.engine = new_engine
    db_mod.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=new_engine, future=True)

    import app.main as main_mod
    import app.services.xui_client as xui_mod

    main_mod.engine = new_engine
    main_mod.SessionLocal = db_mod.SessionLocal
    xui_mod._mock_singleton = None

    Base.metadata.create_all(bind=new_engine)
    ensure_sqlite_migrations(new_engine)

    app = main_mod.create_app()
    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"username": "admin", "password": "testpass123"})
        assert login.status_code == 200
        token = login.json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        # Run initial baseline sync so mock clients exist
        sync_res = client.post("/api/sync/run", headers=headers)
        assert sync_res.status_code == 200
        yield client, headers, db_mod.SessionLocal


def test_phase1_expenses_net_profit_and_analytics(v4_client):
    client, headers, _Session = v4_client

    # Create an expense
    r = client.post(
        "/api/finance/expenses",
        headers=headers,
        json={"title": "Hetzner DE-1", "category": "server", "amount": 500000, "billing_cycle": "monthly"},
    )
    assert r.status_code == 200
    exp_id = r.json()["id"]

    # Profit summary reflects the expense
    ps = client.get("/api/finance/profit-summary?days=30", headers=headers)
    assert ps.status_code == 200
    assert ps.json()["expenses"] == 500000.0

    # Dashboard summary includes net profit, expenses, retention_rate_pct, and top_plans
    dash = client.get("/api/dashboard/summary", headers=headers)
    assert dash.status_code == 200
    body = dash.json()
    assert body["kpis"]["this_month_expenses"] == 500000.0
    assert "net_profit_month" in body["kpis"]
    assert "retention_rate_pct" in body["kpis"]
    assert "top_plans" in body

    # Delete expense
    d = client.delete(f"/api/finance/expenses/{exp_id}", headers=headers)
    assert d.status_code == 200


def test_phase1_discounts_referrals_and_reseller_wallet(v4_client):
    client, headers, _Session = v4_client

    # Create a 20% discount code
    dc = client.post(
        "/api/finance/discounts",
        headers=headers,
        json={"code": "SAVE20", "discount_type": "percent", "value": 20, "max_uses": 5},
    )
    assert dc.status_code == 200

    # Validate discount code
    val = client.get("/api/finance/discounts/validate?code=SAVE20&price=100000", headers=headers)
    assert val.status_code == 200
    assert val.json()["discount_amount"] == 20000.0
    assert val.json()["final_price"] == 80000.0

    # Create a reseller with wallet_enabled=True and 0 balance
    res_user = client.post(
        "/api/users",
        headers=headers,
        json={
            "username": "reseller_w",
            "password": "password123",
            "role": "reseller",
            "allowed_group": "General",
            "wallet_enabled": True,
            "wallet_balance": 0,
            "credit_limit": 0,
        },
    )
    assert res_user.status_code == 200
    res_id = res_user.json()["id"]

    # Login as reseller
    r_login = client.post("/api/auth/login", json={"username": "reseller_w", "password": "password123"})
    assert r_login.status_code == 200
    r_headers = {"Authorization": f"Bearer {r_login.json()['access_token']}"}

    # Creating a paid client with 0 balance should return 402
    fail_create = client.post(
        "/api/clients",
        headers=r_headers,
        json={
            "email": "wallet_fail_user",
            "inbound_ids": [1],
            "custom_days": 30,
            "custom_traffic_gb": 30,
            "custom_price": 100000,
            "payment_status": "paid",
            "discount_code": "SAVE20",
        },
    )
    assert fail_create.status_code == 402

    # Topup reseller wallet with 200,000
    topup = client.post(
        f"/api/finance/wallets/{res_id}/topup",
        headers=headers,
        json={"amount": 200000, "tx_type": "topup", "note": "Initial topup"},
    )
    assert topup.status_code == 200
    assert topup.json()["balance_after"] == 200000.0

    # Now create client with SAVE20 (100k - 20% = 80k) and referral to an existing mock user
    clients_list = client.get("/api/clients", headers=headers).json()
    existing_email = clients_list[0]["email"]

    ok_create = client.post(
        "/api/clients",
        headers=r_headers,
        json={
            "email": "wallet_ok_user",
            "inbound_ids": [1],
            "custom_days": 30,
            "custom_traffic_gb": 30,
            "custom_price": 100000,
            "payment_status": "unpaid",
            "discount_code": "SAVE20",
            "referrer_email": existing_email,
            "referral_reward_days": 3,
            "referral_reward_gb": 2.0,
        },
    )
    assert ok_create.status_code == 200
    tx_data = ok_create.json()["transaction"]
    assert tx_data["amount"] == 80000.0
    assert tx_data["discount_code"] == "SAVE20"
    assert tx_data["discount_amount"] == 20000.0
    assert tx_data["payment_status"] == "paid"  # Auto-paid from wallet

    # Verify wallet balance deducted to 120,000 and ledger recorded
    ledger = client.get(f"/api/finance/wallets/{res_id}/ledger", headers=headers)
    assert ledger.status_code == 200
    assert ledger.json()[0]["balance_after"] == 120000.0

    # Verify referral record exists and was applied
    refs = client.get("/api/finance/referrals", headers=headers)
    assert refs.status_code == 200
    assert any(r["referee_email"] == "wallet_ok_user" and r["applied"] for r in refs.json())


def test_phase2_audit_logs_abuse_monitor_and_backup(v4_client):
    client, headers, SessionLocal = v4_client

    # Insert a heavy daily usage record directly to test abuse monitor flagging
    from app.models import ClientUsageDaily
    from app.services.xui_client import BYTES_PER_GB

    today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    db = SessionLocal()
    try:
        db.add(
            ClientUsageDaily(
                email="heavy_user_test",
                date_str=today_str,
                used_bytes_delta=int(25 * BYTES_PER_GB),
                distinct_ips_count=5,
                ips_json='["1.1.1.1","2.2.2.2","3.3.3.3","4.4.4.4","5.5.5.5"]',
            )
        )
        db.commit()
    finally:
        db.close()

    abuse = client.get("/api/monitoring/abuse", headers=headers)
    assert abuse.status_code == 200
    assert abuse.json()["flagged_count"] >= 1
    assert any(u["email"] == "heavy_user_test" and u["flagged"] for u in abuse.json()["flagged"])

    # Run manual backup
    bkp = client.post("/api/backups/run?send_telegram=false", headers=headers)
    assert bkp.status_code == 200
    fname = bkp.json()["filename"]
    assert fname.endswith(".db.gz")
    assert bkp.json()["size_bytes"] > 0

    # Download backup
    dl = client.get(f"/api/backups/download/{fname}", headers=headers)
    assert dl.status_code == 200
    assert len(dl.content) > 0

    # Verify audit log recorded backup_run
    logs = client.get("/api/audit-logs?action=backup_run", headers=headers)
    assert logs.status_code == 200
    assert len(logs.json()) >= 1


def test_phase3_client_portal_and_revoke(v4_client):
    client, headers, _Session = v4_client

    clients_list = client.get("/api/clients", headers=headers).json()
    target_email = clients_list[0]["email"]

    # Share endpoint returns portal_token and portal_url
    share = client.get(f"/api/clients/{target_email}/share", headers=headers)
    assert share.status_code == 200
    token = share.json()["portal_token"]
    assert token
    assert f"/portal/{token}" in share.json()["portal_url"]

    # Public HTML portal loads without auth
    html_res = client.get(f"/portal/{token}")
    assert html_res.status_code == 200
    assert "WarpDrive" in html_res.text

    # Public API status loads without auth
    status_res = client.get(f"/api/portal/{token}")
    assert status_res.status_code == 200
    assert status_res.json()["email"] == target_email

    # Self-service Revoke UUID succeeds once, then rate-limits immediate retry
    rev1 = client.post(f"/api/portal/{token}/revoke")
    assert rev1.status_code == 200
    assert rev1.json()["ok"] is True

    rev2 = client.post(f"/api/portal/{token}/revoke")
    assert rev2.status_code == 429

    # Automation settings save/load
    put_auto = client.put(
        "/api/settings/automation",
        headers=headers,
        json={"tg_alerts_enabled": True, "abuse_daily_gb_threshold": 20, "auto_backup_interval_hours": 12},
    )
    assert put_auto.status_code == 200
    get_auto = client.get("/api/settings/automation", headers=headers)
    assert get_auto.status_code == 200
    assert get_auto.json()["tg_alerts_enabled"] is True
    assert get_auto.json()["abuse_daily_gb_threshold"] == 20.0


def test_phase4_multinode_management(v4_client):
    client, headers, _Session = v4_client

    # Default node exists automatically
    nodes = client.get("/api/nodes", headers=headers)
    assert nodes.status_code == 200
    assert len(nodes.json()) >= 1
    assert any(n["is_default"] for n in nodes.json())

    # Add a second node
    n2 = client.post(
        "/api/nodes",
        headers=headers,
        json={"name": "Germany-2", "base_url": "mock://3x-ui-2", "is_active": True},
    )
    assert n2.status_code == 200
    n2_id = n2.json()["id"]

    # Health check updates status/load
    chk = client.post(f"/api/nodes/{n2_id}/check", headers=headers)
    assert chk.status_code == 200
    assert chk.json()["last_status"] == "online"

    # Recommended least-loaded node endpoint works
    rec = client.get("/api/nodes/recommended", headers=headers)
    assert rec.status_code == 200
    assert rec.json()["id"] in {n["id"] for n in client.get("/api/nodes", headers=headers).json()}
