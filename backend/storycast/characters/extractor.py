"""Character / prop extraction from story text plus optional picture context.

Flow (``POST /api/books/{id}/characters/extract``):

1. collect the book's page text (ordered) + optional teacher extra text;
2. analyse any teacher-uploaded pictures **locally** with Pillow (size + dominant
   colour palette) and feed that as visual context into the prompt.  A real vision
   model is an explicit, pluggable seam (:func:`register_vision_adapter`); when no
   adapter is configured the response ``notes`` says so honestly — no code path ever
   pretends a VLM was called;
3. ask the LLM for a schema-valid JSON cast list (task ``character_extract``);
4. persist characters/props, de-duplicating by name inside one book so re-running
   extraction updates existing cards instead of duplicating them (a teacher-confirmed
   prompt is never overwritten).

Every call is wrapped in a ``character.extract`` tracer span.
"""

from __future__ import annotations

import hashlib
import inspect
import logging
import re
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from PIL import Image, ImageStat
from pydantic import BaseModel, Field

from ..config import Settings
from ..llm.base import BaseLLMProvider
from ..mapping import character_out, prop_out
from ..prompts.base import clip
from ..prompts.characters import (
    EXTRACT_TASK,
    build_character_extract_messages,
    build_image_prompt,
    default_negative_prompt,
    render_visual_context,
)
from ..quality.tracer import Tracer
from ..schemas.character import (
    CharacterExtractRequest,
    CharacterExtractResult,
    CharacterRelation,
)
from ..storage.db import Storage
from ..storage.files import FileStore

logger = logging.getLogger("storycast.characters.extractor")

_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_FALLBACK_PALETTES: tuple[tuple[str, ...], ...] = (
    ("#F5E6D3", "#E8A87C", "#A8D8B9", "#6C8EBF"),
    ("#FFE8D6", "#FFB4A2", "#B5838D", "#6D6875"),
    ("#E9F5DB", "#CAD2C5", "#84A98C", "#52796F"),
    ("#FFF3B0", "#E09F3E", "#9E2A2B", "#335C67"),
    ("#DDEBF7", "#9DC3E6", "#2E75B6", "#BDD7EE"),
)


# --- internal JSON contract --------------------------------------------------


class ExtractedCharacter(BaseModel):
    """One character card candidate produced by the LLM."""

    name: str = Field(description="角色名，必须使用故事文本里的称呼")
    role: str = Field(default="主角", description="主角/配角/反派/向导")
    species: str = Field(default="", description="物种，如 人/兔子/狐狸/种子精灵")
    gender: str = Field(default="", description="性别")
    age: str = Field(default="", description="年龄，如 5 岁")
    appearance: str = Field(default="", description="中文外貌与服装，含配色与标志物")
    personality: str = Field(default="", description="中文性格画像，2-3 个词")
    catchphrase: str = Field(default="", description="中文口头禅，用角色口吻")
    motivation: str = Field(default="", description="中文角色目标，一句话")
    relations: list[CharacterRelation] = Field(default_factory=list, description="与故事中其他角色的关系")
    color_palette: list[str] = Field(default_factory=list, description="3-5 个十六进制主色，如 #F5E6D3")
    prompt: str = Field(default="", description="英文生图提示词：儿童绘本插画、全身、白底、无文字")
    negative_prompt: str = Field(default="", description="英文负向提示词")


class ExtractedProp(BaseModel):
    """One important story prop candidate."""

    name: str = Field(description="道具名，如 围巾/篮子/金黄的叶子")
    description: str = Field(default="", description="中文外观与剧情作用")
    prompt: str = Field(default="", description="英文生图提示词：儿童绘本风格、白底、无文字")


class CharacterExtractPayload(BaseModel):
    """Full JSON document returned by ``task=character_extract``."""

    characters: list[ExtractedCharacter] = Field(default_factory=list, description="故事中出现的角色，主角在前")
    props: list[ExtractedProp] = Field(default_factory=list, description="推动剧情的关键道具")


# --- multimodal seam ---------------------------------------------------------


@dataclass(frozen=True)
class VisualAnalysis:
    """Locally measured facts about one uploaded picture (no VLM involved)."""

    asset_id: str
    url: str
    width: int
    height: int
    palette: list[str]
    brightness: float
    path: str = ""

    def as_dict(self) -> dict[str, Any]:
        return {
            "asset_id": self.asset_id,
            "url": self.url,
            "width": self.width,
            "height": self.height,
            "palette": list(self.palette),
            "brightness": round(self.brightness, 3),
        }


class VisionAdapter(Protocol):
    """Pluggable vision-model adapter (a real VLM integration implements this)."""

    name: str
    model: str

    def describe(
        self, analyses: Sequence[VisualAnalysis], *, context: str = ""
    ) -> str | Awaitable[str]:
        """Return a natural-language description of the uploaded pictures."""
        ...


VisionAdapterFactory = Callable[[Settings], VisionAdapter | None]

VISION_ADAPTERS: dict[str, VisionAdapterFactory] = {}


def register_vision_adapter(name: str, factory: VisionAdapterFactory) -> None:
    """Register an optional vision-model adapter (called by future VLM integrations)."""
    VISION_ADAPTERS[name] = factory


def resolve_vision_adapter(settings: Settings) -> VisionAdapter | None:
    """Return the first available vision adapter, or ``None`` when none is configured."""
    for factory in VISION_ADAPTERS.values():
        try:
            adapter = factory(settings)
        except Exception:  # pragma: no cover - a broken adapter must not break extraction
            logger.warning("vision adapter factory failed", exc_info=True)
            continue
        if adapter is not None:
            return adapter
    return None


def vision_status(settings: Settings) -> dict[str, Any]:
    """Describe whether a real vision model is available (surfaced in ``notes``)."""
    adapter = resolve_vision_adapter(settings)
    if adapter is None:
        return {
            "configured": False,
            "name": "disabled",
            "reason": (
                "视觉模型（VLM）未配置：未调用任何视觉大模型；已用 Pillow 本地提取上传画面的"
                "尺寸与主色板作为视觉上下文。可通过 register_vision_adapter() 接入真实 VLM。"
            ),
        }
    return {"configured": True, "name": adapter.name, "model": adapter.model, "reason": ""}


def analyse_visual_assets(
    storage: Storage,
    files: FileStore,
    asset_ids: Sequence[str],
) -> tuple[list[VisualAnalysis], list[str]]:
    """Analyse uploaded pictures locally: size + dominant palette + brightness."""
    analyses: list[VisualAnalysis] = []
    missing: list[str] = []
    for raw_id in asset_ids:
        asset_id = str(raw_id or "").strip()
        if not asset_id:
            continue
        row = storage.get("uploads", asset_id)
        if row is None:
            missing.append(asset_id)
            continue
        path = Path(str(row.get("path") or "")) if row.get("path") else None
        if path is None or not path.exists():
            path = files.local_path(str(row.get("url") or ""))
        if path is None or not path.exists():
            missing.append(asset_id)
            continue
        try:
            with Image.open(path) as image:
                image.load()
                width, height = int(image.width), int(image.height)
                thumb = image.convert("RGB")
                thumb.thumbnail((96, 96))
                palette = _dominant_palette(thumb)
                brightness = _brightness(thumb)
        except (OSError, ValueError):  # pragma: no cover - corrupt upload
            missing.append(asset_id)
            continue
        analyses.append(
            VisualAnalysis(
                asset_id=asset_id,
                url=str(row.get("url") or ""),
                width=width,
                height=height,
                palette=palette,
                brightness=brightness,
                path=str(path),
            )
        )
    return analyses, missing


# --- extraction entry point --------------------------------------------------


async def extract_characters(
    book_id: str,
    request: CharacterExtractRequest,
    *,
    storage: Storage,
    llm: BaseLLMProvider,
    tracer: Tracer,
    files: FileStore,
    settings: Settings,
) -> CharacterExtractResult:
    """Extract and persist characters/props for one book."""
    book = storage.get("books", book_id)
    if book is None:
        raise LookupError("绘本不存在")
    course = storage.get("courses", str(book.get("course_id") or "")) if book.get("course_id") else None
    style = str(book.get("visual_style") or book.get("style") or "")
    theme = str((course or {}).get("theme") or "")

    story_text = build_story_text(storage, book_id)
    extra_text = (request.text or "").strip()
    if not story_text and not extra_text:
        story_text = "\n".join(
            part for part in (str(book.get("synopsis") or ""), str(book.get("title") or "")) if part
        )

    analyses, missing_assets = analyse_visual_assets(storage, files, request.asset_ids)
    visual_context = render_visual_context([analysis.as_dict() for analysis in analyses])
    adapter = resolve_vision_adapter(settings)
    vision_note = ""
    source = "llm_extract"
    if adapter is not None:
        try:
            description = adapter.describe(analyses, context=clip(story_text, 1200))
            if inspect.isawaitable(description):
                description = await description
            if str(description or "").strip():
                visual_context = (
                    f"{visual_context}\n视觉模型 {adapter.name} 描述：{clip(str(description).strip(), 1200)}"
                    if visual_context
                    else f"视觉模型 {adapter.name} 描述：{clip(str(description).strip(), 1200)}"
                )
            source = "vision_extract"
            vision_note = f"视觉模型 {adapter.name} 已分析 {len(analyses)} 张上传画面。"
        except Exception as exc:  # noqa: BLE001 - degrade to the local visual context
            logger.warning("vision adapter failed, degrading to local analysis: %s", exc)
            vision_note = (
                f"视觉模型 {adapter.name} 调用失败（{type(exc).__name__}），"
                "已降级为 Pillow 本地画面分析（尺寸/主色板）。"
            )
    elif request.asset_ids:
        vision_note = vision_status(settings)["reason"]

    messages = build_character_extract_messages(
        schema=CharacterExtractPayload,
        book={**book, "theme": theme},
        story_text=story_text,
        extra_text=extra_text,
        visual_context=visual_context,
        max_characters=request.max_characters,
        style=style,
    )
    context: dict[str, Any] = {
        "book": {
            "id": book["id"],
            "title": book.get("title", ""),
            "synopsis": book.get("synopsis", ""),
            "style": style,
        },
        "course_theme": theme,
        "story_text": clip(story_text, 6000),
        "extra_text": clip(extra_text, 1500),
        "max_characters": request.max_characters,
        "style": style,
        "visual": [analysis.as_dict() for analysis in analyses],
        "missing_asset_ids": list(missing_assets),
    }
    provider_name = getattr(llm, "model", "") or "mock"
    created_names: list[str] = []
    updated_names: list[str] = []
    persisted_characters: list[dict[str, Any]] = []
    persisted_props: list[dict[str, Any]] = []
    fallback_prompts = 0
    truncated = 0

    with tracer.span("character.extract", kind="character", book_id=book_id, provider=provider_name) as span:
        span.set("asset_ids", len(request.asset_ids))
        span.set("visuals", len(analyses))
        span.set("max_characters", request.max_characters)
        if missing_assets:
            span.set("missing_assets", len(missing_assets))
        data, response = await llm.complete_json(
            messages,
            task=EXTRACT_TASK,
            schema=CharacterExtractPayload,
            temperature=0.4,
            context=context,
        )
        payload = CharacterExtractPayload.model_validate(data)
        characters = list(payload.characters)
        if len(characters) > request.max_characters:
            truncated = len(characters) - request.max_characters
            characters = characters[: request.max_characters]
        seen_names: set[str] = set()
        for item in characters:
            name = item.name.strip()
            if not name or _normalise_name(name) in seen_names:
                continue
            seen_names.add(_normalise_name(name))
            created_prompt = not item.prompt.strip()
            row, created = _upsert_character(
                storage,
                book_id,
                item,
                style=style,
                visual_palette=_merge_palettes(
                    *(analysis.palette for analysis in analyses), _fallback_palette(name)
                ),
                source=source,
            )
            if created_prompt:
                fallback_prompts += 1
            persisted_characters.append(row)
            (created_names if created else updated_names).append(str(row.get("name", name)))
        seen_props: set[str] = set()
        for prop in payload.props:
            prop_name = prop.name.strip()
            if not prop_name or _normalise_name(prop_name) in seen_props:
                continue
            seen_props.add(_normalise_name(prop_name))
            row = _upsert_prop(storage, book_id, prop)
            persisted_props.append(row)
        span.set("characters", len(persisted_characters))
        span.set("props", len(persisted_props))
        span.set("created", len(created_names))
        span.set("updated", len(updated_names))
        if response.provider == "mock":
            span.mark_degraded("mock provider")

    notes = _build_notes(
        request=request,
        analyses=len(analyses),
        missing=missing_assets,
        created=len(created_names),
        updated=len(updated_names),
        truncated=truncated,
        fallback_prompts=fallback_prompts,
        vision_note=vision_note,
        adapter_available=adapter is not None,
    )
    return CharacterExtractResult(
        characters=[
            character_out(row, avatar_url=resolve_avatar_url(storage, row)) for row in persisted_characters
        ],
        props=[prop_out(row) for row in persisted_props],
        provider=response.provider or getattr(llm, "name", "mock"),
        degraded=response.provider == "mock",
        notes=notes,
    )


# --- persistence -------------------------------------------------------------


def build_story_text(storage: Storage, book_id: str) -> str:
    """Concatenate every non-empty page of the book in reading order."""
    pages = storage.find("pages", {"book_id": book_id}, order_by="index_no ASC", limit=100)
    chunks: list[str] = []
    for position, page in enumerate(pages, start=1):
        title = str(page.get("title") or "").strip()
        text = str(page.get("text") or "").strip()
        if not title and not text:
            continue
        index = int(page.get("index_no") or position)
        if title:
            chunks.append(f"第{index}页《{title}》：{text}")
        else:
            chunks.append(f"第{index}页：{text}")
    return "\n".join(chunks)


def resolve_avatar_url(storage: Storage, row: dict[str, Any]) -> str:
    """Resolve the character's avatar URL: bound asset first, latest asset fallback."""
    asset_id = str(row.get("avatar_asset_id") or "")
    if asset_id:
        asset = storage.get("assets", asset_id)
        if asset and asset.get("url"):
            return str(asset["url"])
    rows = storage.find(
        "assets",
        {
            "book_id": str(row.get("book_id") or ""),
            "owner_type": "character",
            "owner_id": str(row.get("id") or ""),
        },
        order_by="created_at ASC",
    )
    for asset in reversed(rows):
        if asset.get("kind") in {"character_image", "cutout"} and asset.get("url"):
            return str(asset["url"])
    return ""


def _upsert_character(
    storage: Storage,
    book_id: str,
    item: ExtractedCharacter,
    *,
    style: str,
    visual_palette: list[str],
    source: str,
) -> tuple[dict[str, Any], bool]:
    name = item.name.strip()
    palette = _merge_palettes(item.color_palette, visual_palette)
    prompt = item.prompt.strip() or build_image_prompt(
        name=name,
        species=item.species,
        appearance=item.appearance,
        palette=palette,
        style=style,
    )
    negative = item.negative_prompt.strip() or default_negative_prompt()
    fields: dict[str, Any] = {
        "role": item.role.strip() or "主角",
        "species": item.species.strip(),
        "gender": item.gender.strip(),
        "age": item.age.strip(),
        "appearance": item.appearance.strip(),
        "personality": item.personality.strip(),
        "catchphrase": item.catchphrase.strip(),
        "motivation": item.motivation.strip(),
        "relations": [relation.model_dump() for relation in item.relations],
        "color_palette": palette,
    }
    existing = None
    for candidate in storage.find("characters", {"book_id": book_id}):
        if _normalise_name(str(candidate.get("name") or "")) == _normalise_name(name):
            existing = candidate
            break
    if existing is not None:
        patch = dict(fields)
        if existing.get("prompt_status") != "confirmed":
            patch["prompt"] = prompt
            patch["negative_prompt"] = negative
        if existing.get("source") != "manual":
            patch["source"] = source
        updated = storage.update("characters", str(existing["id"]), patch)
        return (updated or existing), False
    row = storage.insert(
        "characters",
        {
            "book_id": book_id,
            "name": name,
            **fields,
            "prompt": prompt,
            "negative_prompt": negative,
            "prompt_status": "draft",
            "source": source,
            "avatar_asset_id": "",
        },
    )
    return row, True


def _upsert_prop(storage: Storage, book_id: str, item: ExtractedProp) -> dict[str, Any]:
    name = item.name.strip()
    fields = {
        "description": item.description.strip(),
        "prompt": item.prompt.strip()
        or build_image_prompt(name=name, appearance=item.description, palette=_fallback_palette(name)),
    }
    for candidate in storage.find("props", {"book_id": book_id}):
        if _normalise_name(str(candidate.get("name") or "")) == _normalise_name(name):
            updated = storage.update("props", str(candidate["id"]), fields)
            return updated or candidate
    return storage.insert(
        "props",
        {
            "book_id": book_id,
            "name": name,
            **fields,
            "prompt_status": "draft",
            "source": "llm_extract",
        },
    )


# --- helpers -----------------------------------------------------------------


def _normalise_name(name: str) -> str:
    return re.sub(r"\s+", "", name or "").lower()


def _merge_palettes(*palettes: Sequence[str]) -> list[str]:
    merged: list[str] = []
    for palette in palettes:
        for raw in palette or []:
            color = str(raw).strip().upper()
            if not _HEX_COLOR.match(color) or color in merged:
                continue
            merged.append(color)
            if len(merged) >= 5:
                return merged
    return merged


def _fallback_palette(name: str) -> list[str]:
    digest = hashlib.sha256((name or "character").encode("utf-8")).digest()
    palette = _FALLBACK_PALETTES[digest[0] % len(_FALLBACK_PALETTES)]
    return list(palette)


def _dominant_palette(image: Image.Image, colors: int = 4) -> list[str]:
    quantized = image.quantize(colors=max(2, colors))
    raw_palette = quantized.getpalette() or []
    counts = quantized.getcolors(maxcolors=max(16, colors * 8)) or []
    ordered = sorted(counts, key=lambda item: item[0], reverse=True)
    palette: list[str] = []
    for _count, index in ordered:
        channels = raw_palette[index * 3 : index * 3 + 3]
        if len(channels) < 3:
            continue
        hex_color = "#{:02X}{:02X}{:02X}".format(*channels)
        if hex_color in palette:
            continue
        # Skip a near-white background unless it is the only colour left.
        if hex_color in {"#FFFFFF", "#FEFEFE", "#FDFDFD"} and len(ordered) > 1:
            continue
        palette.append(hex_color)
        if len(palette) >= colors:
            break
    return palette


def _brightness(image: Image.Image) -> float:
    try:
        return float(ImageStat.Stat(image.convert("L")).mean[0]) / 255.0
    except (OSError, ValueError):  # pragma: no cover - degenerate image
        return 0.0


def _build_notes(
    *,
    request: CharacterExtractRequest,
    analyses: int,
    missing: Sequence[str],
    created: int,
    updated: int,
    truncated: int,
    fallback_prompts: int,
    vision_note: str,
    adapter_available: bool,
) -> str:
    notes: list[str] = []
    if request.asset_ids:
        if analyses:
            source_label = "视觉模型+本地分析" if adapter_available else "Pillow 本地分析"
            notes.append(f"已分析 {analyses} 张上传画面（{source_label}）作为视觉上下文。")
        if vision_note:
            notes.append(vision_note)
    if missing:
        notes.append("忽略未知或不可读取的上传素材：" + "、".join(missing[:5]) + "。")
    notes.append(f"角色新增 {created} 个、同名合并更新 {updated} 个（按 book 去重）。")
    if truncated:
        notes.append(f"超出 max_characters={request.max_characters} 的 {truncated} 个角色已截断。")
    if fallback_prompts:
        notes.append(f"{fallback_prompts} 个角色缺少英文提示词，已由本地规则补全，请教师确认后再生图。")
    return " ".join(notes)


__all__ = [
    "CharacterExtractPayload",
    "ExtractedCharacter",
    "ExtractedProp",
    "VISION_ADAPTERS",
    "VisionAdapter",
    "VisualAnalysis",
    "analyse_visual_assets",
    "build_story_text",
    "extract_characters",
    "register_vision_adapter",
    "resolve_avatar_url",
    "resolve_vision_adapter",
    "vision_status",
]
