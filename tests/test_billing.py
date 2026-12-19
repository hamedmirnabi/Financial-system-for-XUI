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


@pytest.mark.asyncio
async def test_multi_inbound_deduplication_and_single_billing(client: TestClient):
    """A user present across 3 inbounds (like hamedmirnabi on DEAI/DESocial/usNewYork)
    must appear ONCE in /api/clients and dashboard, renew ALL inbounds atomically with
    1 transaction, and generate only 1 event on manual Auto-Sync renewal."""
    headers = get_auth_headers(client)
    mock_xui = get_xui_client()
    now_ms = int(time.time() * 1000)

    # Inject a multi-inbound user across 3 different inbounds
    multi_rows = [
        RemoteClient(
            client_uuid=f"multi-uuid-{idx}",
            inbound_id=10 + idx,
            inbound_remark=remark,
            email="Storyo_multiuser",
            expiry_time_ms=now_ms + 4 * MS_PER_DAY,
            total_bytes=50 * BYTES_PER_GB,
            used_bytes=20 * BYTES_PER_GB,
            up_bytes=5 * BYTES_PER_GB,
            down_bytes=15 * BYTES_PER_GB,
            enable=True,
            raw_client={"id": f"multi-uuid-{idx}", "email": "Storyo_multiuser", "enable": True},
        )
        for idx, remark in enumerate(["DEAI", "DESocial", "usNewYork"])
    ]
    mock_xui._clients.extend(multi_rows)
    try:
        # Baseline sync
        sync1 = client.post("/api/sync/run", headers=headers).json()
        assert sync1["status"] == "baseline"

        # Should appear ONCE in /api/clients with inbound_count == 3
        clients = client.get("/api/clients?search=Storyo_multiuser", headers=headers).json()
        assert len(clients) == 1
        assert clients[0]["inbound_count"] == 3
        assert set(clients[0]["inbounds"]) == {"DEAI", "DESocial", "usNewYork"}
        assert clients[0]["used_gb"] == 20.0

        # Manual renewal in 3x-ui across all 3 inbounds -> Auto-Sync must record ONLY 1 transaction!
        for c in mock_xui._clients:
            if c.email == "Storyo_multiuser":
                c.expiry_time_ms += 30 * MS_PER_DAY

        sync2 = client.post("/api/sync/run", headers=headers).json()
        assert sync2["events_detected"] == 1

        txs = client.get("/api/transactions?search=Storyo_multiuser", headers=headers).json()
        assert len(txs) == 1
        assert txs[0]["amount"] == 180000

        # 1-click renewal from Billing Panel -> updates ALL 3 inbounds & records 1 transaction, 0 duplicates on next sync
        plans = client.get("/api/plans", headers=headers).json()
        plan_50 = next(p for p in plans if p["traffic_gb"] == 50 and p["duration_days"] == 30)
        renew = client.post(
            f"/api/clients/{clients[0]['client_uuid']}/renew",
            headers=headers,
            json={"plan_id": plan_50["id"], "reset_traffic": True, "payment_status": "paid"},
        )
        assert renew.status_code == 200
        assert "(3 اینباند)" in renew.json()["note"]

        # Verify all 3 mock inbounds were updated and next sync detects 0 events
        expiries = {c.expiry_time_ms for c in mock_xui._clients if c.email == "Storyo_multiuser"}
        assert len(expiries) == 1
        sync3 = client.post("/api/sync/run", headers=headers).json()
        assert sync3["events_detected"] == 0

        # Remove 1 of the 3 inbounds -> inbound_count should drop from 3 to 2
        mock_xui._clients = [
            c for c in mock_xui._clients
            if not (c.email == "Storyo_multiuser" and c.inbound_remark == "usNewYork")
        ]
        client.post("/api/sync/run", headers=headers)
        after_inbound_del = client.get("/api/clients?search=Storyo_multiuser", headers=headers).json()
        assert len(after_inbound_del) == 1
        assert after_inbound_del[0]["inbound_count"] == 2

        # Delete the user completely from 3x-ui -> must disappear from /api/clients, but keep transactions
        mock_xui._clients = [c for c in mock_xui._clients if c.email != "Storyo_multiuser"]
        client.post("/api/sync/run", headers=headers)
        after_user_del = client.get("/api/clients?search=Storyo_multiuser", headers=headers).json()
        assert len(after_user_del) == 0

        txs_preserved = client.get("/api/transactions?search=Storyo_multiuser", headers=headers).json()
        assert len(txs_preserved) == 2
    finally:
        mock_xui._clients = [c for c in mock_xui._clients if c.email != "Storyo_multiuser"]


def test_native_3xui_group_realtime_paid_revenue_drilldown_edit_plan_and_filters(client: TestClient):
    headers = get_auth_headers(client)
    mock_xui = get_xui_client()
    now_ms = int(time.time() * 1000)

    # 1. Native 3x-ui group: user without email prefix (like hamedmirnabi) must NOT become Ungrouped
    native_client = RemoteClient(
        client_uuid="native-uuid-999",
        inbound_id=99,
        inbound_remark="DEAI",
        email="hamedmirnabi",
        expiry_time_ms=now_ms + 10 * MS_PER_DAY,
        total_bytes=50 * BYTES_PER_GB,
        used_bytes=10 * BYTES_PER_GB,
        up_bytes=2 * BYTES_PER_GB,
        down_bytes=8 * BYTES_PER_GB,
        enable=True,
        native_group="VIPReseller",
        raw_client={"id": "native-uuid-999", "email": "hamedmirnabi", "enable": True},
    )
    mock_xui._clients.append(native_client)
    try:
        client.post("/api/sync/run", headers=headers)
        found = client.get("/api/clients?search=hamedmirnabi", headers=headers).json()
        assert len(found) == 1
        assert found[0]["group_name"] == "VIPReseller"

        # 2. Edit a plan (PUT /api/plans/{id})
        plans = client.get("/api/plans", headers=headers).json()
        plan_50 = next(p for p in plans if p["traffic_gb"] == 50 and p["duration_days"] == 30)
        edited = client.put(
            f"/api/plans/{plan_50['id']}",
            headers=headers,
            json={"name": "۱ ماهه ۵۰ گیگ ویژه", "price": 210000},
        )
        assert edited.status_code == 200
        assert edited.json()["name"] == "۱ ماهه ۵۰ گیگ ویژه"
        assert edited.json()["price"] == 210000

        # 3. Real-time revenue toggle (paid <-> unpaid)
        # Renew as UNPAID -> must NOT enter today_revenue yet
        renew_res = client.post(
            f"/api/clients/{native_client.client_uuid}/renew",
            headers=headers,
            json={"plan_id": plan_50["id"], "payment_status": "unpaid", "reset_traffic": True},
        )
        assert renew_res.status_code == 200
        tx_id = renew_res.json()["id"]

        dash1 = client.get("/api/dashboard/summary", headers=headers).json()
        assert dash1["kpis"]["today_revenue"] == 0
        assert dash1["kpis"]["total_unpaid_transactions"] == 210000

        # Drill-down unpaid must list hamedmirnabi
        dd_unpaid = client.get("/api/dashboard/drilldown?bucket=unpaid", headers=headers).json()
        assert dd_unpaid["count"] == 1
        assert dd_unpaid["items"][0]["email"] == "hamedmirnabi"
        assert dd_unpaid["items"][0]["plan_name"] == "۱ ماهه ۵۰ گیگ ویژه"

        # Confirm payment -> immediately enters today_revenue & this_month_revenue
        p1 = client.patch(
            f"/api/transactions/{tx_id}/payment-status",
            headers=headers,
            json={"payment_status": "paid"},
        )
        assert p1.status_code == 200

        dash2 = client.get("/api/dashboard/summary", headers=headers).json()
        assert dash2["kpis"]["today_revenue"] == 210000
        assert dash2["kpis"]["this_month_revenue"] == 210000
        assert dash2["kpis"]["total_unpaid_transactions"] == 0

        # Drill-down today must list hamedmirnabi
        dd_today = client.get("/api/dashboard/drilldown?bucket=today", headers=headers).json()
        assert dd_today["count"] == 1
        assert dd_today["total_amount"] == 210000

        # Switch back to UNPAID -> immediately subtracts from revenue!
        p2 = client.patch(
            f"/api/transactions/{tx_id}/payment-status",
            headers=headers,
            json={"payment_status": "unpaid"},
        )
        assert p2.status_code == 200
        dash3 = client.get("/api/dashboard/summary", headers=headers).json()
        assert dash3["kpis"]["today_revenue"] == 0
        assert dash3["kpis"]["total_unpaid_transactions"] == 210000

        # 4. Combined transaction filters (date_from, date_to, plan_id, group_name, search) + filtered export
        from datetime import datetime, timezone

        today_str = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        filtered = client.get(
            f"/api/transactions?date_from={today_str}&date_to={today_str}&plan_id={plan_50['id']}&group_name=VIPReseller&search=hamed",
            headers=headers,
        ).json()
        assert len(filtered) == 1
        assert filtered[0]["email"] == "hamedmirnabi"

        # Future date filter should return 0
        empty_filtered = client.get(
            f"/api/transactions?date_from=2099-01-01&plan_id={plan_50['id']}",
            headers=headers,
        ).json()
        assert len(empty_filtered) == 0

        # Export CSV with plan_id & date filter
        csv_res = client.get(
            f"/api/transactions/export?format=csv&date_from={today_str}&date_to={today_str}&plan_id={plan_50['id']}&group_name=VIPReseller",
            headers=headers,
        )
        assert csv_res.status_code == 200
        assert "hamedmirnabi" in csv_res.content.decode("utf-8")

        # 5. Change plan on existing unpaid invoice (50GB -> 100GB / 290,000) & apply to 3x-ui server
        plan_100 = next(p for p in plans if p["traffic_gb"] == 100 and p["duration_days"] == 30)
        ch_res = client.post(
            f"/api/transactions/{tx_id}/change-plan",
            headers=headers,
            json={"plan_id": plan_100["id"], "apply_to_xui": True, "payment_status": "paid"},
        )
        assert ch_res.status_code == 200, ch_res.text
        ch_tx = ch_res.json()
        assert ch_tx["amount"] == 290000
        assert ch_tx["target_total_gb"] == 100
        assert ch_tx["payment_status"] == "paid"

        # Verify 3x-ui mock server updated to 100GB and next Auto-Sync detects 0 duplicate events
        mock_c = next(c for c in mock_xui._clients if c.email == "hamedmirnabi")
        assert mock_c.total_bytes == 100 * BYTES_PER_GB
        sync_after_change = client.post("/api/sync/run", headers=headers).json()
        assert sync_after_change["events_detected"] == 0

        # Dashboard revenue reflects the new 290,000 price immediately
        dash4 = client.get("/api/dashboard/summary", headers=headers).json()
        assert dash4["kpis"]["today_revenue"] == 290000
    finally:
        mock_xui._clients = [c for c in mock_xui._clients if c.email != "hamedmirnabi"]


def test_create_client_qr_and_reseller_rbac(client: TestClient):
    admin_headers = get_auth_headers(client)
    mock_xui = get_xui_client()

    # Baseline sync
    client.post("/api/sync/run", headers=admin_headers)

    # 1. Create a dedicated plan for Storyo
    groups = client.get("/api/groups", headers=admin_headers).json()
    storyo_grp = next(g for g in groups if g["name"] == "Storyo")
    storyo_plan = client.post(
        "/api/plans",
        headers=admin_headers,
        json={
            "name": "Storyo — ویژه ۵۰ گیگ",
            "duration_days": 30,
            "traffic_gb": 50,
            "price": 160000,
            "currency": "تومان",
            "group_id": storyo_grp["id"],
        },
    ).json()

    # 2. Super Admin creates a Reseller user scoped ONLY to "Storyo" and inbound [1]
    reseller_create = client.post(
        "/api/users",
        headers=admin_headers,
        json={
            "username": "storyo_agent",
            "password": "agentpass123",
            "role": "reseller",
            "allowed_group": "Storyo",
            "allowed_inbound_ids": [1],
            "can_create_clients": True,
            "can_renew_clients": True,
            "can_change_plan": True,
            "can_delete_transactions": False,
        },
    )
    assert reseller_create.status_code == 200, reseller_create.text
    assert reseller_create.json()["role"] == "reseller"
    assert reseller_create.json()["allowed_group"] == "Storyo"
    assert reseller_create.json()["allowed_inbound_ids"] == [1]

    # 3. Log in as the Reseller
    login_res = client.post("/api/auth/login", json={"username": "storyo_agent", "password": "agentpass123"})
    assert login_res.status_code == 200
    reseller_headers = {"Authorization": f"Bearer {login_res.json()['access_token']}"}

    # Reseller can ONLY see Storyo clients
    r_clients = client.get("/api/clients", headers=reseller_headers).json()
    assert len(r_clients) >= 2
    assert all(c["group_name"] == "Storyo" for c in r_clients)

    # Reseller can ONLY see Storyo's dedicated plans
    r_plans = client.get("/api/plans", headers=reseller_headers).json()
    assert len(r_plans) == 1
    assert r_plans[0]["id"] == storyo_plan["id"]

    # Reseller is FORBIDDEN from admin-only endpoints (/api/users, /api/sync/run)
    assert client.get("/api/users", headers=reseller_headers).status_code == 403
    assert client.post("/api/sync/run", headers=reseller_headers).status_code == 403

    # 4. Reseller ONLY sees allowed inbound [1], and attempting inbound [2] returns 403!
    try:
        inbounds = client.get("/api/clients/inbounds", headers=reseller_headers).json()
        assert len(inbounds) == 1
        assert inbounds[0]["id"] == 1

        forbidden_inb = client.post(
            "/api/clients",
            headers=reseller_headers,
            json={
                "email": "Storyo_badinb",
                "inbound_ids": [2],
                "plan_id": storyo_plan["id"],
                "payment_status": "paid",
            },
        )
        assert forbidden_inb.status_code == 403

        created = client.post(
            "/api/clients",
            headers=reseller_headers,
            json={
                "email": "Storyo_newbuyer",
                "inbound_ids": [1],
                "plan_id": storyo_plan["id"],
                "group_name": "Lucifer",  # must be ignored and forced to Storyo!
                "payment_status": "paid",
            },
        )
        assert created.status_code == 200, created.text
        body = created.json()
        assert body["transaction"]["group_name"] == "Storyo"
        assert body["transaction"]["event_type"] == "new_client"
        assert body["transaction"]["amount"] == 160000
        assert body["share"]["has_sub_url"] is True
        assert body["share"]["sub_url"].startswith("https://mock-sub.example.com:2096/sub/")

        # Share QR endpoint works for Storyo client, but returns 403 for Lucifer client
        ok_share = client.get("/api/clients/Storyo_newbuyer/share", headers=reseller_headers)
        assert ok_share.status_code == 200
        assert ok_share.json()["sub_id"] == body["share"]["sub_id"]
        assert client.get("/api/clients/Lucifer_reza/share", headers=reseller_headers).status_code == 403

        # Anti-Duplicate Guard: admin Auto-Sync after create detects 0 events!
        sync_after = client.post("/api/sync/run", headers=admin_headers).json()
        assert sync_after["events_detected"] == 0

        # Reseller dashboard shows ONLY Storyo's 160,000 revenue
        r_dash = client.get("/api/dashboard/summary", headers=reseller_headers).json()
        assert r_dash["kpis"]["today_revenue"] == 160000
        assert all(g["group_name"] == "Storyo" for g in r_dash["groups_breakdown"])

        # Reseller cannot delete transaction (can_delete_transactions=False)
        tx_id = body["transaction"]["id"]
        assert client.delete(f"/api/transactions/{tx_id}", headers=reseller_headers).status_code == 403
    finally:
        mock_xui._clients = [c for c in mock_xui._clients if c.email != "Storyo_newbuyer"]


@pytest.mark.asyncio
async def test_no_false_pending_on_first_connect_and_traffic_glitch():
    """Verify Auto-Sync does NOT create false pending_review transactions when:
    1. A 'start after first connect' user (-30d) connects for the first time (now + 30d).
    2. An unlimited-expiry user (0) is restricted to a finite expiry.
    3. A user has a minor traffic glitch (< 50% quota used) or auto-reset enabled.
    """
    db = SessionLocal()
    mock_xui = get_xui_client()
    now_ms = int(time.time() * 1000)

    extra = [
        RemoteClient(
            client_uuid="first-connect-uuid",
            inbound_id=1,
            inbound_remark="VLESS-443",
            email="Storyo_firstconnect",
            expiry_time_ms=-30 * MS_PER_DAY,  # Start after first connect
            total_bytes=50 * BYTES_PER_GB,
            used_bytes=0,
            up_bytes=0,
            down_bytes=0,
            enable=True,
            raw_client={"id": "first-connect-uuid", "email": "Storyo_firstconnect", "enable": True},
        ),
        RemoteClient(
            client_uuid="unlimited-uuid",
            inbound_id=1,
            inbound_remark="VLESS-443",
            email="Storyo_unlimited",
            expiry_time_ms=0,
            total_bytes=50 * BYTES_PER_GB,
            used_bytes=5 * BYTES_PER_GB,  # only 10% used
            up_bytes=1 * BYTES_PER_GB,
            down_bytes=4 * BYTES_PER_GB,
            enable=True,
            raw_client={"id": "unlimited-uuid", "email": "Storyo_unlimited", "enable": True},
        ),
        RemoteClient(
            client_uuid="autoreset-uuid",
            inbound_id=1,
            inbound_remark="VLESS-443",
            email="Storyo_autoreset",
            expiry_time_ms=now_ms + 20 * MS_PER_DAY,
            total_bytes=50 * BYTES_PER_GB,
            used_bytes=40 * BYTES_PER_GB,
            up_bytes=5 * BYTES_PER_GB,
            down_bytes=35 * BYTES_PER_GB,
            enable=True,
            raw_client={"id": "autoreset-uuid", "email": "Storyo_autoreset", "reset": 30, "enable": True},
        ),
    ]
    mock_xui._clients.extend(extra)
    try:
        # Baseline sync
        log1 = await run_sync_cycle(db, mock_xui)
        assert log1.status == "baseline"

        # Simulate all 3 non-renewal events simultaneously
        for c in mock_xui._clients:
            if c.email == "Storyo_firstconnect":
                # User connected for the first time -> 3x-ui flips -30d to now + 30d
                c.expiry_time_ms = now_ms + 30 * MS_PER_DAY
            elif c.email == "Storyo_unlimited":
                # Restricted from unlimited to 30d + transient stats glitch to 0
                c.expiry_time_ms = now_ms + 30 * MS_PER_DAY
                c.used_bytes = 0
                c.up_bytes = 0
                c.down_bytes = 0
            elif c.email == "Storyo_autoreset":
                # 3x-ui periodic auto-reset zeroed traffic
                c.used_bytes = 0
                c.up_bytes = 0
                c.down_bytes = 0

        log2 = await run_sync_cycle(db, mock_xui)
        assert log2.status == "success"
        assert log2.events_detected == 0
        assert log2.pending_created == 0
        assert db.query(Transaction).count() == 0
    finally:
        mock_xui._clients = [
            c for c in mock_xui._clients
            if c.email not in {"Storyo_firstconnect", "Storyo_unlimited", "Storyo_autoreset"}
        ]
        db.close()


@pytest.mark.asyncio
async def test_groups_debt_summary_and_7day_unpaid_auto_disable(client: TestClient):
    """Verify:
    1. Creating/renewing a client with `auto_disable_if_unpaid=True` sets a 7-day deadline.
    2. `/api/transactions/groups-debt` returns accurate per-group unpaid count, unpaid amount,
       settled amount, and net debt.
    3. Once `auto_disable_at` passes while still unpaid, Auto-Sync disables the user on 3x-ui.
    4. Marking that invoice as `paid` automatically re-enables the user on 3x-ui.
    """
    from datetime import datetime, timedelta, timezone
    from app.services.sync_engine import enforce_overdue_unpaid_disables

    headers = get_auth_headers(client)
    mock_xui = get_xui_client()

    # Baseline sync
    assert client.post("/api/sync/run", headers=headers).status_code == 200
    plans = client.get("/api/plans", headers=headers).json()
    plan_50 = next(p for p in plans if p["traffic_gb"] == 50 and p["duration_days"] == 30)

    # Create unpaid Lucifer client with 7-day auto-disable checked
    create_resp = client.post(
        "/api/clients",
        headers=headers,
        json={
            "email": "Lucifer_autodis",
            "inbound_ids": [1],
            "plan_id": plan_50["id"],
            "group_name": "Lucifer",
            "payment_status": "unpaid",
            "auto_disable_if_unpaid": True,
            "auto_disable_days": 7,
        },
    )
    assert create_resp.status_code == 200, create_resp.text
    tx = create_resp.json()["transaction"]
    assert tx["auto_disable_if_unpaid"] is True
    assert tx["auto_disable_at"] is not None
    assert tx["auto_disabled_at"] is None

    try:
        # Check /api/transactions/groups-debt for Lucifer
        debt_rows = client.get("/api/transactions/groups-debt?group_name=Lucifer", headers=headers).json()
        assert len(debt_rows) == 1
        assert debt_rows[0]["group_name"] == "Lucifer"
        assert debt_rows[0]["unpaid_count"] == 1
        assert debt_rows[0]["unpaid_amount"] == plan_50["price"]
        assert debt_rows[0]["net_debt"] == plan_50["price"]

        # Simulate 8 days passing (overdue!)
        db = SessionLocal()
        try:
            db_tx = db.query(Transaction).filter(Transaction.id == tx["id"]).first()
            db_tx.auto_disable_at = datetime.now(timezone.utc) - timedelta(hours=1)
            db.commit()

            disabled_count = await enforce_overdue_unpaid_disables(db, mock_xui)
            assert disabled_count == 1

            # Verify user is disabled on 3x-ui (mock)
            remote_user = next(c for c in mock_xui._clients if c.email == "Lucifer_autodis")
            assert remote_user.enable is False

            db.refresh(db_tx)
            assert db_tx.auto_disabled_at is not None
        finally:
            db.close()

        # Now mark invoice as paid -> user must automatically be re-enabled on 3x-ui!
        pay_resp = client.patch(
            f"/api/transactions/{tx['id']}/payment-status",
            headers=headers,
            json={"payment_status": "paid"},
        )
        assert pay_resp.status_code == 200, pay_resp.text
        updated_tx = pay_resp.json()
        assert updated_tx["payment_status"] == "paid"
        assert updated_tx["auto_disable_if_unpaid"] is False
        assert updated_tx["auto_disabled_at"] is None

        remote_user_after = next(c for c in mock_xui._clients if c.email == "Lucifer_autodis")
        assert remote_user_after.enable is True

        # Group debt for Lucifer should now be 0 unpaid
        debt_after = client.get("/api/transactions/groups-debt?group_name=Lucifer", headers=headers).json()
        assert debt_after[0]["unpaid_count"] == 0
        assert debt_after[0]["unpaid_amount"] == 0
    finally:
        mock_xui._clients = [c for c in mock_xui._clients if c.email != "Lucifer_autodis"]





