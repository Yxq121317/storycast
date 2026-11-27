"""Deterministic ``character_extract`` fixture for the offline Mock provider.

The fixture must look like a believable extraction result for *this specific book*:
the character names are picked from a curated cast list whenever they actually appear
in the story text, themes fill the gaps (seeds, autumn, night, snow ...), and story
props are detected by the same rule.  That keeps offline demo output consistent with
the page text while staying fully deterministic for tests.
"""

from __future__ import annotations

from typing import Any

from ..llm.mock import mock_json
from ..prompts.characters import build_image_prompt, default_negative_prompt

TASK_NAME = "character_extract"

# name -> stable card; the prompt is generated from species/appearance/palette.
_CAST: tuple[dict[str, Any], ...] = (
    {
        "name": "小兔子",
        "species": "兔子",
        "gender": "女",
        "age": "5 岁",
        "appearance": "米白色绒毛，长耳朵，脖子上围着一条红色围巾，圆尾巴",
        "personality": "好奇、有点急性子、喜欢分享",
        "catchphrase": "哇，好漂亮呀！",
        "motivation": "找到秋天最漂亮的颜色",
        "palette": ["#F5E6D3", "#E8A87C", "#C0392B"],
    },
    {
        "name": "兔妈妈",
        "species": "兔子",
        "gender": "女",
        "age": "成年",
        "appearance": "温柔的浅棕色母兔，系着碎花围裙，眼睛弯弯的",
        "personality": "耐心、温柔",
        "catchphrase": "慢慢来，孩子。",
        "motivation": "陪小兔子收集秋天的颜色",
        "palette": ["#E8D5C4", "#B5838D", "#F2CC8F"],
    },
    {
        "name": "小松鼠",
        "species": "松鼠",
        "gender": "男",
        "age": "6 岁",
        "appearance": "橙色蓬松尾巴，背着小布包，脸颊鼓鼓的",
        "personality": "活泼、机灵、爱帮忙",
        "catchphrase": "这个我帮你保管！",
        "motivation": "把捡到的宝贝藏进树洞",
        "palette": ["#D98E4A", "#8C5A2B", "#F6E7CB"],
    },
    {
        "name": "小种子",
        "species": "种子精灵",
        "gender": "男",
        "age": "刚发芽",
        "appearance": "圆滚滚的棕色小种子，头顶一片嫩绿芽叶，眼睛亮亮的",
        "personality": "勇敢、好奇、有点害羞",
        "catchphrase": "我要长大啦！",
        "motivation": "钻出泥土看看春天",
        "palette": ["#8C5A2B", "#A8D8B9", "#F5E6D3"],
    },
    {
        "name": "小水滴",
        "species": "水滴精灵",
        "gender": "女",
        "age": "很小",
        "appearance": "透明蓝色小水滴，戴着一顶水花小帽，亮晶晶",
        "personality": "轻快、热心",
        "catchphrase": "咕嘟，喝饱啦！",
        "motivation": "叫醒泥土里的小种子",
        "palette": ["#9DC3E6", "#2E75B6", "#EAF4FB"],
    },
    {
        "name": "太阳公公",
        "species": "太阳精灵",
        "gender": "男",
        "age": "很老",
        "appearance": "圆圆的橙红色太阳，留着金色的胡须，笑眯眯",
        "personality": "温暖、慈祥",
        "catchphrase": "春天来喽——",
        "motivation": "把阳光送给每一颗种子",
        "palette": ["#F4A259", "#E76F51", "#FFE8A3"],
    },
    {
        "name": "小星星",
        "species": "星星精灵",
        "gender": "女",
        "age": "很小",
        "appearance": "五角星形的小光点，淡黄色，边缘发着柔和的光",
        "personality": "安静、好奇",
        "catchphrase": "嘘，月亮在唱歌。",
        "motivation": "给夜晚的小动物照路",
        "palette": ["#FFF3B0", "#E09F3E", "#9E2A2B"],
    },
    {
        "name": "月亮婆婆",
        "species": "月亮精灵",
        "gender": "女",
        "age": "很老",
        "appearance": "弯弯的淡黄色月牙，戴着星星发卡，披着云朵披肩",
        "personality": "温柔、安宁",
        "catchphrase": "晚安，小宝贝。",
        "motivation": "守护所有孩子的梦",
        "palette": ["#FFF3B0", "#C9C9EE", "#335C67"],
    },
    {
        "name": "小狐狸",
        "species": "狐狸",
        "gender": "男",
        "age": "5 岁",
        "appearance": "橘红色皮毛，白色胸口，蓬松大尾巴，围着绿色围巾",
        "personality": "聪明、嘴硬心软",
        "catchphrase": "哼，才不是我帮的呢。",
        "motivation": "交到第一个好朋友",
        "palette": ["#E76F51", "#F4F1DE", "#52796F"],
    },
    {
        "name": "小熊",
        "species": "熊",
        "gender": "男",
        "age": "6 岁",
        "appearance": "圆滚滚的棕色小熊，穿黄色背带裤，耳朵圆圆的",
        "personality": "憨厚、可靠",
        "catchphrase": "我来抱一抱！",
        "motivation": "给好朋友一个大大的拥抱",
        "palette": ["#A9744F", "#F2CC8F", "#6D6875"],
    },
    {
        "name": "小蚂蚁",
        "species": "蚂蚁",
        "gender": "男",
        "age": "3 岁",
        "appearance": "小小的黑蚂蚁，背着比身体还大的面包屑，触角晃来晃去",
        "personality": "勤劳、坚持不懈",
        "catchphrase": "一二一，搬回家！",
        "motivation": "把食物搬回蚁巢过冬",
        "palette": ["#4A4A4A", "#C9A66B", "#F6E7CB"],
    },
    {
        "name": "小鸭子",
        "species": "鸭子",
        "gender": "女",
        "age": "4 岁",
        "appearance": "嫩黄色小鸭子，橙色的扁嘴和脚掌，摇摇摆摆",
        "personality": "活泼、爱唱歌",
        "catchphrase": "嘎嘎，一起玩吧！",
        "motivation": "找到池塘里最舒服的荷叶",
        "palette": ["#FFE066", "#F4A259", "#9DC3E6"],
    },
    {
        "name": "小蜜蜂",
        "species": "蜜蜂",
        "gender": "女",
        "age": "4 岁",
        "appearance": "黄黑条纹的小蜜蜂，透明翅膀，抱着小小的花粉篮",
        "personality": "勤劳、热情",
        "catchphrase": "嗡嗡，花蜜真甜！",
        "motivation": "为花丛采到最好的花蜜",
        "palette": ["#F2CC8F", "#3D405B", "#E9F5DB"],
    },
    {
        "name": "小鱼",
        "species": "鱼",
        "gender": "女",
        "age": "4 岁",
        "appearance": "橙白色的小鱼，尾巴像小扇子，身上有泡泡花纹",
        "personality": "活泼、爱探险",
        "catchphrase": "咕噜咕噜，游呀游！",
        "motivation": "游到珊瑚礁的另一边",
        "palette": ["#F4A259", "#9DC3E6", "#EAF4FB"],
    },
    {
        "name": "海龟",
        "species": "海龟",
        "gender": "男",
        "age": "很老",
        "appearance": "深绿色的大海龟，龟壳上有年轮花纹，动作慢慢的",
        "personality": "沉稳、睿智",
        "catchphrase": "别急，海水会带路。",
        "motivation": "回到出生的沙滩",
        "palette": ["#52796F", "#84A98C", "#E9F5DB"],
    },
    {
        "name": "雪人",
        "species": "雪人",
        "gender": "男",
        "age": "刚堆好",
        "appearance": "白白的雪人，胡萝卜鼻子，红色围巾和黑色小帽子",
        "personality": "安静、善良",
        "catchphrase": "冬天其实暖暖的。",
        "motivation": "在融化前看完一场雪",
        "palette": ["#F8F9FA", "#F4A259", "#C0392B"],
    },
    {
        "name": "小恐龙",
        "species": "恐龙",
        "gender": "男",
        "age": "5 岁",
        "appearance": "嫩绿色的小恐龙，背上有圆圆的黄色小刺，尾巴短短",
        "personality": "可爱、有点胆小",
        "catchphrase": "吼——其实我不凶！",
        "motivation": "找到一个不害怕他的朋友",
        "palette": ["#A8D8B9", "#F2CC8F", "#6D6875"],
    },
)

_CAST_BY_NAME = {entry["name"]: entry for entry in _CAST}

_DEFAULT_CAST = ("小主人公", "小伙伴", "老师")
_CUSTOM_CAST: dict[str, dict[str, Any]] = {
    "小主人公": {
        "species": "人",
        "gender": "女",
        "age": "6 岁",
        "appearance": "扎两个小辫子的小女孩，穿黄色小雨衣和红色雨靴",
        "personality": "好奇、勇敢、爱提问",
        "catchphrase": "咦，这是为什么呢？",
        "motivation": "弄明白身边的小秘密",
        "palette": ["#F4A259", "#FFE066", "#2E75B6"],
    },
    "小伙伴": {
        "species": "人",
        "gender": "男",
        "age": "6 岁",
        "appearance": "短发小男孩，穿蓝色条纹 T 恤和背带裤",
        "personality": "开朗、爱帮忙",
        "catchphrase": "我来帮你！",
        "motivation": "和好朋友一起完成一件事",
        "palette": ["#9DC3E6", "#2E75B6", "#F5E6D3"],
    },
    "老师": {
        "species": "人",
        "gender": "女",
        "age": "成年",
        "appearance": "温柔的长发老师，穿米色针织开衫，抱着图画书",
        "personality": "耐心、鼓励人",
        "catchphrase": "我们一起试试看。",
        "motivation": "陪孩子们发现故事里的美好",
        "palette": ["#E8D5C4", "#B5838D", "#84A98C"],
    },
}

_THEME_CAST: tuple[tuple[tuple[str, ...], tuple[str, ...]], ...] = (
    (("种子", "发芽", "春天", "泥土", "植物"), ("小种子", "小水滴", "太阳公公")),
    (("秋天", "落叶", "叶子", "枫叶", "丰收"), ("小兔子", "小松鼠", "兔妈妈")),
    (("月亮", "星星", "夜晚", "夜空", "梦"), ("小星星", "月亮婆婆", "小兔子")),
    (("雪", "冬天", "寒冷", "冰"), ("雪人", "小狐狸", "小松鼠")),
    (("海洋", "大海", "鱼", "水", "池塘"), ("小鱼", "海龟", "小水滴")),
    (("恐龙", "远古"), ("小恐龙", "小主人公")),
    (("蜜蜂", "花", "花园", "春天"), ("小蜜蜂", "小兔子")),
)

_PROP_CATALOG: tuple[dict[str, Any], ...] = (
    {
        "name": "红围巾",
        "aliases": ("围巾", "红围巾"),
        "description": "小兔子的红色围巾，软软的，是故事里最暖的颜色",
    },
    {
        "name": "金黄的叶子",
        "aliases": ("叶子", "落叶", "枫叶", "树叶"),
        "description": "一片金黄的枫叶，叶脉清晰，是秋天的信物",
    },
    {
        "name": "小篮子",
        "aliases": ("篮子", "小篮子", "竹篮"),
        "description": "装着收获的小竹篮，提手用藤条编成",
    },
    {
        "name": "南瓜",
        "aliases": ("南瓜", "大南瓜"),
        "description": "圆滚滚的橙色南瓜，是丰收的象征",
    },
    {
        "name": "蘑菇",
        "aliases": ("蘑菇", "小蘑菇"),
        "description": "红底白点的小蘑菇，像一把小小的伞",
    },
    {
        "name": "风筝",
        "aliases": ("风筝", "纸鸢"),
        "description": "燕子形状的彩色风筝，尾巴上系着三条丝带",
    },
    {
        "name": "小雨伞",
        "aliases": ("雨伞", "伞"),
        "description": "黄色的小雨伞，撑开像一朵圆圆的花",
    },
    {
        "name": "胡萝卜",
        "aliases": ("胡萝卜", "萝卜"),
        "description": "橙色的胡萝卜，缨子是嫩绿色的",
    },
    {
        "name": "蜂蜜罐",
        "aliases": ("蜂蜜", "蜂蜜罐", "蜜罐"),
        "description": "装着金色蜂蜜的小陶罐，罐口系着格子布",
    },
    {
        "name": "星星灯",
        "aliases": ("星星灯", "灯笼", "小灯"),
        "description": "星星形状的小夜灯，会发出暖暖的黄光",
    },
)

_THEME_PROPS: dict[str, tuple[str, ...]] = {
    "种子": ("小篮子",),
    "秋天": ("金黄的叶子", "红围巾"),
    "月亮": ("星星灯",),
    "雪": ("红围巾",),
    "海洋": (),
    "蜜蜂": ("蜂蜜罐",),
}
_PROP_BY_NAME = {prop["name"]: prop for prop in _PROP_CATALOG}


def _entry(name: str) -> dict[str, Any]:
    if name in _CAST_BY_NAME:
        return _CAST_BY_NAME[name]
    return {"name": name, **_CUSTOM_CAST[name]}


def _detect_cast(text: str, theme: str, max_characters: int) -> list[dict[str, Any]]:
    found = [entry for entry in _CAST if entry["name"] in text]
    if found:
        found.sort(key=lambda entry: text.find(entry["name"]))
        return found[:max_characters]
    for keywords, names in _THEME_CAST:
        if any(keyword in theme for keyword in keywords):
            return [_entry(name) for name in names][:max_characters]
    return [_entry(name) for name in _DEFAULT_CAST][:max_characters]


def _build_character(entry: dict[str, Any], index: int, *, style: str) -> dict[str, Any]:
    name = str(entry["name"])
    role = "主角" if index == 0 else ("配角" if index == 1 else "向导")
    return {
        "name": name,
        "role": role,
        "species": str(entry.get("species", "")),
        "gender": str(entry.get("gender", "")),
        "age": str(entry.get("age", "")),
        "appearance": str(entry.get("appearance", "")),
        "personality": str(entry.get("personality", "")),
        "catchphrase": str(entry.get("catchphrase", "")),
        "motivation": str(entry.get("motivation", "")),
        "relations": [],
        "color_palette": list(entry.get("palette", [])),
        "prompt": build_image_prompt(
            name=name,
            species=str(entry.get("species", "")),
            appearance=str(entry.get("appearance", "")),
            palette=list(entry.get("palette", [])),
            style=style,
        ),
        "negative_prompt": default_negative_prompt(),
    }


def _attach_relations(characters: list[dict[str, Any]]) -> None:
    """Give the cast simple, story-consistent relations (main character first)."""
    if not characters:
        return
    main = characters[0]
    others = characters[1:]
    main_name = str(main["name"])
    main_relations: list[dict[str, str]] = []
    for other in others[:2]:
        relation = "家人" if ("妈妈" in str(other["name"]) or "爸爸" in str(other["name"])) else "好朋友"
        main_relations.append({"name": str(other["name"]), "relation": relation})
    main["relations"] = main_relations
    for other in others:
        other["relations"] = [{"name": main_name, "relation": "好朋友"}]


def _detect_props(text: str, theme: str) -> list[dict[str, Any]]:
    props: list[dict[str, Any]] = []
    for prop in _PROP_CATALOG:
        if any(alias in text for alias in prop["aliases"]):
            props.append(prop)
        if len(props) >= 3:
            break
    if not props:
        for keyword, names in _THEME_PROPS.items():
            if keyword in theme:
                props = [_PROP_BY_NAME[name] for name in names if name in _PROP_BY_NAME]
                break
    result: list[dict[str, Any]] = []
    for prop in props:
        name = str(prop["name"])
        result.append(
            {
                "name": name,
                "description": str(prop["description"]),
                "prompt": build_image_prompt(
                    name=name,
                    appearance=str(prop["description"]),
                    palette=["#F5E6D3", "#E8A87C", "#A8D8B9"],
                ),
            }
        )
    return result


@mock_json(TASK_NAME)
def character_extract_fixture(context: dict[str, Any]) -> dict[str, Any]:
    """Return a deterministic cast/prop extraction for the current book context."""
    story_text = str(context.get("story_text") or "")
    extra_text = str(context.get("extra_text") or "")
    text = f"{story_text}\n{extra_text}"
    theme = " ".join(
        str(part)
        for part in (
            context.get("course_theme", ""),
            (context.get("book") or {}).get("title", ""),
            (context.get("book") or {}).get("synopsis", ""),
        )
    )
    try:
        max_characters = int(context.get("max_characters") or 4)
    except (TypeError, ValueError):
        max_characters = 4
    max_characters = max(1, min(8, max_characters))
    style = str(context.get("style") or "温暖水彩")
    cast = _detect_cast(text, theme, max_characters)
    characters = [
        _build_character(entry, index, style=style) for index, entry in enumerate(cast)
    ]
    _attach_relations(characters)
    return {"characters": characters, "props": _detect_props(text, theme)}


__all__ = ["TASK_NAME", "character_extract_fixture"]
