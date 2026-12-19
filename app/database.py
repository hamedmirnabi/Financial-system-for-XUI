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
        if snap_cols and "native_group" not in snap_cols:
            conn.exec_driver_sql(
                "ALTER TABLE client_snapshots ADD COLUMN native_group VARCHAR(64) NOT NULL DEFAULT ''"
            )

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
                ("auto_disable_if_unpaid", "ALTER TABLE transactions ADD COLUMN auto_disable_if_unpaid BOOLEAN NOT NULL DEFAULT 0"),
                ("auto_disable_at", "ALTER TABLE transactions ADD COLUMN auto_disable_at DATETIME"),
                ("auto_disabled_at", "ALTER TABLE transactions ADD COLUMN auto_disabled_at DATETIME"),
            ]
            for col_name, ddl in tx_migrations:
                if col_name not in tx_cols:
                    conn.exec_driver_sql(ddl)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
