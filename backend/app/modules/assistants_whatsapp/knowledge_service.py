"""Service de base de connaissances Markdown de l'atelier (chargée à la demande).

Indexe les fiches versionnées du dossier knowledge/ avec mise en cache sur
les dates de modification. Le prompt système ne reçoit que la liste des titres ;
le contenu détaillé d'une fiche n'est chargé que lorsque le LLM ou le moteur
métier en fait la demande.
"""

from dataclasses import dataclass
from pathlib import Path
import re
import threading
import unicodedata

KNOWLEDGE_DIR = Path(__file__).resolve().parent / "knowledge"


@dataclass(frozen=True)
class KnowledgeDocument:
    """Fiche de connaissance indexée en mémoire."""

    slug: str
    title: str
    keywords: tuple[str, ...]
    body: str


_cache_lock = threading.Lock()
_cache_signature: tuple[tuple[str, float], ...] = ()
_cached_docs: list[KnowledgeDocument] = []


def _normalize(text: str) -> str:
    """Supprime les accents et met en minuscules."""
    decomposed = unicodedata.normalize("NFD", text.lower().strip())
    return "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")


def _parse_markdown_doc(path: Path) -> KnowledgeDocument:
    """Extrait titre, mots-clés et corps d'une fiche Markdown."""
    raw = path.read_text(encoding="utf-8").strip()
    title = path.stem.replace("_", " ").capitalize()
    keywords: list[str] = []
    body_lines: list[str] = []

    for line in raw.splitlines():
        stripped = line.strip()
        if stripped.lower().startswith("titre:"):
            title = stripped.split(":", 1)[1].strip() or title
        elif stripped.lower().startswith(("mots-cles:", "mots-clés:", "tags:")):
            raw_kw = stripped.split(":", 1)[1]
            keywords.extend(_normalize(tok) for tok in raw_kw.split(",") if tok.strip())
        else:
            body_lines.append(line)

    body = "\n".join(body_lines).strip()
    return KnowledgeDocument(
        slug=path.stem,
        title=title,
        keywords=tuple(keywords),
        body=body,
    )


def _load_documents(directory: Path | None = None) -> list[KnowledgeDocument]:
    """Charge toutes les fiches Markdown avec invalidation automatique si un fichier change."""
    global _cache_signature, _cached_docs
    target_dir = directory or KNOWLEDGE_DIR
    if not target_dir.exists():
        return []

    md_files = sorted(target_dir.glob("*.md"))
    sig = tuple((f.name, f.stat().st_mtime) for f in md_files)

    if target_dir == KNOWLEDGE_DIR:
        with _cache_lock:
            if sig == _cache_signature and _cached_docs:
                return list(_cached_docs)
            docs = [_parse_markdown_doc(f) for f in md_files]
            _cache_signature = sig
            _cached_docs = docs
            return list(docs)

    return [_parse_markdown_doc(f) for f in md_files]


def list_knowledge_titles(directory: Path | None = None) -> list[str]:
    """Retourne uniquement la liste concise des titres de fiches disponibles."""
    return [doc.title for doc in _load_documents(directory)]


def search_knowledge(
    query: str,
    *,
    top_k: int = 2,
    directory: Path | None = None,
) -> list[KnowledgeDocument]:
    """Recherche les fiches les plus pertinentes par mots-clés normalisés."""
    docs = _load_documents(directory)
    if not docs:
        return []

    norm_query = _normalize(query)
    query_tokens = [tok for tok in re.findall(r"[a-z0-9]+", norm_query) if len(tok) >= 3]
    if not query_tokens:
        return []

    scored: list[tuple[int, KnowledgeDocument]] = []
    for doc in docs:
        score = 0
        norm_title = _normalize(doc.title)
        norm_body = _normalize(doc.body)
        if norm_query in norm_title:
            score += 10
        for kw in doc.keywords:
            if kw and kw in norm_query:
                score += 6
        for tok in query_tokens:
            if tok in norm_title:
                score += 4
            if any(tok in kw for kw in doc.keywords):
                score += 3
            if tok in norm_body:
                score += 1
        if score > 0:
            scored.append((score, doc))

    if not scored:
        return []
    scored.sort(key=lambda item: (-item[0], item[1].slug))
    top_score = scored[0][0]
    filtered = [
        doc
        for idx, (sc, doc) in enumerate(scored[: max(1, top_k)])
        if idx == 0 or (sc >= 4 and sc >= top_score * 0.6)
    ]
    return filtered


def format_knowledge_excerpt(docs: list[KnowledgeDocument]) -> str:
    """Formate les fiches trouvées en texte clair pour la synthèse LLM ou le moteur métier."""
    if not docs:
        return ""
    blocks = [f"{doc.title} :\n{doc.body}" for doc in docs]
    return "\n\n".join(blocks)


def summarize_knowledge_fallback(docs: list[KnowledgeDocument]) -> str:
    """Produit un résumé court (jamais un déversement brut de plusieurs fiches) si la synthèse LLM échoue."""
    if not docs:
        return ""
    doc = docs[0]
    lines = [line.strip() for line in doc.body.splitlines() if line.strip()]
    short_lines = lines[:4]
    return f"Concernant {doc.title.lower()} :\n" + "\n".join(short_lines)

