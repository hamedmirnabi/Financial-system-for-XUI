from __future__ import annotations

import asyncio
import logging
from typing import Any

from sqlalchemy.orm import Session

from app.bot.admin_handlers import handle_admin_callback, handle_admin_message
from app.bot.api import TelegramBotAPI
from app.bot.customer_handlers import handle_customer_callback, handle_customer_message
from app.database import Base, SessionLocal, engine, ensure_sqlite_migrations
from app.routers.nodes_router import ensure_default_node
from app.seed import seed_initial_data
from app.services.notification_service import get_notification_config

logger = logging.getLogger("xui_billing.bot")


async def process_update(db: Session, api: TelegramBotAPI, update: dict[str, Any]) -> None:
    """Dispatch a single Telegram Bot API Update to admin or customer handlers."""
    if "callback_query" in update:
        cb = update["callback_query"]
        handled = await handle_admin_callback(db, api, cb)
        if not handled:
            await handle_customer_callback(db, api, cb)
        return

    msg = update.get("message")
    if not msg:
        return

    # Ignore non-private chats (groups/channels) for bot commands
    chat_type = (msg.get("chat") or {}).get("type", "private")
    if chat_type != "private":
        return

    handled = await handle_admin_message(db, api, msg)
    if not handled:
        await handle_customer_message(db, api, msg)


async def run_bot_forever() -> None:
    """Standalone long-polling worker for the WarpDrive Telegram Bot service."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    # Ensure DB schema & default seed exist (safe to run alongside xui-billing)
    Base.metadata.create_all(bind=engine)
    ensure_sqlite_migrations(engine)
    init_db = SessionLocal()
    try:
        seed_initial_data(init_db)
        ensure_default_node(init_db)
    finally:
        init_db.close()

    offset = 0
    active_token = ""
    active_proxy = ""
    api: TelegramBotAPI | None = None
    warned_no_token = False

    loop = asyncio.get_running_loop()
    current_task = asyncio.current_task()

    def _handle_stop(sig_name: str) -> None:
        logger.info("Received %s — shutting down WarpDrive Telegram Bot cleanly...", sig_name)
        if current_task and not current_task.done():
            current_task.cancel()

    import signal

    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, _handle_stop, sig.name)
        except NotImplementedError:
            pass

    logger.info("WarpDrive Telegram Bot service started.")

    try:
        while True:
            db = SessionLocal()
            try:
                cfg = get_notification_config(db)
                token = (cfg.get("tg_bot_token") or "").strip()
                proxy = (cfg.get("tg_proxy_url") or "").strip()
            finally:
                db.close()

            if not token:
                if not warned_no_token:
                    logger.warning("TG_BOT_TOKEN is not configured yet. Waiting for settings in Web Panel or .env...")
                    warned_no_token = True
                await asyncio.sleep(5)
                continue

            warned_no_token = False
            if api is None or token != active_token or proxy != active_proxy:
                token_changed = token != active_token
                active_token = token
                active_proxy = proxy
                if token_changed:
                    offset = 0
                api = TelegramBotAPI(bot_token=token, proxy_url=proxy)
                logger.info(
                    "Telegram Bot API client initialized (proxy=%s, token_changed=%s).",
                    "configured" if proxy else "direct",
                    token_changed,
                )
                if token_changed:
                    try:
                        wh_res = await api.delete_webhook(drop_pending_updates=False)
                        logger.info("deleteWebhook on bot init: ok=%s", wh_res.get("ok"))
                    except Exception as exc:
                        logger.warning("deleteWebhook failed: %s", exc)
                    try:
                        from app.bot.state import get_miniapp_url

                        menu_db = SessionLocal()
                        try:
                            ma_url = get_miniapp_url(menu_db)
                        finally:
                            menu_db.close()
                        mb_res = await api.set_chat_menu_button(ma_url, text="🛍 فروشگاه")
                        logger.info("setChatMenuButton (%s): ok=%s", ma_url, mb_res.get("ok"))
                    except Exception as exc:
                        logger.warning("setChatMenuButton failed: %s", exc)

            try:
                updates = await api.get_updates(offset=offset, timeout=25)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("get_updates exception: %s", exc)
                await asyncio.sleep(4)
                continue

            for upd in updates:
                uid = int(upd.get("update_id") or 0)
                if uid >= offset:
                    offset = uid + 1
                db = SessionLocal()
                try:
                    await process_update(db, api, upd)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    logger.exception("Error processing Telegram update %s: %s", uid, exc)
                finally:
                    db.close()

            if not updates:
                await asyncio.sleep(0.5)
    except asyncio.CancelledError:
        logger.info("WarpDrive Telegram Bot stopped cleanly.")


if __name__ == "__main__":
    asyncio.run(run_bot_forever())
