#!/usr/bin/env bash
# Script de restauration d'une sauvegarde PostgreSQL (.sql.gz) et optionnellement
# d'une archive media (.tar.gz) apres controle d'integrite gzip.

set -euo pipefail

if [ $# -lt 1 ]; then
    echo "Usage : $0 <chemin_sauvegarde.sql.gz> [--media <chemin_media.tar.gz>]" >&2
    exit 1
fi

BACKUP_FILE="$1"
shift

MEDIA_FILE=""
while [ $# -gt 0 ]; do
    case "$1" in
        --media)
            MEDIA_FILE="${2:-}"
            shift 2
            ;;
        *)
            echo "Option inconnue : $1" >&2
            exit 1
            ;;
    esac
done

CONTAINER_NAME="${POSTGRES_CONTAINER:-bakery_postgres_prod}"
BACKEND_CONTAINER="${BACKEND_CONTAINER:-bakery_backend_prod}"
DB_USER="${POSTGRES_USER:-bakery}"
DB_NAME="${TARGET_DB:-${POSTGRES_DB:-bakery_db}}"

if [ ! -f "$BACKUP_FILE" ]; then
    echo "Erreur : fichier introuvable : ${BACKUP_FILE}" >&2
    exit 1
fi

if ! gzip -t "$BACKUP_FILE"; then
    echo "Erreur : l'archive SQL est corrompue : ${BACKUP_FILE}" >&2
    exit 1
fi

echo "Restauration de ${BACKUP_FILE} dans la base ${DB_NAME}"
gunzip -c "$BACKUP_FILE" | docker exec -i "$CONTAINER_NAME" psql -U "$DB_USER" -d "$DB_NAME" -v ON_ERROR_STOP=1

if [ -n "$MEDIA_FILE" ]; then
    if [ ! -f "$MEDIA_FILE" ] || ! gzip -t "$MEDIA_FILE"; then
        echo "Erreur : archive media introuvable ou corrompue : ${MEDIA_FILE}" >&2
        exit 1
    fi
    echo "Restauration des medias depuis ${MEDIA_FILE}"
    cat "$MEDIA_FILE" | docker exec -i "$BACKEND_CONTAINER" tar -xzf - -C /app
fi

echo "Restauration terminee avec succes."
