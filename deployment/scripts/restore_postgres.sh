#!/usr/bin/env bash
# Script de restauration d'une sauvegarde compressee (.sql.gz) vers PostgreSQL.

set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Usage : $0 <chemin_fichier_sauvegarde.sql.gz>" >&2
    exit 1
fi

BACKUP_FILE="$1"
CONTAINER_NAME="${POSTGRES_CONTAINER:-bakery_postgres_prod}"
DB_USER="${POSTGRES_USER:-bakery}"
DB_NAME="${POSTGRES_DB:-bakery_db}"

if [ ! -f "$BACKUP_FILE" ]; then
    echo "Erreur : fichier introuvable : ${BACKUP_FILE}" >&2
    exit 1
fi

echo "Restauration de ${BACKUP_FILE} dans la base ${DB_NAME}"
gunzip -c "$BACKUP_FILE" | docker exec -i "$CONTAINER_NAME" psql -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1

echo "Restauration terminee avec succes."

