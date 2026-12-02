#!/usr/bin/env bash
# Script de sauvegarde quotidienne compressee de PostgreSQL avec rotation 14 jours
# et synchronisation externe optionnelle via rclone.

set -euo pipefail

CONTAINER_NAME="${POSTGRES_CONTAINER:-bakery_postgres_prod}"
DB_USER="${POSTGRES_USER:-bakery}"
DB_NAME="${POSTGRES_DB:-bakery_db}"
BACKUP_DIR="${BACKUP_DIR:-$(cd "$(dirname "$0")/.." && pwd)/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
RCLONE_REMOTE="${RCLONE_REMOTE:-}"

mkdir -p "$BACKUP_DIR"

TIMESTAMP="$(date -u +"%Y%m%d_%H%M%S")"
BACKUP_FILE="${BACKUP_DIR}/bakery_${TIMESTAMP}.sql.gz"

echo "Debut de la sauvegarde PostgreSQL vers ${BACKUP_FILE}"
docker exec "$CONTAINER_NAME" pg_dump -U "$DB_USER" -d "$DB_NAME" --no-owner --no-acl | gzip -9 > "$BACKUP_FILE"

if [ ! -s "$BACKUP_FILE" ]; then
    echo "Erreur : le fichier de sauvegarde est vide." >&2
    rm -f "$BACKUP_FILE"
    exit 1
fi

# Rotation locale des sauvegardes de plus de RETENTION_DAYS jours
find "$BACKUP_DIR" -type f -name "bakery_*.sql.gz" -mtime +"$RETENTION_DAYS" -delete

# Copie hors VPS si un stockage distant rclone est configure
if [ -n "$RCLONE_REMOTE" ]; then
    echo "Synchronisation hors VPS vers ${RCLONE_REMOTE}"
    rclone copy "$BACKUP_FILE" "$RCLONE_REMOTE"
fi

echo "Sauvegarde terminee avec succes : ${BACKUP_FILE}"

