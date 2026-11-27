"""Animate a picture-book page: 3-5s silent looping MP4 from the page illustration.

Two providers behind one interface (``POST /api/pages/{id}/animate``):

* **real 图生视频 API** — DashScope ``wanx2.1-i2v-turbo`` style async task.  The API
  needs a *public* image URL, so this path only triggers when the illustration asset
  already points at an http(s) URL (e.g. images generated straight from an OSS-backed
  pipeline).  Set ``VIDEO_MODE=real`` to require it.
* **local-kenburns fallback** — renders the same 3-5s silent clip offline with
  Pillow + FFmpeg: a ping-pong Ken Burns (zoom in → out) framed on the illustration.
  First and last frames match, so ``<video autoplay muted loop>`` loops seamlessly.

Either way the result is published as ``assets.kind="page_video"`` and the React
player swaps the ``<img>`` for ``<video autoplay muted loop playsinline>``; narration
is played separately by the player, which is why the clip itself stays silent.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import httpx
from PIL import Image, ImageDraw, ImageFilter

from ..config import Settings
from ..storage.db import Storage
from ..storage.files import FileStore

logger = logging.getLogger("storycast.animate")

W, H = 1280, 720
FPS = 24
LOCAL_PROVIDER = "local-kenburns"
DASHSCOPE_TASK_ENDPOINT = "/api/v1/services/aigc/video-generation/video-synthesis"
DASHSCOPE_TASK_QUERY = "/api/v1/tasks/{task_id}"
KLING_DEFAULT_MODEL = "kling-2.6"
KLING_CREATE_PATH = "/image-to-video/{model}"
KLING_QUERY_PATH = "/tasks"


class AnimateError(RuntimeError):
    """Page animation failed (validation / provider error)."""

    def __init__(self, message: str, *, status_code: int = 400):
        super().__init__(message)
        self.status_code = status_code


def _resolve_provider(settings: Settings, mode: str | None = None) -> str:
    """Pick the real i2v provider: kling / dashscope / local."""
    mode = (mode or settings.video_mode or "auto").strip().lower()
    provider = (settings.video_provider or "auto").strip().lower()
    key = (settings.video_api_key or "").strip()
    if mode == "mock" or not key:
        return "local"
    if provider in {"kling", "dashscope"}:
        return provider
    if key.startswith("api-key-kling") or "kling" in (settings.video_base_url or ""):
        return "kling"
    return "dashscope"


def provider_status(settings: Settings) -> dict[str, Any]:
    mode = (settings.video_mode or "auto").strip().lower()
    chosen = _resolve_provider(settings, mode)
    if chosen == "kling":
        return {
            "name": "kling",
            "model": settings.video_model or KLING_DEFAULT_MODEL,
            "mode": mode,
            "degraded": False,
            "reason": "Kling 图生视频（首帧 base64，无需公网图片 URL）",
        }
    if chosen == "dashscope":
        return {
            "name": "wanx-i2v",
            "model": settings.video_model,
            "mode": mode,
            "degraded": False,
            "reason": "需要页插画为公网 URL；本地素材自动走本地动效",
        }
    return {
        "name": LOCAL_PROVIDER,
        "model": "",
        "mode": mode,
        "degraded": mode != "mock",
        "reason": "未配置图生视频 Key，使用本地 Ken Burns 动效",
    }


# --- local renderer ----------------------------------------------------------


def _rounded_mask(size: tuple[int, int], radius: int) -> Image.Image:
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0], size[1]), radius=radius, fill=255)
    return mask


def _render_local_frames(source: Path, frame_dir: Path, duration: float, prompt: str = "") -> int:
    image = Image.open(source).convert("RGB")
    background = image.resize((W, H), Image.LANCZOS).filter(ImageFilter.GaussianBlur(28))
    background = Image.blend(background, Image.new("RGB", (W, H), (18, 14, 10)), 0.55)

    card_w, card_h = 720, 720
    left = (W - card_w) // 2
    top = (H - card_h) // 2
    mask = _rounded_mask((card_w, card_h), 26)

    total = max(2, int(round(duration * FPS)))
    for frame_index in range(total):
        # ping-pong progress 0 → 1 → 0 keeps first and last frame identical (seamless loop)
        t = frame_index / total
        phase = 1 - abs(2 * t - 1)
        zoom = 1.0 + 0.10 * phase
        crop_w = int(image.width / zoom)
        crop_h = int(image.height / zoom)
        span_x = image.width - crop_w
        span_y = image.height - crop_h
        x0 = int(span_x * (0.5 - 0.08 + 0.16 * phase))
        y0 = int(span_y * (0.5 - 0.05 + 0.10 * phase))
        card = image.crop((x0, y0, x0 + crop_w, y0 + crop_h)).resize((card_w, card_h), Image.LANCZOS)
        frame = background.copy()
        frame.paste(card, (left, top), mask)
        # soft light sweep for a little life
        sweep_x = int(W * phase)
        overlay = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        draw = ImageDraw.Draw(overlay)
        draw.ellipse((sweep_x - 420, -220, sweep_x + 420, H + 220), fill=(255, 238, 200, 16))
        frame = Image.alpha_composite(frame.convert("RGBA"), overlay).convert("RGB")
        frame.save(frame_dir / f"{frame_index:05d}.jpg", quality=90)
    return total


def _encode_local(frame_dir: Path, target: Path, duration: float) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-loglevel",
            "error",
            "-framerate",
            str(FPS),
            "-i",
            str(frame_dir / "%05d.jpg"),
            "-c:v",
            "libx264",
            "-preset",
            "medium",
            "-crf",
            "23",
            "-pix_fmt",
            "yuv420p",
            "-r",
            str(FPS),
            "-t",
            f"{duration:.2f}",
            "-movflags",
            "+faststart",
            "-an",
            str(target),
        ],
        check=True,
    )


def _render_local(source: Path, target: Path, duration: float, prompt: str = "") -> Path:
    work = Path(tempfile.mkdtemp(prefix="storycast-animate-"))
    try:
        frame_dir = work / "frames"
        frame_dir.mkdir(parents=True, exist_ok=True)
        _render_local_frames(source, frame_dir, duration, prompt)
        _encode_local(frame_dir, target, duration)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    return target


# --- DashScope i2v (real provider) -------------------------------------------


async def _generate_via_dashscope(img_url: str, prompt: str, settings: Settings, target: Path) -> Path:
    key = (settings.video_api_key or "").strip()
    base = (settings.video_base_url or "").rstrip("/")
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json", "X-DashScope-Async": "enable"}
    payload = {
        "model": settings.video_model,
        "input": {"img_url": img_url, "prompt": prompt or "subtle gentle motion, children picture book, loop"},
        "parameters": {"resolution": "720P", "duration": int(max(3, min(5, round(settings.video_duration_s))))},
    }
    async with httpx.AsyncClient(timeout=settings.video_timeout_s) as client:
        submit = await client.post(base + DASHSCOPE_TASK_ENDPOINT, headers=headers, json=payload)
        submit.raise_for_status()
        task_id = (submit.json().get("output") or {}).get("task_id")
        if not task_id:
            raise AnimateError("图生视频任务提交失败", status_code=502)
        for _ in range(int(settings.video_timeout_s / 3)):
            await asyncio.sleep(3)
            query = await client.get(base + DASHSCOPE_TASK_QUERY.format(task_id=task_id), headers=headers)
            query.raise_for_status()
            output = query.json().get("output") or {}
            if output.get("task_status") == "SUCCEEDED":
                results = output.get("results") or []
                video_url = results[0].get("url") if results else ""
                if not video_url:
                    raise AnimateError("图生视频成功但未返回视频地址", status_code=502)
                video = await client.get(video_url, follow_redirects=True)
                video.raise_for_status()
                target.write_bytes(video.content)
                return target
            if output.get("task_status") in {"FAILED", "CANCELED"}:
                raise AnimateError(f"图生视频失败：{output.get('message') or output.get('task_status')}", status_code=502)
    raise AnimateError("图生视频超时", status_code=504)


# --- Kling (real provider, base64 first frame so no public URL needed) ------


async def _generate_via_kling(source_path: Path, prompt: str, settings: Settings, target: Path) -> Path:
    key = (settings.video_api_key or "").strip()
    base = (settings.video_base_url or "https://api-beijing.klingai.com").rstrip("/")
    model = (settings.video_model or KLING_DEFAULT_MODEL).strip() or KLING_DEFAULT_MODEL
    image_b64 = base64.b64encode(source_path.read_bytes()).decode("ascii")
    text_prompt = prompt or "温柔自然的绘本动效，角色轻微动作，镜头缓慢推进，画面稳定"
    payload = {
        "contents": [
            {"type": "prompt", "text": text_prompt[:2500]},
            {"type": "first_frame", "url": image_b64},
        ],
        "settings": {
            "audio": "off",
            "resolution": "720p",
            "duration": 5 if settings.video_duration_s >= 5 else 5,
        },
        "options": {"watermark_info": {"enabled": False}, "external_task_id": ""},
    }
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    async with httpx.AsyncClient(timeout=settings.video_timeout_s) as client:
        response = await client.post(base + KLING_CREATE_PATH.format(model=model), headers=headers, json=payload)
        if response.status_code >= 400:
            raise AnimateError(f"Kling 提交失败 HTTP {response.status_code}: {response.text[:200]}", status_code=502)
        data = response.json()
        if data.get("code") not in (0, None):
            raise AnimateError(f"Kling 提交失败：{data.get('message') or data.get('code')}", status_code=502)
        task_id = str((data.get("data") or {}).get("id") or "")
        if not task_id:
            raise AnimateError("Kling 未返回 task id", status_code=502)
        for _ in range(int(settings.video_timeout_s / 5)):
            await asyncio.sleep(5)
            query = await client.get(base + KLING_QUERY_PATH, headers=headers, params={"task_ids": task_id})
            query.raise_for_status()
            payload_data = query.json().get("data") or []
            record = payload_data[0] if isinstance(payload_data, list) and payload_data else {}
            status = str(record.get("status") or "")
            if status == "succeeded":
                outputs = record.get("outputs") or []
                video_url = next((item.get("url") for item in outputs if item.get("type") == "video"), "")
                if not video_url:
                    raise AnimateError("Kling 成功但未返回视频地址", status_code=502)
                media = await client.get(
                    video_url,
                    follow_redirects=True,
                    headers={"Referer": "https://klingai.com", "User-Agent": "Mozilla/5.0"},
                )
                media.raise_for_status()
                target.write_bytes(media.content)
                return target
            if status in {"failed"}:
                raise AnimateError(f"Kling 生成失败：{record.get('message') or status}", status_code=502)
    raise AnimateError("Kling 生成超时", status_code=504)


# --- orchestration -----------------------------------------------------------


def _find_page_illustration(storage: Storage, page: dict[str, Any]) -> dict[str, Any] | None:
    return storage.find_one(
        "assets", {"book_id": page["book_id"], "owner_type": "page", "owner_id": page["id"], "kind": "illustration"}
    )


def animate_page(
    *,
    storage: Storage,
    files: FileStore,
    settings: Settings,
    page_id: str,
    prompt: str = "",
    duration: float = 0.0,
    force: bool = False,
) -> dict[str, Any]:
    """Generate (or reuse) the 3-5s silent loop video for one page."""
    page = storage.get("pages", page_id)
    if page is None:
        raise AnimateError("页面不存在", status_code=404)
    illustration = _find_page_illustration(storage, page)
    if illustration is None or not Path(illustration.get("path", "")).exists():
        raise AnimateError("该页还没有插画，请先生成页插画", status_code=400)

    seconds = float(duration or settings.video_duration_s or 4.0)
    seconds = max(3.0, min(5.0, seconds))
    prompt = (prompt or "").strip()
    book_id = page["book_id"]
    source_path = Path(illustration["path"])
    digest = hashlib.sha256(
        json.dumps(
            {"page": page_id, "prompt": prompt, "duration": round(seconds, 2), "src": source_path.stat().st_mtime_ns},
            sort_keys=True,
        ).encode("utf-8")
    ).hexdigest()[:10]

    existing = storage.find_one(
        "assets", {"book_id": book_id, "owner_type": "page", "owner_id": page_id, "kind": "page_video"}
    )
    if not force and existing and (existing.get("meta_json") or {}).get("digest") == digest:
        return {
            "asset": existing,
            "provider": (existing.get("meta_json") or {}).get("provider", LOCAL_PROVIDER),
            "degraded": bool((existing.get("meta_json") or {}).get("degraded")),
            "reason": "",
            "duration": (existing.get("meta_json") or {}).get("duration", seconds),
            "reused": True,
        }

    mode = (settings.video_mode or "auto").strip().lower()
    provider = LOCAL_PROVIDER
    degraded = False
    reason = ""
    workdir = Path(settings.data_dir) / "video_cache"
    workdir.mkdir(parents=True, exist_ok=True)
    target = workdir / f"page-{page_id}-{digest}.mp4"

    public_url = str(illustration.get("url") or "")
    chosen = _resolve_provider(settings, mode)
    provider_model = (settings.video_model or KLING_DEFAULT_MODEL) if chosen != "local" else ""
    try:
        if chosen == "kling":
            import asyncio as _asyncio

            _asyncio.run(_generate_via_kling(source_path, prompt, settings, target))
            provider = "kling"
        elif chosen == "dashscope" and public_url.startswith(("http://", "https://")):
            import asyncio as _asyncio

            _asyncio.run(_generate_via_dashscope(public_url, prompt, settings, target))
            provider = "wanx-i2v"
        else:
            if mode == "real":
                raise AnimateError(
                    "VIDEO_MODE=real 需要可用的图生视频 provider（Kling Key 或公网图片 URL）", status_code=503
                )
            _render_local(source_path, target, seconds, prompt)
            provider = LOCAL_PROVIDER
            provider_model = ""
            if chosen == "dashscope":
                reason = "万相图生视频需要公网图片 URL；已用本地 Ken Burns 循环动效兜底"
                degraded = mode == "auto"
    except AnimateError as exc:
        # Provider/account errors (e.g. Kling "balance not enough") degrade loudly in
        # auto mode so the teacher still gets a playable page, with the reason shown.
        if mode == "real" or chosen == "local":
            raise
        logger.warning("i2v provider %s failed, falling back to local renderer: %s", chosen, exc)
        _render_local(source_path, target, seconds, prompt)
        provider = LOCAL_PROVIDER
        provider_model = ""
        degraded = True
        reason = f"图生视频调用失败（{str(exc)[:120]}），已降级本地 Ken Burns 动效"
    except Exception as exc:  # noqa: BLE001 - degrade to local renderer
        if mode == "real":
            raise AnimateError(f"图生视频调用失败：{type(exc).__name__}: {exc}", status_code=502) from exc
        logger.warning("i2v failed, falling back to local renderer: %s", exc)
        _render_local(source_path, target, seconds, prompt)
        provider = LOCAL_PROVIDER
        provider_model = ""
        degraded = True
        reason = f"图生视频 API 不可用（{type(exc).__name__}），已降级本地动效"

    stored = files.copy(target, name=f"page-{page['index_no']:02d}-{digest}.mp4", subdir=f"videos/{book_id}")
    meta = {
        "page_id": page_id,
        "page_index": page["index_no"],
        "digest": digest,
        "provider": provider,
        "model": provider_model,
        "prompt": prompt,
        "duration": round(seconds, 2),
        "degraded": degraded,
        "reason": reason,
        "source_asset_id": illustration["id"],
    }
    payload = {
        "book_id": book_id,
        "owner_type": "page",
        "owner_id": page_id,
        "kind": "page_video",
        "path": str(stored.path),
        "url": stored.url,
        "mime": "video/mp4",
        "width": W,
        "height": H,
        "transparent": False,
        "provider": provider,
        "prompt": prompt,
        "source_asset_id": illustration["id"],
        "meta_json": meta,
    }
    if existing:
        asset = storage.update("assets", existing["id"], payload)
    else:
        asset = storage.insert("assets", payload)
    return {
        "asset": asset,
        "provider": provider,
        "degraded": degraded,
        "reason": reason,
        "duration": round(seconds, 2),
        "reused": False,
    }


__all__ = ["AnimateError", "animate_page", "provider_status"]
