"""Service d'extraction sécurisée d'adresse et de coordonnées GPS depuis un lien cartographique.

Prend en charge uniquement les domaines cartographiques explicitement autorisés
(Google Maps et OpenStreetMap) afin de prévenir tout risque SSRF. Résout les
liens courts (ex. https://maps.app.goo.gl/...), extrait latitude/longitude et
nom de lieu, puis enrichit l'adresse lisible via géocodage inverse Nominatim.
"""

import logging
import re
import threading
import time
from typing import Any
from urllib.parse import parse_qs, unquote_plus, urlparse

import httpx

logger = logging.getLogger("bakery_api")

_NOMINATIM_LOCK = threading.Lock()
_LAST_NOMINATIM_TS: float = 0.0
_NOMINATIM_CACHE: dict[tuple[float, float], str] = {}
_NOMINATIM_CACHE_MAX = 512

URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
AT_COORDS_RE = re.compile(r"@(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)")
BANG_COORDS_RE = re.compile(r"!3d(-?\d+(?:\.\d+)?)!4d(-?\d+(?:\.\d+)?)")
QUERY_COORDS_RE = re.compile(
    r"[?&](?:q|ll|query)=(-?\d+(?:\.\d+)?)(?:%2C|,)(?:\+|%20|\s)*(-?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
PATH_COORDS_RE = re.compile(
    r"/maps/(?:search|place)/(-?\d+(?:\.\d+)?)(?:%2C|,)(?:\+|%20|\s)*(-?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)
OSM_HASH_COORDS_RE = re.compile(r"#map=\d+/(-?\d+(?:\.\d+)?)/(-?\d+(?:\.\d+)?)")
PLACE_SEGMENT_RE = re.compile(r"/maps/place/([^/@?]+)", re.IGNORECASE)

ALLOWED_MAP_HOSTS: frozenset[str] = frozenset(
    {
        "maps.app.goo.gl",
        "goo.gl",
        "g.co",
        "share.google",
        "maps.google.com",
        "www.google.com",
        "google.com",
        "maps.google.fr",
        "www.google.fr",
        "maps.google.bj",
        "www.google.bj",
        "google.bj",
        "maps.apple.com",
        "waze.com",
        "www.waze.com",
        "osm.org",
        "openstreetmap.org",
        "www.openstreetmap.org",
    }
)


def is_allowed_map_url(url: str) -> bool:
    """Vérifie qu'une URL pointe strictement vers un service cartographique autorisé."""
    try:
        parsed = urlparse(url.strip())
    except Exception:
        return False
    if parsed.scheme not in ("http", "https"):
        return False
    host = (parsed.hostname or "").lower()
    if host not in ALLOWED_MAP_HOSTS:
        return False
    if host in ("goo.gl", "google.com", "www.google.com", "www.google.fr", "google.bj", "www.google.bj"):
        if not parsed.path.lower().startswith("/maps"):
            return False
    return True


def extract_allowed_map_url(raw_text: str) -> str | None:
    """Retourne la première URL cartographique autorisée détectée dans un texte."""
    for match in URL_IN_TEXT_RE.finditer(raw_text):
        candidate = match.group(0).rstrip(".,);!?")
        if is_allowed_map_url(candidate):
            return candidate
    return None


def extract_coords_and_place_from_url(url: str) -> tuple[float | None, float | None, str | None]:
    """Extrait (latitude, longitude, nom_de_lieu) depuis une URL Google Maps ou OpenStreetMap."""
    lat: float | None = None
    lon: float | None = None

    for pattern in (BANG_COORDS_RE, AT_COORDS_RE, PATH_COORDS_RE, QUERY_COORDS_RE, OSM_HASH_COORDS_RE):
        m = pattern.search(url)
        if m:
            try:
                cand_lat = float(m.group(1))
                cand_lon = float(m.group(2))
                if -90.0 <= cand_lat <= 90.0 and -180.0 <= cand_lon <= 180.0:
                    lat, lon = cand_lat, cand_lon
                    break
            except ValueError:
                continue

    place_label: str | None = None
    place_match = PLACE_SEGMENT_RE.search(url)
    if place_match:
        decoded = unquote_plus(place_match.group(1)).strip()
        # Ignorer les simples coordonnées brutes comme nom de lieu
        if decoded and not re.match(r"^-?\d+(?:\.\d+)?,\s*-?\d+(?:\.\d+)?$", decoded):
            place_label = decoded[:200]

    return lat, lon, place_label


def reverse_geocode_nominatim(
    lat: float,
    lon: float,
    *,
    timeout_seconds: float = 4.0,
) -> str | None:
    """Effectue un géocodage inverse gratuit (OpenStreetMap Nominatim) avec cache et throttling 1 req/s."""
    global _LAST_NOMINATIM_TS
    cache_key = (round(lat, 4), round(lon, 4))
    cached = _NOMINATIM_CACHE.get(cache_key)
    if cached is not None:
        return cached

    try:
        with _NOMINATIM_LOCK:
            elapsed = time.monotonic() - _LAST_NOMINATIM_TS
            if elapsed < 1.05:
                time.sleep(1.05 - elapsed)
            _LAST_NOMINATIM_TS = time.monotonic()

        with httpx.Client(timeout=timeout_seconds) as client:
            resp = client.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={
                    "format": "jsonv2",
                    "lat": f"{lat:.6f}",
                    "lon": f"{lon:.6f}",
                    "accept-language": "fr",
                    "zoom": "17",
                },
                headers={"User-Agent": "BakeryIntelligenceSystem/1.0 (+mailto:contact@atelier-patisserie.local)"},
            )
            if resp.status_code != 200:
                logger.warning("nominatim_reverse_http_error", extra={"status_code": resp.status_code})
                return None
            data = resp.json()
            addr_obj = data.get("address") if isinstance(data, dict) else None
            resolved: str | None = None
            if isinstance(addr_obj, dict):
                parts: list[str] = []
                for key in ("amenity", "building", "road", "neighbourhood", "suburb", "city_district", "city", "town", "village"):
                    val = str(addr_obj.get(key) or "").strip()
                    if val and val not in parts:
                        parts.append(val)
                if parts:
                    resolved = ", ".join(parts[:4])[:220]
            if not resolved:
                display = str(data.get("display_name") or "").strip() if isinstance(data, dict) else ""
                resolved = display[:220] if display else None
            if resolved:
                if len(_NOMINATIM_CACHE) >= _NOMINATIM_CACHE_MAX:
                    _NOMINATIM_CACHE.pop(next(iter(_NOMINATIM_CACHE)))
                _NOMINATIM_CACHE[cache_key] = resolved
            return resolved
    except Exception as exc:
        logger.warning("nominatim_reverse_failed", extra={"error": type(exc).__name__})
        return None


def _follow_map_redirects(url: str, *, timeout_seconds: float = 5.0) -> str:
    """Suit les redirections d'un lien court cartographique en vérifiant chaque hôte cible."""
    current = url
    try:
        with httpx.Client(timeout=timeout_seconds, follow_redirects=False) as client:
            for _ in range(5):
                if not is_allowed_map_url(current):
                    break
                resp = client.get(
                    current,
                    headers={"User-Agent": "Mozilla/5.0 (compatible; BakeryIntelligenceSystem/1.0)"},
                )
                location = resp.headers.get("location")
                if resp.status_code in (301, 302, 303, 307, 308) and location:
                    next_url = str(httpx.URL(current).join(location))
                    parsed_next = urlparse(next_url)
                    if (parsed_next.hostname or "").lower() == "consent.google.com":
                        cont = parse_qs(parsed_next.query).get("continue", [None])[0]
                        if cont and is_allowed_map_url(cont):
                            current = cont
                            continue
                        break
                    if not is_allowed_map_url(next_url):
                        break
                    current = next_url
                    continue
                break
    except Exception:
        pass
    return current


def resolve_map_link(raw_text: str) -> dict[str, Any] | None:
    """Extrait adresse et coordonnées GPS depuis un lien Google Maps ou OpenStreetMap.

    Retourne None si aucun lien cartographique autorisé n'est présent dans le texte.
    """
    original_url = extract_allowed_map_url(raw_text)
    if original_url is None:
        return None

    lat, lon, place_label = extract_coords_and_place_from_url(original_url)
    resolved_url = original_url

    if lat is None or lon is None:
        resolved_url = _follow_map_redirects(original_url)
        lat, lon, place_label = extract_coords_and_place_from_url(resolved_url)

    geocoded_address: str | None = None
    if lat is not None and lon is not None:
        geocoded_address = reverse_geocode_nominatim(lat, lon)

    if place_label and geocoded_address and place_label.lower() not in geocoded_address.lower():
        display_address = f"{place_label}, {geocoded_address}"[:240]
    elif geocoded_address:
        display_address = geocoded_address
    elif place_label:
        display_address = place_label
    elif lat is not None and lon is not None:
        display_address = f"Position GPS ({lat:.5f}, {lon:.5f})"
    else:
        return {
            "resolved": False,
            "url": original_url,
            "resolved_url": resolved_url,
            "latitude": None,
            "longitude": None,
            "address": None,
        }

    return {
        "resolved": True,
        "url": original_url,
        "resolved_url": resolved_url,
        "latitude": lat,
        "longitude": lon,
        "address": display_address,
    }

