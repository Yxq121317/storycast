"""TTS voice catalog (DashScope ``qwen3-tts-flash``).

Labels/styles are for the teacher-facing dropdown; ``id`` is the value sent to the
TTS API.  Narrator voices and character voices share one pool, but the narrator gets
its own default so a page can have a narrator timbre that differs from every actor.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class VoiceOption:
    id: str
    label: str
    gender: str
    style: str
    description: str = ""

    def as_dict(self) -> dict[str, str]:
        return {
            "id": self.id,
            "label": self.label,
            "gender": self.gender,
            "style": self.style,
            "description": self.description,
        }


VOICE_CATALOG: list[VoiceOption] = [
    VoiceOption("Cherry", "芊悦", "female", "温柔亲和", "适合旁白与温柔的主角"),
    VoiceOption("Serena", "苏瑶", "female", "温暖知性", "适合妈妈、老师与讲述"),
    VoiceOption("Chelsie", "千雪", "female", "活泼清脆", "适合姐姐与轻快的旁白"),
    VoiceOption("Jada", "阿珍", "female", "爽朗成熟", "适合阿姨、奶奶等成熟角色"),
    VoiceOption("Sunny", "晴儿", "female", "甜美可爱", "适合小朋友角色"),
    VoiceOption("Ethan", "晨煦", "male", "沉稳温和", "适合爷爷、爸爸与长辈"),
    VoiceOption("Dylan", "云健", "male", "少年清亮", "适合哥哥与小动物角色"),
    VoiceOption("Peter", "清泉", "male", "清亮书卷", "适合老师、向导与旁白"),
]

VOICE_BY_ID: dict[str, VoiceOption] = {voice.id: voice for voice in VOICE_CATALOG}
NARRATOR_VOICES: list[VoiceOption] = [voice for voice in VOICE_CATALOG if voice.style != "甜美可爱"]

DEFAULT_NARRATOR = "Chelsie"
DEFAULT_PROTAGONIST_VOICE = "Sunny"  # 孩童音，和旁白明显区分（真正取值见 protagonist_voice）
NARRATOR_SPEAKER = "旁白"

# Keyword hints for the deterministic role -> voice mapping.
FEMALE_HINTS = ("妈妈", "姐姐", "妹妹", "阿姨", "奶奶", "姑娘", "女", "兔", "猫", "鹿", "羊", "鸭", "鸡", "妮", "妹")
MALE_HINTS = ("爷爷", "叔叔", "爸爸", "哥哥", "先生", "老", "男", "狮", "虎", "熊", "猴", "狼", "龙", "象", "壮", "王子", "弟")
FEMALE_POOL = ["Serena", "Jada", "Sunny", "Chelsie"]
MALE_POOL = ["Ethan", "Dylan", "Peter"]


__all__ = [
    "DEFAULT_NARRATOR",
    "DEFAULT_PROTAGONIST_VOICE",
    "FEMALE_HINTS",
    "FEMALE_POOL",
    "MALE_HINTS",
    "MALE_POOL",
    "NARRATOR_SPEAKER",
    "NARRATOR_VOICES",
    "VOICE_BY_ID",
    "VOICE_CATALOG",
    "VoiceOption",
]
