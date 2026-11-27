"""Unit tests for the offline interactive templates, sanitiser and generator.

These tests never touch the network: the mock provider plus the template library are
the whole offline surface, exactly like the demo machine.
"""

from __future__ import annotations

import json

import pytest

import storycast.interactive.mock  # noqa: F401  (registers the interactive_page fixture)
from storycast.interactive import generator, templates
from storycast.llm.base import JSONGuardError, LLMResponse
from storycast.llm.mock import JSON_HANDLERS, MockProvider
from storycast.prompts.interactive import InteractiveLLMPayload

PAGE = {
    "title": "秋天的第一片叶子",
    "text": "小兔子跳进树林，捡起一片金黄的枫叶。风儿轻轻吹，叶子飘呀飘。",
    "character_names": ["小兔子", "小松鼠"],
    "interaction_hint": "点击枫叶，叶子会飘落",
    "requirement": "课堂投屏使用",
}

PLAY_MARKERS = {
    "tap": 'class="actor"',
    "drag": 'class="basket"',
    "quiz": 'id="options"',
    "sort": 'class="leaf-sort"',
    "reveal": 'class="flip-card"',
    "paint": 'id="paint-canvas"',
}


def _document(kind: str) -> tuple[templates.TemplateParts, str]:
    parts = templates.render(kind, **PAGE)
    return parts, generator.build_document(parts.html, parts.css, parts.js, title=parts.title)


# ---------------------------------------------------------------------------
# templates
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", templates.TEMPLATE_KINDS)
def test_template_documents_are_complete_self_contained_and_playable(kind: str):
    parts, document = _document(kind)
    assert parts.kind == kind
    assert parts.title and parts.description
    assert document.startswith("<!DOCTYPE html>")
    assert '<meta charset="utf-8">' in document
    assert "viewport" in document
    assert "<style>" in document and "<script>" in document
    assert PLAY_MARKERS[kind] in document
    assert "秋天的第一片叶子" in document
    assert "点击枫叶" in document or "课堂投屏使用" in document
    # zero external resources / network calls
    lowered = document.lower()
    for token in ("http://", "https://", "<script src", "@import", "fetch(", "xmlhttprequest", "websocket"):
        assert token not in lowered
    # real interaction logic with success feedback
    assert "addEventListener" in parts.js
    assert "celebrate(" in parts.js
    assert len(document) <= generator.MAX_DOCUMENT


def test_tap_template_has_one_button_per_character():
    parts, document = _document("tap")
    assert document.count('<button class="actor"') == 2
    assert "小松鼠" in document
    assert "data.question" in parts.js
    assert "data.line" in parts.js


def test_drag_template_exposes_pointer_keyboard_and_basket():
    parts, _ = _document("drag")
    assert parts.js.count('class="leaf"') == 0  # leaves live in HTML, not JS
    assert "pointerdown" in parts.js and "pointermove" in parts.js and "pointerup" in parts.js
    assert "setPointerCapture" in parts.js
    assert 'event.key === "Enter"' in parts.js
    assert 'class="leaf"' in parts.html


def test_quiz_template_renders_three_questions_with_three_options():
    parts, _ = _document("quiz")
    payload = parts.js.split("var QUESTIONS = ", 1)[1].split(";\n", 1)[0]
    questions = json.loads(payload)
    assert len(questions) == 3
    assert all(len(item["options"]) == 3 for item in questions)
    assert all(0 <= item["answer"] < 3 for item in questions)
    assert all(len(set(item["options"])) == 3 for item in questions)
    assert "小兔子" in {option for item in questions for option in item["options"]}
    assert "window.setTimeout" in parts.js


def test_sort_template_has_four_ranked_shapes():
    parts, document = _document("sort")
    assert document.count('class="leaf-sort"') == 4
    for rank in (1, 2, 3, 4):
        assert f'data-rank="{rank}"' in document
    assert "expectedRank" in parts.js


def test_reveal_template_has_four_flip_cards():
    parts, document = _document("reveal")
    assert document.count('class="flip-card"') == 4
    assert "rotateY" in parts.css
    assert "aria-pressed" in document


def test_paint_template_has_canvas_swatches_and_clear_button():
    parts, document = _document("paint")
    assert "paint-canvas" in document
    assert 'class="swatch' in document
    assert 'id="clear"' in document
    assert "getContext" in parts.js
    assert "pointermove" in parts.js


def test_templates_vary_with_page_parameters():
    first = templates.render("tap", title="第一页", text="小兔子在树林里散步。", character_names=["小兔子"])
    second = templates.render("tap", title="第二页", text="小熊在河边喝水。", character_names=["小熊"])
    assert first.html != second.html
    assert "小兔子" in first.html and "小熊" in second.html
    unknown = templates.render("not-a-kind", title="兜底", text="小兔子。", character_names=["小兔子"])
    assert unknown.kind == "tap"


# ---------------------------------------------------------------------------
# mock fixture
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", templates.TEMPLATE_KINDS)
def test_mock_fixture_returns_schema_valid_playable_payload(kind: str):
    handler = JSON_HANDLERS["interactive_page"]
    raw = handler(
        {
            "kind": kind,
            "page_title": "秋天的第一片叶子",
            "book_title": "秋天·绘本",
            "page_index": 1,
            "text": PAGE["text"],
            "character_names": PAGE["character_names"],
            "interaction_hint": PAGE["interaction_hint"],
            "requirement": "课堂投屏使用",
        }
    )
    payload = InteractiveLLMPayload.model_validate(raw)
    assert payload.title and payload.description
    assert payload.html and payload.css and payload.js
    assert "秋天的第一片叶子" in payload.html
    assert "addEventListener" in payload.js
    document = generator.build_document(payload.html, payload.css, payload.js, title=payload.title)
    assert document.startswith("<!DOCTYPE html>")
    assert PLAY_MARKERS[kind] in document


def test_mock_fixture_varies_with_page_context_and_unknown_kind_falls_back():
    handler = JSON_HANDLERS["interactive_page"]
    first = handler({"kind": "tap", "page_title": "第一页", "text": "小兔子在树林里。", "character_names": ["小兔子"]})
    second = handler({"kind": "tap", "page_title": "第二页", "text": "小熊在河边。", "character_names": ["小熊"]})
    assert first["html"] != second["html"]
    assert "小兔子" in first["html"] and "小熊" in second["html"]
    fallback = handler({"kind": "unknown", "page_title": "未知", "text": "小兔子。", "character_names": ["小兔子"]})
    assert '<button class="actor"' in fallback["html"]


# ---------------------------------------------------------------------------
# sanitiser
# ---------------------------------------------------------------------------


def test_sanitizer_removes_external_scripts_urls_and_network_calls():
    raw_html = (
        '<div id="ok">好</div>'
        '<script src="https://cdn.example/x.js"></script>'
        '<img src="https://cdn.example/a.png">'
        '<iframe src="https://cdn.example/embed"></iframe>'
        '<a href="https://cdn.example/page">链接</a>'
        '<link rel="stylesheet" href="https://cdn.example/a.css">'
    )
    raw_css = '@import url("https://fonts.example/x.css"); body { background: url(https://cdn.example/bg.png); }'
    raw_js = (
        'fetch("https://api.example/data");'
        'var request = new XMLHttpRequest();'
        'var socket = new WebSocket("wss://api.example/ws");'
        'eval("1 + 1");'
        'import("./module.js");'
    )
    parts = generator.sanitize_parts(html=raw_html, css=raw_css, js=raw_js)
    assert parts.warnings
    blob = parts.html + parts.css + parts.js
    for token in (
        "http://",
        "https://",
        "<script src",
        "fetch(",
        "XMLHttpRequest",
        "WebSocket",
        "eval(",
        "import(",
        "@import",
    ):
        assert token not in blob
    assert "好" in parts.html


def test_sanitizer_keeps_inline_script_and_inline_svg():
    html = '<div id="a">x</div><script>document.getElementById("a").textContent = "ok";</script>'
    cleaned, warnings = generator.sanitize_snippet(html, label="html")
    assert cleaned == html
    assert warnings == []
    svg = '<svg viewBox="0 0 10 10"><circle cx="5" cy="5" r="4" fill="#f90"/></svg>'
    cleaned_svg, svg_warnings = generator.sanitize_snippet(svg, label="html")
    assert cleaned_svg == svg and not svg_warnings


def test_sanitizer_removes_protocol_relative_urls():
    cleaned, warnings = generator.sanitize_snippet('<img src="//cdn.example/a.png">', label="html")
    assert "cdn.example" not in cleaned
    assert warnings


# ---------------------------------------------------------------------------
# generator: happy path, truncation, degradation
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("kind", templates.TEMPLATE_KINDS)
async def test_generator_mock_provider_produces_complete_document(kind: str):
    result = await generator.generate(
        MockProvider(),
        kind=kind,
        title=PAGE["title"],
        text=PAGE["text"],
        character_names=PAGE["character_names"],
        interaction_hint=PAGE["interaction_hint"],
        requirement=PAGE["requirement"],
        book_title="秋天·绘本",
        page_index=1,
    )
    assert result.provider == "mock"
    assert result.degraded is False
    assert result.document.startswith("<!DOCTYPE html>")
    assert result.html and result.css and result.js
    assert PLAY_MARKERS[kind] in result.document
    assert "http://" not in result.document.lower()
    assert not result.warnings


async def test_generator_degrades_dirty_llm_output_to_playable_template(monkeypatch):
    dirty = {
        "title": "坏页面",
        "description": "带有外链",
        "html": '<div><img src="https://evil.example/a.png"></div><script src="https://evil.example/x.js"></script>',
        "css": "@import url(https://evil.example/a.css); body { color: red; }",
        "js": 'fetch("https://evil.example/api"); eval("1");',
    }
    monkeypatch.setitem(JSON_HANDLERS, "interactive_page", lambda _context: dirty)
    result = await generator.generate(
        MockProvider(),
        kind="quiz",
        title="测试页",
        text="小兔子跳进树林，捡起一片金黄的枫叶。",
        character_names=["小兔子"],
    )
    assert result.degraded is True
    assert result.provider == "template"
    assert result.document.startswith("<!DOCTYPE html>")
    assert "小兔子" in result.document
    assert 'id="options"' in result.document  # the fallback is a real quiz, not an empty shell
    assert result.warnings
    assert "http://" not in result.document.lower()
    assert "https" not in result.document.lower()
    assert "fetch(" not in result.document


class _BrokenProvider(MockProvider):
    """Provider that cannot produce usable JSON (simulates a hard LLM failure)."""

    mode = "real"

    async def complete_json(self, messages, **kwargs):  # type: ignore[override]
        raise JSONGuardError("simulated invalid JSON")


async def test_generator_falls_back_when_provider_fails():
    result = await generator.generate(
        _BrokenProvider(),
        kind="tap",
        title="兜底页",
        text="小熊在河边喝水。",
        character_names=["小熊"],
    )
    assert result.provider == "template"
    assert result.degraded is True
    assert result.document.startswith("<!DOCTYPE html>")
    assert "小熊" in result.document


async def test_generator_falls_back_when_payload_is_not_an_object(monkeypatch):
    monkeypatch.setitem(JSON_HANDLERS, "interactive_page", lambda _context: ["not", "an", "object"])
    result = await generator.generate(MockProvider(), kind="tap", title="x", text="小兔子。", character_names=["小兔子"])
    assert result.provider == "template"
    assert result.degraded is True
    assert result.document.startswith("<!DOCTYPE html>")


async def test_generator_truncates_overlong_fragments(monkeypatch):
    huge = {
        "title": "长" * 200,
        "description": "描" * 800,
        "html": "<div>" + "x" * 30_000 + "</div>",
        "css": "y" * 20_000,
        "js": "z" * 30_000,
    }
    monkeypatch.setitem(JSON_HANDLERS, "interactive_page", lambda _context: huge)
    result = await generator.generate(MockProvider(), kind="tap", title="x", text="小兔子。", character_names=["小兔子"])
    assert result.provider == "mock"
    assert result.degraded is False
    assert len(result.html) == generator.MAX_HTML
    assert len(result.css) == generator.MAX_CSS
    assert len(result.js) == generator.MAX_JS
    assert len(result.title) <= generator.MAX_TITLE
    assert len(result.description) <= generator.MAX_DESCRIPTION
    assert len(result.document) <= generator.MAX_DOCUMENT
    assert any("truncated" in warning for warning in result.warnings)


# ---------------------------------------------------------------------------
# provider degradation flag + document envelope
# ---------------------------------------------------------------------------


def test_provider_degraded_flag_only_marks_real_to_mock_fallback():
    response = LLMResponse(text="{}", provider="mock")
    assert generator.provider_degraded(MockProvider(), response) is False

    class AutoFailed:
        mode = "auto"
        degraded = True

    class AutoSilent:
        mode = "auto"
        degraded = False

    assert generator.provider_degraded(AutoFailed(), response) is True
    assert generator.provider_degraded(AutoSilent(), response) is True
    assert generator.provider_degraded(MockProvider(), LLMResponse(provider="deepseek-chat")) is False


def test_build_document_escapes_title_and_has_expected_envelope():
    document = generator.build_document(
        "<p>正文</p>",
        "body { color: #333; }",
        "var answer = 42;",
        title="<script>alert(1)</script>",
    )
    assert document.startswith("<!DOCTYPE html>")
    assert "<title>&lt;script&gt;alert(1)&lt;/script&gt;</title>" in document
    assert "<p>正文</p>" in document
    assert "body { color: #333; }" in document
    assert "var answer = 42;" in document
