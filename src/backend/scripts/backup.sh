#!/usr/bin/env bash
# Automated local backup for OpenStrap TimescaleDB + immutable raw archive.
# Designed to run via cron or systemd timer on a self-hosted Linux server.
#
# Usage:
#   ./backup.sh [/path/to/.env]
#
# Recommended off-host pull (over Tailscale / SSH):
#   rsync -avz --delete <user>@<host>:<remote-backup-dir>/ ~/Backups/openstrap/

set -euo pipefail
umask 077

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
DEFAULT_ENV_FILE="${SCRIPT_DIR}/../../../.env"
if [[ ! -f "$DEFAULT_ENV_FILE" && -f "./.env" ]]; then
  DEFAULT_ENV_FILE="./.env"
fi

ENV_FILE="${1:-$DEFAULT_ENV_FILE}"
if [[ -f "$ENV_FILE" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "$ENV_FILE"
  set +a
fi

DB_CONTAINER="${WHOOP_DB_CONTAINER:-whoop-db}"
DB_NAME="${WHOOP_DB_NAME:-whoop}"
DB_USER="${WHOOP_DB_USER:-whoop}"
DATA_ROOT="${WHOOP_DATA_ROOT:-./data}"
BACKUP_ROOT="${WHOOP_BACKUP_ROOT:-./backups}"
RETENTION_DAYS="${WHOOP_BACKUP_RETENTION_DAYS:-14}"

STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
DB_BACKUP_DIR="${BACKUP_ROOT}/db"
RAW_BACKUP_DIR="${BACKUP_ROOT}/raw"
DUMP_FILE="${DB_BACKUP_DIR}/whoop_${STAMP}.dump"

trap 'rm -f "${DUMP_FILE}.tmp"' EXIT

mkdir -p "$DB_BACKUP_DIR" "$RAW_BACKUP_DIR"

# 1. Compressed logical dump of TimescaleDB (custom format for fast selective restore)
docker exec "$DB_CONTAINER" pg_dump -U "$DB_USER" -d "$DB_NAME" -Fc > "${DUMP_FILE}.tmp"
if [[ ! -s "${DUMP_FILE}.tmp" ]]; then
  echo "ERROR: pg_dump produced an empty file" >&2
  rm -f "${DUMP_FILE}.tmp"
  exit 1
fi
mv "${DUMP_FILE}.tmp" "$DUMP_FILE"
sha256sum "$DUMP_FILE" > "${DUMP_FILE}.sha256"

# 2. Mirror immutable raw BLE batches (uses rsync if installed, falls back to cp -a)
if [[ -d "${DATA_ROOT}/raw" ]]; then
  if command -v rsync >/dev/null 2>&1; then
    rsync -a --delete "${DATA_ROOT}/raw/" "${RAW_BACKUP_DIR}/"
  else
    cp -a "${DATA_ROOT}/raw/." "${RAW_BACKUP_DIR}/"
  fi
fi

# 3. Prune old DB dumps beyond retention window (raw archive is kept intact)
find "$DB_BACKUP_DIR" -type f -name "whoop_*.dump*" -mtime +"$RETENTION_DAYS" -delete

echo "[$(date -u +%FT%TZ)] Backup completed: ${DUMP_FILE}"
