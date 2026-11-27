"""Hybrid retrieval over the ``chunks`` table (BM25 + cosine).

The demo must work offline and deterministically, so retrieval mixes two cheap
signals that complement each other:

* **BM25** over Chinese character bigrams — exact-ish lexical recall, no external
  tokenizer/dependency, works even if every stored vector is a hash vector;
* **cosine similarity** over the stored embeddings — semantic recall once a real
  embedding endpoint is configured (hash vectors still add a lexical signal).

Scores are normalised and blended 50/50, then an optional :mod:`rerank` stage
reorders the shortlist.  ``ensure_book_index`` rebuilds a ``(book, character)``
namespace only when the source content fingerprint changes, using the generic
repository (no schema changes, no direct SQL writes beyond ``chunks`` rows).
"""

from __future__ import annotations

import json
import logging
import math
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from ..config import Settings, get_settings
from ..storage.db import Storage
from .chunker import CHUNK_KINDS, INDEX_KIND, build_chunk_specs, namespace_for, namespace_prefix
from .embed import embed_texts, tokenize
from .rerank import RerankedItem, rerank_candidates

logger = logging.getLogger("storycast.rag.store")

BM25_K1 = 1.5
BM25_B = 0.75
COSINE_WEIGHT = 0.5
BM25_WEIGHT = 0.5
#: A grounded chunk must reach this blended score; below it a strict dialogue turn
#: asks a clarifying question instead of letting the character invent an answer.
EVIDENCE_MIN_SCORE = 0.12
DEFAULT_TOP_K = 6


@dataclass
class RetrievedChunk:
    """One retrieved chunk plus the scores that produced its rank."""

    chunk_id: str
    namespace: str
    ref_type: str
    ref_id: str
    text: str
    score: float
    meta: dict[str, Any] = field(default_factory=dict)
    embedding: list[float] = field(default_factory=list)
    before_score: float = 0.0
    lexical_score: float = 0.0

    @property
    def kind(self) -> str:
        return str(self.meta.get("kind") or "")

    def as_citation(self, *, quote_limit: int = 80) -> dict[str, Any]:
        """Serialise to the API ``Citation`` shape (clipped quote + rounded score)."""
        quote = self.text[:quote_limit] if quote_limit > 0 else self.text
        return {
            "ref_type": self.ref_type,
            "ref_id": self.ref_id,
            "quote": quote,
            "score": round(float(self.score), 4),
        }


# ---------------------------------------------------------------------------
# index maintenance
# ---------------------------------------------------------------------------


def _marker_namespace(book_id: str, character_id: str) -> str:
    return f"{namespace_prefix(book_id, character_id)}:{INDEX_KIND}"


def _load_chunks(storage: Storage, book_id: str, character_id: str) -> list[dict[str, Any]]:
    """All non-marker chunks of one ``(book, character)`` namespace family."""
    prefix = namespace_prefix(book_id, character_id) + ":"
    marker = _marker_namespace(book_id, character_id)
    rows = storage.find("chunks", {"book_id": book_id})
    return [
        row
        for row in rows
        if str(row.get("namespace", "")).startswith(prefix) and row.get("namespace") != marker
    ]


def index_marker(storage: Storage, book_id: str, character_id: str) -> dict[str, Any] | None:
    """Return the marker chunk that records the current source fingerprint."""
    return storage.find_one("chunks", {"namespace": _marker_namespace(book_id, character_id)})


def _delete_index(storage: Storage, book_id: str, character_id: str) -> None:
    for kind in (*CHUNK_KINDS, INDEX_KIND):
        storage.delete_where("chunks", {"namespace": namespace_for(book_id, character_id, kind)})


async def ensure_book_index(
    storage: Storage | str,
    book_id: str | None = None,
    character_id: str | None = None,
    *,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Ensure the chunk index for ``(book, character)`` exists and is fresh.

    Args:
        storage: Generic repository (read/write of ``chunks`` only).  For convenience
            a book id may be passed instead (``ensure_book_index(book_id,
            character_id)``), in which case the process-wide storage is used.
        book_id: Book that owns the character.
        character_id: Character whose memory is indexed.
        settings: Optional settings override (embedding provider/dimension).

    Returns:
        ``{"rebuilt": bool, "chunks": int, "fingerprint": str, "embedded": str,
        "counts": dict}`` — ``rebuilt`` is ``False`` when the content hash and chunk
        count still match, which keeps repeated chat turns cheap.

    Raises:
        ValueError: if the book or character does not exist / does not belong together.
    """
    settings = settings or get_settings()
    if isinstance(storage, str):
        # Convenience overload: ensure_book_index(book_id, character_id).
        if character_id is None and book_id is not None:
            character_id = book_id
        book_id = storage
        from ..storage.db import get_storage

        storage = get_storage(settings)
    if not book_id or not character_id:
        raise ValueError("ensure_book_index requires both book_id and character_id")
    build = build_chunk_specs(storage, book_id, character_id)
    marker = index_marker(storage, book_id, character_id)
    existing = _load_chunks(storage, book_id, character_id)
    marker_meta = dict((marker or {}).get("meta_json") or {})
    if (
        marker_meta.get("fingerprint") == build.fingerprint
        and len(existing) == build.total
        and existing
    ):
        return {
            "rebuilt": False,
            "chunks": len(existing),
            "fingerprint": build.fingerprint,
            "embedded": "cached",
            "counts": marker_meta.get("counts", {}),
        }

    texts = [spec.text for spec in build.specs]
    vectors = await embed_texts(texts, settings=settings)
    if len(vectors) != len(texts):  # pragma: no cover - embed contract guarantees it
        raise RuntimeError("embedding count mismatch while indexing dialogue chunks")

    _delete_index(storage, book_id, character_id)
    for spec, vector in zip(build.specs, vectors, strict=True):
        storage.insert(
            "chunks",
            {
                "namespace": spec.namespace,
                "book_id": book_id,
                "ref_type": spec.ref_type,
                "ref_id": spec.ref_id,
                "text": spec.text,
                "embedding_json": vector,
                "meta_json": {**spec.meta, "character_id": character_id, "fingerprint": build.fingerprint},
            },
        )
    storage.insert(
        "chunks",
        {
            "namespace": _marker_namespace(book_id, character_id),
            "book_id": book_id,
            "ref_type": INDEX_KIND,
            "ref_id": character_id,
            "text": build.fingerprint,
            "embedding_json": [],
            "meta_json": {
                "kind": INDEX_KIND,
                "character_id": character_id,
                "book_id": book_id,
                "fingerprint": build.fingerprint,
                "chunks": build.total,
                "counts": build.counts,
            },
        },
    )
    return {
        "rebuilt": True,
        "chunks": build.total,
        "fingerprint": build.fingerprint,
        "embedded": _embedded_provider_name(settings),
        "counts": build.counts,
    }


def _embedded_provider_name(settings: Settings) -> str:
    from .embed import embedding_provider_status

    return str(embedding_provider_status(settings).get("name", "hash"))


# ---------------------------------------------------------------------------
# scoring
# ---------------------------------------------------------------------------


def bm25_scores(
    query_tokens: list[str],
    document_tokens: list[list[str]],
    *,
    k1: float = BM25_K1,
    b: float = BM25_B,
) -> list[float]:
    """OKAPI BM25 over in-memory token lists (deterministic, no corpus dependency)."""
    count = len(document_tokens)
    if count == 0 or not query_tokens:
        return [0.0] * count
    document_frequency: Counter[str] = Counter()
    for tokens in document_tokens:
        document_frequency.update(set(tokens))
    avg_length = sum(len(tokens) for tokens in document_tokens) / count or 1.0
    unique_query = list(dict.fromkeys(query_tokens))
    scores: list[float] = []
    for tokens in document_tokens:
        length = len(tokens) or 1
        term_frequency = Counter(tokens)
        score = 0.0
        for term in unique_query:
            frequency = term_frequency.get(term, 0)
            if not frequency:
                continue
            df = document_frequency.get(term, 0)
            idf = math.log(1.0 + (count - df + 0.5) / (df + 0.5))
            denominator = frequency + k1 * (1.0 - b + b * length / avg_length)
            score += idf * frequency * (k1 + 1.0) / denominator
        scores.append(score)
    return scores


def cosine_scores(query_vector: list[float], document_vectors: list[list[float]]) -> list[float]:
    """Cosine similarity for already-normalised or raw vectors (zero-safe)."""
    query_norm = math.sqrt(sum(value * value for value in query_vector))
    if query_norm <= 0.0:
        return [0.0] * len(document_vectors)
    scores: list[float] = []
    for vector in document_vectors:
        doc_norm = math.sqrt(sum(value * value for value in vector))
        if doc_norm <= 0.0:
            scores.append(0.0)
            continue
        dot = sum(left * right for left, right in zip(query_vector, vector, strict=False))
        scores.append(dot / (query_norm * doc_norm))
    return scores


def _normalise(values: list[float]) -> list[float]:
    maximum = max(values) if values else 0.0
    if maximum <= 0.0:
        return [0.0] * len(values)
    return [max(0.0, value) / maximum for value in values]


def _load_embedding(row: dict[str, Any]) -> list[float]:
    raw = row.get("embedding_json")
    if isinstance(raw, list):
        return [float(value) for value in raw if isinstance(value, (int, float))]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
            return [float(value) for value in parsed if isinstance(value, (int, float))]
        except json.JSONDecodeError:  # pragma: no cover - corrupt row
            return []
    return []


# ---------------------------------------------------------------------------
# retrieval
# ---------------------------------------------------------------------------


async def retrieve(
    storage: Storage,
    query: str,
    *,
    book_id: str,
    character_id: str,
    top_k: int | None = None,
    settings: Settings | None = None,
) -> list[RetrievedChunk]:
    """Hybrid search inside one ``(book, character)`` namespace family.

    Args:
        storage: Generic repository.
        query: Teacher/child utterance (Chinese is expected but not required).
        book_id: Book scope.
        character_id: Character scope (its bible + plot + line chunks).
        top_k: Number of results; defaults to ``settings.rag_top_k``.
        settings: Optional settings override.

    Returns:
        Up to ``top_k`` chunks, best first, each carrying its blended score, the
        pre-rerank score and the lexical rerank score.  Empty when nothing is indexed.
    """
    settings = settings or get_settings()
    limit = max(1, int(top_k or settings.rag_top_k or DEFAULT_TOP_K))
    rows = _load_chunks(storage, book_id, character_id)
    if not rows:
        return []

    query = str(query or "").strip()
    query_vector = (await embed_texts([query], settings=settings))[0] if query else []
    query_tokens = tokenize(query)
    document_tokens = [tokenize(str(row.get("text") or "")) for row in rows]
    bm25_raw = bm25_scores(query_tokens, document_tokens)
    cosine_raw = cosine_scores(query_vector, [_load_embedding(row) for row in rows])
    bm25_norm = _normalise(bm25_raw)
    blended = [
        BM25_WEIGHT * bm25 + COSINE_WEIGHT * max(0.0, cosine)
        for bm25, cosine in zip(bm25_norm, cosine_raw, strict=True)
    ]

    candidates: list[RetrievedChunk] = []
    for index, row in enumerate(rows):
        score = round(blended[index], 6)
        candidates.append(
            RetrievedChunk(
                chunk_id=str(row.get("id") or ""),
                namespace=str(row.get("namespace") or ""),
                ref_type=str(row.get("ref_type") or ""),
                ref_id=str(row.get("ref_id") or ""),
                text=str(row.get("text") or ""),
                score=score,
                meta=dict(row.get("meta_json") or {}),
                embedding=_load_embedding(row),
                before_score=score,
            )
        )

    candidates.sort(key=lambda chunk: (-chunk.score, chunk.ref_type, chunk.ref_id, chunk.chunk_id))
    shortlist_size = max(limit * 3, limit)
    shortlist = candidates[:shortlist_size]

    if settings.rag_rerank and shortlist:
        reranked: list[RerankedItem] = await rerank_candidates(
            query, shortlist, top_k=limit, settings=settings
        )
        if reranked:
            results: list[RetrievedChunk] = []
            for item in reranked:
                chunk = item.chunk
                chunk.before_score = round(item.before_score, 6)
                chunk.lexical_score = round(item.lexical_score, 6)
                chunk.score = round(item.score, 6)
                results.append(chunk)
            return results

    return [chunk for chunk in shortlist[:limit]]


def has_evidence(results: list[RetrievedChunk], *, threshold: float = EVIDENCE_MIN_SCORE) -> bool:
    """Whether retrieval found at least one chunk strong enough to ground a reply.

    The check deliberately uses the *pre-rerank* hybrid score and the lexical score
    instead of the final rerank score: the lexical fallback normalises against the
    shortlist maximum, which would otherwise inflate a uniformly weak shortlist into
    "evidence" for an unrelated question.
    """
    for chunk in results:
        relevance = max(float(chunk.before_score), float(chunk.lexical_score))
        if relevance >= threshold:
            return True
    return False


__all__ = [
    "BM25_B",
    "BM25_K1",
    "DEFAULT_TOP_K",
    "EVIDENCE_MIN_SCORE",
    "RetrievedChunk",
    "bm25_scores",
    "cosine_scores",
    "ensure_book_index",
    "has_evidence",
    "index_marker",
    "retrieve",
    "tokenize",
]
