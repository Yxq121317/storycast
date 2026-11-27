"""Character / prop / generated-asset routes (owner: character pipeline).

Endpoints (contract in ``docs/api.md`` §4):

* ``POST /books/{book_id}/characters/extract``        LLM multi-modal extraction
* ``GET  /books/{book_id}/characters``                list character cards
* ``PUT  /characters/{character_id}``                 edit a card
* ``POST /characters/{character_id}/prompt/confirm``  teacher confirms the prompt
* ``POST /characters/{character_id}/assets/generate`` AIGC showcase image
* ``POST /assets/{asset_id}/cutout``                  one-click transparent cutout
* ``GET  /books/{book_id}/assets``                    asset library

Routes stay thin: validation/404 mapping happens here, while the product flow lives
in :mod:`storycast.characters.service`.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from ...characters import service
from ...characters.cutout import CutoutError
from ...config import Settings
from ...llm.registry import AutoProvider
from ...quality.tracer import Tracer
from ...schemas.character import (
    AssetOut,
    CharacterExtractRequest,
    CharacterExtractResult,
    CharacterOut,
    CharacterUpdateRequest,
    GenerateAssetRequest,
    PromptConfirmRequest,
)
from ...storage.db import Storage
from ...storage.files import FileStore
from ..deps import (
    get_app_settings,
    get_files_dep,
    get_llm_dep,
    get_storage_dep,
    get_tracer_dep,
)

router = APIRouter(tags=["characters"])


class GeneratedAssetsOut(BaseModel):
    """Composite response of the image-generation endpoint."""

    assets: list[AssetOut] = Field(default_factory=list)
    provider: str = ""
    degraded: bool = False


class CutoutResultOut(BaseModel):
    """Composite response of the one-click cutout endpoint."""

    asset: AssetOut
    provider: str = ""


class CutoutRequestIn(BaseModel):
    """Request body of the cutout endpoint (``asset_id`` may come from the path)."""

    asset_id: str = ""
    tolerance: int = Field(default=28, ge=5, le=80, description="背景色容差")
    feather: int = Field(default=2, ge=0, le=8, description="边缘羽化半径")


# --- extraction / listing ----------------------------------------------------


@router.post(
    "/books/{book_id}/characters/extract",
    response_model=CharacterExtractResult,
    summary="从故事与上传画面抽取角色/道具",
)
async def extract_characters(
    book_id: str,
    payload: CharacterExtractRequest | None = None,
    storage: Storage = Depends(get_storage_dep),
    llm: AutoProvider = Depends(get_llm_dep),
    tracer: Tracer = Depends(get_tracer_dep),
    files: FileStore = Depends(get_files_dep),
    settings: Settings = Depends(get_app_settings),
) -> CharacterExtractResult:
    request = payload or CharacterExtractRequest()
    try:
        return await service.extract_character_assets(
            book_id,
            request,
            storage=storage,
            llm=llm,
            tracer=tracer,
            files=files,
            settings=settings,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get(
    "/books/{book_id}/characters",
    response_model=list[CharacterOut],
    summary="角色卡列表",
)
def list_characters(book_id: str, storage: Storage = Depends(get_storage_dep)) -> list[CharacterOut]:
    try:
        return service.list_characters(book_id, storage=storage)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# --- card editing / prompt confirmation -------------------------------------


@router.put(
    "/characters/{character_id}",
    response_model=CharacterOut,
    summary="编辑角色卡",
)
def update_character(
    character_id: str,
    payload: CharacterUpdateRequest,
    storage: Storage = Depends(get_storage_dep),
) -> CharacterOut:
    try:
        return service.update_character(character_id, payload, storage=storage)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/characters/{character_id}/prompt/confirm",
    response_model=CharacterOut,
    summary="确认（可微调）生图提示词",
)
def confirm_prompt(
    character_id: str,
    payload: PromptConfirmRequest | None = None,
    storage: Storage = Depends(get_storage_dep),
) -> CharacterOut:
    request = payload or PromptConfirmRequest()
    try:
        return service.confirm_prompt(character_id, request, storage=storage)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


# --- image generation / cutout ----------------------------------------------


@router.post(
    "/characters/{character_id}/assets/generate",
    response_model=GeneratedAssetsOut,
    summary="生成角色展示图（未确认提示词返回 400）",
)
async def generate_assets(
    character_id: str,
    payload: GenerateAssetRequest | None = None,
    storage: Storage = Depends(get_storage_dep),
    tracer: Tracer = Depends(get_tracer_dep),
    files: FileStore = Depends(get_files_dep),
    settings: Settings = Depends(get_app_settings),
) -> GeneratedAssetsOut:
    request = payload or GenerateAssetRequest()
    try:
        assets, provider, degraded = await service.generate_character_assets(
            character_id,
            request,
            storage=storage,
            tracer=tracer,
            files=files,
            settings=settings,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    return GeneratedAssetsOut(assets=assets, provider=provider, degraded=degraded)


@router.post(
    "/assets/{asset_id}/cutout",
    response_model=CutoutResultOut,
    summary="一键抠图（透明 PNG）",
)
async def cutout_asset(
    asset_id: str,
    payload: CutoutRequestIn | None = None,
    storage: Storage = Depends(get_storage_dep),
    tracer: Tracer = Depends(get_tracer_dep),
    files: FileStore = Depends(get_files_dep),
    settings: Settings = Depends(get_app_settings),
) -> CutoutResultOut:
    request = payload or CutoutRequestIn()
    try:
        asset, provider = await service.cutout_asset(
            asset_id,
            tolerance=request.tolerance,
            feather=request.feather,
            storage=storage,
            tracer=tracer,
            files=files,
            settings=settings,
        )
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except CutoutError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return CutoutResultOut(asset=asset, provider=provider)


@router.get(
    "/books/{book_id}/assets",
    response_model=list[AssetOut],
    summary="绘本素材库",
)
def list_assets(book_id: str, storage: Storage = Depends(get_storage_dep)) -> list[AssetOut]:
    try:
        return service.list_book_assets(book_id, storage=storage)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


__all__ = ["router"]
