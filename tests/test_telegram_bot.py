from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from app.bot.runner import process_update
from app.bot.state import upsert_runtime_setting
from app.models import (
    AdminUser,
    BotOrder,
    ClientSnapshot,
    DiscountCode,
    Expense,
    Plan,
    Transaction,
    XuiNode,
)


class FakeTelegramAPI:
    """In-memory mock of TelegramBotAPI capturing all outgoing bot messages & files."""

    def __init__(self) -> None:
        self.messages: list[dict[str, Any]] = []
        self.edits: list[dict[str, Any]] = []
        self.photos: list[dict[str, Any]] = []
        self.photo_bytes: list[dict[str, Any]] = []
        self.documents: list[dict[str, Any]] = []
        self.callbacks: list[dict[str, Any]] = []

    async def send_message(self, chat_id: str | int, text: str, reply_markup: dict | None = None, **_kw) -> dict:
        self.messages.append({"chat_id": str(chat_id), "text": text, "reply_markup": reply_markup})
        return {"ok": True, "result": {"message_id": len(self.messages)}}

    async def edit_message_text(self, chat_id: str | int, message_id: int, text: str, reply_markup: dict | None = None, **_kw) -> dict:
        self.edits.append({"chat_id": str(chat_id), "message_id": message_id, "text": text, "reply_markup": reply_markup})
        return {"ok": True}

    async def send_photo(self, chat_id: str | int, photo: str, caption: str = "", reply_markup: dict | None = None, **_kw) -> dict:
        self.photos.append({"chat_id": str(chat_id), "photo": photo, "caption": caption, "reply_markup": reply_markup})
        return {"ok": True, "result": {"message_id": len(self.photos)}}

    async def send_photo_bytes(
        self,
        chat_id: str | int,
        photo_bytes: bytes,
        filename: str = "qrcode.png",
        caption: str = "",
        reply_markup: dict | None = None,
        **_kw,
    ) -> dict:
        self.photo_bytes.append(
            {"chat_id": str(chat_id), "bytes": photo_bytes, "filename": filename, "caption": caption, "reply_markup": reply_markup}
        )
        return {"ok": True, "result": {"message_id": len(self.photo_bytes)}}

    async def send_document(self, chat_id: str | int, file_path: Path, caption: str = "", **_kw) -> dict:
        self.documents.append({"chat_id": str(chat_id), "file": str(file_path), "exists": file_path.exists(), "caption": caption})
        return {"ok": True}

    async def answer_callback_query(self, callback_query_id: str, text: str = "", show_alert: bool = False) -> dict:
        self.callbacks.append({"id": callback_query_id, "text": text, "show_alert": show_alert})
        return {"ok": True}

    async def get_chat_member(self, channel_id: str, user_id: str | int) -> dict:
        return {"ok": True, "result": {"status": "member"}}


def _msg_update(chat_id: int, text: str = "", photo_file_id: str | None = None, username: str = "user1") -> dict:
    msg: dict[str, Any] = {
        "message_id": 10,
        "from": {"id": chat_id, "username": username, "first_name": "Test"},
        "chat": {"id": chat_id, "type": "private"},
    }
    if photo_file_id:
        msg["photo"] = [{"file_id": photo_file_id, "width": 800, "height": 600}]
        if text:
            msg["caption"] = text
    else:
        msg["text"] = text
    return {"update_id": 1, "message": msg}


def _cb_update(chat_id: int, data: str, msg_id: int = 10) -> dict:
    return {
        "update_id": 2,
        "callback_query": {
            "id": "cb_1",
            "from": {"id": chat_id, "username": "user1", "first_name": "Test"},
            "message": {"message_id": msg_id, "chat": {"id": chat_id, "type": "private"}},
            "data": data,
        },
    }


@pytest.fixture()
def bot_env(tmp_path: Path, monkeypatch):
    db_file = tmp_path / "test_bot.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{db_file}")
    monkeypatch.setenv("XUI_MOCK_MODE", "true")
    monkeypatch.setenv("SYNC_ENABLED", "false")
    monkeypatch.setenv("JWT_SECRET", "test-secret-bot-1234567890")

    from app.config import get_settings

    get_settings.cache_clear()

    import app.database as db_mod
    from app.database import Base, create_db_engine, ensure_sqlite_migrations
    from sqlalchemy.orm import sessionmaker
    import app.services.xui_client as xui_mod
    from app.routers.nodes_router import ensure_default_node
    from app.seed import seed_initial_data

    new_engine = create_db_engine(f"sqlite:///{db_file}")
    db_mod.engine = new_engine
    db_mod.SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=new_engine, future=True)
    xui_mod._mock_singleton = None

    Base.metadata.create_all(bind=new_engine)
    ensure_sqlite_migrations(new_engine)

    db = db_mod.SessionLocal()
    seed_initial_data(db)
    ensure_default_node(db)

    # Configure admin chat ID and storefront card details
    upsert_runtime_setting(db, "tg_admin_chat_id", "999001")
    upsert_runtime_setting(db, "bot_enabled", "1")
    upsert_runtime_setting(db, "bot_card_number", "6037-9911-2233-4455")
    upsert_runtime_setting(db, "bot_card_holder", "حامد میرنبی")
    upsert_runtime_setting(db, "bot_sales_group", "BotSales")
    upsert_runtime_setting(db, "bot_test_enabled", "1")
    upsert_runtime_setting(db, "bot_test_days", "1")
    upsert_runtime_setting(db, "bot_test_gb", "0.5")

    api = FakeTelegramAPI()
    try:
        yield db, api, tmp_path
    finally:
        db.close()


def test_customer_purchase_discount_and_admin_approval(bot_env):
    db, api, _ = bot_env
    customer_id = 100500
    admin_id = 999001

    from app.bot.state import ensure_bot_plans_group

    bot_grp = ensure_bot_plans_group(db)
    plan = db.query(Plan).filter(Plan.group_id == bot_grp.id, Plan.is_active.is_(True)).first()
    assert plan is not None
    assert plan.name == "یک ماهه 30 گیگ"
    orig_price = float(plan.price)

    dc = DiscountCode(code="SAVE20", discount_type="percent", value=20.0, max_uses=5, is_active=True)
    db.add(dc)
    db.commit()

    async def scenario():
        # 1. Customer starts bot & opens Buy menu -> sees 6 categories first
        await process_update(db, api, _msg_update(customer_id, "/start"))
        await process_update(db, api, _msg_update(customer_id, "🛒 خرید سرویس جدید"))
        assert any("دسته‌بندی" in m["text"] for m in api.messages)

        # 1b. Customer clicks 'یک ماهه' category -> sees plans in '1m' category
        await process_update(db, api, _cb_update(customer_id, "buy_cat:1m:new:"))
        assert any("یک ماهه" in e["text"] for e in api.edits)

        # 2. Select plan & apply discount code SAVE20 -> creates BotOrder and shows card checkout
        await process_update(db, api, _cb_update(customer_id, f"buy_plan:{plan.id}:new:"))
        await process_update(db, api, _cb_update(customer_id, f"buy_discount:{plan.id}:new:"))
        await process_update(db, api, _msg_update(customer_id, "SAVE20"))

        order = db.query(BotOrder).filter(BotOrder.tg_chat_id == str(customer_id)).first()
        assert order is not None
        assert order.status == "awaiting_receipt"
        assert order.discount_code == "SAVE20"
        assert order.final_amount == pytest.approx(orig_price * 0.8, rel=1e-2)

        # 4. Customer submits receipt photo
        await process_update(db, api, _msg_update(customer_id, text="واریز شد", photo_file_id="PHOTO_FILE_123"))
        db.refresh(order)
        assert order.status == "pending_approval"
        assert order.receipt_file_id == "PHOTO_FILE_123"
        # Admin should have received receipt photo with approve/reject buttons
        assert any(p["chat_id"] == str(admin_id) and p["photo"] == "PHOTO_FILE_123" for p in api.photos)

        # 5. Unauthorized customer tries to approve own order -> blocked
        await process_update(db, api, _cb_update(customer_id, f"adm_ord_ok:{order.id}"))
        db.refresh(order)
        assert order.status == "pending_approval"
        assert any("دسترسی" in c["text"] for c in api.callbacks)

        # 6. Admin approves order -> 3x-ui account created, paid Transaction recorded, customer notified with QR + portal URL
        await process_update(db, api, _cb_update(admin_id, f"adm_ord_ok:{order.id}"))
        db.refresh(order)
        db.refresh(dc)
        assert order.status == "approved"
        assert order.created_email != ""
        assert order.transaction_id is not None
        assert dc.used_count == 1

        tx = db.query(Transaction).filter(Transaction.id == order.transaction_id).first()
        assert tx is not None
        assert tx.payment_status == "paid"
        assert tx.amount == pytest.approx(orig_price * 0.8, rel=1e-2)

        snap = db.query(ClientSnapshot).filter(ClientSnapshot.email == order.created_email).first()
        assert snap is not None
        assert snap.tg_chat_id == str(customer_id)
        raw_c = json.loads(snap.raw_client_json or "{}")
        assert order.created_email in str(raw_c.get("subId") or "")
        assert len(str(raw_c.get("password") or "")) >= 12
        assert len(str(raw_c.get("auth") or "")) >= 12

        # Customer received delivery QR PNG photo (or message) with full https://acc.sadraguard.ir/portal/ URL
        delivered = [
            p for p in api.photo_bytes
            if p["chat_id"] == str(customer_id) and order.created_email in p["caption"]
        ]
        assert len(delivered) == 1
        assert delivered[0]["bytes"].startswith(b"\x89PNG\r\n\x1a\n")
        assert "https://acc.sadraguard.ir/portal/" in delivered[0]["caption"]

    asyncio.run(scenario())


def test_customer_free_test_account_once(bot_env):
    db, api, _ = bot_env
    customer_id = 200500

    async def scenario():
        await process_update(db, api, _msg_update(customer_id, "/start"))
        await process_update(db, api, _msg_update(customer_id, "🧪 اکانت تست رایگان"))
        snaps = db.query(ClientSnapshot).filter(ClientSnapshot.tg_chat_id == str(customer_id)).all()
        assert len(snaps) >= 1

        # Second attempt should be rejected
        prev_count = len(snaps)
        await process_update(db, api, _msg_update(customer_id, "🧪 اکانت تست رایگان"))
        snaps_after = db.query(ClientSnapshot).filter(ClientSnapshot.tg_chat_id == str(customer_id)).all()
        assert len(snaps_after) == prev_count
        assert any("قبلاً" in m["text"] for m in api.messages[-2:])

    asyncio.run(scenario())


def test_admin_panel_expense_unpaid_reseller_inbounds_and_nodes(bot_env, monkeypatch):
    db, api, tmp_path = bot_env
    admin_id = 999001

    # Seed an unpaid transaction
    unpaid_tx = Transaction(
        client_uuid="uuid-1",
        inbound_id=1,
        email="debtor_user",
        group_name="VIP",
        plan_name="1M",
        source="billing_panel",
        event_type="renewal",
        amount=180000.0,
        currency="تومان",
        payment_status="unpaid",
        review_status="confirmed",
    )
    db.add(unpaid_tx)
    db.commit()

    # Redirect backup dir to tmp_path so repo ./data/backups stays clean
    import app.services.backup_service as bkp_mod
    monkeypatch.setattr(bkp_mod, "BACKUP_DIR", tmp_path / "backups")

    async def scenario():
        # 1. Open Admin panel & Dashboard
        await process_update(db, api, _msg_update(admin_id, "🛠 پنل مدیریت"))
        await process_update(db, api, _cb_update(admin_id, "adm_dash"))
        assert any("سود خالص" in e["text"] for e in api.edits)

        # 2. Add Expense via FSM
        await process_update(db, api, _cb_update(admin_id, "adm_exp_new"))
        await process_update(db, api, _msg_update(admin_id, "سرور هتزنر"))
        await process_update(db, api, _msg_update(admin_id, "2500000"))
        exp = db.query(Expense).filter(Expense.title == "سرور هتزنر").first()
        assert exp is not None
        assert exp.amount == 2500000.0

        # 3. Confirm Unpaid Transaction 1-click
        await process_update(db, api, _cb_update(admin_id, f"adm_pay_ok:{unpaid_tx.id}"))
        db.refresh(unpaid_tx)
        assert unpaid_tx.payment_status == "paid"

        # 4. Create Reseller with Multi-Inbound Toggle Picker
        await process_update(db, api, _cb_update(admin_id, "adm_res_new"))
        await process_update(db, api, _msg_update(admin_id, "reseller_ali"))
        await process_update(db, api, _msg_update(admin_id, "secret123"))
        await process_update(db, api, _msg_update(admin_id, "AliGroup"))
        # Toggle inbound #1 and #2 then save
        await process_update(db, api, _cb_update(admin_id, "adm_res_inb:1"))
        await process_update(db, api, _cb_update(admin_id, "adm_res_inb:2"))
        await process_update(db, api, _cb_update(admin_id, "adm_res_save"))

        reseller = db.query(AdminUser).filter(AdminUser.username == "reseller_ali").first()
        assert reseller is not None
        assert reseller.role == "reseller"
        assert reseller.allowed_group == "AliGroup"
        assert json.loads(reseller.allowed_inbound_ids) == [1, 2]

        # 5. Topup reseller wallet
        await process_update(db, api, _cb_update(admin_id, f"adm_res_topup:{reseller.id}"))
        await process_update(db, api, _msg_update(admin_id, "750000"))
        db.refresh(reseller)
        assert reseller.wallet_balance == 750000.0

        # 6. Add a new 3x-ui Node step-by-step and test health check
        await process_update(db, api, _cb_update(admin_id, "adm_node_new"))
        await process_update(db, api, _msg_update(admin_id, "سرور آلمان ۲"))
        await process_update(db, api, _msg_update(admin_id, "mock://de2"))
        await process_update(db, api, _msg_update(admin_id, "admin"))
        await process_update(db, api, _msg_update(admin_id, "pass"))
        node = db.query(XuiNode).filter(XuiNode.name == "سرور آلمان ۲").first()
        assert node is not None
        await process_update(db, api, _cb_update(admin_id, f"adm_node_chk:{node.id}"))
        db.refresh(node)
        assert node.last_status == "online"
        assert node.last_client_count > 0

        # 7. Instant SQLite backup to Telegram
        await process_update(db, api, _cb_update(admin_id, "adm_backup_now"))
        assert len(api.documents) == 1
        assert api.documents[0]["exists"] is True
        assert api.documents[0]["file"].endswith(".db.gz")

    asyncio.run(scenario())


def test_backup_restore_validation_and_recovery(bot_env, monkeypatch):
    from app.services.backup_service import create_sqlite_backup, restore_sqlite_backup_bytes

    db, _api, tmp_path = bot_env
    import app.services.backup_service as bkp_mod
    monkeypatch.setattr(bkp_mod, "BACKUP_DIR", tmp_path / "backups")

    # Seed a distinctive expense, take backup, then delete it and restore!
    db.add(Expense(title="هزینه تست بازیابی", category="server", amount=999000.0, currency="تومان"))
    db.commit()

    bkp = create_sqlite_backup(backup_dir=tmp_path / "backups")
    raw_gz = Path(bkp["path"]).read_bytes()

    # Delete the expense to simulate data loss
    db.query(Expense).filter(Expense.title == "هزینه تست بازیابی").delete()
    db.commit()
    assert db.query(Expense).filter(Expense.title == "هزینه تست بازیابی").first() is None

    # Corrupt file must be rejected safely
    with pytest.raises(ValueError):
        restore_sqlite_backup_bytes(b"not a valid sqlite file at all" * 10, filename="bad.db")

    # Valid .db.gz restores the lost expense and creates a pre-restore safety backup
    res = restore_sqlite_backup_bytes(raw_gz, filename=bkp["filename"], backup_dir=tmp_path / "backups")
    assert res["ok"] is True
    assert res["safety_backup"].endswith(".db.gz")
    db.expire_all()
    restored = db.query(Expense).filter(Expense.title == "هزینه تست بازیابی").first()
    assert restored is not None
    assert restored.amount == 999000.0

