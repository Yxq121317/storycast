"""Page animation route: turn a page illustration into a 3-5s silent looping MP4.

Used by the player's「让本页动起来」button; the frontend then renders
``<video autoplay muted loop playsinline>`` instead of ``<img>`` while narration keeps
playing from the separate audio track.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from ...animate import AnimateError, animate_page, provider_status
from ...config import Settings
from ...mapping import asset_out
from ...schemas.animate import AnimateRequest, AnimateResult, AnimateStatus
from ...storage.db import Storage
from ...storage.files import FileStore
from ..deps import get_app_settings, get_files_dep, get_storage_dep, get_tracer_dep

router = APIRouter(tags=["animation"])


@router.get("/animate/status", response_model=AnimateStatus, summary="图生视频 provider 状态")
def animate_status(settings: Settings = Depends(get_app_settings)) -> AnimateStatus:
    return AnimateStatus(**provider_status(settings))


@router.post("/pages/{page_id}/animate", response_model=AnimateResult, summary="生成页面 3-5s 无声循环视频")
def animate_page_route(
    page_id: str,
    payload: AnimateRequest,
    storage: Storage = Depends(get_storage_dep),
    files: FileStore = Depends(get_files_dep),
    settings: Settings = Depends(get_app_settings),
    tracer=Depends(get_tracer_dep),
) -> AnimateResult:
    try:
        with tracer.span("page.animate", kind="character", book_id="", provider=settings.video_model) as span:
            span.set("page_id", page_id)
            span.set("prompt", payload.prompt[:120])
            result = animate_page(
                storage=storage,
                files=files,
                settings=settings,
                page_id=page_id,
                prompt=payload.prompt,
                duration=payload.duration,
                force=payload.force,
            )
            span.set("provider", result["provider"])
            if result["degraded"]:
                span.mark_degraded(result["reason"])
    except AnimateError as exc:
        raise HTTPException(status_code=exc.status_code, detail=str(exc)) from exc
    return AnimateResult(
        asset=asset_out(result["asset"]),
        provider=result["provider"],
        degraded=result["degraded"],
        reason=result["reason"],
        duration=result["duration"],
        reused=result["reused"],
    )
