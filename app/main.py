from __future__ import annotations

import asyncio
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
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
    server_monitor_router,
    settings_router,
    transactions_router,
)
from app.routers.nodes_router import ensure_default_node
from app.routers.settings_router import get_runtime_sync_config
from app.seed import seed_initial_data
from app.services.backup_service import run_scheduled_backup_if_due
from app.services.notification_service import run_alert_checks
from app.services.server_monitor_service import collect_all_nodes_metrics, gateway_tracker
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


async def _background_metrics_loop(stop_event: asyncio.Event) -> None:
    """Dedicated 60-second lightweight collector for 7-day server & API gateway telemetry."""
    try:
        await asyncio.wait_for(stop_event.wait(), timeout=4.0)
        return
    except asyncio.TimeoutError:
        pass

    tick = 0
    while not stop_event.is_set():
        tick += 1
        try:
            db = SessionLocal()
            try:
                await collect_all_nodes_metrics(db, prune=(tick % 30 == 1))
            finally:
                db.close()
        except Exception as exc:
            logger.warning("Server metrics collector cycle error: %s", exc)

        try:
            await asyncio.wait_for(stop_event.wait(), timeout=60.0)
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
    sync_task = asyncio.create_task(_background_sync_loop(stop_event))
    metrics_task = asyncio.create_task(_background_metrics_loop(stop_event))
    try:
        yield
    finally:
        stop_event.set()
        for t in (sync_task, metrics_task):
            t.cancel()
        for t in (sync_task, metrics_task):
            try:
                await t
            except asyncio.CancelledError:
                pass
        try:
            db_flush = SessionLocal()
            try:
                gateway_tracker.flush_to_db(db_flush, include_current=True)
            finally:
                db_flush.close()
        except Exception:
            pass


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(
        title="xui-billing",
        description="سیستم مدیریت مالی، تمدید تک‌کلیکی و رصد خودکار MHSanaei/3x-ui",
        version="7.0.0",
        lifespan=lifespan,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.middleware("http")
    async def api_gateway_telemetry_middleware(request: Request, call_next):
        t0 = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            gateway_tracker.record(request.url.path, status_code, elapsed_ms)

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
    app.include_router(server_monitor_router.router)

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
