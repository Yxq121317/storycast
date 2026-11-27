"""Prompt wording for the character pipeline (owner: character pipeline).

Two tasks live here:

* **character extraction** — turn the book's page text (+ teacher extra text and an
  optional locally analysed picture context) into a structured cast list with
  Chinese character cards and an English illustration prompt per character;
* **illustration prompting** — deterministic English prompt composition used both as
  a fallback when the LLM omits ``prompt`` and as the shared style/negative suffix
  every image generation call uses.

The JSON contract itself is derived from the Pydantic schema by
:mod:`storycast.prompts.base`; this module only owns the wording.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel

from ..llm.base import Message
from .base import build_json_messages, clip

# --- feature vocabulary ------------------------------------------------------

EXTRACT_TASK = "character_extract"

_STYLE_EN: dict[str, str] = {
    "温暖水彩": "warm watercolor",
    "水彩": "watercolor",
    "淡彩": "soft watercolor",
    "蜡笔": "crayon drawing",
    "水墨": "ink wash painting",
    "剪纸": "paper-cut art",
    "卡通": "cartoon",
    "扁平": "flat illustration",
    "3d": "soft 3d render",
    "3D": "soft 3d render",
    "油画": "oil painting",
}

_SPECIES_EN: dict[str, str] = {
    "兔子": "rabbit",
    "兔": "rabbit",
    "松鼠": "squirrel",
    "狐狸": "fox",
    "熊": "bear",
    "小熊": "bear",
    "蚂蚁": "ant",
    "鸭子": "duck",
    "小鸟": "little bird",
    "蜜蜂": "bee",
    "海龟": "turtle",
    "鱼": "fish",
    "猫": "cat",
    "狗": "puppy",
    "雪人": "snowman",
    "恐龙": "dinosaur",
    "种子精灵": "seed sprite",
    "水滴精灵": "water droplet sprite",
    "太阳精灵": "sun spirit",
    "月亮精灵": "moon spirit",
    "星星精灵": "star sprite",
    "人": "human child",
}

_BACKGROUND_EN: dict[str, str] = {
    "白底": "plain white background for easy cutout",
    "纯白": "plain white background for easy cutout",
    "透明": "transparent background",
    "浅色": "light plain background for easy cutout",
    "暖色": "warm plain background for easy cutout",
}

CHARACTER_EXTRACT_SYSTEM = (
    "你是绘本角色设定师。请从给出的故事文本（以及可选的画面视觉线索）里，"
    "提取故事真正出现的角色与关键道具，为每个角色写一份可直接用于小学/幼儿园绘本插画的设定卡。\n"
    "规则：\n"
    "1) 角色名必须使用故事文本里的称呼（如“小兔子”“兔妈妈”），不要另起名字，也不要凭空增加未出现的角色。\n"
    "2) 主角排在最前，其次配角/向导/反派；最多 {max_characters} 个角色。\n"
    "3) 中文字段要具体、可画：外貌包含体型/毛色/服装/标志物；性格 2-3 个词；口头禅用角色口吻；动机一句话。\n"
    "4) relations 只写文本中能推断的关系，名字同样必须出现在故事里。\n"
    "5) color_palette 给 3-5 个十六进制颜色（如 #F5E6D3），与外貌描述一致，整体温暖、适合幼儿。\n"
    "6) prompt 用英文写生图提示词：children picture book illustration, 物种/体型/服装/配色/画风，"
    "纯白背景、全身、正面、可爱友好、无文字；不要写暴力或恐怖内容。\n"
    "7) negative_prompt 用英文短句：blurry, extra limbs, deformed hands, text, watermark, scary, "
    "realistic photo, low quality。\n"
    "8) 道具 props 只保留推动剧情或反复出现的物件（如围巾、篮子、叶子），给出中文描述与英文提示词；没有就返回空列表。"
)

_DEFAULT_NEGATIVE = (
    "blurry, extra limbs, deformed hands, bad anatomy, text, watermark, logo, "
    "scary, horror, realistic photo, low quality"
)


# --- extraction prompts ------------------------------------------------------


def style_in_english(style: str) -> str:
    """Translate a Chinese book style label to a compact English style phrase."""
    label = (style or "").strip()
    if not label:
        return "warm children picture book style"
    return _STYLE_EN.get(label, f"{label} children picture book style")


def species_in_english(species: str) -> str:
    """Translate the most common story species labels (fallback: ``character``)."""
    label = (species or "").strip()
    if not label:
        return "character"
    if label in _SPECIES_EN:
        return _SPECIES_EN[label]
    for key, value in _SPECIES_EN.items():
        if key in label:
            return value
    return f"{label} character"


def background_in_english(background: str) -> str:
    """Translate the teacher's background preference for the image prompt."""
    label = (background or "").strip()
    if not label:
        return _BACKGROUND_EN["白底"]
    return _BACKGROUND_EN.get(label, "plain light background for easy cutout")


def default_negative_prompt() -> str:
    """Shared safe-for-kids negative prompt."""
    return _DEFAULT_NEGATIVE


def render_visual_context(visuals: list[Mapping[str, Any]]) -> str:
    """Render locally analysed upload pictures as a compact visual-context block."""
    if not visuals:
        return ""
    lines = ["以下为教师上传画面的本地分析结果（Pillow 提取，非视觉大模型描述）："]
    for index, visual in enumerate(visuals, start=1):
        palette = ", ".join(str(color) for color in visual.get("palette", [])[:5]) or "未知"
        lines.append(
            f"- 画面{index}：尺寸 {visual.get('width', 0)}x{visual.get('height', 0)}，"
            f"主色板 {palette}（亮度 {float(visual.get('brightness', 0.0)):.2f}）"
        )
    return "\n".join(lines)


def build_character_extract_messages(
    *,
    schema: type[BaseModel],
    book: Mapping[str, Any],
    story_text: str,
    extra_text: str = "",
    visual_context: str = "",
    max_characters: int = 4,
    style: str = "",
) -> list[Message]:
    """Assemble the extraction conversation (system persona + structured request)."""
    style_label = style or str(book.get("visual_style") or book.get("style") or "")
    system = CHARACTER_EXTRACT_SYSTEM.format(max_characters=max(1, int(max_characters)))
    user_parts = [
        "【绘本信息】",
        f"书名：{book.get('title', '')}",
        f"画风：{style_label or '温暖水彩'}",
        f"简介：{book.get('synopsis', '')}",
        "",
        "【故事全文】",
        clip(story_text or "（暂无正文，请按书名与简介推断）", 6000),
    ]
    if extra_text.strip():
        user_parts += ["", "【教师补充素材】", clip(extra_text.strip(), 1500)]
    if visual_context.strip():
        user_parts += ["", "【上传画面视觉上下文】", clip(visual_context.strip(), 1500)]
    user_parts += [
        "",
        f"【输出要求】最多 {max_characters} 个角色；主角在前；角色名必须与故事文本一致；"
        "每个角色都要有中文设定卡、hex 色板与英文 prompt。",
    ]
    return build_json_messages(
        task=EXTRACT_TASK,
        system=system,
        user="\n".join(user_parts),
        schema=schema,
        context_hint=f"绘本《{book.get('title', '')}》；目标读者 3-6 岁；画风 {style_label or '温暖水彩'}",
    )


# --- image prompt helpers ----------------------------------------------------


def build_image_prompt(
    *,
    name: str,
    species: str = "",
    appearance: str = "",
    palette: list[str] | None = None,
    style: str = "",
    background: str = "白底",
) -> str:
    """Build a deterministic English character prompt (fallback / teacher aid)."""
    colors = ", ".join(str(color) for color in (palette or [])[:5])
    parts = [
        "children picture book illustration",
        f'a cute {species_in_english(species)} character named "{name}"',
    ]
    if appearance.strip():
        parts.append(appearance.strip())
    if colors:
        parts.append(f"color palette {colors}")
    parts.extend(
        [
            style_in_english(style),
            background_in_english(background),
            "full body, front view, centered, friendly expression, soft edges, high quality",
        ]
    )
    return ", ".join(part.strip(" ,") for part in parts if part and part.strip())


def compose_generation_prompt(
    prompt: str,
    *,
    style: str = "",
    background: str = "白底",
) -> str:
    """Append the shared style/background/composition suffix to a confirmed prompt."""
    core = (prompt or "").strip()
    parts = [core] if core else ["children picture book illustration, cute storybook character"]
    parts.append(style_in_english(style))
    parts.append(background_in_english(background))
    parts.append("single character, full body, centered, no text, no watermark")
    return ", ".join(part for part in parts if part)


__all__ = [
    "CHARACTER_EXTRACT_SYSTEM",
    "EXTRACT_TASK",
    "background_in_english",
    "build_character_extract_messages",
    "build_image_prompt",
    "compose_generation_prompt",
    "default_negative_prompt",
    "render_visual_context",
    "species_in_english",
    "style_in_english",
]
