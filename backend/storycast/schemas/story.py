"""Story-generation contracts: outline, per-page script, memory, requests, SSE events.

The memory object is the heart of cross-page coherence: ``bible`` (global setting),
``rolling_summary`` (compressed history), ``character_state`` (who knows/owns what)
and ``foreshadow`` (planted → paid-off threads).  Every page generation receives a
rendered memory block so page N cannot contradict page 1.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from .common import PageStatus


class OutlinePage(BaseModel):
    index: int = Field(ge=1)
    title: str
    goal: str = Field(default="", description="本页承担的情节功能")
    beats: str = Field(default="", description="本页关键动作/画面节拍")
    characters: list[str] = Field(default_factory=list)


class StoryOutline(BaseModel):
    title: str
    synopsis: str = Field(default="", description="一句话故事梗概")
    moral: str = Field(default="", description="主题/寓意，用于课程延伸")
    visual_style: str = ""
    characters_planned: list[str] = Field(default_factory=list)
    pages: list[OutlinePage] = Field(default_factory=list)


class PageScript(BaseModel):
    """One generated page of the picture book."""

    title: str = Field(description="本页小标题")
    text: str = Field(description="绘本正文（幼儿可听懂的短句）")
    illustration_prompt: str = Field(default="", description="插画提示词（画面+角色+构图）")
    character_names: list[str] = Field(default_factory=list, description="本页出现的角色名")
    interaction_hint: str = Field(default="", description="可选的互动点描述（点击/拖拽/问答）")
    dialogue_lines: list[str] = Field(default_factory=list, description="角色台词，可直接用于投屏对话")


class ForeshadowItem(BaseModel):
    id: str
    setup_page: int
    payoff_page: int = 0
    hint: str
    status: Literal["planted", "paid_off", "dropped"] = "planted"


class CharacterState(BaseModel):
    name: str
    role: str = ""
    state: str = Field(default="", description="当前处境/情绪/目标")
    last_seen_page: int = 0


class StoryMemoryOut(BaseModel):
    """Serializable snapshot of the story bible + rolling memory."""

    bible: dict[str, Any] = Field(default_factory=dict, description="主题/年龄/画风/寓意等全局设定")
    character_state: dict[str, CharacterState] = Field(default_factory=dict)
    rolling_summary: str = Field(default="", description="前文压缩摘要")
    foreshadow: list[ForeshadowItem] = Field(default_factory=list)
    last_page_index: int = 0


class StoryMemory(StoryMemoryOut):
    """Internal memory object with rendering helpers."""

    def render(self, max_chars: int = 2200) -> str:
        """Render a compact, deterministic memory block for the next page prompt."""
        lines: list[str] = ["【全局设定】"]
        for key, value in self.bible.items():
            if value:
                lines.append(f"- {key}: {value}")
        if self.rolling_summary:
            lines.append("【前文摘要】")
            lines.append(self.rolling_summary)
        if self.character_state:
            lines.append("【角色当前状态】")
            for state in self.character_state.values():
                lines.append(f"- {state.name}（{state.role}）: {state.state}（最后出现于第 {state.last_seen_page} 页）")
        active = [item for item in self.foreshadow if item.status == "planted"]
        if active:
            lines.append("【待回收伏笔】")
            for item in active:
                lines.append(f"- 第 {item.setup_page} 页埋下：{item.hint}")
        rendered = "\n".join(lines)
        if len(rendered) > max_chars:
            rendered = rendered[: max_chars - 20] + "\n…（记忆已截断）"
        return rendered


class GenerateStoryRequest(BaseModel):
    page_count: int = Field(default=8, ge=3, le=16)
    style: str = Field(default="", description="画风，留空沿用课程/书籍设置")
    extra_instruction: str = Field(default="", max_length=600, description="补充要求")
    enable_interaction: bool = Field(default=True, description="是否为每页生成互动点")
    review_each_page: bool = Field(default=False, description="逐页生成后暂停等待教师预审")
    language: str = Field(default="zh", description="语言，目前支持 zh")


class PageRewriteRequest(BaseModel):
    instruction: str = Field(min_length=1, max_length=600, description="改写要求，如“把结尾改得更温暖”")
    tone: str = Field(default="", description="语气：温暖/幽默/悬疑/诗意")
    keep_characters: bool = Field(default=True, description="改写时保持本页角色不变")


class PageContinueRequest(BaseModel):
    instruction: str = Field(default="", max_length=600, description="续写要求")
    count: int = Field(default=1, ge=1, le=4, description="续写页数")


class PageReviewRequest(BaseModel):
    approved: bool = True
    note: str = Field(default="", max_length=200)


class StoryRunOut(BaseModel):
    run_id: str
    book_id: str
    status: str
    provider: str
    degraded: bool = False
    started_at: str
    finished_at: str = ""
    page_count: int = 0
    error: str = ""


class StoryProgressEvent(BaseModel):
    """SSE frame payload. ``type`` drives the frontend timeline."""

    type: Literal[
        "run_started",
        "outline_ready",
        "page_started",
        "page_delta",
        "page_ready",
        "memory_updated",
        "review_required",
        "book_ready",
        "error",
        "done",
    ]
    data: dict[str, Any] = Field(default_factory=dict)
    ts: str = ""


class StoryReviewOut(BaseModel):
    book_id: str
    page_id: str
    page_index: int
    status: PageStatus
    approved: bool
    remaining: int = Field(default=0, description="仍有待预审的页数")
