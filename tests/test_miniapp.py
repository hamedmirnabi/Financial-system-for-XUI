from __future__ import annotations

import hashlib
import hmac
import json
import time
from pathlib import Path
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient

from app.bot.state import upsert_runtime_setting
from app.models import BotOrder, DiscountCode


def _make_signed_init_data(bot_token: str, user_dict: dict) -> str:
    params = {
        "auth_date": str(int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(user_dict, separators=(",", ":")),
    }
    data_check_string = "\n".join(f"{k}={params[k]}" for k in sorted(params.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    params["hash"] = sig
    return urlencode(params)


@pytest.fixture()
def miniapp_client(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "test_miniapp.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("XUI_MOCK_MODE", "true")
    monkeypatch.setenv("SYNC_ENABLED", "false")
    monkeypatch.setenv("JWT_SECRET", "test-secret-miniapp-1234567890")

    from app.config import get_settings

    get_settings.cache_clear()

    import app.database as db_mod
    import app.main as main_mod
    import app.services.xui_client as xui_mod
    from app.database import Base, create_db_engine, ensure_sqlite_migrations
    from sqlalchemy.orm import sessionmaker

    new_engine = create_db_engine(f"sqlite:///{db_file}")
    db_mod.engine = new_engine
    db_mod.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=new_engine, future=True)
    main_mod.engine = new_engine
    main_mod.SessionLocal = db_mod.SessionLocal
    xui_mod._mock_singleton = None

    Base.metadata.create_all(bind=new_engine)
    ensure_sqlite_migrations(new_engine)

    bot_token = "123456:TEST_MINIAPP_BOT_TOKEN"

    app = main_mod.create_app()
    with TestClient(app) as client:
        db = db_mod.SessionLocal()
        try:
            upsert_runtime_setting(db, "tg_bot_token", bot_token)
            upsert_runtime_setting(db, "tg_admin_chat_id", "999001")
            upsert_runtime_setting(db, "bot_enabled", "true")
            upsert_runtime_setting(db, "bot_card_number", "6037-9911-2233-4455")
            upsert_runtime_setting(db, "bot_card_holder", "حامد میرنبی")
            upsert_runtime_setting(db, "bot_test_enabled", "true")
            upsert_runtime_setting(db, "bot_test_days", "1")
            upsert_runtime_setting(db, "bot_test_gb", "0.5")
            db.add(DiscountCode(code="MINI25", discount_type="percent", value=25.0, max_uses=10, is_active=True))
            db.commit()
        finally:
            db.close()

        yield client, db_mod.SessionLocal, bot_token


def test_miniapp_html_and_hmac_auth(miniapp_client):
    client, _session_cls, bot_token = miniapp_client

    # Static Mini App HTML loads
    r_html = client.get("/miniapp")
    assert r_html.status_code == 200
    assert "telegram-web-app.js" in r_html.text

    # Missing or tampered initData -> 401
    assert client.get("/api/miniapp/bootstrap").status_code == 401
    bad_init = _make_signed_init_data("wrong:token", {"id": 555111, "first_name": "Evil"})
    assert client.get("/api/miniapp/bootstrap", headers={"X-Telegram-Init-Data": bad_init}).status_code == 401

    # Valid signed initData -> 200 with 6 categories & default BotSales plan
    good_init = _make_signed_init_data(bot_token, {"id": 555111, "first_name": "Ali", "username": "ali_vpn"})
    r = client.get("/api/miniapp/bootstrap", headers={"X-Telegram-Init-Data": good_init})
    assert r.status_code == 200
    body = r.json()
    assert body["user"]["chat_id"] == "555111"
    assert len(body["categories"]) == 6
    assert any(p["name"] == "یک ماهه 30 گیگ" for p in body["plans"])
    assert body["store"]["card_number"] == "6037-9911-2233-4455"


def test_miniapp_discount_order_and_test_account(miniapp_client, monkeypatch):
    client, session_cls, bot_token = miniapp_client
    headers = {"X-Telegram-Init-Data": _make_signed_init_data(bot_token, {"id": 777222, "first_name": "Sara", "username": "sara"})}

    # Mock outgoing Telegram photo/message calls to admin
    sent_admin_photos: list[dict] = []

    async def fake_send_photo_bytes(self, chat_id, photo_bytes, filename="receipt.jpg", caption="", **_kw):
        sent_admin_photos.append({"chat_id": str(chat_id), "filename": filename, "caption": caption, "size": len(photo_bytes)})
        return {"ok": True}

    import app.routers.miniapp_router as ma_mod
    monkeypatch.setattr(ma_mod.TelegramBotAPI, "send_photo_bytes", fake_send_photo_bytes)

    boot = client.get("/api/miniapp/bootstrap", headers=headers).json()
    plan = boot["plans"][0]
    orig_price = plan["price"]

    # 1. Check discount code MINI25
    r_disc = client.post("/api/miniapp/discount/check", headers=headers, json={"plan_id": plan["id"], "code": "MINI25"})
    assert r_disc.status_code == 200
    assert r_disc.json()["final_amount"] == pytest.approx(orig_price * 0.75, rel=1e-2)

    # 2. Submit order with receipt image upload
    r_ord = client.post(
        "/api/miniapp/orders",
        headers=headers,
        data={
            "plan_id": str(plan["id"]),
            "order_type": "new",
            "discount_code": "MINI25",
            "receipt_text": "کد پیگیری 8844",
        },
        files={"receipt_file": ("receipt.png", b"\x89PNG\r\n\x1a\nFAKE_RECEIPT", "image/png")},
    )
    assert r_ord.status_code == 200
    oid = r_ord.json()["order_id"]
    assert len(sent_admin_photos) == 1
    assert sent_admin_photos[0]["chat_id"] == "999001"
    assert f"#{oid}" in sent_admin_photos[0]["caption"]

    db = session_cls()
    try:
        order = db.query(BotOrder).filter(BotOrder.id == oid).first()
        assert order is not None
        assert order.status == "pending_approval"
        assert order.discount_code == "MINI25"
    finally:
        db.close()

    # 3. Free test account once per user
    r_test1 = client.post("/api/miniapp/test-account", headers=headers)
    assert r_test1.status_code == 200
    assert r_test1.json()["email"].startswith("test_")
    assert "/portal/" in r_test1.json()["portal_url"]

    # Second attempt rejected
    r_test2 = client.post("/api/miniapp/test-account", headers=headers)
    assert r_test2.status_code == 400


def test_jalali_calendar_accuracy():
    from datetime import datetime, timezone
    from app.services.jalali import (
        current_jalali_month_bounds_utc,
        gregorian_to_jalali,
        jalali_to_gregorian,
        last_n_jalali_months,
    )

    # Nowruz 1405 = 2026-03-21; 1 Dey 1405 = 2026-12-22
    assert gregorian_to_jalali(2026, 3, 21) == (1405, 1, 1)
    assert jalali_to_gregorian(1405, 1, 1) == (2026, 3, 21)
    assert gregorian_to_jalali(2026, 12, 22) == (1405, 10, 1)
    assert jalali_to_gregorian(1405, 10, 1) == (2026, 12, 22)

    # On 2026-12-23 12:00 UTC (2 Dey 1405 in Tehran), current month must be Dey 1405 (1405-10)
    sample_now = datetime(2026, 12, 23, 12, 0, tzinfo=timezone.utc)
    start_u, end_u, jy, jm = current_jalali_month_bounds_utc(sample_now)
    assert (jy, jm) == (1405, 10)
    assert start_u < sample_now < end_u

    months = last_n_jalali_months(sample_now, n=6)
    assert len(months) == 6
    assert months[-1]["key"] == "1405-10"
    assert "دی" in months[-1]["label"]
    assert months[-2]["key"] == "1405-09"
    assert "آذر" in months[-2]["label"]

