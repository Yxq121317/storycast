"""Embedding providers for the RAG dialogue pipeline.

Three providers are tried in ``auto`` order, mirroring the product contract:

1. **DashScope** ``text-embedding-v4`` (native async HTTP API, batches of <= 10);
2. a **custom OpenAI-compatible** ``/embeddings`` endpoint (``EMB_BASE_URL``);
3. a **deterministic sha256 hash embedder** — always available, fully offline and
   reproducible.  The hash embedder is a feature-hashing vectoriser over the same
   Chinese bigram tokens used by BM25, so offline retrieval is still meaningful.

Whatever the provider, :func:`embed_texts` returns exactly
``settings.embedding_dim`` floats per text: real vectors are truncated/zero-padded
(and re-normalised), which keeps the ``chunks.embedding_json`` column uniform even
when a custom model has a different native dimension.

Every failure degrades silently and is logged **once** per reason; a provider that
already failed is skipped for a short cooldown so a dead endpoint cannot stall a
demo.  The deterministic hash path is what the offline test-suite exercises.
"""

from __future__ import annotations

import hashlib
import logging
import math
import re
import time
from collections.abc import Awaitable, Callable
from typing import Any

import httpx

from ..config import Settings, get_settings

logger = logging.getLogger("storycast.rag.embed")

DASHSCOPE_EMBEDDING_PATH = "/api/v1/services/embeddings/text-embedding/text-embedding"
DASHSCOPE_BATCH_SIZE = 10
CUSTOM_BATCH_SIZE = 32
_HASH_MODEL = "sha256-bigram-hash"
_PROVIDER_COOLDOWN_S = 120.0

_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_WORD_RE = re.compile(r"[a-z0-9]+")
_WHITESPACE_RE = re.compile(r"\s+")

# provider name -> monotonic timestamp of the last failure
_DOWN_UNTIL: dict[str, float] = {}
_WARNED: set[str] = set()
_LAST_USED: dict[str, Any] = {"provider": "", "reason": ""}

EmbedFn = Callable[[list[str], Settings, int], Awaitable[list[list[float]]]]


# ---------------------------------------------------------------------------
# tokenisation (shared with the BM25 half of the hybrid retriever)
# ---------------------------------------------------------------------------


def tokenize(text: str) -> list[str]:
    """Tokenise Chinese/English text into OKAPI-style retrieval terms.

    Chinese runs become overlapping bigrams (single-character runs stay unigrams);
    latin/digit runs become lower-cased words.  Bigrams are the standard trick for
    dependency-free Chinese BM25 and are also reused by the hash embedder.
    """
    lowered = (text or "").lower()
    tokens: list[str] = []
    for match in _CJK_RE.finditer(lowered):
        run = match.group(0)
        if len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[index : index + 2] for index in range(len(run) - 1))
    tokens.extend(_WORD_RE.findall(lowered))
    return tokens


# ---------------------------------------------------------------------------
# deterministic hash embedding (offline fallback)
# ---------------------------------------------------------------------------


def _normalise(values: list[float]) -> list[float]:
    norm = math.sqrt(sum(value * value for value in values))
    if norm <= 0.0:
        return values
    rounded = [round(value / norm, 8) for value in values]
    # Rounding can only make the vector *more* reproducible; a final scale keeps it
    # unit-length within tolerance, which is all cosine similarity needs.
    return rounded


def _hashed_vector(text: str, dim: int) -> list[float]:
    """Feature-hash the bigram tokens with sha256 into a fixed-dim unit vector."""
    counts: dict[str, float] = {}
    for token in tokenize(text):
        counts[token] = counts.get(token, 0.0) + 1.0
    vector = [0.0] * dim
    for token, count in counts.items():
        digest = hashlib.sha256(token.encode("utf-8")).digest()
        index = int.from_bytes(digest[:4], "big") % dim
        sign = 1.0 if digest[4] & 1 else -1.0
        vector[index] += sign * (1.0 + math.log1p(count))
    if all(value == 0.0 for value in vector):
        return _pseudo_random_vector(text, dim)
    return _normalise(vector)


def _pseudo_random_vector(text: str, dim: int) -> list[float]:
    """Deterministic non-zero vector for empty/blank text (sha256 expanded)."""
    values: list[float] = []
    counter = 0
    seed = text or "\x00empty"
    while len(values) < dim:
        block = hashlib.sha256(f"{seed}#{counter}".encode("utf-8")).digest()
        for offset in range(0, len(block), 4):
            raw = int.from_bytes(block[offset : offset + 4], "big")
            values.append(raw / 2**32 * 2.0 - 1.0)
            if len(values) >= dim:
                break
        counter += 1
    return _normalise(values)


def _align_dimension(vector: list[float], dim: int) -> list[float]:
    """Truncate/zero-pad a provider vector to ``dim`` and re-normalise it."""
    values = [float(value) for value in vector if isinstance(value, (int, float))]
    if not values:
        return _pseudo_random_vector("zero-vector", dim)
    if len(values) > dim:
        values = values[:dim]
    elif len(values) < dim:
        values = values + [0.0] * (dim - len(values))
    normalised = _normalise(values)
    if all(value == 0.0 for value in normalised):  # pragma: no cover - degenerate model
        return _pseudo_random_vector("zero-vector", dim)
    return normalised


# ---------------------------------------------------------------------------
# provider chain
# ---------------------------------------------------------------------------


def _warn_once(key: str, message: str, *args: Any) -> None:
    if key in _WARNED:
        return
    _WARNED.add(key)
    logger.warning(message, *args)


def _mark_down(provider: str, exc: Exception) -> None:
    _DOWN_UNTIL[provider] = time.monotonic() + _PROVIDER_COOLDOWN_S
    _LAST_USED["provider"] = "hash"
    _LAST_USED["reason"] = f"{provider} unavailable: {type(exc).__name__}: {exc}"[:200]
    _warn_once(
        provider,
        "embedding provider %s unavailable (%s: %s); falling back to deterministic hash vectors",
        provider,
        type(exc).__name__,
        exc,
    )


def _is_down(provider: str) -> bool:
    until = _DOWN_UNTIL.get(provider)
    return until is not None and time.monotonic() < until


def _http_timeout(settings: Settings) -> httpx.Timeout:
    total = max(2.0, min(float(settings.embedding_timeout_s or 20.0), 10.0))
    return httpx.Timeout(total, connect=min(3.0, total))


def _dashscope_endpoint(settings: Settings) -> str:
    base = (settings.embedding_base_url or "https://dashscope.aliyuncs.com").rstrip("/")
    if base.endswith("/embeddings") or DASHSCOPE_EMBEDDING_PATH in base:
        return base
    return base + DASHSCOPE_EMBEDDING_PATH


def _custom_endpoint(settings: Settings) -> str:
    base = (settings.custom_embedding_base_url or "").strip().rstrip("/")
    if not base:
        return ""
    if base.endswith("/embeddings"):
        return base
    return base + "/embeddings"


async def _dashscope_embeddings(texts: list[str], settings: Settings, dim: int) -> list[list[float]]:
    endpoint = _dashscope_endpoint(settings)
    headers = {"Content-Type": "application/json"}
    if settings.embedding_api_key:
        headers["Authorization"] = f"Bearer {settings.embedding_api_key}"
    model = settings.embedding_model or "text-embedding-v4"
    collected: list[list[float]] = []
    async with httpx.AsyncClient(timeout=_http_timeout(settings)) as client:
        for start in range(0, len(texts), DASHSCOPE_BATCH_SIZE):
            batch = texts[start : start + DASHSCOPE_BATCH_SIZE]
            body: dict[str, Any] = {
                "model": model,
                "input": {"texts": batch},
                "parameters": {"dimension": dim},
            }
            response = await client.post(endpoint, headers=headers, json=body)
            if response.status_code >= 400:
                raise RuntimeError(f"DashScope HTTP {response.status_code}: {response.text[:200]}")
            payload = response.json()
            items = ((payload.get("output") or {}).get("embeddings")) or []
            if len(items) != len(batch):
                raise RuntimeError(f"DashScope returned {len(items)} vectors for {len(batch)} texts")
            ordered = sorted(items, key=lambda item: int(item.get("text_index") or 0))
            collected.extend([list(item.get("embedding") or []) for item in ordered])
    return collected


async def _custom_embeddings(texts: list[str], settings: Settings, dim: int) -> list[list[float]]:
    endpoint = _custom_endpoint(settings)
    if not endpoint:  # pragma: no cover - chain guard
        raise RuntimeError("EMB_BASE_URL is empty")
    headers = {"Content-Type": "application/json"}
    if settings.custom_embedding_api_key:
        headers["Authorization"] = f"Bearer {settings.custom_embedding_api_key}"
    model = settings.custom_embedding_model or settings.embedding_model or "text-embedding-3-small"
    collected: list[list[float]] = []
    async with httpx.AsyncClient(timeout=_http_timeout(settings)) as client:
        for start in range(0, len(texts), CUSTOM_BATCH_SIZE):
            batch = texts[start : start + CUSTOM_BATCH_SIZE]
            response = await client.post(
                endpoint,
                headers=headers,
                json={"model": model, "input": batch},
            )
            if response.status_code >= 400:
                raise RuntimeError(f"custom embeddings HTTP {response.status_code}: {response.text[:200]}")
            payload = response.json()
            items = payload.get("data")
            if not isinstance(items, list) or len(items) != len(batch):
                raise RuntimeError("custom embeddings returned an unexpected payload shape")
            ordered = sorted(items, key=lambda item: int(item.get("index") or 0))
            collected.extend([list(item.get("embedding") or []) for item in ordered])
    return collected


def _provider_chain(settings: Settings) -> list[tuple[str, EmbedFn]]:
    """Ordered real providers for the current configuration (hash appended last)."""
    chain: list[tuple[str, EmbedFn]] = []
    if (settings.embedding_api_key or "").strip():
        chain.append(("dashscope", _dashscope_embeddings))
    if (settings.custom_embedding_base_url or "").strip():
        chain.append(("custom", _custom_embeddings))
    return chain


def _resolve_dim(settings: Settings) -> int:
    """The embedding width is *always* ``settings.embedding_dim`` (default 1024)."""
    dim = int(settings.embedding_dim or 1024)
    return dim if dim > 0 else 1024


async def embed_texts(texts: list[str], *, settings: Settings | None = None) -> list[list[float]]:
    """Embed ``texts`` with the configured provider chain.

    Args:
        texts: Input strings (any language; Chinese bigram aware).
        settings: Optional settings override; defaults to the process settings.

    Returns:
        One vector per input text, each of length ``settings.embedding_dim``.  The
        deterministic sha256 hash embedder guarantees this even fully offline.
    """
    settings = settings or get_settings()
    prepared = [_WHITESPACE_RE.sub(" ", str(text or "")).strip() for text in texts]
    if not prepared:
        return []
    dim = _resolve_dim(settings)
    mode = (settings.embedding_mode or "auto").strip().lower()
    if mode == "mock":
        return [_hashed_vector(text, dim) for text in prepared]

    for name, provider in _provider_chain(settings):
        if _is_down(name):
            continue
        try:
            vectors = await provider(prepared, settings, dim)
            if len(vectors) != len(prepared):  # pragma: no cover - defensive
                raise RuntimeError(f"{name} returned {len(vectors)} vectors for {len(prepared)} texts")
            aligned = [_align_dimension(vector, dim) for vector in vectors]
            _LAST_USED["provider"] = name
            _LAST_USED["reason"] = ""
            return aligned
        except Exception as exc:  # noqa: BLE001 - auto mode degrades on anything
            _mark_down(name, exc)
    return [_hashed_vector(text, dim) for text in prepared]


# ---------------------------------------------------------------------------
# status
# ---------------------------------------------------------------------------


def embedding_provider_status(settings: Settings) -> dict[str, Any]:
    """Describe the effective embedder for ``GET /api/health``.

    Returns:
        ``{"name", "model", "mode", "degraded", "reason"}`` matching the health
        contract.  ``degraded`` is true when the configured primary is missing or
        when the last call already fell back to the deterministic hash embedder.
    """
    mode = (settings.embedding_mode or "auto").strip().lower()
    dim = _resolve_dim(settings)
    if mode == "mock":
        return {
            "name": "hash",
            "model": _HASH_MODEL,
            "mode": "mock",
            "degraded": False,
            "reason": f"离线确定性哈希向量（{dim} 维，sha256 bigram，可复现）",
        }

    if (settings.embedding_api_key or "").strip():
        name, model = "dashscope", settings.embedding_model or "text-embedding-v4"
    elif (settings.custom_embedding_base_url or "").strip():
        name, model = "custom", settings.custom_embedding_model or settings.embedding_model
    else:
        return {
            "name": "hash",
            "model": _HASH_MODEL,
            "mode": mode,
            "degraded": True,
            "reason": "未配置 EMBEDDING_API_KEY / EMB_BASE_URL，使用确定性哈希向量",
        }

    degraded = _LAST_USED.get("provider") == "hash" and bool(_LAST_USED.get("reason"))
    reason = str(_LAST_USED.get("reason") or "")
    if mode == "real" and not degraded:
        reason = ""
    return {
        "name": name if not degraded else "hash",
        "model": model if not degraded else _HASH_MODEL,
        "mode": mode,
        "degraded": degraded,
        "reason": reason,
    }


def reset_embedding_state() -> None:
    """Testing helper: clear provider cooldowns/warnings and status bookkeeping."""
    _DOWN_UNTIL.clear()
    _WARNED.clear()
    _LAST_USED["provider"] = ""
    _LAST_USED["reason"] = ""


__all__ = [
    "DASHSCOPE_EMBEDDING_PATH",
    "embed_texts",
    "embedding_provider_status",
    "reset_embedding_state",
    "tokenize",
]
