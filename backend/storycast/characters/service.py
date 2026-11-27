"""Character workspace orchestration: extraction, card editing, image generation, cutout.

The heavy lifting lives in the sibling modules (``extractor`` / ``imagegen`` /
``cutout``); this service layer is where the *product flow* is enforced:

* extraction must persist before the teacher can edit cards;
* image generation is only allowed for a **confirmed** prompt;
* generated images are copied into the asset store, recorded in the ``assets`` table
  and bound back to the character as ``avatar_asset_id`` (cutout wins over the raw
  showcase image);
* every slow operation is wrapped in an ``asyncio.to_thread`` call where it is CPU
  bound and in a ``tracer.span(kind="character")`` / ``metric_events`` counter so the
  quality dashboard can aggregate success, degradation and latency.

Route modules only translate HTTP <-> service calls, which keeps the contract tests
able to exercise the service directly when convenient.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from pathlib import Path
from typing import Any

from ..config import Settings
from ..llm.base import BaseLLMProvider
from ..mapping import asset_out, character_out
from ..prompts.characters import compose_generation_prompt, default_negative_prompt
from ..quality.tracer import Tracer
from ..schemas.character import (
    AssetOut,
    CharacterExtractRequest,
    CharacterExtractResult,
    CharacterOut,
    CharacterUpdateRequest,
    GenerateAssetRequest,
    PromptConfirmRequest,
)
from ..schemas.common import new_id
from ..storage.db import Storage
from ..storage.files import FileStore
from .cutout import CutoutError, CutoutResult, cutout_image
from .extractor import extract_characters, resolve_avatar_url
from .imagegen import GeneratedImage, generate_image, image_provider_status

logger = logging.getLogger("storycast.characters.service")

CUTOUT_MARGIN = 8


class CharacterNotFound(LookupError):
    """Raised when a character / asset / book id does not exist."""


# --- metrics -----------------------------------------------------------------


def record_metric(
    storage: Storage,
    name: str,
    *,
    value: float = 1.0,
    book_id: str = "",
    **labels: Any,
) -> None:
    """Write one business counter for the quality dashboard (best effort)."""
    try:
        storage.insert(
            "metric_events",
            {
                "name": name,
                "value": float(value),
                "book_id": book_id,
                "labels_json": {key: val for key, val in labels.items() if val is not None},
            },
        )
    except Exception:  # pragma: no cover - metrics must never break a request
        logger.debug("metric event insert failed: %s", name, exc_info=True)


# --- extraction --------------------------------------------------------------


async def extract_character_assets(
    book_id: str,
    request: CharacterExtractRequest,
    *,
    storage: Storage,
    llm: BaseLLMProvider,
    tracer: Tracer,
    files: FileStore,
    settings: Settings,
) -> CharacterExtractResult:
    """Run the multi-modal extraction and persist the resulting cards."""
    return await extract_characters(
        book_id,
        request,
        storage=storage,
        llm=llm,
        tracer=tracer,
        files=files,
        settings=settings,
    )


# --- card reads / edits ------------------------------------------------------


def list_characters(book_id: str, *, storage: Storage) -> list[CharacterOut]:
    """List every character card of a book (extraction order)."""
    if storage.get("books", book_id) is None:
        raise CharacterNotFound("绘本不存在")
    rows = storage.find(
        "characters", {"book_id": book_id}, order_by="created_at ASC, rowid ASC"
    )
    return [character_out(row, avatar_url=resolve_avatar_url(storage, row)) for row in rows]


def character_payload(storage: Storage, row: dict[str, Any]) -> CharacterOut:
    """Map one character row to the API model (with resolved avatar URL)."""
    return character_out(row, avatar_url=resolve_avatar_url(storage, row))


def update_character(
    character_id: str,
    payload: CharacterUpdateRequest,
    *,
    storage: Storage,
) -> CharacterOut:
    """Patch an editable character card (teacher edits)."""
    character = storage.get("characters", character_id)
    if character is None:
        raise CharacterNotFound("角色不存在")
    patch = {key: value for key, value in payload.model_dump().items() if value is not None}
    if not patch:
        return character_payload(storage, character)
    if "prompt" in patch and patch["prompt"] != character.get("prompt"):
        # A prompt edited after confirmation must be confirmed again before rendering.
        patch["prompt_status"] = "draft"
    row = storage.update("characters", character_id, patch) or character
    return character_payload(storage, row)


def confirm_prompt(
    character_id: str,
    payload: PromptConfirmRequest,
    *,
    storage: Storage,
) -> CharacterOut:
    """Confirm (and optionally fine-tune) the illustration prompt."""
    character = storage.get("characters", character_id)
    if character is None:
        raise CharacterNotFound("角色不存在")
    prompt = payload.prompt if payload.prompt is not None else str(character.get("prompt") or "")
    if not prompt.strip():
        raise ValueError("提示词不能为空，请先编辑角色卡")
    patch: dict[str, Any] = {"prompt": prompt.strip(), "prompt_status": "confirmed"}
    if payload.negative_prompt is not None:
        patch["negative_prompt"] = payload.negative_prompt.strip()
    row = storage.update("characters", character_id, patch) or character
    return character_payload(storage, row)


# --- image generation --------------------------------------------------------


async def generate_character_assets(
    character_id: str,
    request: GenerateAssetRequest,
    *,
    storage: Storage,
    tracer: Tracer,
    files: FileStore,
    settings: Settings,
) -> tuple[list[AssetOut], str, bool]:
    """Render ``request.n`` showcase images for a confirmed character prompt.

    Returns ``(assets, provider, degraded)``.  For an unconfirmed prompt this raises
    ``ValueError`` which the API layer maps to HTTP 400 "请先确认提示词".
    """
    character = storage.get("characters", character_id)
    if character is None:
        raise CharacterNotFound("角色不存在")
    if str(character.get("prompt_status") or "draft") != "confirmed":
        raise ValueError("请先确认提示词")
    book = storage.get("books", str(character.get("book_id") or "")) or {}
    book_id = str(character.get("book_id") or "")
    style = str(book.get("visual_style") or book.get("style") or "")
    base_prompt = compose_generation_prompt(
        str(character.get("prompt") or ""),
        style=style,
        background=request.background,
    )
    negative_prompt = str(character.get("negative_prompt") or "") or default_negative_prompt()
    palette = [str(color) for color in (character.get("color_palette") or [])]
    status = image_provider_status(settings)
    provider = str(status.get("name") or "")
    degraded = False
    assets: list[AssetOut] = []
    count = max(1, min(4, int(request.n or 1)))

    with tracer.span(
        "character.image.generate", kind="character", book_id=book_id, provider=provider
    ) as span:
        span.set("character_id", character_id)
        span.set("n", count)
        span.set("size", request.size)
        for index in range(count):
            prompt = base_prompt if index == 0 else f"{base_prompt}, variation {index + 1}"
            try:
                generated = await generate_image(
                    prompt,
                    size=request.size,
                    negative_prompt=negative_prompt,
                    cache_key=f"character:{character_id}",
                    character_name=str(character.get("name") or ""),
                    species=str(character.get("species") or ""),
                    palette=palette,
                    settings=settings,
                )
            except Exception:
                record_metric(
                    storage, "image.failed", book_id=book_id, character_id=character_id
                )
                raise
            row = _persist_generated_asset(
                storage,
                files,
                generated,
                book_id=book_id,
                character_id=character_id,
                prompt=prompt,
            )
            assets.append(asset_out(row))
            provider = generated.provider
            degraded = degraded or generated.degraded
            record_metric(
                storage,
                "image.generated",
                book_id=book_id,
                character_id=character_id,
                provider=generated.provider,
                degraded=generated.degraded,
                cached=generated.cached,
            )
            if generated.degraded:
                record_metric(
                    storage,
                    "image.degraded",
                    book_id=book_id,
                    character_id=character_id,
                    provider=generated.provider,
                )
            if generated.cached:
                record_metric(
                    storage, "image.cache_hit", book_id=book_id, character_id=character_id
                )
            span.count("assets", 1)
            span.set("provider", generated.provider)
            span.set("degraded", generated.degraded)
            if generated.degraded:
                span.mark_degraded(generated.reason or "offline image provider")
        if assets:
            storage.update("characters", character_id, {"avatar_asset_id": assets[-1].id})
    return assets, provider, degraded


def _persist_generated_asset(
    storage: Storage,
    files: FileStore,
    generated: GeneratedImage,
    *,
    book_id: str,
    character_id: str,
    prompt: str,
) -> dict[str, Any]:
    suffix = generated.path.suffix or ".png"
    stored = files.save_bytes(
        generated.read_bytes(),
        name=f"{character_id}_{uuid.uuid4().hex[:8]}{suffix}",
        subdir=f"characters/{character_id}",
        mime=generated.mime,
    )
    return storage.insert(
        "assets",
        {
            "book_id": book_id,
            "owner_type": "character",
            "owner_id": character_id,
            "kind": "character_image",
            "path": str(stored.path),
            "url": stored.url,
            "mime": generated.mime,
            "width": generated.width,
            "height": generated.height,
            "transparent": False,
            "provider": generated.provider,
            "prompt": prompt,
            "source_asset_id": "",
            "meta_json": {
                "cached": generated.cached,
                "degraded": generated.degraded,
                "reason": generated.reason,
                "model": generated.model,
                "latency_ms": generated.latency_ms,
                "size": generated.size,
            },
        },
    )


# --- cutout ------------------------------------------------------------------


async def cutout_asset(
    asset_id: str,
    *,
    tolerance: int = 28,
    feather: int = 2,
    storage: Storage,
    tracer: Tracer,
    files: FileStore,
    settings: Settings,
) -> tuple[AssetOut, str]:
    """Turn one showcase asset into a transparent PNG cutout asset.

    Returns ``(asset, provider)`` where ``provider`` is ``pillow-floodfill``,
    ``pillow-svg-transparent`` / ``pillow-reuse-alpha`` (see :mod:`cutout`) or
    ``reuse`` when the source asset is already a transparent cutout.
    """
    asset = storage.get("assets", asset_id)
    if asset is None:
        raise CharacterNotFound("素材不存在")
    book_id = str(asset.get("book_id") or "")
    if str(asset.get("kind")) == "cutout" and bool(asset.get("transparent")):
        return asset_out(asset), "reuse"
    source_path = _asset_source_path(asset, files)
    if source_path is None:
        raise CharacterNotFound("素材文件不存在")
    output_path = Path(settings.image_cache_dir) / "cutouts" / f"{new_id('cut')}.png"
    provider = "pillow"
    with tracer.span(
        "character.cutout", kind="character", book_id=book_id, provider=provider
    ) as span:
        span.set("source_asset_id", asset_id)
        span.set("tolerance", tolerance)
        span.set("feather", feather)
        try:
            result = await asyncio.to_thread(
                cutout_image,
                source_path,
                tolerance=tolerance,
                feather=feather,
                margin=CUTOUT_MARGIN,
                output_path=output_path,
            )
        except CutoutError as exc:
            record_metric(
                storage,
                "cutout.failed",
                book_id=book_id,
                asset_id=asset_id,
                reason=type(exc).__name__,
            )
            span.set("cutout", "failed")
            raise
        except Exception as exc:  # pragma: no cover - unexpected Pillow failure
            record_metric(
                storage,
                "cutout.failed",
                book_id=book_id,
                asset_id=asset_id,
                reason=type(exc).__name__,
            )
            span.set("cutout", "failed")
            raise CutoutError(f"抠图失败：{exc}") from exc
        row = _persist_cutout_asset(
            storage, files, result, source_asset=asset, book_id=book_id
        )
        provider = str(row.get("provider") or "pillow")
        record_metric(
            storage,
            "cutout.ok",
            book_id=book_id,
            asset_id=asset_id,
            method=result.method,
        )
        span.set("cutout", "ok")
        span.set("method", result.method)
        span.set("width", result.width)
        span.set("height", result.height)
        span.set("provider", provider)
    return asset_out(row), provider


def _persist_cutout_asset(
    storage: Storage,
    files: FileStore,
    result: CutoutResult,
    *,
    source_asset: dict[str, Any],
    book_id: str,
) -> dict[str, Any]:
    owner_type = str(source_asset.get("owner_type") or "character")
    owner_id = str(source_asset.get("owner_id") or "")
    stored = files.save_bytes(
        result.read_bytes(),
        name=f"{source_asset['id']}_cutout_{uuid.uuid4().hex[:8]}.png",
        subdir=_owner_subdir(owner_type, owner_id, book_id),
        mime="image/png",
    )
    row = storage.insert(
        "assets",
        {
            "book_id": book_id,
            "owner_type": owner_type,
            "owner_id": owner_id,
            "kind": "cutout",
            "path": str(stored.path),
            "url": stored.url,
            "mime": "image/png",
            "width": result.width,
            "height": result.height,
            "transparent": True,
            "provider": f"pillow-{result.method}",
            "prompt": str(source_asset.get("prompt") or ""),
            "source_asset_id": str(source_asset.get("id") or ""),
            "meta_json": {
                "method": result.method,
                "tolerance": result.tolerance,
                "feather": result.feather,
                "margin": result.margin,
                "background": list(result.background) if result.background else None,
                "source_size": (result.meta or {}).get("source_size"),
            },
        },
    )
    if owner_type == "character" and owner_id:
        storage.update("characters", owner_id, {"avatar_asset_id": row["id"]})
    return row


# --- asset reads -------------------------------------------------------------


def list_book_assets(book_id: str, *, storage: Storage) -> list[AssetOut]:
    """Asset library of one book, newest first."""
    if storage.get("books", book_id) is None:
        raise CharacterNotFound("绘本不存在")
    rows = storage.find(
        "assets", {"book_id": book_id}, order_by="created_at DESC, rowid DESC"
    )
    return [asset_out(row) for row in rows]


# --- helpers -----------------------------------------------------------------


def _asset_source_path(asset: dict[str, Any], files: FileStore) -> Path | None:
    raw_path = str(asset.get("path") or "").strip()
    if raw_path:
        path = Path(raw_path)
        if path.is_file():
            return path
    return files.local_path(str(asset.get("url") or ""))


def _owner_subdir(owner_type: str, owner_id: str, book_id: str) -> str:
    if owner_type == "character" and owner_id:
        return f"characters/{owner_id}"
    if owner_type in {"prop", "page"} and owner_id:
        return f"{owner_type}s/{owner_id}"
    return f"books/{book_id}"


__all__ = [
    "CharacterNotFound",
    "character_payload",
    "confirm_prompt",
    "cutout_asset",
    "extract_character_assets",
    "generate_character_assets",
    "list_book_assets",
    "list_characters",
    "record_metric",
    "update_character",
]
