"""Client HTTP sortant unifié basé sur httpx avec timeouts et reprises contrôlées.

Centralise les appels JSON vers les fournisseurs externes (WhatsApp Cloud API,
passerelles Email/SMS et opérateurs Mobile Money) afin de maîtriser les délais
d'attente, la journalisation d'erreurs et les reprises sur pannes transitoires.
"""

import time
from typing import Any

import httpx

RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})


def post_json(
    url: str,
    *,
    payload: dict[str, Any],
    headers: dict[str, str] | None = None,
    timeout_seconds: float = 10.0,
    max_retries: int = 2,
) -> tuple[bool, int | None, dict[str, Any] | None, str | None]:
    """Exécute un POST JSON via httpx avec reprise bornée sur erreurs transitoires.

    Retourne (succes, status_code, corps_json_ou_None, detail_erreur).
    """
    attempts = max(1, max_retries)
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    timeout = httpx.Timeout(timeout_seconds, connect=min(5.0, timeout_seconds))

    last_status: int | None = None
    last_body: dict[str, Any] | None = None
    last_error: str | None = None

    with httpx.Client(timeout=timeout) as client:
        for attempt in range(attempts):
            try:
                resp = client.post(url, json=payload, headers=request_headers)
                last_status = resp.status_code
                try:
                    parsed = resp.json()
                    last_body = parsed if isinstance(parsed, dict) else None
                except Exception:
                    last_body = None

                if 200 <= resp.status_code < 300:
                    return True, resp.status_code, last_body, None

                last_error = f"HTTP {resp.status_code}"
                if resp.status_code not in RETRYABLE_STATUS_CODES:
                    break
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"Erreur réseau HTTP : {str(exc)[:240]}"
            except Exception as exc:
                last_error = f"Erreur HTTP : {str(exc)[:240]}"
                break

            if attempt + 1 < attempts:
                time.sleep(0.25 * (attempt + 1))

    return False, last_status, last_body, last_error or "Échec de l'appel HTTP sortant"

