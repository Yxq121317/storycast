"""LLM -> self-contained interactive page generator with a hard safety envelope.

Pipeline::

    page text/characters
        -> prompt (interactive_page JSON contract)
        -> provider.complete_json (auto provider may degrade to the mock)
        -> InteractiveLLMPayload fragments (title/description/html/css/js)
        -> sanitise (no external URL, no <script src>, no network/eval calls)
        -> truncate (bounded snippets / bounded document)
        -> assemble a complete <!DOCTYPE html> document for the sandboxed iframe
        -> on *any* invalid or unsafe reply: deterministic offline template fallback
           (``provider="template"``, ``degraded=True``) that is still playable.

Safety model
------------
The preview runs in ``<iframe sandbox="allow-scripts">`` (no ``allow-same-origin``),
so scripts execute but cannot touch the app origin.  Even so the generator strips
everything that would phone home or break the "single self-contained file" promise:

* ``<script src=...>``, ``<link>``, ``<iframe>``, ``<base>`` and media tags that
  reference an external URL are removed;
* ``http(s)://`` and protocol-relative URLs are removed from every fragment;
* any fragment containing ``fetch(``/``XMLHttpRequest``/``WebSocket``/``eval(``/
  ``import(`` (or CSS ``@import``) is dropped and the whole page degrades to a
  template, because a half-mangled script would not be playable;
* snippets are capped (html 20k / css 12k / js 20k) and the assembled document is
  capped, so a runaway generation can never bloat the DB or the iframe.
"""

from __future__ import annotations

import html as _html
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from ..llm.base import BaseLLMProvider, LLMResponse
from ..prompts.interactive import InteractiveLLMPayload, build_interactive_messages
from . import templates

MAX_HTML = 20_000
MAX_CSS = 12_000
MAX_JS = 20_000
MAX_TITLE = 80
MAX_DESCRIPTION = 300
MAX_DOCUMENT = 64_000

#: Runtime APIs that would let a page talk to the network or execute strings.
FORBIDDEN_RUNTIME_TOKENS: tuple[str, ...] = ("fetch(", "XMLHttpRequest", "WebSocket", "eval(", "import(")

#: Style directives that would pull in external stylesheets/fonts.
FORBIDDEN_STYLE_TOKENS: tuple[str, ...] = ("@import",)

_DOC_TEMPLATE = (
    "<!DOCTYPE html>\n"
    '<html lang="zh-CN">\n'
    "<head>\n"
    '<meta charset="utf-8">\n'
    '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
    '<meta name="color-scheme" content="light">\n'
    "<title>@@TITLE@@</title>\n"
    "<style>\n@@CSS@@\n</style>\n"
    "</head>\n"
    "<body>\n@@HTML@@\n"
    "<script>\n@@JS@@\n</script>\n"
    "</body>\n"
    "</html>\n"
)

_EXTERNAL_SCRIPT = re.compile(r"<script\b[^>]*\bsrc\s*=[^>]*>\s*(?:.*?</script\s*>)?", re.IGNORECASE | re.DOTALL)
_LINK_TAG = re.compile(r"<link\b[^>]*>", re.IGNORECASE)
_IFRAME_PAIR = re.compile(r"<iframe\b[^>]*>.*?</iframe\s*>", re.IGNORECASE | re.DOTALL)
_IFRAME_TAG = re.compile(r"<iframe\b[^>]*>", re.IGNORECASE)
_BASE_TAG = re.compile(r"<base\b[^>]*>", re.IGNORECASE)
_EXTERNAL_MEDIA_TAG = re.compile(
    r"<(?:img|source|video|audio|embed|object|track)\b[^>]*(?:https?:)?//[^>]*>",
    re.IGNORECASE,
)
_STYLE_IMPORT = re.compile(r"@import[^;]*;?", re.IGNORECASE)
_URL = re.compile(r"https?://[^\s\"'<>)]*", re.IGNORECASE)
_PROTOCOL_RELATIVE = re.compile(
    r"(?<![:/\w])//(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}(?:/[^\s\"'<>)]*)?",
    re.IGNORECASE,
)
_SCRIPT_CLOSE = re.compile(r"</script", re.IGNORECASE)
_STYLE_CLOSE = re.compile(r"</style", re.IGNORECASE)


@dataclass(frozen=True)
class SanitizedParts:
    """Result of sanitising one interactive page: cleaned snippets + warnings."""

    html: str
    css: str
    js: str
    warnings: list[str] = field(default_factory=list)


@dataclass
class GeneratedInteractive:
    """A generated (or template-degraded) interactive page, ready to persist."""

    title: str
    description: str
    html: str
    css: str
    js: str
    document: str
    provider: str = ""
    degraded: bool = False
    warnings: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# truncation helpers
# ---------------------------------------------------------------------------


def _truncate(text: str, limit: int, label: str, warnings: list[str]) -> str:
    """Cap a snippet, recording a warning so callers can surface the trade-off."""
    value = text or ""
    if limit <= 0 or len(value) <= limit:
        return value
    warnings.append(f"{label}: truncated from {len(value)} to {limit} chars")
    return value[:limit]


def _clip(value: Any, limit: int) -> str:
    text = str(value or "").strip()
    if limit <= 0 or len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


# ---------------------------------------------------------------------------
# sanitisation
# ---------------------------------------------------------------------------


def _drop_fragment(text: str, label: str, warnings: list[str], reason: str) -> str:
    warnings.append(f"{label}: dropped fragment ({reason})")
    return ""


def sanitize_snippet(text: str, *, label: str = "fragment") -> tuple[str, list[str]]:
    """Strip external resources and network/eval calls from one HTML/CSS/JS snippet.

    Returns ``(cleaned, warnings)``.  A non-empty warning list means the caller
    should treat the page as degraded; this module's generator then swaps in an
    offline template so the classroom never gets a half-broken game.
    """
    warnings: list[str] = []
    cleaned = str(text or "")
    if not cleaned.strip():
        return "", warnings

    # External scripts / stylesheets / embedding / base URL are removed outright.
    for pattern, reason in (
        (_EXTERNAL_SCRIPT, "external <script src>"),
        (_LINK_TAG, "<link> external stylesheet"),
        (_IFRAME_PAIR, "<iframe> embed"),
        (_IFRAME_TAG, "<iframe> embed"),
        (_BASE_TAG, "<base> URL override"),
        (_EXTERNAL_MEDIA_TAG, "external media tag"),
    ):
        updated = pattern.sub("", cleaned)
        if updated != cleaned:
            warnings.append(f"{label}: removed {reason}")
            cleaned = updated

    updated = _STYLE_IMPORT.sub("", cleaned)
    if updated != cleaned:
        warnings.append(f"{label}: removed @import")
        cleaned = updated

    updated = _URL.sub("", cleaned)
    if updated != cleaned:
        warnings.append(f"{label}: removed external URL")
        cleaned = updated

    updated = _PROTOCOL_RELATIVE.sub("", cleaned)
    if updated != cleaned:
        warnings.append(f"{label}: removed protocol-relative URL")
        cleaned = updated

    tokens = FORBIDDEN_STYLE_TOKENS if label == "css" else FORBIDDEN_RUNTIME_TOKENS
    lowered = cleaned.lower()
    for token in tokens:
        if token.lower() in lowered:
            return _drop_fragment(cleaned, label, warnings, f"forbidden call {token!r}"), warnings

    if label == "js" and _SCRIPT_CLOSE.search(cleaned):
        return _drop_fragment(cleaned, label, warnings, "inline </script> inside JS"), warnings
    if label == "css" and _STYLE_CLOSE.search(cleaned):
        return _drop_fragment(cleaned, label, warnings, "inline </style> inside CSS"), warnings

    if not cleaned.strip():
        warnings.append(f"{label}: empty after sanitising")
    return cleaned, warnings


def sanitize_parts(*, html: str, css: str, js: str) -> SanitizedParts:
    """Sanitise the three fragments an LLM (or a teacher edit) supplies."""
    warnings: list[str] = []
    clean_html, html_warnings = sanitize_snippet(html, label="html")
    clean_css, css_warnings = sanitize_snippet(css, label="css")
    clean_js, js_warnings = sanitize_snippet(js, label="js")
    warnings.extend(html_warnings + css_warnings + js_warnings)
    return SanitizedParts(html=clean_html, css=clean_css, js=clean_js, warnings=warnings)


# ---------------------------------------------------------------------------
# document assembly
# ---------------------------------------------------------------------------


def build_document(html_part: str, css_part: str, js_part: str, *, title: str = "") -> str:
    """Assemble the complete self-contained HTML document served to the iframe."""
    safe_title = _html.escape(str(title or "互动页"), quote=False)
    safe_css = str(css_part or "").replace("</style", "<\\/style")
    safe_js = str(js_part or "").replace("</script", "<\\/script")
    return (
        _DOC_TEMPLATE.replace("@@TITLE@@", safe_title)
        .replace("@@CSS@@", safe_css)
        .replace("@@HTML@@", str(html_part or ""))
        .replace("@@JS@@", safe_js)
    )


# ---------------------------------------------------------------------------
# provider degradation helpers
# ---------------------------------------------------------------------------


def provider_degraded(provider: BaseLLMProvider | Any, response: LLMResponse | None) -> bool:
    """Whether the response actually came from the offline mock fallback.

    Forced ``LLM_MODE=mock`` is *not* a degradation (it is the configured demo
    mode); a real provider failing over to the mock is.
    """
    if bool(getattr(provider, "degraded", False)):
        return True
    mode = str(getattr(provider, "mode", "") or "").lower()
    actual = str(getattr(response, "provider", "") or "") if response is not None else ""
    if mode == "mock":
        return False
    return actual == "mock"


# ---------------------------------------------------------------------------
# template fallback
# ---------------------------------------------------------------------------


def _default_title(kind: str, params: dict[str, Any]) -> str:
    names = list(params.get("character_names") or [])
    subject = str(names[0]) if names else "小朋友"
    titles = {
        "tap": f"点一点{subject}",
        "drag": f"{subject}的落叶篮",
        "quiz": f"{subject}的绘本问答",
        "sort": f"{subject}来排序",
        "reveal": f"{subject}的小秘密",
        "paint": f"{subject}的画板",
    }
    return titles.get(kind, "互动小游戏")


def _render_fallback(kind: str, params: dict[str, Any], *, reason: str) -> GeneratedInteractive:
    """Render a deterministic, playable offline template and mark it degraded."""
    clean_title, title_warnings = sanitize_snippet(str(params.get("title") or ""), label="title")
    clean_text, text_warnings = sanitize_snippet(str(params.get("text") or ""), label="page text")
    clean_hint, hint_warnings = sanitize_snippet(str(params.get("interaction_hint") or ""), label="hint")
    clean_requirement, requirement_warnings = sanitize_snippet(
        str(params.get("requirement") or ""), label="requirement"
    )
    parts = templates.render(
        kind,
        title=clean_title,
        text=clean_text,
        character_names=list(params.get("character_names") or []),
        interaction_hint=clean_hint,
        requirement=clean_requirement,
    )
    sanitized = sanitize_parts(html=parts.html, css=parts.css, js=parts.js)
    limit_warnings: list[str] = []
    html_part = _truncate(sanitized.html, MAX_HTML, "html", limit_warnings)
    css_part = _truncate(sanitized.css, MAX_CSS, "css", limit_warnings)
    js_part = _truncate(sanitized.js, MAX_JS, "js", limit_warnings)
    warnings = [f"template fallback ({kind}): {reason}"]
    warnings.extend(title_warnings + text_warnings + hint_warnings + requirement_warnings)
    warnings.extend(sanitized.warnings)
    warnings.extend(limit_warnings)
    document = build_document(html_part, css_part, js_part, title=parts.title)
    return GeneratedInteractive(
        title=parts.title,
        description=parts.description,
        html=html_part,
        css=css_part,
        js=js_part,
        document=document,
        provider="template",
        degraded=True,
        warnings=warnings,
    )


# ---------------------------------------------------------------------------
# generation entry point
# ---------------------------------------------------------------------------


async def generate(
    provider: BaseLLMProvider,
    *,
    kind: str = "tap",
    title: str = "",
    text: str = "",
    character_names: Sequence[str] | None = None,
    interaction_hint: str = "",
    book_title: str = "",
    requirement: str = "",
    page_index: int = 0,
) -> GeneratedInteractive:
    """Generate one interactive page, degrading to a playable template on failure."""
    safe_kind = str(kind or "").strip()
    if safe_kind not in templates.TEMPLATE_KINDS:
        safe_kind = "tap"
    params: dict[str, Any] = {
        "title": title,
        "text": text,
        "character_names": list(character_names or []),
        "interaction_hint": interaction_hint,
        "requirement": requirement,
    }

    try:
        messages = build_interactive_messages(
            kind=safe_kind,
            book_title=book_title,
            page_title=title,
            text=text,
            character_names=list(character_names or []),
            interaction_hint=interaction_hint,
            requirement=requirement,
            page_index=page_index,
        )
        data, response = await provider.complete_json(
            messages,
            task="interactive_page",
            schema=InteractiveLLMPayload,
            context={
                "kind": safe_kind,
                "book_title": book_title,
                "page_title": title,
                "page_index": page_index,
                "text": _clip(text, 1200),
                "character_names": list(character_names or []),
                "interaction_hint": interaction_hint,
                "requirement": requirement,
            },
        )
        payload = InteractiveLLMPayload.model_validate(data)
    except Exception as exc:  # noqa: BLE001 - any provider/schema failure degrades to template
        return _render_fallback(safe_kind, params, reason=f"{type(exc).__name__}: {str(exc)[:160]}")

    sanitized = sanitize_parts(html=payload.html, css=payload.css, js=payload.js)
    if sanitized.warnings:
        return _render_fallback(
            safe_kind,
            params,
            reason="unsafe LLM output: " + "; ".join(sanitized.warnings)[:200],
        )
    if not (sanitized.html.strip() or sanitized.js.strip()):
        return _render_fallback(safe_kind, params, reason="LLM returned empty html/js fragments")

    meta_warnings: list[str] = []
    raw_title, title_warnings = sanitize_snippet(payload.title, label="title")
    raw_description, description_warnings = sanitize_snippet(payload.description, label="description")
    meta_warnings.extend(title_warnings + description_warnings)

    document_title = _clip(raw_title or _default_title(safe_kind, params), MAX_TITLE)
    description = _clip(raw_description or f"{_default_title(safe_kind, params)}：可投屏游玩的绘本互动页", MAX_DESCRIPTION)
    limit_warnings: list[str] = []
    html_part = _truncate(sanitized.html, MAX_HTML, "html", limit_warnings)
    css_part = _truncate(sanitized.css, MAX_CSS, "css", limit_warnings)
    js_part = _truncate(sanitized.js, MAX_JS, "js", limit_warnings)
    document = build_document(html_part, css_part, js_part, title=document_title)

    # Defence in depth: never hand the frontend a document with an external call.
    lowered = document.lower()
    if len(document) > MAX_DOCUMENT or "http://" in lowered or "https://" in lowered or "<script src" in lowered:
        return _render_fallback(safe_kind, params, reason="assembled document failed the safety envelope")

    provider_name = str(getattr(response, "provider", "") or getattr(provider, "name", "") or "")
    return GeneratedInteractive(
        title=document_title,
        description=description,
        html=html_part,
        css=css_part,
        js=js_part,
        document=document,
        provider=provider_name or "unknown",
        degraded=provider_degraded(provider, response),
        warnings=meta_warnings + limit_warnings,
    )


__all__ = [
    "FORBIDDEN_RUNTIME_TOKENS",
    "MAX_CSS",
    "MAX_DOCUMENT",
    "MAX_HTML",
    "MAX_JS",
    "GeneratedInteractive",
    "SanitizedParts",
    "build_document",
    "generate",
    "provider_degraded",
    "sanitize_parts",
    "sanitize_snippet",
]
