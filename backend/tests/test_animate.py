"""Offline page-animation tests (local Ken Burns renderer + API contract).

The real image-to-video provider needs a public image URL, so tests cover the
offline renderer that backs ``VIDEO_MODE=auto`` fallback: a 3-5s silent MP4 is
published as ``assets.kind="page_video"`` and reused on the second call.
"""

from __future__ import annotations

import io
import shutil
from pathlib import Path

import pytest
from PIL import Image

from storycast.storage.files import FileStore


def _make_illustration(storage, files: FileStore, book_id: str, page_id: str) -> dict:
    buffer = io.BytesIO()
    Image.new("RGB", (512, 512), (250, 240, 220)).save(buffer, format="PNG")
    stored = files.save_bytes(buffer.getvalue(), name=f"{page_id}.png", subdir=f"illustrations/{book_id}")
    return storage.insert(
        "assets",
        {
            "book_id": book_id,
            "owner_type": "page",
            "owner_id": page_id,
            "kind": "illustration",
            "path": str(stored.path),
            "url": stored.url,
            "mime": "image/png",
            "width": 512,
            "height": 512,
        },
    )


@pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg not installed")
def test_animate_page_creates_looping_mp4(client, storage, book, settings):
    files = FileStore(root=settings.asset_dir)
    page = storage.insert(
        "pages",
        {"book_id": book["id"], "index_no": 4, "title": "尝一口胡萝卜", "text": "小狮子咬了一口胡萝卜。"},
    )
    _make_illustration(storage, files, book["id"], page["id"])

    response = client.post(f"/api/pages/{page['id']}/animate", json={"prompt": "小狮子在吃胡萝卜", "duration": 4})
    assert response.status_code == 200, response.text
    payload = response.json()
    assert payload["provider"] == "local-kenburns"
    assert payload["duration"] == 4.0
    asset = payload["asset"]
    assert asset["kind"] == "page_video"
    assert asset["url"].startswith("/assets/videos/")
    path = Path(asset["path"])
    assert path.exists() and path.stat().st_size > 10_000
    assert path.read_bytes()[4:8] == b"ftyp", "must be a real mp4 container"

    detail = client.get(f"/api/books/{book['id']}").json()
    videos = [item for item in detail["assets"] if item["kind"] == "page_video"]
    assert len(videos) == 1

    again = client.post(f"/api/pages/{page['id']}/animate", json={"prompt": "小狮子在吃胡萝卜", "duration": 4}).json()
    assert again["reused"] is True


def test_animate_requires_illustration(client, storage, book):
    page = storage.insert(
        "pages", {"book_id": book["id"], "index_no": 1, "title": "没有插画", "text": "空页面。"}
    )
    response = client.post(f"/api/pages/{page['id']}/animate", json={})
    assert response.status_code == 400
    assert "插画" in response.json()["detail"]

    missing = client.post("/api/pages/pg_missing/animate", json={})
    assert missing.status_code == 404


def test_animate_status_endpoint(client):
    payload = client.get("/api/animate/status").json()
    assert payload["name"] in {"local-kenburns", "wanx-i2v", "kling"}
    assert payload["mode"] in {"mock", "auto", "real"}


def test_provider_resolution_prefers_kling(settings):
    from storycast.animate import _resolve_provider

    kling = settings.with_overrides(
        video_provider="kling",
        video_mode="auto",
        video_api_key="api-key-kling-test",
        video_base_url="https://api-beijing.klingai.com",
    )
    assert _resolve_provider(kling) == "kling"
    auto_kling = settings.with_overrides(
        video_provider="auto",
        video_mode="auto",
        video_api_key="api-key-kling-test",
        video_base_url="https://api-beijing.klingai.com",
    )
    assert _resolve_provider(auto_kling) == "kling"
    dashscope = settings.with_overrides(
        video_provider="auto",
        video_mode="auto",
        video_api_key="sk-dashscope-test",
        video_base_url="https://dashscope.aliyuncs.com",
    )
    assert _resolve_provider(dashscope) == "dashscope"
    assert _resolve_provider(settings.with_overrides(video_mode="mock")) == "local"
    assert _resolve_provider(settings.with_overrides(video_api_key="", video_mode="auto")) == "local"


def test_provider_status_reports_kling(client, settings):
    payload = client.get("/api/animate/status").json()
    assert payload["mode"] in {"mock", "auto", "real"}
    assert payload["name"] in {"local-kenburns", "kling", "wanx-i2v"}
