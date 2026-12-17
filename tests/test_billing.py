from __future__ import annotations

import io
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook

# Configure isolated test environment BEFORE importing app modules
TEST_DB = Path("/tmp/test_xui_billing.db")
if TEST_DB.exists():
    TEST_DB.unlink()

os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB}"
os.environ["XUI_MOCK_MODE"] = "true"
os.environ["SYNC_ENABLED"] = "false"
os.environ["ADMIN_USERNAME"] = "admin"
os.environ["ADMIN_PASSWORD"] = "testpass123"
os.environ["JWT_SECRET"] = "unit-test-secret-key-32-chars-minimum"

from app.database import Base, SessionLocal, engine
from app.main import create_app
from app.models import GroupRule, Plan, Transaction
from app.seed import seed_initial_data
from app.services.group_matcher import match_email_to_group
from app.services.sync_engine import MS_PER_DAY, run_sync_cycle
from app.services.xui_client import BYTES_PER_GB, RemoteClient, get_xui_client


@pytest.fixture(autouse=True)
def reset_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    db = SessionLocal()
    try:
        seed_initial_data(db)
    finally:
        db.close()
    yield


@pytest.fixture
def client():
    app = create_app()
    with TestClient(app) as tc:
        yield tc


def get_auth_headers(client: TestClient) -> dict[str, str]:
    resp = client.post("/api/auth/login", json={"username": "admin", "password": "testpass123"})
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


def test_group_matcher_prefix_suffix_regex():
    rules = [
        GroupRule(id=1, name="Free", match_type="prefix", pattern="Free", priority=5, is_free=True),
        GroupRule(id=2, name="Storyo", match_type="prefix", pattern="Storyo", priority=10, is_free=False),
        GroupRule(id=3, name="AI", match_type="prefix", pattern="AI", priority=20, is_free=False),
        GroupRule(id=4, name="VIP", match_type="suffix", pattern="vip", priority=30, is_free=False),
        GroupRule(id=5, name="Corp", match_type="regex", pattern=r"^corp\d+", priority=40, is_free=False),
    ]

    assert match_email_to_group("Storyo_ali", rules).group_name == "Storyo"
    assert match_email_to_group("storyo-02", rules).group_name == "Storyo"
    assert match_email_to_group("Free_test1", rules).is_free is True
    assert match_email_to_group("AI_user1", rules).group_name == "AI"
    # Should NOT falsely match "Aiden" as "AI"
    assert match_email_to_group("Aiden", rules).group_name == "Ungrouped"
    assert match_email_to_group("reza_vip", rules).group_name == "VIP"
    assert match_email_to_group("corp42_main", rules).group_name == "Corp"


def test_auth_protection_and_password_change(client: TestClient):
    # Unauthenticated request must fail
    assert client.get("/api/dashboard/summary").status_code == 401

    headers = get_auth_headers(client)
    me = client.get("/api/auth/me", headers=headers)
    assert me.status_code == 200
    assert me.json()["username"] == "admin"

    # Change password
    ch = client.post(
        "/api/auth/change-password",
        headers=headers,
        json={"current_password": "testpass123", "new_password": "newstrongpass99"},
    )
    assert ch.status_code == 200

    # Old password fails, new password succeeds
    assert client.post("/api/auth/login", json={"username": "admin", "password": "testpass123"}).status_code == 401
    assert client.post("/api/auth/login", json={"username": "admin", "password": "newstrongpass99"}).status_code == 200


@pytest.mark.asyncio
async def test_autosync_baseline_matching_pending_and_free():
    db = SessionLocal()
    try:
        mock_xui = get_xui_client()
        # 1. Initial baseline sync -> scans all clients, creates 0 transactions
        log1 = await run_sync_cycle(db, mock_xui)
        assert log1.status == "baseline"
        assert log1.clients_scanned >= 5
        assert db.query(Transaction).count() == 0

        # Add a group-specific plan override for Storyo (30 days / 50GB = 150,000 instead of 180,000)
        storyo_group = db.query(GroupRule).filter(GroupRule.name == "Storyo").first()
        db.add(
            Plan(
                name="Storyo — ۱ ماهه ۵۰ گیگ",
                duration_days=30,
                traffic_gb=50,
                price=150000,
                currency="تومان",
                group_id=storyo_group.id,
            )
        )
        db.commit()

        # 2. Simulate manual changes directly in 3x-ui:
        #   a) Storyo_ali renewed +30 days (50GB) -> should match Storyo override (150,000)
        #   b) Lucifer_reza given +2 gift days -> should go to pending_review
        #   c) Free_test1 renewed +30 days -> Free group -> 0 amount, payment_status=free
        for c in mock_xui._clients:
            if c.email == "Storyo_ali":
                c.expiry_time_ms += 30 * MS_PER_DAY
                c.used_bytes = 0
            elif c.email == "Lucifer_reza":
                c.expiry_time_ms += 2 * MS_PER_DAY
            elif c.email == "Free_test1":
                c.expiry_time_ms += 30 * MS_PER_DAY

        log2 = await run_sync_cycle(db, mock_xui)
        assert log2.status == "success"
        assert log2.events_detected == 3
        assert log2.pending_created == 1

        tx_storyo = db.query(Transaction).filter(Transaction.email == "Storyo_ali").first()
        assert tx_storyo is not None
        assert tx_storyo.review_status == "confirmed"
        assert tx_storyo.amount == 150000

        tx_lucifer = db.query(Transaction).filter(Transaction.email == "Lucifer_reza").first()
        assert tx_lucifer is not None
        assert tx_lucifer.review_status == "pending_review"
        assert tx_lucifer.amount == 0

        tx_free = db.query(Transaction).filter(Transaction.email == "Free_test1").first()
        assert tx_free is not None
        assert tx_free.payment_status == "free"
        assert tx_free.amount == 0
    finally:
        db.close()


def test_billing_first_renew_antiduplicate_settlements_and_export(client: TestClient):
    headers = get_auth_headers(client)

    # Run baseline sync via API
    sync_resp = client.post("/api/sync/run", headers=headers)
    assert sync_resp.status_code == 200
    assert sync_resp.json()["status"] == "baseline"

    # List clients
    clients = client.get("/api/clients", headers=headers).json()
    assert len(clients) >= 5
    target = next(c for c in clients if c["email"] == "Storyo_sara")

    # Find 1-month 100GB plan (290,000)
    plans = client.get("/api/plans", headers=headers).json()
    plan_100 = next(p for p in plans if p["traffic_gb"] == 100 and p["duration_days"] == 30)

    # 1-click Billing-First renewal
    renew_resp = client.post(
        f"/api/clients/{target['client_uuid']}/renew?inbound_id={target['inbound_id']}",
        headers=headers,
        json={
            "plan_id": plan_100["id"],
            "reset_traffic": True,
            "extend_from_existing": True,
            "payment_status": "paid",
            "note": "تمدید تستی",
        },
    )
    assert renew_resp.status_code == 200, renew_resp.text
    tx = renew_resp.json()
    assert tx["source"] == "billing_panel"
    assert tx["amount"] == 290000
    assert tx["review_status"] == "confirmed"

    # Anti-duplicate guard: running Auto-Sync immediately after must detect 0 events!
    sync_after = client.post("/api/sync/run", headers=headers).json()
    assert sync_after["events_detected"] == 0

    # Record partial settlement for Storyo (100,000) -> remaining balance should be 190,000
    st_resp = client.post(
        "/api/transactions/settlements",
        headers=headers,
        json={"group_name": "Storyo", "amount": 100000, "currency": "تومان", "note": "واریز اول"},
    )
    assert st_resp.status_code == 200

    dash = client.get("/api/dashboard/summary", headers=headers).json()
    assert dash["kpis"]["today_revenue"] == 290000
    storyo_row = next(g for g in dash["groups_breakdown"] if g["group_name"] == "Storyo")
    assert storyo_row["total_revenue"] == 290000
    assert storyo_row["settled_amount"] == 100000
    assert storyo_row["outstanding_balance"] == 190000

    # Export Excel (.xlsx) & verify workbook contents
    xlsx_resp = client.get("/api/transactions/export?format=xlsx", headers=headers)
    assert xlsx_resp.status_code == 200
    wb = load_workbook(io.BytesIO(xlsx_resp.content))
    ws = wb.active
    assert ws.title == "Transactions"
    assert ws.max_row >= 3

    # Export CSV (.csv) with UTF-8 BOM
    csv_resp = client.get("/api/transactions/export?format=csv", headers=headers)
    assert csv_resp.status_code == 200
    assert csv_resp.content.startswith(b"\xef\xbb\xbf")
    assert "Storyo_sara" in csv_resp.content.decode("utf-8")
