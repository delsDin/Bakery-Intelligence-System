"""Script d'exécution périodique des calculs analytiques et prédictifs.

Destiné à être planifié par cron sur le serveur afin de rafraîchir les tables
de segmentation RFM et de prévision des ventes sans bloquer les requêtes HTTP.
"""

from pathlib import Path
import json
import sys

# Ajoute le dossier backend au chemin Python pour réutiliser les modèles et services
PROJECT_ROOT = Path(__file__).resolve().parent.parent
BACKEND_DIR = PROJECT_ROOT / "backend"
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.core.database import SessionLocal
from app.core.retention import run_data_retention_policy
from app.modules.analytics_ml import ml_service


def run_batch(horizon_days: int = 7) -> dict[str, object]:
    """Exécute la mise à jour des segments RFM, prévisions, évaluations réelles et rétention."""
    with SessionLocal() as db:
        segments = ml_service.compute_rfm_segments(db=db, persist=True)
        evaluations = ml_service.evaluate_matured_forecasts(db=db, persist=True)
        forecasts = ml_service.forecast_product_sales(db=db, horizon_days=horizon_days, persist=True)
        retention = run_data_retention_policy(db=db, dry_run=False)
    return {
        "segments_updated": len(segments),
        "forecasts_evaluated": evaluations["evaluated_count"],
        "forecasts_updated": len(forecasts),
        "horizon_days": horizon_days,
        "retention": retention["affected"],
    }


if __name__ == "__main__":
    summary = run_batch()
    print(json.dumps(summary, ensure_ascii=False))

