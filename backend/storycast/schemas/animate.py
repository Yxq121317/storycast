"""Page animation contracts: 3-5s silent loop video for one page."""

from __future__ import annotations

from pydantic import BaseModel, Field

from .character import AssetOut


class AnimateRequest(BaseModel):
    prompt: str = Field(default="", max_length=300, description="图生视频提示词，如“小狮子在吃胡萝卜”")
    duration: float = Field(default=0, description="秒数 3-5；0 表示用服务端默认")
    force: bool = Field(default=False, description="忽略同页缓存强制重生成")


class AnimateStatus(BaseModel):
    name: str
    model: str = ""
    mode: str = "auto"
    degraded: bool = False
    reason: str = ""


class AnimateResult(BaseModel):
    asset: AssetOut = Field(description="page_video 素材（mp4）")
    provider: str = Field(description="local-kenburns / wanx-i2v")
    degraded: bool = False
    reason: str = ""
    duration: float = 0.0
    reused: bool = False
