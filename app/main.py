from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import get_settings
from app.database import Base, SessionLocal, engine, ensure_sqlite_migrations
from app.routers import (
    auth_router,
    clients_router,
    dashboard_router,
    finance_router,
    miniapp_router,
    monitoring_router,
    nodes_router,
    portal_router,
    settings_router,
    transactions_router,
)
from app.routers.nodes_router import ensure_default_node
from app.routers.settings_router import get_runtime_sync_config
from app.seed import seed_initial_data
from app.services.backup_service import run_scheduled_backup_if_due
from app.services.notification_service import run_alert_checks
from app.services.sync_engine import run_sync_cycle
from app.services.xui_client import get_xui_client

logger = logging.getLogger("xui_billing")
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(name)s: %(message)s")

STATIC_DIR = Path(__file__).resolve().parent / "static"


async def _background_sync_loop(stop_event: asyncio.Event) -> None:
    """Periodic Auto-Sync worker that reads dynamic sync interval from SQLite."""
    # Small startup delay so app starts cleanly
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=2.0)
        return
    except asyncio.TimeoutError:
        pass

    while not stop_event.is_set():
        interval = get_settings().sync_interval_seconds
        try:
            db = SessionLocal()
            try:
                cfg = get_runtime_sync_config(db)
                interval = max(int(cfg["sync_interval_seconds"]), 30)
                if cfg["sync_enabled"]:
                    xui = get_xui_client()
                    log = await run_sync_cycle(db, xui)
                    logger.info(
                        "Auto-Sync finished: status=%s scanned=%d events=%d pending=%d",
                        log.status,
                        log.clients_scanned,
                        log.events_detected,
                        log.pending_created,
                    )
                # Phase 2 & 3 background jobs: Telegram alerts + scheduled SQLite backup
                try:
                    await run_alert_checks(db)
                except Exception as alert_exc:
                    logger.warning("Alert checks error: %s", alert_exc)
                try:
                    await run_scheduled_backup_if_due(db)
                except Exception as bkp_exc:
                    logger.warning("Scheduled backup error: %s", bkp_exc)
            finally:
                db.close()
        except Exception as exc:
            logger.exception("Unexpected error in Auto-Sync loop: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=float(interval))
        except asyncio.TimeoutError:
            continue


@asynccontextmanager
async def lifespan(_app: FastAPI):
    Base.metadata.create_all(bind=engine)
    ensure_sqlite_migrations(engine)
    db = SessionLocal()
    try:
        seed_initial_data(db)
        ensure_default_node(db)
        from app.services.sales_routing import ensure_bot_mode_groups

        ensure_bot_mode_groups(db)
    finally:
        db.close()

    stop_event = asyncio.Event()
    task = asyncio.create_task(_background_sync_loop(stop_event))
    try:
        yield
    finally:
        stop_event.set()
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="xui-billing",
        description="سیستم مدیریت مالی، تمدید تک‌کلیکی و رصد خودکار MHSanaei/3x-ui",
        version="4.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(auth_router.router)
    app.include_router(dashboard_router.router)
    app.include_router(clients_router.router)
    app.include_router(transactions_router.router)
    app.include_router(settings_router.router)
    app.include_router(finance_router.router)
    app.include_router(monitoring_router.router)
    app.include_router(portal_router.router)
    app.include_router(nodes_router.router)
    app.include_router(miniapp_router.router)

    @app.get("/api/health")
    def health() -> dict:
        return {"status": "ok", "app": settings.app_name, "mock_mode": settings.xui_mock_mode}

    if STATIC_DIR.exists():
        app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @app.get("/")
    def index():
        index_file = STATIC_DIR / "index.html"
        if index_file.exists():
            return FileResponse(str(index_file))
        return {"message": "xui-billing API is running. Visit /docs for Swagger UI."}

    return app


app = create_app()
