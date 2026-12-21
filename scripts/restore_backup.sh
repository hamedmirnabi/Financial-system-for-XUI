#!/usr/bin/env bash
set -euo pipefail

# WarpDrive Disaster Recovery Script
# Usage: ./scripts/restore_backup.sh /path/to/warpdrive_backup_YYYYMMDD_HHMMSS.db.gz

if [[ $# -lt 1 ]]; then
  echo "Usage: $0 <path-to-backup.db.gz-or-.db>"
  exit 1
fi

BACKUP_FILE="$1"
if [[ ! -f "$BACKUP_FILE" ]]; then
  echo "ERROR: Backup file not found: $BACKUP_FILE"
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
DATA_DIR="$PROJECT_DIR/data"
TARGET_DB="$DATA_DIR/billing.db"

mkdir -p "$DATA_DIR/backups"

TMP_DB="$(mktemp /tmp/warpdrive_restore_XXXXXX.db)"
trap 'rm -f "$TMP_DB"' EXIT

echo "[1/4] Extracting & validating backup file..."
if [[ "$BACKUP_FILE" == *.gz ]]; then
  gzip -dc "$BACKUP_FILE" > "$TMP_DB"
else
  cp "$BACKUP_FILE" "$TMP_DB"
fi

python3 - "$TMP_DB" <<'PY'
import sqlite3, sys
p = sys.argv[1]
with open(p, "rb") as f:
    hdr = f.read(16)
if hdr != b"SQLite format 3\x00":
    sys.exit("ERROR: Not a valid SQLite 3 database file.")
conn = sqlite3.connect(p)
chk = conn.execute("PRAGMA integrity_check").fetchone()
if not chk or str(chk[0]).lower() != "ok":
    sys.exit(f"ERROR: SQLite integrity check failed: {chk}")
tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
missing = {"admin_users", "plans", "transactions"} - tables
if missing:
    sys.exit(f"ERROR: Missing WarpDrive tables: {sorted(missing)}")
print(f"OK: Backup verified ({len(tables)} tables).")
conn.close()
PY

echo "[2/4] Stopping running containers (if any)..."
if command -v docker >/dev/null 2>&1 && [[ -f "$PROJECT_DIR/docker-compose.yml" ]]; then
  (cd "$PROJECT_DIR" && docker compose stop xui-billing xui-bot 2>/dev/null || true)
fi

if [[ -f "$TARGET_DB" ]]; then
  TS="$(date -u +%Y%m%d_%H%M%S)"
  SAFETY="$DATA_DIR/backups/warpdrive_backup_prerestore_${TS}.db.gz"
  echo "[3/4] Saving pre-restore safety backup -> $SAFETY"
  gzip -c "$TARGET_DB" > "$SAFETY"
else
  echo "[3/4] Fresh install detected (no existing billing.db)."
fi

rm -f "${TARGET_DB}-wal" "${TARGET_DB}-shm"
cp "$TMP_DB" "$TARGET_DB"
chmod 664 "$TARGET_DB"

echo "[4/4] Starting containers..."
if command -v docker >/dev/null 2>&1 && [[ -f "$PROJECT_DIR/docker-compose.yml" ]]; then
  (cd "$PROJECT_DIR" && docker compose up -d)
fi

echo "✅ Restore complete! Database restored to $TARGET_DB"
