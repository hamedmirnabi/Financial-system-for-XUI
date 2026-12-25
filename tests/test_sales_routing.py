from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from urllib.parse import urlencode

from fastapi.testclient import TestClient

from app.bot.admin_handlers import handle_admin_callback, handle_admin_message
from app.bot.customer_handlers import fulfill_bot_order, handle_customer_callback, handle_customer_message
from app.bot.state import upsert_runtime_setting
from app.database import Base, create_db_engine
from app.main import create_app
from app.models import BotOrder, BotSalesLocation, ClientSnapshot, Plan, XuiNode
from app.services.sales_routing import (
    ensure_bot_mode_groups,
    get_location_mode_inbounds,
    get_plans_for_location_and_mode,
    sync_location_samples,
)
from sqlalchemy.orm import sessionmaker


class FakeTelegramAPI:
    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send_message(self, chat_id, text, reply_markup=None, parse_mode="HTML"):
        self.sent.append({"method": "sendMessage", "chat_id": str(chat_id), "text": text, "reply_markup": reply_markup})
        return {"ok": True, "result": {"message_id": len(self.sent)}}

    async def edit_message_text(self, chat_id, message_id, text, reply_markup=None, parse_mode="HTML"):
        self.sent.append({"method": "editMessageText", "chat_id": str(chat_id), "text": text, "reply_markup": reply_markup})
        return {"ok": True}

    async def send_photo(self, chat_id, photo, caption="", reply_markup=None, parse_mode="HTML"):
        self.sent.append({"method": "sendPhoto", "chat_id": str(chat_id), "caption": caption, "reply_markup": reply_markup})
        return {"ok": True}

    async def send_photo_bytes(self, chat_id, photo_bytes, filename="qr.png", caption="", reply_markup=None, parse_mode="HTML"):
        self.sent.append({"method": "sendPhotoBytes", "chat_id": str(chat_id), "caption": caption, "len": len(photo_bytes)})
        return {"ok": True}

    async def answer_callback_query(self, callback_query_id, text="", show_alert=False):
        return {"ok": True}


def _make_db():
    eng = create_db_engine("sqlite:///:memory:")
    Base.metadata.create_all(bind=eng)
    Session = sessionmaker(bind=eng, future=True)
    return Session()


def _sign_init_data(bot_token: str, user_obj: dict) -> str:
    pairs = {
        "auth_date": str(int(time.time())),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": json.dumps(user_obj, separators=(",", ":")),
    }
    dcs = "\n".join(f"{k}={pairs[k]}" for k in sorted(pairs.keys()))
    secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    pairs["hash"] = hmac.new(secret, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
    return urlencode(pairs)


def test_sample_user_inbound_learning_and_auto_union():
    db = _make_db()
    # Seed sample client snapshots across multiple inbounds
    for email, inb_id, remark in [
        ("sample_us_social", 2, "US-Reality"),
        ("sample_us_social", 5, "Social-WS"),
        ("sample_us_ai", 2, "US-Reality"),
        ("sample_us_ai", 8, "AI-OpenAI"),
    ]:
        db.add(
            ClientSnapshot(
                node_id=1,
                client_uuid=f"uuid-{email}-{inb_id}",
                inbound_id=inb_id,
                inbound_remark=remark,
                email=email,
                group_name="Templates",
            )
        )
    loc = BotSalesLocation(
        code="us",
        name="آمریکا",
        flag="🇺🇸",
        is_active=True,
        sample_social_email="sample_us_social",
        sample_ai_email="sample_us_ai",
        sample_both_email="",  # Should auto-union to [2, 5, 8]
    )
    db.add(loc)
    db.commit()

    asyncio.run(sync_location_samples(db, loc))
    assert get_location_mode_inbounds(loc, "social") == [2, 5]
    assert get_location_mode_inbounds(loc, "ai") == [2, 8]
    assert get_location_mode_inbounds(loc, "both") == [2, 5, 8]


def test_three_groups_separate_pricing_and_telegram_3step_flow():
    db = _make_db()
    upsert_runtime_setting(db, "tg_admin_chat_id", "999")
    upsert_runtime_setting(db, "bot_enabled", "true")
    upsert_runtime_setting(db, "bot_card_number", "6037-9975-1234-5678")
    upsert_runtime_setting(db, "bot_card_holder", "مدیریت تست")

    groups = ensure_bot_mode_groups(db)
    assert set(groups.keys()) == {"social", "ai", "both"}
    assert groups["social"].name == "Social"
    assert groups["ai"].name == "AI"

    # Seed sample snapshots for NL
    for email, inb_id, remark in [
        ("nl_soc", 3, "NL-Base"),
        ("nl_soc", 5, "Social"),
        ("nl_ai", 3, "NL-Base"),
        ("nl_ai", 9, "AI-Clean"),
    ]:
        db.add(
            ClientSnapshot(
                node_id=1,
                client_uuid=f"u-{email}-{inb_id}",
                inbound_id=inb_id,
                inbound_remark=remark,
                email=email,
                group_name="Templates",
            )
        )
    loc = BotSalesLocation(
        code="nl",
        name="هلند",
        flag="🇳🇱",
        is_active=True,
        sample_social_email="nl_soc",
        sample_ai_email="nl_ai",
    )
    db.add(loc)
    db.commit()
    asyncio.run(sync_location_samples(db, loc))

    # Different prices per mode
    p_soc = Plan(name="یک‌ماهه Social", category="1m", duration_days=30, traffic_gb=30, price=100000, group_id=groups["social"].id, is_active=True)
    p_ai = Plan(name="یک‌ماهه AI", category="1m", duration_days=30, traffic_gb=30, price=180000, group_id=groups["ai"].id, is_active=True)
    p_both = Plan(name="یک‌ماهه کامل", category="1m", duration_days=30, traffic_gb=30, price=240000, group_id=groups["both"].id, is_active=True)
    db.add_all([p_soc, p_ai, p_both])
    db.commit()

    assert [p.name for p in get_plans_for_location_and_mode(db, loc.id, "social")] == ["یک‌ماهه Social"]
    assert [p.name for p in get_plans_for_location_and_mode(db, loc.id, "ai")] == ["یک‌ماهه AI"]
    assert [p.name for p in get_plans_for_location_and_mode(db, loc.id, "both") if p.name == "یک‌ماهه کامل"]

    api = FakeTelegramAPI()
    # Step 1: Customer clicks Buy -> sees countries
    asyncio.run(handle_customer_message(db, api, {"chat": {"id": 555}, "from": {"id": 555, "first_name": "Ali"}, "text": "🛒 خرید سرویس جدید"}))
    assert "کشور" in api.sent[-1]["text"]

    # Step 2: Customer selects NL -> sees 3 service modes
    asyncio.run(handle_customer_callback(db, api, {"id": "cb1", "data": f"buy_loc:{loc.id}", "message": {"chat": {"id": 555}, "message_id": 1}}))
    assert "کاربری" in api.sent[-1]["text"]

    # Step 3: Customer selects AI -> sees categories
    asyncio.run(handle_customer_callback(db, api, {"id": "cb2", "data": f"buy_mode:{loc.id}:ai", "message": {"chat": {"id": 555}, "message_id": 1}}))
    assert "هوش مصنوعی" in api.sent[-1]["text"]

    # Step 3b: Customer selects 1m category -> sees AI plan (180,000)
    asyncio.run(handle_customer_callback(db, api, {"id": "cb3", "data": "buy_cat:1m:new:", "message": {"chat": {"id": 555}, "message_id": 1}}))
    kb_texts = [b["text"] for row in api.sent[-1]["reply_markup"]["inline_keyboard"] for b in row]
    assert any("یک‌ماهه AI" in t for t in kb_texts)
    assert not any("یک‌ماهه Social" in t for t in kb_texts)

    # Checkout creates BotOrder with location_id, service_mode='ai', resolved_inbound_ids=[3, 9]
    asyncio.run(handle_customer_callback(db, api, {"id": "cb4", "data": f"buy_checkout:{p_ai.id}:new:", "message": {"chat": {"id": 555}, "message_id": 2}}))
    order = db.query(BotOrder).order_by(BotOrder.id.desc()).first()
    assert order is not None
    assert order.location_id == loc.id
    assert order.service_mode == "ai"
    assert json.loads(order.resolved_inbound_ids) == [3, 9]
    assert order.final_amount == 180000.0


def test_admin_telegram_country_wizard():
    db = _make_db()
    upsert_runtime_setting(db, "tg_admin_chat_id", "999")
    db.add(ClientSnapshot(node_id=1, client_uuid="u1", inbound_id=4, inbound_remark="DE-Social", email="de_soc", group_name="T"))
    db.add(ClientSnapshot(node_id=1, client_uuid="u2", inbound_id=7, inbound_remark="DE-AI", email="de_ai", group_name="T"))
    db.commit()

    api = FakeTelegramAPI()
    asyncio.run(handle_admin_callback(db, api, {"id": "a1", "data": "adm_loc_new", "message": {"chat": {"id": 999}, "message_id": 10}}))
    asyncio.run(handle_admin_message(db, api, {"chat": {"id": 999}, "text": "آلمان"}))
    asyncio.run(handle_admin_message(db, api, {"chat": {"id": 999}, "text": "de_soc"}))
    asyncio.run(handle_admin_message(db, api, {"chat": {"id": 999}, "text": "de_ai"}))
    asyncio.run(handle_admin_message(db, api, {"chat": {"id": 999}, "text": "auto"}))

    loc = db.query(BotSalesLocation).filter(BotSalesLocation.name == "آلمان").first()
    assert loc is not None
    assert loc.flag == "🇩🇪"
    assert get_location_mode_inbounds(loc, "social") == [4]
    assert get_location_mode_inbounds(loc, "ai") == [7]
    assert get_location_mode_inbounds(loc, "both") == [4, 7]


def test_miniapp_3step_bootstrap_and_order(tmp_path, monkeypatch):
    db_path = tmp_path / "miniapp_loc.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_path}")
    monkeypatch.setenv("XUI_MOCK_MODE", "true")
    monkeypatch.setenv("SYNC_INTERVAL_SECONDS", "3600")
    from app.config import get_settings
    get_settings.cache_clear()

    app = create_app()
    with TestClient(app) as client:
        # Configure bot token + location via DB
        from app.database import SessionLocal
        db = SessionLocal()
        try:
            bot_token = "123456:TEST_ROUTING_TOKEN"
            upsert_runtime_setting(db, "tg_bot_token", bot_token)
            upsert_runtime_setting(db, "bot_enabled", "true")
            groups = ensure_bot_mode_groups(db)
            loc = BotSalesLocation(
                code="us",
                name="آمریکا",
                flag="🇺🇸",
                is_active=True,
                social_inbound_ids="[2, 5]",
                ai_inbound_ids="[2, 8]",
                both_inbound_ids="[2, 5, 8]",
            )
            db.add(loc)
            p_soc = Plan(name="Social 30G", category="1m", duration_days=30, traffic_gb=30, price=110000, group_id=groups["social"].id, is_active=True)
            db.add(p_soc)
            db.commit()
            db.refresh(loc)
            db.refresh(p_soc)
            loc_id = loc.id
            plan_id = p_soc.id
        finally:
            db.close()

        init_hdr = {"X-Telegram-Init-Data": _sign_init_data(bot_token, {"id": 777, "first_name": "Sara"})}
        boot = client.get("/api/miniapp/bootstrap", headers=init_hdr)
        assert boot.status_code == 200
        bdata = boot.json()
        assert len(bdata["locations"]) == 1
        assert bdata["locations"][0]["name"] == "آمریکا"
        assert len(bdata["service_modes"]) == 3
        assert any(p["service_mode"] == "social" and p["name"] == "Social 30G" for p in bdata["plans"])

        ord_resp = client.post(
            "/api/miniapp/orders",
            headers=init_hdr,
            data={
                "plan_id": str(plan_id),
                "order_type": "new",
                "location_id": str(loc_id),
                "service_mode": "social",
                "receipt_text": "REF-998877",
            },
        )
        assert ord_resp.status_code == 200
        oid = ord_resp.json()["order_id"]

        db = SessionLocal()
        try:
            saved = db.query(BotOrder).filter(BotOrder.id == oid).first()
            assert saved is not None
            assert saved.location_id == loc_id
            assert saved.service_mode == "social"
            assert json.loads(saved.resolved_inbound_ids) == [2, 5]
        finally:
            db.close()


def test_fulfill_order_passes_learned_inbounds_to_xui(monkeypatch):
    """Verify fulfill_bot_order passes exact sample-learned inbound_ids into xui.create_client."""
    db = _make_db()
    groups = ensure_bot_mode_groups(db)
    captured_calls: list[dict] = []

    class CapturingXUI:
        async def list_clients(self):
            from app.services.xui_client import RemoteClient
            return [
                RemoteClient("u1", 2, "US-Core", "tpl_us_ai", 0, 0, 0, 0, 0, True),
                RemoteClient("u2", 8, "US-AI", "tpl_us_ai", 0, 0, 0, 0, 0, True),
            ]

        async def create_client(self, **kwargs):
            from app.services.xui_client import RemoteClient
            captured_calls.append(kwargs)
            rows = [
                RemoteClient(f"gen-{i}", i, f"Inb-{i}", kwargs["email"], kwargs["expiry_time_ms"], kwargs["total_bytes"], 0, 0, 0, True)
                for i in kwargs["inbound_ids"]
            ]
            return rows, "sub_123"

        async def get_subscription_base_url(self):
            return "https://sub.example.com/"

    fake_node = XuiNode(id=1, name="Main", base_url="http://127.0.0.1:2053", is_active=True, is_default=True)
    db.add(fake_node)
    db.commit()

    monkeypatch.setattr(
        "app.services.sales_routing.build_client_for_node",
        lambda _db, _nid=None: (fake_node, CapturingXUI()),
    )

    loc = BotSalesLocation(
        code="us",
        name="آمریکا",
        flag="🇺🇸",
        is_active=True,
        node_id=1,
        sample_ai_email="tpl_us_ai",
    )
    db.add(loc)
    plan = Plan(name="AI 30G", category="1m", duration_days=30, traffic_gb=30, price=190000, group_id=groups["ai"].id, is_active=True)
    db.add(plan)
    db.commit()
    db.refresh(loc)
    db.refresh(plan)

    order = BotOrder(
        tg_chat_id="888",
        order_type="new",
        location_id=loc.id,
        location_name="🇺🇸 آمریکا",
        service_mode="ai",
        plan_id=plan.id,
        plan_name=plan.name,
        base_amount=190000,
        final_amount=190000,
        status="pending_approval",
    )
    db.add(order)
    db.commit()
    db.refresh(order)

    api = FakeTelegramAPI()
    ok, msg = asyncio.run(fulfill_bot_order(db, api, order, admin_chat_id="999"))
    assert ok is True
    assert len(captured_calls) == 1
    assert captured_calls[0]["inbound_ids"] == [2, 8]
    assert captured_calls[0]["group"] == "AI"
    assert json.loads(order.resolved_inbound_ids) == [2, 8]
    assert "آمریکا" in (api.sent[-1].get("caption") or api.sent[-1].get("text") or "")
