#!/usr/bin/env bash
# Script de sauvegarde quotidienne compressee de PostgreSQL (restaurable sur base
# existante via --clean --if-exists) et du dossier media (/app/media), avec
# verification d'integrite, rotation locale et synchronisation rclone optionnelle.

set -euo pipefail

CONTAINER_NAME="${POSTGRES_CONTAINER:-bakery_postgres_prod}"
BACKEND_CONTAINER="${BACKEND_CONTAINER:-bakery_backend_prod}"
DB_USER="${POSTGRES_USER:-bakery}"
DB_NAME="${POSTGRES_DB:-bakery_db}"
BACKUP_DIR="${BACKUP_DIR:-$(cd "$(dirname "$0")/.." && pwd)/backups}"
RETENTION_DAYS="${RETENTION_DAYS:-14}"
RCLONE_REMOTE="${RCLONE_REMOTE:-}"
INCLUDE_MEDIA="${INCLUDE_MEDIA:-true}"

mkdir -p "$BACKUP_DIR"

TIMESTAMP="$(date -u +"%Y%m%d_%H%M%S")"
BACKUP_FILE="${BACKUP_DIR}/bakery_${TIMESTAMP}.sql.gz"
MEDIA_FILE="${BACKUP_DIR}/bakery_media_${TIMESTAMP}.tar.gz"

echo "Debut de la sauvegarde PostgreSQL vers ${BACKUP_FILE}"
docker exec "$CONTAINER_NAME" pg_dump \
    -U "$DB_USER" \
    -d "$DB_NAME" \
    --clean \
    --if-exists \
    --no-owner \
    --no-acl \
    | gzip -9 > "$BACKUP_FILE"

if [ ! -s "$BACKUP_FILE" ] || ! gzip -t "$BACKUP_FILE"; then
    echo "Erreur : la sauvegarde PostgreSQL est vide ou corrompue." >&2
    rm -f "$BACKUP_FILE"
    exit 1
fi

if [ "$INCLUDE_MEDIA" = "true" ] && docker ps --format '{{.Names}}' | grep -qx "$BACKEND_CONTAINER"; then
    echo "Sauvegarde du volume media vers ${MEDIA_FILE}"
    docker exec "$BACKEND_CONTAINER" tar -czf - -C /app media > "$MEDIA_FILE"
    if [ ! -s "$MEDIA_FILE" ] || ! gzip -t "$MEDIA_FILE"; then
        echo "Erreur : l'archive media est vide ou corrompue." >&2
        rm -f "$MEDIA_FILE"
        exit 1
    fi
fi

# Rotation locale des sauvegardes de plus de RETENTION_DAYS jours
find "$BACKUP_DIR" -type f -name "bakery_*.sql.gz" -mtime +"$RETENTION_DAYS" -delete
find "$BACKUP_DIR" -type f -name "bakery_media_*.tar.gz" -mtime +"$RETENTION_DAYS" -delete

# Copie hors VPS si un stockage distant rclone est configure
if [ -n "$RCLONE_REMOTE" ]; then
    echo "Synchronisation hors VPS vers ${RCLONE_REMOTE}"
    rclone copy "$BACKUP_FILE" "$RCLONE_REMOTE"
    if [ -f "$MEDIA_FILE" ]; then
        rclone copy "$MEDIA_FILE" "$RCLONE_REMOTE"
    fi
fi

echo "Sauvegarde terminee avec succes : ${BACKUP_FILE}"
