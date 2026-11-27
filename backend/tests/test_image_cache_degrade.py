"""Regression: a degraded image fallback must not poison the generation cache.

When the real provider fails (rate limit / network), ``auto`` mode returns the offline
SVG painter — but that placeholder must stay ephemeral so the next request retries the
real provider.  ``IMAGE_MODE=mock`` is different: the painter *is* the provider there,
so its output is cached like any deterministic result (covered by
``tests/test_characters_image.py``).
"""

from __future__ import annotations

import pytest

from storycast.characters import imagegen


@pytest.fixture()
def auto_settings(settings):
    return settings.with_overrides(image_mode="auto", image_api_key="test-key")


async def test_degraded_fallback_is_not_cached(monkeypatch, auto_settings, tmp_path):
    calls = {"n": 0}

    async def failing_wanx(**kwargs):
        calls["n"] += 1
        raise RuntimeError("HTTP 429 rate limit")

    monkeypatch.setattr(imagegen, "_generate_via_wanx", failing_wanx)

    first = await imagegen.generate_image("一只小白兔", cache_key="regression", settings=auto_settings)
    second = await imagegen.generate_image("一只小白兔", cache_key="regression", settings=auto_settings)

    assert first.degraded is True and second.degraded is True
    assert first.provider == second.provider == imagegen.OFFLINE_PROVIDER
    # Both requests tried the real provider: the fallback was never served from cache.
    assert calls["n"] == 2
    # And no cache sidecar was written for the degraded digest.
    cache_dir = auto_settings.image_cache_dir
    assert not list(cache_dir.glob("*.json"))


async def test_successful_image_is_cached(monkeypatch, auto_settings):
    calls = {"n": 0}
    png_bytes = _tiny_png()

    async def fake_wanx(**kwargs):
        calls["n"] += 1
        return png_bytes

    monkeypatch.setattr(imagegen, "_generate_via_wanx", fake_wanx)

    first = await imagegen.generate_image("一只小白兔", cache_key="cached", settings=auto_settings)
    second = await imagegen.generate_image("一只小白兔", cache_key="cached", settings=auto_settings)

    assert first.degraded is False
    assert second.cached is True
    assert calls["n"] == 1
    assert first.path.exists()


def _tiny_png() -> bytes:
    import io

    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), (250, 245, 235)).save(buffer, format="PNG")
    return buffer.getvalue()
