"""Optional second-stage rerank with a deterministic lexical fallback.

The rerank service is configured purely through environment variables (matching the
deployment notes: ``RERANK_BASE_URL`` / ``RERANK_MODEL_NAME`` / ``RERANK_API_KEY``):

* when a base URL is configured and the app is not fully offline, the shortlist is
  posted to the endpoint (tries ``/rerank`` then ``/v1/rerank``, short timeout);
* on any error — or when no endpoint is configured — a **lexical** reranker takes
  over: query-bigram coverage + phrase containment.  This keeps ranking
  deterministic and usable with zero external services.

Both paths return the *before* (hybrid) score and the *after* score so the trace /
docs can explain why an order changed.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from typing import Any, Protocol

import httpx

from ..config import Settings, get_settings
from .embed import tokenize

logger = logging.getLogger("storycast.rag.rerank")

RERANK_TIMEOUT_S = 3.0
_HTTP_DISABLED = False
_WARNED = False
_LAST_ERROR = ""
LEXICAL_BLEND = 0.7
BEFORE_BLEND = 0.3


class RerankableChunk(Protocol):
    """Minimal duck-typed interface accepted by :func:`rerank_candidates`."""

    text: str
    score: float


@dataclass
class RerankedItem:
    """A shortlisted chunk with its pre/post rerank scores."""

    chunk: Any
    before_score: float
    score: float
    lexical_score: float = 0.0


def _env(name: str) -> str:
    value = os.environ.get(name)
    return value.strip() if value and value.strip() else ""


def _config() -> tuple[str, str, str]:
    return _env("RERANK_BASE_URL"), _env("RERANK_MODEL_NAME"), _env("RERANK_API_KEY")


def _endpoints(base: str) -> list[str]:
    base = base.rstrip("/")
    candidates: list[str] = []
    if base.endswith("/rerank"):
        return [base]
    if base.endswith("/v1"):
        return [base + "/rerank"]
    candidates.append(base + "/rerank")
    candidates.append(base + "/v1/rerank")
    return candidates


def _lexical_score(query: str, text: str) -> float:
    """Deterministic word/bigram overlap score in ``[0, 1]``."""
    query_tokens = list(dict.fromkeys(tokenize(query)))
    if not query_tokens:
        return 0.0
    text_tokens = set(tokenize(text))
    coverage = sum(1 for token in query_tokens if token in text_tokens) / len(query_tokens)
    haystack = (text or "").lower()
    needle = (query or "").strip().lower()
    phrase = 0.0
    if needle and needle in haystack:
        phrase = 1.0
    elif len(needle) >= 4 and needle[:4] in haystack:
        phrase = 0.5
    return min(1.0, 0.7 * coverage + 0.3 * phrase)


def _normalise_scores(scores: list[float]) -> list[float]:
    if not scores:  # pragma: no cover - defensive
        return []
    low, high = min(scores), max(scores)
    if low >= 0.0 and high <= 1.0:
        return [max(0.0, min(1.0, score)) for score in scores]
    if high - low <= 1e-12:
        return [0.0 for _ in scores]
    return [(score - low) / (high - low) for score in scores]


def _parse_http_scores(payload: dict[str, Any], size: int) -> list[float]:
    """Extract an aligned score list from the common rerank response shapes."""
    results = payload.get("results")
    if results is None:
        results = payload.get("data")
    if isinstance(results, list) and results:
        scores = [0.0] * size
        for rank, item in enumerate(results):
            if not isinstance(item, dict):
                continue
            index = item.get("index")
            if not isinstance(index, int) or not (0 <= index < size):
                index = rank
            raw = item.get("relevance_score", item.get("score"))
            try:
                scores[index] = float(raw)
            except (TypeError, ValueError):
                scores[index] = 0.0
        return scores
    raw_scores = payload.get("scores")
    if isinstance(raw_scores, list) and len(raw_scores) == size:
        try:
            return [float(score) for score in raw_scores]
        except (TypeError, ValueError):
            return [0.0] * size
    return [0.0] * size


async def _http_rerank(query: str, texts: list[str], base: str, model: str, api_key: str) -> list[float]:
    """Call the configured rerank endpoint; raises on any failure."""
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    body: dict[str, Any] = {
        "model": model or "reranker",
        "query": query,
        "documents": texts,
        "top_n": len(texts),
    }
    last_error: Exception | None = None
    async with httpx.AsyncClient(timeout=httpx.Timeout(RERANK_TIMEOUT_S, connect=1.5)) as client:
        for endpoint in _endpoints(base):
            try:
                response = await client.post(endpoint, headers=headers, json=body)
                if response.status_code >= 400:
                    last_error = RuntimeError(f"HTTP {response.status_code} from {endpoint}")
                    continue
                return _normalise_scores(_parse_http_scores(response.json(), len(texts)))
            except (httpx.HTTPError, ValueError, RuntimeError) as exc:
                last_error = exc
                continue
    raise RuntimeError(f"rerank endpoint unavailable: {last_error}")


def _disable_http(reason: str) -> None:
    global _HTTP_DISABLED, _WARNED, _LAST_ERROR
    _HTTP_DISABLED = True
    _LAST_ERROR = reason[:200]
    if not _WARNED:
        _WARNED = True
        logger.warning("rerank endpoint unavailable (%s); using lexical rerank", reason)


async def rerank_candidates(
    query: str,
    chunks: list[Any],
    *,
    top_k: int | None = None,
    settings: Settings | None = None,
) -> list[RerankedItem]:
    """Rerank a shortlist, with HTTP when configured and lexical otherwise.

    Args:
        query: User utterance used for relevance.
        chunks: Objects exposing ``text`` and ``score`` (usually ``RetrievedChunk``).
        top_k: Optional result cap.
        settings: Settings override; ``settings.rag_rerank`` gates the stage.

    Returns:
        Reranked items, best first.  ``before_score`` is the hybrid score,
        ``score`` the post-rerank score and ``lexical_score`` the fallback signal.
    """
    if not chunks:
        return []
    settings = settings or get_settings()
    limit = max(1, int(top_k or settings.rag_top_k or len(chunks)))
    texts = [str(getattr(chunk, "text", "") or "") for chunk in chunks]
    before = [float(getattr(chunk, "score", 0.0) or 0.0) for chunk in chunks]
    max_before = max(before) if before else 0.0
    before_norm = [value / max_before if max_before > 0 else 0.0 for value in before]
    lexical = [_lexical_score(query, text) for text in texts]

    http_scores: list[float] | None = None
    base, model, api_key = _config()
    if base and not settings.offline and not _HTTP_DISABLED:
        try:
            http_scores = await _http_rerank(query, texts, base, model, api_key)
        except Exception as exc:  # noqa: BLE001 - rerank is strictly optional
            _disable_http(f"{type(exc).__name__}: {exc}")

    items: list[RerankedItem] = []
    for index, chunk in enumerate(chunks):
        if http_scores is not None:
            after = max(0.0, min(1.0, http_scores[index]))
        else:
            after = min(1.0, LEXICAL_BLEND * lexical[index] + BEFORE_BLEND * before_norm[index])
        items.append(
            RerankedItem(
                chunk=chunk,
                before_score=round(before[index], 6),
                score=round(after, 6),
                lexical_score=round(lexical[index], 6),
            )
        )
    items.sort(key=lambda item: (-item.score, -item.before_score, str(getattr(item.chunk, "chunk_id", ""))))
    return items[:limit]


def rerank_provider_status(settings: Settings | None = None) -> dict[str, Any]:
    """Describe the effective rerank path (handy for docs/health/debugging)."""
    settings = settings or get_settings()
    base, model, _ = _config()
    if not settings.rag_rerank:
        return {
            "name": "none",
            "model": "",
            "mode": "off",
            "degraded": False,
            "reason": "RAG_RERANK=false，按混合检索分数排序",
        }
    if _HTTP_DISABLED or not base or settings.offline:
        reason = _LAST_ERROR if _HTTP_DISABLED else (
            "离线模式，使用词面重排" if settings.offline else "未配置 RERANK_BASE_URL，使用词面重排"
        )
        return {
            "name": "lexical",
            "model": "",
            "mode": "auto",
            "degraded": bool(_HTTP_DISABLED or base),
            "reason": reason,
        }
    return {"name": "http", "model": model or "reranker", "mode": "auto", "degraded": False, "reason": base}


def reset_rerank_state() -> None:
    """Testing helper: allow the HTTP reranker to be probed again."""
    global _HTTP_DISABLED, _WARNED, _LAST_ERROR
    _HTTP_DISABLED = False
    _WARNED = False
    _LAST_ERROR = ""


__all__ = [
    "RerankableChunk",
    "RerankedItem",
    "rerank_candidates",
    "rerank_provider_status",
    "reset_rerank_state",
]
