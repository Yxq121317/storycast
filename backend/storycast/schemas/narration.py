"""Narration contracts: voice catalog + per-book narration generation."""

from __future__ import annotations

from pydantic import BaseModel, Field


class VoiceOptionOut(BaseModel):
    id: str = Field(description="TTS 音色 id（如 Cherry / Serena / Ethan）")
    label: str = Field(description="教师端显示的中文名")
    gender: str = Field(description="female / male")
    style: str = Field(description="音色风格，如 温柔亲和 / 沉稳温和")
    description: str = ""


class NarrationVoiceCatalog(BaseModel):
    narrator_voices: list[VoiceOptionOut] = Field(description="可选旁白音色")
    character_voices: list[VoiceOptionOut] = Field(description="可选角色音色")
    default_narrator: str
    provider: str = "qwen3-tts-flash"


class NarrationRequest(BaseModel):
    narrator_voice: str = Field(default="", description="旁白音色 id；留空用默认")
    character_voices: dict[str, str] = Field(default_factory=dict, description="角色名 → 音色 id 覆盖")
    page_ids: list[str] = Field(default_factory=list, description="只重配这些页；留空表示整本")
    force: bool = Field(default=False, description="忽略页级缓存强制重生成")


class NarrationPageOut(BaseModel):
    page_id: str
    page_index: int
    url: str = Field(description="分页配音 URL（/assets/narration/...wav）")
    duration: float = Field(default=0.0, description="秒")
    speakers: list[dict] = Field(default_factory=list, description="[{speaker, voice}]")
    cached: bool = False


class NarrationResult(BaseModel):
    book_id: str
    narrator_voice: str
    voice_map: dict[str, str] = Field(default_factory=dict, description="角色名 → 音色 id，含 旁白")
    pages: list[NarrationPageOut] = Field(default_factory=list)
    generated: int = 0
    cached: int = 0
    provider: str = "qwen3-tts-flash"
    degraded: bool = False
    reason: str = ""
