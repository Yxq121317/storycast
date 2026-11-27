"""AIGC character image generation: DashScope Wanx + offline SVG character painter.

The pipeline is *degrade-first*: a live demo must always end up with a real image
file on disk, so both providers write the same kind of artefact and the caller only
sees ``provider`` / ``degraded`` metadata.

* **wanx** — DashScope 通义万相 asynchronous text-to-image task
  (``POST /api/v1/services/aigc/text2image/image-synthesis`` with
  ``X-DashScope-Async: enable``, then poll ``/api/v1/tasks/{task_id}`` until
  ``SUCCEEDED`` and download ``results[0].url``).  Only used when ``IMAGE_API_KEY``
  is configured and ``IMAGE_MODE`` is ``auto`` / ``real``.
* **offline-svg** — a deterministic local painter that emits a genuine 512x512
  white-background SVG (character name + main colours + species), which is still a
  real image file the browser can display and the cutout pipeline can rasterise.

Every result is cached in ``settings.image_cache_dir`` keyed by
``sha256(model + prompt + size)`` so a repeated generation (or a warm demo) never
spends another API quota unit.

Public contract (``docs/contracts.md`` §5)::

    def image_provider_status(settings) -> dict
    async def generate_image(prompt, *, size, negative_prompt="", cache_key="") -> GeneratedImage
"""

from __future__ import annotations

import asyncio
import hashlib
import html
import io
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from ..config import Settings, get_settings

logger = logging.getLogger("storycast.characters.imagegen")

WANX_PROVIDER = "wanx"
OFFLINE_PROVIDER = "offline-svg"
OFFLINE_MODEL = "storycast-svg-painter-v1"
OFFLINE_SIZE = 512

_WANX_TASK_URL = "/api/v1/services/aigc/text2image/image-synthesis"
_WANX_POLL_URL = "/api/v1/tasks/{task_id}"

_HEX_COLOR = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6})$")
_DEFAULT_PALETTE = ("#F5E6D3", "#E8A87C", "#A8D8B9", "#6C8EBF")

_MIME_SUFFIX = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
}


class ImageGenerationError(RuntimeError):
    """Raised when an image cannot be produced (real mode only; auto degrades)."""


@dataclass(frozen=True)
class GeneratedImage:
    """One generated image on disk (cached or freshly produced)."""

    path: Path
    mime: str
    width: int
    height: int
    provider: str
    model: str
    prompt: str
    negative_prompt: str
    size: str
    degraded: bool
    cached: bool
    latency_ms: int
    reason: str = ""
    meta: dict[str, Any] = field(default_factory=dict)

    def read_bytes(self) -> bytes:
        """Return the raw image payload (used to persist it into the asset store)."""
        return self.path.read_bytes()

    def as_dict(self) -> dict[str, Any]:
        """JSON-friendly summary for traces / responses."""
        return {
            "provider": self.provider,
            "model": self.model,
            "degraded": self.degraded,
            "cached": self.cached,
            "width": self.width,
            "height": self.height,
            "mime": self.mime,
            "latency_ms": self.latency_ms,
            "reason": self.reason,
        }


# --- provider status ---------------------------------------------------------


def image_provider_status(settings: Settings) -> dict[str, Any]:
    """Describe the configured image provider for ``/api/health`` and the UI badge."""
    settings = settings or get_settings()
    mode = (settings.image_mode or "auto").strip().lower()
    api_key = (settings.image_api_key or "").strip()
    if mode == "mock":
        return {
            "name": OFFLINE_PROVIDER,
            "model": OFFLINE_MODEL,
            "mode": "mock",
            "degraded": True,
            "reason": "IMAGE_MODE=mock：使用离线 SVG 角色画师（确定性示例，非 AI 生成）",
        }
    if mode == "real" and not api_key:
        return {
            "name": WANX_PROVIDER,
            "model": settings.image_model,
            "mode": "real",
            "degraded": True,
            "reason": "IMAGE_MODE=real 需要非空 IMAGE_API_KEY（DashScope）",
        }
    if api_key:
        return {
            "name": WANX_PROVIDER,
            "model": settings.image_model,
            "mode": mode,
            "degraded": False,
            "reason": "",
        }
    return {
        "name": OFFLINE_PROVIDER,
        "model": OFFLINE_MODEL,
        "mode": mode,
        "degraded": True,
        "reason": "未配置 IMAGE_API_KEY（DashScope），降级离线 SVG 角色画师",
    }


# --- public generation entry point ------------------------------------------


async def generate_image(
    prompt: str,
    *,
    size: str = "",
    negative_prompt: str = "",
    cache_key: str = "",
    character_name: str = "",
    species: str = "",
    palette: list[str] | None = None,
    settings: Settings | None = None,
) -> GeneratedImage:
    """Generate a character image and cache it on disk.

    ``prompt`` is the confirmed English illustration prompt.  The extra keyword
    arguments are only used by the offline painter (they let the placeholder carry
    the character's name / main colours / species, as required by the contract).
    Network calls only happen in ``auto``/``real`` mode with an API key; ``mock`` is
    fully deterministic and offline.
    """
    settings = settings or get_settings()
    settings.ensure_dirs()
    requested_size = (size or settings.image_size or "1024*1024").strip()
    prompt = (prompt or "").strip()
    negative_prompt = (negative_prompt or "").strip()
    digest = _cache_digest(settings, prompt, requested_size, cache_key)

    cached = _load_cached_image(settings, digest)
    if cached is not None:
        return cached

    started = time.perf_counter()
    mode = (settings.image_mode or "auto").strip().lower()
    api_key = (settings.image_api_key or "").strip()
    degraded = False
    reason = ""
    provider = OFFLINE_PROVIDER
    model = OFFLINE_MODEL
    mime = "image/svg+xml"

    if mode == "mock":
        data = _render_svg_bytes(
            name=character_name, species=species, palette=palette, prompt=prompt
        )
        degraded = True
        reason = "IMAGE_MODE=mock：离线 SVG 角色画师"
    elif mode in {"auto", "real"} and api_key:
        try:
            data = await _generate_via_wanx(
                prompt=prompt,
                negative_prompt=negative_prompt,
                size=requested_size,
                settings=settings,
            )
            provider = WANX_PROVIDER
            model = settings.image_model
            mime, _suffix = _detect_mime(data)
        except Exception as exc:  # noqa: BLE001 - degrade path must catch everything
            if mode == "real":
                raise
            degraded = True
            reason = f"DashScope 万相调用失败，已降级离线 SVG：{type(exc).__name__}: {exc}"[:300]
            logger.warning("image generation degraded to offline SVG: %s", reason)
            data = _render_svg_bytes(
                name=character_name, species=species, palette=palette, prompt=prompt
            )
            provider = OFFLINE_PROVIDER
            model = OFFLINE_MODEL
            mime = "image/svg+xml"
    else:
        if mode == "real":
            raise ImageGenerationError("IMAGE_MODE=real 需要非空 IMAGE_API_KEY（DashScope）")
        degraded = True
        reason = "未配置 IMAGE_API_KEY（DashScope），降级离线 SVG 角色画师"
        data = _render_svg_bytes(name=character_name, species=species, palette=palette, prompt=prompt)

    mime, suffix = _detect_mime(data) if mime != "image/svg+xml" else ("image/svg+xml", ".svg")
    width, height = _image_dimensions(data, suffix)
    latency_ms = int((time.perf_counter() - started) * 1000)
    meta = {
        "prompt": prompt,
        "negative_prompt": negative_prompt,
        "size": requested_size,
        "provider": provider,
        "model": model,
        "degraded": degraded,
        "reason": reason,
        "mime": mime,
        "width": width,
        "height": height,
        "created_at": _now_stamp(),
    }
    if degraded and mode != "mock":
        # A degraded fallback (offline SVG) must never poison the cache: after a transient
        # provider failure (HTTP 429 / network blip) the next request should retry the real
        # provider instead of silently serving the placeholder forever.  ``IMAGE_MODE=mock``
        # is different — there the offline painter *is* the configured provider, so its
        # output is cached like any other deterministic result.
        fallback_dir = Path(settings.image_cache_dir) / "degraded"
        fallback_dir.mkdir(parents=True, exist_ok=True)
        path = fallback_dir / f"{digest}{suffix}"
        try:
            path.write_bytes(data)
        except OSError:  # pragma: no cover - unwritable cache dir
            logger.warning("could not write degraded fallback image")
    else:
        path = _store_cached_image(settings, digest, data, suffix, meta)
    return GeneratedImage(
        path=path,
        mime=mime,
        width=width,
        height=height,
        provider=provider,
        model=model,
        prompt=prompt,
        negative_prompt=negative_prompt,
        size=requested_size,
        degraded=degraded,
        cached=False,
        latency_ms=latency_ms,
        reason=reason,
        meta=meta,
    )


# --- DashScope Wanx adapter --------------------------------------------------


async def _generate_via_wanx(
    *,
    prompt: str,
    negative_prompt: str,
    size: str,
    settings: Settings,
) -> bytes:
    """Run one Wanx asynchronous text-to-image task and return the image bytes."""
    base_url = (settings.image_base_url or "https://dashscope.aliyuncs.com").rstrip("/")
    api_key = (settings.image_api_key or "").strip()
    if not api_key:  # pragma: no cover - guarded by the caller
        raise ImageGenerationError("缺少 IMAGE_API_KEY")
    payload: dict[str, Any] = {
        "model": settings.image_model,
        "input": {"prompt": prompt},
        "parameters": {"size": size, "n": 1},
    }
    if negative_prompt:
        payload["input"]["negative_prompt"] = negative_prompt
    headers = {"Authorization": f"Bearer {api_key}", "X-DashScope-Async": "enable"}

    timeout = max(10.0, float(settings.image_timeout_s or 180.0))
    deadline = asyncio.get_running_loop().time() + timeout
    async with httpx.AsyncClient(timeout=timeout) as client:
        response = await client.post(base_url + _WANX_TASK_URL, headers=headers, json=payload)
        if response.status_code >= 400:
            raise ImageGenerationError(
                f"Wanx 提交失败 HTTP {response.status_code}: {response.text[:200]}"
            )
        submitted = response.json()
        output = submitted.get("output") or {}
        task_id = output.get("task_id") or submitted.get("task_id")
        if not task_id:
            raise ImageGenerationError(f"Wanx 未返回 task_id: {str(submitted)[:200]}")

        poll_headers = {"Authorization": f"Bearer {api_key}"}
        interval = max(0.2, float(settings.image_poll_interval_s or 2.0))
        while True:
            if asyncio.get_running_loop().time() > deadline:
                raise ImageGenerationError(f"Wanx 任务 {task_id} 轮询超时（{timeout:.0f}s）")
            await asyncio.sleep(interval)
            polled = await client.get(
                base_url + _WANX_POLL_URL.format(task_id=task_id), headers=poll_headers
            )
            if polled.status_code >= 400:
                raise ImageGenerationError(
                    f"Wanx 轮询失败 HTTP {polled.status_code}: {polled.text[:200]}"
                )
            result = polled.json().get("output") or {}
            status = str(result.get("task_status", "")).upper()
            if status == "SUCCEEDED":
                results = result.get("results") or []
                url = str(results[0].get("url", "")) if results else ""
                if not url:
                    raise ImageGenerationError("Wanx 任务成功但没有图片 URL")
                # The OSS bucket serving Wanx results has a TLS compatibility quirk
                # with urllib; a plain httpx download with relaxed verification is the
                # path the lead verified end-to-end (200, ~366KB).  The URL is a
                # short-lived signed DashScope URL, not sensitive user content.
                async with httpx.AsyncClient(verify=False, timeout=120.0) as downloader:
                    image_response = await downloader.get(url)
                    image_response.raise_for_status()
                    return image_response.content
            if status in {"FAILED", "CANCELED", "UNKNOWN"}:
                message = result.get("message") or result.get("code") or status
                raise ImageGenerationError(f"Wanx 任务失败：{message}")


# --- offline SVG character painter ------------------------------------------

_SAFE_TEXT = re.compile(r"[\x00-\x1f]")


def _render_svg_bytes(
    *,
    name: str,
    species: str,
    palette: list[str] | None,
    prompt: str,
) -> bytes:
    """Paint a deterministic 512x512 white-background SVG character card."""
    return _render_svg(name=name, species=species, palette=palette, prompt=prompt).encode("utf-8")


def _render_svg(
    *,
    name: str,
    species: str,
    palette: list[str] | None,
    prompt: str,
) -> str:
    colors = _normalise_palette(palette)
    label = _safe_text(name, "小主角")
    species_label = _safe_text(species, "角色")
    head, body, accent, extra = colors[0], colors[1], colors[2], colors[3]
    swatches = "".join(
        f'<rect x="{176 + index * 52}" y="468" width="36" height="24" rx="6" fill="{color}"/>'
        for index, color in enumerate(colors)
    )
    # A deliberately simple, parseable subset (rect/circle/line/text) so the cutout
    # rasteriser can render the same artwork without an SVG engine dependency.
    return (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{OFFLINE_SIZE}" height="{OFFLINE_SIZE}" '
        f'viewBox="0 0 {OFFLINE_SIZE} {OFFLINE_SIZE}">\n'
        f'  <rect x="0" y="0" width="{OFFLINE_SIZE}" height="{OFFLINE_SIZE}" fill="#FFFFFF" data-background="true"/>\n'
        f'  <circle cx="256" cy="168" r="96" fill="{head}"/>\n'
        f'  <circle cx="204" cy="70" r="34" fill="{accent}"/>\n'
        f'  <circle cx="308" cy="70" r="34" fill="{accent}"/>\n'
        f'  <rect x="146" y="246" width="220" height="164" rx="72" fill="{body}"/>\n'
        f'  <circle cx="220" cy="156" r="9" fill="#333333"/>\n'
        f'  <circle cx="292" cy="156" r="9" fill="#333333"/>\n'
        f'  <line x1="236" y1="196" x2="276" y2="196" stroke="#333333" stroke-width="6" stroke-linecap="round"/>\n'
        f'  <circle cx="178" cy="190" r="14" fill="{extra}"/>\n'
        f'  <circle cx="334" cy="190" r="14" fill="{extra}"/>\n'
        f'  <text x="256" y="404" font-family="Microsoft YaHei, Noto Sans SC, sans-serif" '
        f'font-size="40" fill="#333333" text-anchor="middle">{html.escape(label)}</text>\n'
        f'  <text x="256" y="442" font-family="Microsoft YaHei, Noto Sans SC, sans-serif" '
        f'font-size="24" fill="#666666" text-anchor="middle">{html.escape(species_label)}'
        f' · {" / ".join(colors)}</text>\n'
        f"  {swatches}\n"
        '  <text x="16" y="28" font-family="sans-serif" font-size="16" fill="#AAAAAA">'
        "StoryCast offline SVG painter</text>\n"
        "</svg>\n"
    )


def _normalise_palette(palette: list[str] | None) -> list[str]:
    """Keep valid hex colours, pad with the default palette, always return 4."""
    values: list[str] = []
    for color in palette or []:
        candidate = str(color).strip()
        if _HEX_COLOR.match(candidate) and candidate.upper() not in values:
            values.append(candidate.upper())
    for fallback in _DEFAULT_PALETTE:
        if len(values) >= 4:
            break
        if fallback not in values:
            values.append(fallback)
    return values[:4]


def _safe_text(value: str, fallback: str) -> str:
    text = _SAFE_TEXT.sub("", str(value or "")).strip()
    if not text:
        return fallback
    return text[:24]


# --- cache helpers -----------------------------------------------------------


def _cache_digest(settings: Settings, prompt: str, size: str, cache_key: str) -> str:
    material = f"{settings.image_model}|{prompt}|{size}|{cache_key}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def _load_cached_image(settings: Settings, digest: str) -> GeneratedImage | None:
    cache_dir = Path(settings.image_cache_dir)
    meta_path = cache_dir / f"{digest}.json"
    if not meta_path.exists():
        return None
    try:
        meta = json.loads(meta_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):  # pragma: no cover - corrupt cache entry
        return None
    asset_path = cache_dir / str(meta.get("file") or f"{digest}.svg")
    if not asset_path.exists():
        return None
    suffix = asset_path.suffix.lower()
    mime = str(meta.get("mime") or ("image/svg+xml" if suffix == ".svg" else "image/png"))
    width = int(meta.get("width") or (OFFLINE_SIZE if suffix == ".svg" else 0))
    height = int(meta.get("height") or width)
    return GeneratedImage(
        path=asset_path,
        mime=mime,
        width=width,
        height=height,
        provider=str(meta.get("provider") or OFFLINE_PROVIDER),
        model=str(meta.get("model") or OFFLINE_MODEL),
        prompt=str(meta.get("prompt") or ""),
        negative_prompt=str(meta.get("negative_prompt") or ""),
        size=str(meta.get("size") or settings.image_size),
        degraded=bool(meta.get("degraded")),
        cached=True,
        latency_ms=0,
        reason=str(meta.get("reason") or ""),
        meta=meta,
    )


def _store_cached_image(
    settings: Settings,
    digest: str,
    data: bytes,
    suffix: str,
    meta: dict[str, Any],
) -> Path:
    cache_dir = Path(settings.image_cache_dir)
    cache_dir.mkdir(parents=True, exist_ok=True)
    asset_path = cache_dir / f"{digest}{suffix}"
    try:
        asset_path.write_bytes(data)
        payload = dict(meta, file=asset_path.name)
        (cache_dir / f"{digest}.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError as exc:  # pragma: no cover - unwritable cache dir
        logger.warning("image cache write failed: %s", exc)
    return asset_path


# --- small helpers -----------------------------------------------------------


def _detect_mime(data: bytes) -> tuple[str, str]:
    """Detect the real mime type / suffix of a downloaded image payload."""
    try:
        with Image.open(io.BytesIO(data)) as image:
            mime = Image.MIME.get(image.format or "", "image/png")
    except (OSError, ValueError):
        return "image/png", ".png"
    return mime, _MIME_SUFFIX.get(mime, ".png")


def _image_dimensions(data: bytes, suffix: str) -> tuple[int, int]:
    if suffix == ".svg":
        return OFFLINE_SIZE, OFFLINE_SIZE
    try:
        with Image.open(io.BytesIO(data)) as image:
            return int(image.width), int(image.height)
    except (OSError, ValueError):  # pragma: no cover - corrupt download
        return 0, 0


def _now_stamp() -> str:
    from ..schemas.common import utc_now

    return utc_now()


__all__ = [
    "GeneratedImage",
    "ImageGenerationError",
    "OFFLINE_PROVIDER",
    "OFFLINE_SIZE",
    "WANX_PROVIDER",
    "generate_image",
    "image_provider_status",
]
