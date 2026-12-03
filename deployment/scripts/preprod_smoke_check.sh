#!/usr/bin/env bash
set -euo pipefail

# Script non destructif de verification preproduction / post-deploiement.
# Usage :
#   BASE_URL="https://api.example.com" ADMIN_EMAIL="..." ADMIN_PASSWORD="..." ./deployment/scripts/preprod_smoke_check.sh

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"

echo "[1/4] Verification de la sonde /health sur ${BASE_URL}"
HEALTH_BODY=$(curl -fsS "${BASE_URL}/health")
echo "Reponse /health : ${HEALTH_BODY}"
echo "${HEALTH_BODY}" | grep -q '"status":"ok"'

echo "[2/4] Verification des en-tetes de securite HTTP"
HEADERS=$(curl -fsSI "${BASE_URL}/health")
echo "${HEADERS}" | grep -qi "x-content-type-options: nosniff"
echo "${HEADERS}" | grep -qi "x-frame-options: DENY"

echo "[3/4] Verification du catalogue des modules actifs"
MODULES_BODY=$(curl -fsS "${BASE_URL}/api/modules")
echo "${MODULES_BODY}" | grep -q '"core_auth"'

if [ -n "${ADMIN_EMAIL:-}" ] && [ -n "${ADMIN_PASSWORD:-}" ]; then
  echo "[4/4] Verification authentifiee des metriques operationnelles (/api/system/metrics)"
  TOKEN=$(curl -fsS -X POST "${BASE_URL}/api/auth/staff/login" \
    -H "Content-Type: application/json" \
    -d "{\"email\":\"${ADMIN_EMAIL}\",\"password\":\"${ADMIN_PASSWORD}\"}" \
    | python3 -c "import sys, json; print(json.load(sys.stdin)['access_token'])")
  METRICS_BODY=$(curl -fsS "${BASE_URL}/api/system/metrics" -H "Authorization: Bearer ${TOKEN}")
  echo "Metriques : ${METRICS_BODY}"
  echo "${METRICS_BODY}" | grep -q '"http_requests_total"'
else
  echo "[4/4] Etape authentifiee ignoree (definir ADMIN_EMAIL et ADMIN_PASSWORD pour verifier /api/system/metrics)."
fi

echo "Recette smoke check reussie."
echo "Pensez egalement a valider la sauvegarde/restauration via : ./deployment/scripts/verify_backup_restore.sh"

