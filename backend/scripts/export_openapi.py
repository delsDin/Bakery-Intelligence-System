"""Exporte la spécification OpenAPI complète du backend vers un fichier JSON.

Permet de versionner le contrat d'interface du moteur backend et de générer
automatiquement les clients TypeScript et types côté frontend.
"""

import json
from pathlib import Path
import sys

BACKEND_DIR = Path(__file__).resolve().parent.parent
PROJECT_ROOT = BACKEND_DIR.parent
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from app.main import app


def export_openapi_schema(output_path: Path | None = None) -> Path:
    """Génère et écrit le schéma OpenAPI JSON du moteur backend."""
    target = output_path or (PROJECT_ROOT / "documentation" / "openapi.json")
    target.parent.mkdir(parents=True, exist_ok=True)
    schema = app.openapi()
    target.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return target


if __name__ == "__main__":
    exported = export_openapi_schema()
    print(f"OpenAPI exporté vers : {exported}")

