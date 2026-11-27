"""Health / readiness endpoint.

The UI shows one status pill driven by this payload: which providers are live, whether
the request path has already degraded to the offline mock, and where data is stored.
Probes are capped at 3s so the page never blocks on a flaky third-party endpoint.
"""

from __future__ import annotations

import asyncio

from fastapi import APIRouter, Request

from ...config import Settings
from ...schemas.common import HealthOut, ProviderInfo
from ..deps import get_app_settings, get_llm_dep

router = APIRouter(tags=["health"])


async def _llm_info(provider, settings: Settings) -> tuple[ProviderInfo, str]:
    described = provider.describe()
    info = ProviderInfo(
        name=described.get("name", "mock"),
        model=described.get("model", ""),
        mode=described.get("mode", settings.llm_mode),
        degraded=bool(described.get("degraded")),
        reason=described.get("reason", ""),
    )
    try:
        result = await asyncio.wait_for(provider.health(), timeout=3.0)
        ok = result.get("ok")
        detail = str(result.get("detail", ""))[:160]
        if ok is True:
            return info, "ok"
        if ok is False:
            info.degraded = True
            return info, f"unavailable: {detail}"
        return info, "not-probed"
    except (asyncio.TimeoutError, Exception) as exc:  # noqa: B014 - status only
        info.degraded = True
        return info, f"probe failed: {type(exc).__name__}"


def _optional_provider_info(module_name: str, function_name: str, settings: Settings, mode: str) -> tuple[ProviderInfo, str]:
    """Resolve an optional provider status (image / embedding) without importing hard."""
    try:
        module = __import__(module_name, fromlist=[function_name])
        describe = getattr(module, function_name)
        raw = describe(settings)
    except Exception:  # pragma: no cover - provider module not written yet
        return ProviderInfo(name="unavailable", mode=mode), "not-ready"
    info = ProviderInfo(
        name=str(raw.get("name", "unknown")),
        model=str(raw.get("model", "")),
        mode=str(raw.get("mode", mode)),
        degraded=bool(raw.get("degraded")),
        reason=str(raw.get("reason", "")),
    )
    return info, "ok"


@router.get("/health", response_model=HealthOut)
async def health(request: Request) -> HealthOut:
    settings = get_app_settings(request)
    provider = get_llm_dep(request)
    llm, llm_check = await _llm_info(provider, settings)
    image, image_check = _optional_provider_info(
        "storycast.characters.imagegen", "image_provider_status", settings, settings.image_mode
    )
    embedding, embedding_check = _optional_provider_info(
        "storycast.rag.embed", "embedding_provider_status", settings, settings.embedding_mode
    )
    checks = {"llm": llm_check, "image": image_check, "embedding": embedding_check, "db": "ok"}
    degraded = bool(llm.degraded or llm_check not in {"ok", "not-probed"})
    return HealthOut(
        status="degraded" if degraded else "ok",
        llm=llm,
        image=image,
        embedding=embedding,
        db_path=str(settings.db_path),
        offline=settings.offline,
        checks=checks,
    )
