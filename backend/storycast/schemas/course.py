"""Course / book / page contracts.

One course row is the shared dataset the whole product hangs off: a course owns a
book, a book owns pages, characters, props, assets and interactive pages, so the
teacher never re-uploads material between the story, character and classroom
tools (that is the stated product goal).
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from .common import BookStatus, PageStatus


# --- course ------------------------------------------------------------------


class CourseCreate(BaseModel):
    title: str = Field(min_length=1, max_length=80, description="课程名，如《秋天的颜色》")
    subject: str = Field(default="语言", description="领域：语言/科学/艺术/健康/社会")
    grade: str = Field(default="中班", description="年龄段：小班/中班/大班")
    theme: str = Field(default="", max_length=120, description="主题词，用于生成故事")
    summary: str = Field(default="", max_length=600, description="课程内容简介")
    story_idea: str = Field(default="", max_length=600, description="可选的原始故事素材/大纲")


class CourseUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=80)
    subject: str | None = None
    grade: str | None = None
    theme: str | None = None
    summary: str | None = Field(default=None, max_length=600)
    story_idea: str | None = Field(default=None, max_length=600)


class CourseOut(BaseModel):
    id: str
    title: str
    subject: str
    grade: str
    theme: str = ""
    summary: str = ""
    story_idea: str = ""
    cover_url: str = ""
    book_count: int = 0
    created_at: str
    updated_at: str


# --- book --------------------------------------------------------------------


class BookCreate(BaseModel):
    title: str = Field(default="", max_length=80, description="留空则自动生成书名")
    style: str = Field(default="温暖水彩", description="画风：温暖水彩/国风剪纸/蜡笔手绘/3D 卡通")
    page_count: int = Field(default=8, ge=3, le=16, description="页数")
    synopsis_hint: str = Field(default="", max_length=600, description="给故事的补充要求")


class BookUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=80)
    style: str | None = Field(default=None, max_length=40)
    page_count: int | None = Field(default=None, ge=3, le=16)
    synopsis: str | None = Field(default=None, max_length=600)
    moral: str | None = Field(default=None, max_length=300)


class BookOut(BaseModel):
    id: str
    course_id: str
    title: str
    style: str
    page_count: int
    status: BookStatus = "draft"
    synopsis: str = ""
    moral: str = ""
    cover_url: str = ""
    page_ready_count: int = 0
    character_count: int = 0
    created_at: str
    updated_at: str


class BookDetailOut(BookOut):
    pages: list["PageOut"] = Field(default_factory=list)
    characters: list["CharacterOut"] = Field(default_factory=list)
    props: list["PropOut"] = Field(default_factory=list)
    assets: list["AssetOut"] = Field(default_factory=list)
    interactive_pages: list["InteractivePageOut"] = Field(default_factory=list)
    memory: "StoryMemoryOut | None" = Field(default=None, description="跨页记忆快照")


# --- page --------------------------------------------------------------------


class PageOut(BaseModel):
    id: str
    book_id: str
    index: int = Field(description="页码，从 1 开始")
    title: str
    text: str = Field(description="本页绘本正文")
    illustration_prompt: str = ""
    character_names: list[str] = Field(default_factory=list)
    interaction_hint: str = ""
    status: PageStatus = "pending"
    version: int = 1
    created_at: str
    updated_at: str


class PageUpdate(BaseModel):
    title: str | None = Field(default=None, max_length=80)
    text: str | None = Field(default=None, max_length=4000)
    illustration_prompt: str | None = Field(default=None, max_length=1200)
    character_names: list[str] | None = None
    interaction_hint: str | None = Field(default=None, max_length=400)
    status: PageStatus | None = None


class PageVersionOut(BaseModel):
    id: str
    page_id: str
    version: int
    title: str
    text: str
    illustration_prompt: str = ""
    source: str = Field(description="generate / rewrite / continue / manual / rollback")
    note: str = ""
    created_at: str


class PageVersionDiff(BaseModel):
    from_version: int
    to_version: int
    title_changed: bool
    text_changed: bool
    before: str
    after: str


# Resolve the forward references declared above (BookDetailOut -> PageOut ...).
from .character import AssetOut, CharacterOut, PropOut  # noqa: E402  (circular-safe: character has no course import)
from .interactive import InteractivePageOut  # noqa: E402
from .story import StoryMemoryOut  # noqa: E402

BookDetailOut.model_rebuild()
