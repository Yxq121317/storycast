"""Character stage contracts (cutout sprites + per-character speech)."""

from __future__ import annotations

from pydantic import BaseModel, Field

from .narration import VoiceOptionOut


class StageCharacter(BaseModel):
    character_id: str
    name: str
    role: str = ""
    cutout_url: str = Field(description="透明底角色素材，前端作为舞台精灵")
    avatar_url: str = ""
    voice: str = Field(description="该角色在本绘本分配到的 TTS 音色 id")
    catchphrase: str = ""
    personality: str = ""
    lines: list[str] = Field(default_factory=list, description="本页里属于该角色的台词")


class StagePage(BaseModel):
    page_id: str
    page_index: int
    title: str = ""
    text: str = ""
    interaction_hint: str = ""
    illustration_url: str = ""
    video_url: str = ""
    characters: list[StageCharacter] = Field(default_factory=list)


class StageBook(BaseModel):
    book_id: str
    title: str = ""
    style: str = ""
    narrator_voice: str = ""
    pages: list[StagePage] = Field(default_factory=list)
    provider: str = "cutout+motion"
    degraded: bool = False
    reason: str = ""


class SpeakRequest(BaseModel):
    text: str = Field(min_length=1, max_length=120, description="角色台词")


class SpeakResult(BaseModel):
    character_id: str
    name: str = ""
    voice: str = ""
    url: str = ""
    duration: float = 0.0
    provider: str = "qwen3-tts-flash"
    degraded: bool = False
    created_at: str = ""


class CharacterVoiceSetting(BaseModel):
    character_id: str
    name: str
    role: str = ""
    voice: str = Field(description="当前分配音色 id")
    default_voice: str = Field(description="规则映射的默认音色 id")


class BookVoiceSettings(BaseModel):
    book_id: str
    narrator_voice: str
    characters: list[CharacterVoiceSetting] = Field(default_factory=list)
    narrator_options: list[VoiceOptionOut] = Field(default_factory=list)
    character_options: list[VoiceOptionOut] = Field(default_factory=list)


class CharacterVoiceUpdate(BaseModel):
    voices: dict[str, str] = Field(default_factory=dict, description="character_id -> voice id")
    narrator_voice: str = Field(default="", description="可选：同时保存旁白音色")
