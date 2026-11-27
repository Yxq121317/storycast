"""Deterministic cross-page memory for the story pipeline.

The memory object is what stops page 8 from contradicting page 1.  It has four
blocks (see :class:`storycast.schemas.story.StoryMemory`):

* ``bible``          — theme / age group / visual style / moral / tone (set once),
* ``rolling_summary``— a compressed history of what already happened,
* ``character_state``— per-character role, current situation and last seen page,
* ``foreshadow``     — planted → paid-off threads extracted from the outline beats.

Everything here is **pure and deterministic**: the rolling summary is derived from
the page we just generated and the outline beats, character state from the outline
character table, foreshadowing from ``埋下伏笔`` / ``回收伏笔`` markers.  No extra LLM
call is spent on summarisation, which keeps the pipeline cheap and the offline demo
reproducible (``tests/test_story_memory.py`` pins the behaviour).
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import ValidationError

from ..schemas.story import CharacterState, ForeshadowItem, StoryMemory, StoryOutline

MAX_SUMMARY_LINES = 8
SUMMARY_SENTENCE_LIMIT = 42
MAX_STATE_CHARS = 60

_SENTENCE_END = re.compile(r"[。！？；!?;]")
_HINT_PATTERN = re.compile(r"伏笔[：:]\s*([^。；;！？\n]{1,60})")
_SUMMARY_TITLE_PATTERN = re.compile(r"第(\d+)页《(.+?)》")


# --- construction ------------------------------------------------------------


def build_bible(
    *,
    theme: str = "",
    age_group: str = "中班",
    style: str = "温暖水彩",
    moral: str = "",
    tone: str = "温暖明亮",
) -> dict[str, str]:
    """Assemble the global bible block stored with the memory."""
    return {
        "theme": theme,
        "age_group": age_group,
        "style": style,
        "moral": moral,
        "tone": tone,
    }


def memory_from_row(raw: Any) -> StoryMemory | None:
    """Rebuild a memory object from ``books.memory_json`` (tolerant of partial rows)."""
    if not isinstance(raw, Mapping) or not raw:
        return None
    try:
        return StoryMemory.model_validate(dict(raw))
    except ValidationError:  # pragma: no cover - legacy / partial memory rows
        return None


def memory_to_row(memory: StoryMemory) -> dict[str, Any]:
    """Serialize the memory for the ``books.memory_json`` JSON column."""
    return memory.model_dump(mode="json")


def _outline_model(outline: StoryOutline | Mapping[str, Any] | None) -> StoryOutline | None:
    if outline is None:
        return None
    if isinstance(outline, StoryOutline):
        return outline
    try:
        return StoryOutline.model_validate(dict(outline))
    except ValidationError:
        return None


def outline_pages(outline: StoryOutline | Mapping[str, Any] | None) -> list[dict[str, Any]]:
    """Outline page plans as plain dicts (empty when no usable outline)."""
    model = _outline_model(outline)
    return [page.model_dump(mode="json") for page in model.pages] if model else []


def main_character(outline: StoryOutline | Mapping[str, Any] | None) -> str:
    """The protagonist: first planned character, else the first character on any page."""
    model = _outline_model(outline)
    if model is None:
        return ""
    if model.characters_planned:
        return model.characters_planned[0]
    for page in model.pages:
        if page.characters:
            return page.characters[0]
    return ""


# --- foreshadow --------------------------------------------------------------


def extract_foreshadow(outline: StoryOutline | Mapping[str, Any] | None) -> list[ForeshadowItem]:
    """Extract planted→paid-off threads from ``埋下伏笔`` / ``回收伏笔`` outline markers."""
    items: list[ForeshadowItem] = []
    for page in outline_pages(outline):
        index = int(page.get("index") or 0)
        blob = f"{page.get('goal', '')} {page.get('beats', '')}".strip()
        if not blob:
            continue
        if "回收" in blob and "伏笔" in blob:
            for item in items:
                if item.payoff_page == 0:
                    item.payoff_page = index
                    break
            continue
        if "伏笔" in blob:
            items.append(ForeshadowItem(id=f"fs_{index}", setup_page=index, hint=_hint_from_beats(blob)))
    return items


def _hint_from_beats(blob: str) -> str:
    match = _HINT_PATTERN.search(blob)
    if match:
        return match.group(1).strip()
    cleaned = blob.replace("埋下伏笔", "").replace("回收伏笔", "").strip("，。；:： ")
    return cleaned[:60] or "一个小小的秘密"


# --- rolling summary ---------------------------------------------------------


def one_line_summary(text: str, limit: int = SUMMARY_SENTENCE_LIMIT) -> str:
    """First sentence of the page text, clipped — deterministic, no LLM needed."""
    for part in _SENTENCE_END.split(text or ""):
        cleaned = part.strip()
        if cleaned:
            return cleaned[:limit]
    return ""


def append_summary(
    memory: StoryMemory,
    *,
    page_index: int,
    title: str,
    text: str,
    goal: str = "",
) -> None:
    """Append one deterministic summary line, keeping the block bounded."""
    label = title or f"第{page_index}页"
    line = f"第{int(page_index)}页《{label}》：{one_line_summary(text) or goal or label}"
    lines = [item for item in memory.rolling_summary.split("\n") if item.strip()]
    lines.append(line)
    if len(lines) > MAX_SUMMARY_LINES:
        kept = lines[-MAX_SUMMARY_LINES:]
        dropped = len(lines) - len(kept)
        kept[0] = f"（更早 {dropped} 页）：{kept[0]}"
        lines = kept
    memory.rolling_summary = "\n".join(lines)


def previous_page_title(memory: StoryMemory) -> str:
    """Title of the most recent page recorded in the rolling summary."""
    for line in reversed(memory.rolling_summary.split("\n")):
        match = _SUMMARY_TITLE_PATTERN.search(line)
        if match:
            return match.group(2)
    return ""


# --- update ------------------------------------------------------------------


def update_memory(
    memory: StoryMemory,
    *,
    page_index: int,
    title: str,
    text: str,
    goal: str = "",
    beats: str = "",
    character_names: Iterable[str] = (),
    main_character_name: str = "",
) -> StoryMemory:
    """Fold one generated page into the memory (summary + characters + foreshadow)."""
    index = int(page_index)
    append_summary(memory, page_index=index, title=title, text=text, goal=goal)

    names = [str(name).strip() for name in character_names if str(name).strip()]
    moment = (goal or title or "出场").strip()
    for position, name in enumerate(names):
        existing = memory.character_state.get(name)
        if existing is not None and existing.role:
            role = existing.role
        elif main_character_name and name == main_character_name:
            role = "主角"
        elif not main_character_name and index == 1 and position == 0:
            role = "主角"
        else:
            role = "配角"
        memory.character_state[name] = CharacterState(
            name=name,
            role=role,
            state=f"第{index}页：{moment}"[:MAX_STATE_CHARS],
            last_seen_page=index,
        )
    if main_character_name and main_character_name not in memory.character_state:
        # The protagonist should always be tracked, even on a page the model forgot them.
        memory.character_state[main_character_name] = CharacterState(
            name=main_character_name,
            role="主角",
            state=f"故事进行到第{index}页"[:MAX_STATE_CHARS],
            last_seen_page=index,
        )

    for item in memory.foreshadow:
        if item.status == "planted" and item.payoff_page and index >= item.payoff_page:
            item.status = "paid_off"

    memory.last_page_index = max(memory.last_page_index, index)
    return memory


def replay_memory(
    memory: StoryMemory,
    pages: Iterable[Mapping[str, Any]],
    *,
    outline: StoryOutline | Mapping[str, Any] | None = None,
    main_character_name: str = "",
) -> StoryMemory:
    """Replay deterministic updates for pages already generated but missing from memory.

    This makes the memory self-healing: a book whose ``memory_json`` was reset (or an
    interrupted run resumed from disk) still gets a correct rolling summary before the
    next page is generated, without calling the LLM.
    """
    plans = {int(page.get("index") or 0): page for page in outline_pages(outline)}
    for page in sorted(pages, key=lambda row: int(row.get("index_no") or 0)):
        index = int(page.get("index_no") or 0)
        if index <= 0 or index <= memory.last_page_index:
            continue
        plan = plans.get(index, {})
        update_memory(
            memory,
            page_index=index,
            title=str(page.get("title", "")),
            text=str(page.get("text", "")),
            goal=str(plan.get("goal", "")),
            beats=str(plan.get("beats", "")),
            character_names=page.get("character_names") or plan.get("characters") or [],
            main_character_name=main_character_name,
        )
    return memory


def init_memory(
    *,
    theme: str = "",
    age_group: str = "中班",
    style: str = "温暖水彩",
    moral: str = "",
    tone: str = "温暖明亮",
    outline: StoryOutline | Mapping[str, Any] | None = None,
) -> StoryMemory:
    """Create a fresh memory for a book (bible + foreshadow from the outline)."""
    return StoryMemory(
        bible=build_bible(theme=theme, age_group=age_group, style=style, moral=moral, tone=tone),
        foreshadow=extract_foreshadow(outline),
        last_page_index=0,
    )


__all__ = [
    "MAX_SUMMARY_LINES",
    "append_summary",
    "build_bible",
    "extract_foreshadow",
    "init_memory",
    "main_character",
    "memory_from_row",
    "memory_to_row",
    "one_line_summary",
    "outline_pages",
    "previous_page_title",
    "replay_memory",
    "update_memory",
]
