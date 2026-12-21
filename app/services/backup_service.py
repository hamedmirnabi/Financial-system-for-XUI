from __future__ import annotations

import gzip
import logging
import os
import shutil
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import RuntimeSetting
from app.services.notification_service import get_notification_config

logger = logging.getLogger("xui_billing.backup")

BACKUP_DIR = Path("./data/backups")
MAX_LOCAL_BACKUPS = 14


def _resolve_sqlite_path() -> Path | None:
    url = get_settings().database_url
    if not url.startswith("sqlite:///") or url.endswith(":memory:"):
        return None
    return Path(url.replace("sqlite:///", "", 1)).resolve()


def create_sqlite_backup(backup_dir: Path | None = None) -> dict[str, Any]:
    """Safely snapshot the SQLite database using sqlite3 online backup API and gzip it."""
    src_path = _resolve_sqlite_path()
    if src_path is None or not src_path.exists():
        raise RuntimeError("مسیر فایل دیتابیس SQLite برای بکاپ‌گیری در دسترس نیست.")

    out_dir = (backup_dir or BACKUP_DIR).resolve()
    out_dir.mkdir(parents=True, exist_ok=True)

    ts = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    raw_tmp = out_dir / f"warpdrive_backup_{ts}.db"
    gz_path = out_dir / f"warpdrive_backup_{ts}.db.gz"

    src_conn = sqlite3.connect(str(src_path))
    dst_conn = sqlite3.connect(str(raw_tmp))
    try:
        src_conn.backup(dst_conn)
    finally:
        dst_conn.close()
        src_conn.close()

    with open(raw_tmp, "rb") as f_in, gzip.open(gz_path, "wb", compresslevel=6) as f_out:
        shutil.copyfileobj(f_in, f_out)
    try:
        raw_tmp.unlink()
    except OSError:
        pass

    # Rotate old local backups
    existing = sorted(out_dir.glob("warpdrive_backup_*.db.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old_file in existing[MAX_LOCAL_BACKUPS:]:
        try:
            old_file.unlink()
        except OSError:
            pass

    size_bytes = gz_path.stat().st_size
    return {
        "filename": gz_path.name,
        "path": str(gz_path),
        "size_bytes": size_bytes,
        "created_at": datetime.now(timezone.utc).isoformat(),
    }


def list_local_backups(backup_dir: Path | None = None) -> list[dict[str, Any]]:
    out_dir = (backup_dir or BACKUP_DIR).resolve()
    if not out_dir.exists():
        return []
    files = sorted(out_dir.glob("warpdrive_backup_*.db.gz"), key=lambda p: p.stat().st_mtime, reverse=True)
    return [
        {
            "filename": p.name,
            "size_bytes": p.stat().st_size,
            "created_at": datetime.fromtimestamp(p.stat().st_mtime, tz=timezone.utc).isoformat(),
        }
        for p in files
    ]


async def upload_backup_to_telegram(
    bot_token: str,
    chat_id: str,
    file_path: Path,
    caption: str = "",
    proxy_url: str = "",
) -> bool:
    from app.services.notification_service import normalize_proxy_url

    token = (bot_token or "").strip()
    cid = str(chat_id or "").strip()
    if not token or not cid or not file_path.exists():
        return False
    url = f"https://api.telegram.org/bot{token}/sendDocument"
    norm_proxy = normalize_proxy_url(proxy_url)
    candidates: list[str | None] = [norm_proxy] if norm_proxy else [None]
    if norm_proxy.startswith("http://"):
        candidates.append("socks5://" + norm_proxy[len("http://"):])
    elif norm_proxy.startswith("socks5://"):
        candidates.append("http://" + norm_proxy[len("socks5://"):])

    for pxy in candidates:
        try:
            client_kwargs: dict[str, Any] = {"timeout": 60.0}
            if pxy:
                client_kwargs["proxy"] = pxy
            async with httpx.AsyncClient(**client_kwargs) as client:
                with open(file_path, "rb") as fh:
                    resp = await client.post(
                        url,
                        data={"chat_id": cid, "caption": caption or f"بکاپ دیتابیس WarpDrive ({file_path.name})"},
                        files={"document": (file_path.name, fh, "application/gzip")},
                    )
                if resp.status_code == 200 and resp.json().get("ok"):
                    return True
                logger.warning("Telegram backup upload failed (%s): %s", resp.status_code, resp.text[:200])
                return False
        except Exception as exc:
            logger.warning("Telegram backup upload error (proxy=%s): %s", bool(pxy), exc)
    return False


async def run_scheduled_backup_if_due(db: Session) -> dict[str, Any] | None:
    cfg = get_notification_config(db)
    if not cfg["auto_backup_enabled"]:
        return None

    now = datetime.now(timezone.utc)
    last_raw = cfg["auto_backup_last_run"]
    if last_raw:
        try:
            last_dt = datetime.fromisoformat(last_raw)
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            if (now - last_dt) < timedelta(hours=cfg["auto_backup_interval_hours"]):
                return None
        except ValueError:
            pass

    info = create_sqlite_backup()
    tg_chat = cfg["tg_backup_chat_id"] or cfg["tg_admin_chat_id"]
    sent_tg = False
    if cfg["tg_bot_token"] and tg_chat:
        sent_tg = await upload_backup_to_telegram(
            cfg["tg_bot_token"],
            tg_chat,
            Path(info["path"]),
            caption=f"🗄 بکاپ خودکار دیتابیس مالی WarpDrive\nفایل: {info['filename']}",
            proxy_url=cfg["tg_proxy_url"],
        )
    info["telegram_sent"] = sent_tg

    row = db.query(RuntimeSetting).filter(RuntimeSetting.key == "auto_backup_last_run").first()
    if row:
        row.value = now.isoformat()
        row.updated_at = now
    else:
        db.add(RuntimeSetting(key="auto_backup_last_run", value=now.isoformat(), updated_at=now))
    db.commit()
    return info


def restore_sqlite_backup_bytes(
    raw_bytes: bytes,
    filename: str = "backup.db.gz",
    backup_dir: Path | None = None,
) -> dict[str, Any]:
    """Validate and atomically restore a .db or .db.gz SQLite backup into the live database.

    - Supports both gzip-compressed (.db.gz) and uncompressed (.db) SQLite files.
    - Verifies SQLite magic header, PRAGMA integrity_check, and core billing tables.
    - Creates a pre-restore safety backup of the current database before replacing it.
    - Disposes SQLAlchemy connection pool and runs ensure_sqlite_migrations on the restored DB.
    """
    import tempfile

    import app.database as db_mod
    from app.database import Base, ensure_sqlite_migrations

    dst_path = _resolve_sqlite_path()
    if dst_path is None:
        raise RuntimeError("بازیابی فقط برای دیتابیس SQLite پشتیبانی می‌شود.")
    if not raw_bytes or len(raw_bytes) < 100:
        raise ValueError("فایل بکاپ خالی یا نامعتبر است.")

    # Decompress if gzip magic header (\x1f\x8b) is present
    if raw_bytes[:2] == b"\x1f\x8b":
        try:
            db_bytes = gzip.decompress(raw_bytes)
        except Exception as exc:
            raise ValueError(f"خطا در باز کردن فایل فشرده gzip: {exc}") from exc
    else:
        db_bytes = raw_bytes

    if not db_bytes.startswith(b"SQLite format 3\x00"):
        raise ValueError("فایل انتخاب‌شده یک دیتابیس معتبر SQLite نیست.")

    dst_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(prefix="wd_restore_", suffix=".db", delete=False) as tmp:
        tmp.write(db_bytes)
        tmp_path = Path(tmp.name)

    try:
        # 1. Validate integrity & core tables on staged file
        chk_conn = sqlite3.connect(str(tmp_path))
        try:
            integrity = chk_conn.execute("PRAGMA integrity_check").fetchone()
            if not integrity or str(integrity[0]).lower() != "ok":
                raise ValueError(f"فایل بکاپ آسیب دیده است (integrity_check={integrity}).")
            tables = {
                row[0]
                for row in chk_conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()
            }
            required = {"admin_users", "plans", "transactions"}
            missing = required - tables
            if missing:
                raise ValueError(f"این فایل بکاپ متعلق به WarpDrive نیست (جدول‌های مفقود: {', '.join(sorted(missing))}).")

            def _count(tbl: str) -> int:
                if tbl not in tables:
                    return 0
                r = chk_conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()
                return int(r[0]) if r else 0

            stats = {
                "clients": _count("client_snapshots"),
                "transactions": _count("transactions"),
                "plans": _count("plans"),
                "expenses": _count("expenses"),
                "resellers": int(
                    chk_conn.execute("SELECT COUNT(*) FROM admin_users WHERE role='reseller'").fetchone()[0]
                ),
            }
        finally:
            chk_conn.close()

        # 2. Take a pre-restore safety backup of current DB (if present)
        safety_name = ""
        if dst_path.exists() and dst_path.stat().st_size > 0:
            try:
                safety_info = create_sqlite_backup(backup_dir=backup_dir)
                safety_name = safety_info["filename"]
            except Exception as exc:
                logger.warning("Pre-restore safety backup skipped: %s", exc)

        # 3. Dispose active SQLAlchemy connections before atomic SQLite online restore
        try:
            db_mod.engine.dispose()
        except Exception:
            pass

        src_conn = sqlite3.connect(str(tmp_path))
        dst_conn = sqlite3.connect(str(dst_path))
        try:
            src_conn.backup(dst_conn)
        finally:
            dst_conn.close()
            src_conn.close()

        # 4. Dispose again & apply any newer schema migrations onto the restored DB
        try:
            db_mod.engine.dispose()
        except Exception:
            pass
        Base.metadata.create_all(bind=db_mod.engine)
        ensure_sqlite_migrations(db_mod.engine)

        return {
            "ok": True,
            "restored_from": filename,
            "safety_backup": safety_name,
            "stats": stats,
            "restored_at": datetime.now(timezone.utc).isoformat(),
        }
    finally:
        try:
            tmp_path.unlink()
        except OSError:
            pass


def restore_local_backup(filename: str, backup_dir: Path | None = None) -> dict[str, Any]:
    safe_name = Path(filename).name
    if not safe_name.startswith("warpdrive_backup_") or not safe_name.endswith(".db.gz"):
        raise ValueError("نام فایل بکاپ نامعتبر است.")
    out_dir = (backup_dir or BACKUP_DIR).resolve()
    file_path = (out_dir / safe_name).resolve()
    if not file_path.exists():
        raise FileNotFoundError("فایل بکاپ یافت نشد.")
    return restore_sqlite_backup_bytes(file_path.read_bytes(), filename=safe_name, backup_dir=backup_dir)

