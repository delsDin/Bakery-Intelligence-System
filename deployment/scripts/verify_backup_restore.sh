#!/usr/bin/env bash
# Verifie automatiquement qu'une sauvegarde PostgreSQL (.sql.gz) est restaurable
# en la chargeant dans une base temporaire isolee puis en la supprimant.

set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Usage : $0 <chemin_sauvegarde.sql.gz>" >&2
    exit 1
fi

BACKUP_FILE="$1"
CONTAINER_NAME="${POSTGRES_CONTAINER:-bakery_postgres_prod}"
DB_USER="${POSTGRES_USER:-bakery}"
TEMP_DB="bakery_restore_verify_$(date -u +%s)"

if [ ! -f "$BACKUP_FILE" ] || ! gzip -t "$BACKUP_FILE"; then
    echo "Erreur : archive introuvable ou corrompue : ${BACKUP_FILE}" >&2
    exit 1
fi

cleanup() {
    docker exec "$CONTAINER_NAME" psql -U "$DB_USER" -d postgres -c "DROP DATABASE IF EXISTS ${TEMP_DB};" >/dev/null 2>&1 || true
}
trap cleanup EXIT

echo "Creation de la base temporaire ${TEMP_DB}"
docker exec "$CONTAINER_NAME" psql -U "$DB_USER" -d postgres -v ON_ERROR_STOP=1 -c "CREATE DATABASE ${TEMP_DB};"

echo "Test de restauration de ${BACKUP_FILE}"
gunzip -c "$BACKUP_FILE" | docker exec -i "$CONTAINER_NAME" psql -U "$DB_USER" -d "$TEMP_DB" -v ON_ERROR_STOP=1 >/dev/null

echo "Verification des tables essentielles"
docker exec "$CONTAINER_NAME" psql -U "$DB_USER" -d "$TEMP_DB" -v ON_ERROR_STOP=1 -c "SELECT count(*) FROM alembic_version; SELECT count(*) FROM users; SELECT count(*) FROM orders;" >/dev/null

echo "Verification reussie : la sauvegarde ${BACKUP_FILE} est restaurable."

