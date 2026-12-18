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
        cols = {
            row[1]
            for row in conn.exec_driver_sql("PRAGMA table_info(client_snapshots)").fetchall()
        }
        if cols and "native_group" not in cols:
            conn.exec_driver_sql(
                "ALTER TABLE client_snapshots ADD COLUMN native_group VARCHAR(64) NOT NULL DEFAULT ''"
            )


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()
