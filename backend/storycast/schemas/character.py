"""Character / prop / generated-asset contracts.

Teacher flow: LLM extracts character candidates from the story text (+ optional
picture) -> teacher edits and confirms the visual prompt -> AIGC renders the
character showcase ->> one-click cutout yields a transparent PNG used by the
classroom projection UI.
"""

from __future__ import annotations

from pydantic import BaseModel, Field

from .common import AssetKind, CharacterSource, OwnerType, PromptStatus


class CharacterRelation(BaseModel):
    name: str
    relation: str = Field(description="如“妈妈”“好朋友”“对手”")


class CharacterOut(BaseModel):
    id: str
    book_id: str
    name: str
    role: str = Field(default="主角", description="主角/配角/反派/向导")
    species: str = Field(default="", description="人/兔子/狐狸/道具精灵")
    gender: str = ""
    age: str = ""
    appearance: str = Field(default="", description="外貌、服装、配色等视觉设定")
    personality: str = Field(default="", description="性格画像，用于角色对话不跳脱")
    catchphrase: str = Field(default="", description="口头禅")
    motivation: str = Field(default="", description="角色目标，驱动对话")
    relations: list[CharacterRelation] = Field(default_factory=list)
    color_palette: list[str] = Field(default_factory=list, description="主色板（hex）")
    prompt: str = Field(default="", description="生图提示词（教师确认后生效）")
    negative_prompt: str = ""
    prompt_status: PromptStatus = "draft"
    source: CharacterSource = "llm_extract"
    avatar_asset_id: str = ""
    avatar_url: str = ""
    created_at: str
    updated_at: str


class CharacterExtractRequest(BaseModel):
    text: str = Field(default="", max_length=8000, description="可选的额外文本素材")
    asset_ids: list[str] = Field(default_factory=list, description="可选：上传的画面素材（多模态抽取）")
    max_characters: int = Field(default=4, ge=1, le=8)


class CharacterUpdateRequest(BaseModel):
    name: str | None = Field(default=None, max_length=40)
    role: str | None = None
    species: str | None = None
    gender: str | None = None
    age: str | None = None
    appearance: str | None = Field(default=None, max_length=1200)
    personality: str | None = Field(default=None, max_length=1200)
    catchphrase: str | None = Field(default=None, max_length=200)
    motivation: str | None = Field(default=None, max_length=600)
    relations: list[CharacterRelation] | None = None
    color_palette: list[str] | None = None
    prompt: str | None = Field(default=None, max_length=2000)
    negative_prompt: str | None = Field(default=None, max_length=600)


class PromptConfirmRequest(BaseModel):
    prompt: str | None = Field(default=None, max_length=2000, description="教师确认/微调后的生图提示词")
    negative_prompt: str | None = Field(default=None, max_length=600)


class GenerateAssetRequest(BaseModel):
    size: str = Field(default="1024*1024")
    n: int = Field(default=1, ge=1, le=4)
    background: str = Field(default="白底", description="白底便于一键抠图")


class CutoutRequest(BaseModel):
    asset_id: str = Field(description="待抠图的角色展示图 asset id")
    tolerance: int = Field(default=28, ge=5, le=80, description="背景色容差")
    feather: int = Field(default=2, ge=0, le=8, description="边缘羽化半径")


class AssetOut(BaseModel):
    id: str
    book_id: str
    owner_type: OwnerType
    owner_id: str
    kind: AssetKind
    url: str
    path: str = ""
    mime: str = "image/png"
    width: int = 0
    height: int = 0
    transparent: bool = False
    provider: str = ""
    prompt: str = ""
    source_asset_id: str = ""
    created_at: str


class PropOut(BaseModel):
    id: str
    book_id: str
    name: str
    description: str = ""
    prompt: str = ""
    prompt_status: PromptStatus = "draft"
    source: CharacterSource = "llm_extract"
    created_at: str


class PropUpdateRequest(BaseModel):
    name: str | None = None
    description: str | None = None
    prompt: str | None = None


class CharacterExtractResult(BaseModel):
    characters: list[CharacterOut] = Field(default_factory=list)
    props: list[PropOut] = Field(default_factory=list)
    provider: str = ""
    degraded: bool = False
    notes: str = Field(default="", description="多模态降级说明（如 VLM 不可用）")


class PromptPreviewOut(BaseModel):
    character_id: str
    prompt: str
    negative_prompt: str
    style_suffix: str = ""
    estimated_tokens: int = 0
