from __future__ import annotations

import os
from pathlib import Path
from typing import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import get_settings


class Base(DeclarativeBase):
    pass


def _ensure_sqlite_dir(database_url: str) -> None:
    if database_url.startswith("sqlite:///") and not database_url.endswith(":memory:"):
        db_path = database_url.replace("sqlite:///", "", 1)
        parent = Path(db_path).parent
        if parent and str(parent) not in ("", "."):
            os.makedirs(parent, exist_ok=True)


def create_db_engine(database_url: str | None = None):
    url = database_url or get_settings().database_url
    _ensure_sqlite_dir(url)
    connect_args = {"check_same_thread": False} if url.startswith("sqlite") else {}
    engine = create_engine(url, connect_args=connect_args, future=True)

    if url.startswith("sqlite"):
        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_connection, _connection_record):
            cursor = dbapi_connection.cursor()
            cursor.execute("PRAGMA journal_mode=WAL;")
            cursor.execute("PRAGMA foreign_keys=ON;")
            cursor.execute("PRAGMA synchronous=NORMAL;")
            cursor.close()

    return engine


engine = create_db_engine()
SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine, future=True)


def ensure_sqlite_migrations(db_engine) -> None:
    """Safely add newly introduced columns to existing SQLite databases."""
    if not str(db_engine.url).startswith("sqlite"):
        return
    with db_engine.begin() as conn:
        snap_cols = {
            row[1]
            for row in conn.exec_driver_sql("PRAGMA table_info(client_snapshots)").fetchall()
        }
        if snap_cols:
            snap_migrations = [
                ("native_group", "ALTER TABLE client_snapshots ADD COLUMN native_group VARCHAR(64) NOT NULL DEFAULT ''"),
                ("node_id", "ALTER TABLE client_snapshots ADD COLUMN node_id INTEGER NOT NULL DEFAULT 1"),
                ("portal_token", "ALTER TABLE client_snapshots ADD COLUMN portal_token VARCHAR(64) NOT NULL DEFAULT ''"),
                ("tg_chat_id", "ALTER TABLE client_snapshots ADD COLUMN tg_chat_id VARCHAR(64) NOT NULL DEFAULT ''"),
                ("last_low_traffic_alert_at", "ALTER TABLE client_snapshots ADD COLUMN last_low_traffic_alert_at DATETIME"),
                ("last_expiry_alert_at", "ALTER TABLE client_snapshots ADD COLUMN last_expiry_alert_at DATETIME"),
            ]
            for col_name, ddl in snap_migrations:
                if col_name not in snap_cols:
                    conn.exec_driver_sql(ddl)

        user_cols = {
            row[1]
            for row in conn.exec_driver_sql("PRAGMA table_info(admin_users)").fetchall()
        }
        if user_cols:
            migrations = [
                ("role", "ALTER TABLE admin_users ADD COLUMN role VARCHAR(24) NOT NULL DEFAULT 'admin'"),
                ("allowed_group", "ALTER TABLE admin_users ADD COLUMN allowed_group VARCHAR(64)"),
                ("can_create_clients", "ALTER TABLE admin_users ADD COLUMN can_create_clients BOOLEAN NOT NULL DEFAULT 1"),
                ("can_renew_clients", "ALTER TABLE admin_users ADD COLUMN can_renew_clients BOOLEAN NOT NULL DEFAULT 1"),
                ("can_change_plan", "ALTER TABLE admin_users ADD COLUMN can_change_plan BOOLEAN NOT NULL DEFAULT 1"),
                ("can_delete_transactions", "ALTER TABLE admin_users ADD COLUMN can_delete_transactions BOOLEAN NOT NULL DEFAULT 1"),
                ("allowed_inbound_ids", "ALTER TABLE admin_users ADD COLUMN allowed_inbound_ids TEXT NOT NULL DEFAULT '[]'"),
                ("wallet_enabled", "ALTER TABLE admin_users ADD COLUMN wallet_enabled BOOLEAN NOT NULL DEFAULT 0"),
                ("wallet_balance", "ALTER TABLE admin_users ADD COLUMN wallet_balance FLOAT NOT NULL DEFAULT 0.0"),
                ("credit_limit", "ALTER TABLE admin_users ADD COLUMN credit_limit FLOAT NOT NULL DEFAULT 0.0"),
            ]
            for col_name, ddl in migrations:
                if col_name not in user_cols:
                    conn.exec_driver_sql(ddl)

        tx_cols = {
            row[1]
            for row in conn.exec_driver_sql("PRAGMA table_info(transactions)").fetchall()
        }
        if tx_cols:
            tx_migrations = [
                ("node_id", "ALTER TABLE transactions ADD COLUMN node_id INTEGER NOT NULL DEFAULT 1"),
                ("discount_code", "ALTER TABLE transactions ADD COLUMN discount_code VARCHAR(64) NOT NULL DEFAULT ''"),
                ("discount_amount", "ALTER TABLE transactions ADD COLUMN discount_amount FLOAT NOT NULL DEFAULT 0.0"),
                ("due_date", "ALTER TABLE transactions ADD COLUMN due_date DATETIME"),
                ("auto_disable_if_unpaid", "ALTER TABLE transactions ADD COLUMN auto_disable_if_unpaid BOOLEAN NOT NULL DEFAULT 0"),
                ("auto_disable_at", "ALTER TABLE transactions ADD COLUMN auto_disable_at DATETIME"),
                ("auto_disabled_at", "ALTER TABLE transactions ADD COLUMN auto_disabled_at DATETIME"),
            ]
            for col_name, ddl in tx_migrations:
                if col_name not in tx_cols:
                    conn.exec_driver_sql(ddl)

        plan_cols = {
            row[1]
            for row in conn.exec_driver_sql("PRAGMA table_info(plans)").fetchall()
        }
        if plan_cols:
            if "category" not in plan_cols:
                conn.exec_driver_sql("ALTER TABLE plans ADD COLUMN category VARCHAR(32) NOT NULL DEFAULT ''")
            if "location_id" not in plan_cols:
                conn.exec_driver_sql("ALTER TABLE plans ADD COLUMN location_id INTEGER")

        order_cols = {
            row[1]
            for row in conn.exec_driver_sql("PRAGMA table_info(bot_orders)").fetchall()
        }
        if order_cols:
            order_migrations = [
                ("location_id", "ALTER TABLE bot_orders ADD COLUMN location_id INTEGER"),
                ("location_name", "ALTER TABLE bot_orders ADD COLUMN location_name VARCHAR(96) NOT NULL DEFAULT ''"),
                ("service_mode", "ALTER TABLE bot_orders ADD COLUMN service_mode VARCHAR(24) NOT NULL DEFAULT ''"),
                ("target_node_id", "ALTER TABLE bot_orders ADD COLUMN target_node_id INTEGER NOT NULL DEFAULT 0"),
                ("resolved_inbound_ids", "ALTER TABLE bot_orders ADD COLUMN resolved_inbound_ids TEXT NOT NULL DEFAULT '[]'"),
            ]
            for col_name, ddl in order_migrations:
                if col_name not in order_cols:
                    conn.exec_driver_sql(ddl)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
