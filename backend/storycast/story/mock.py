"""Deterministic offline fixtures for the story pipeline.

Registered with :func:`storycast.llm.mock.mock_json` at import time (``api.app``
imports ``storycast.mocks`` which imports this module), so the whole generation
chain works with zero network access and reproducible output.

The fixtures are **theme-aware**: the context passed to ``llm.complete_json`` carries
the course theme, age group, page index / page count and the rendered cross-page
memory, and the payloads below vary accordingly.  A story therefore keeps one
protagonist across every page, walks through a different concrete scene per page
(never the same copy twice), and pays the planted secret off on the last page.

Covered seed themes: 《秋天的颜色》《小水滴的旅行》《不挑食的小狮子》(plus 影子/排队
and a generic fallback for any other course theme).
"""

from __future__ import annotations

import re
from typing import Any

from ..llm.mock import mock_json

_FILLERS: tuple[tuple[str, str], ...] = (
    ("亮晶晶的露珠", "{p}发现一颗露珠，圆圆的，亮亮的。滴答，露珠滚进了小口袋。"),
    ("沙沙响的落叶", "{p}踩过一片落叶，沙沙，沙沙，像在唱歌。"),
    ("软软的青苔", "青苔软软的，{p}用小脚轻轻踩了踩。噗叽，真有趣。"),
    ("甜甜的果子", "{p}找到一颗小果子，红红的，甜甜的。咕嘟，吃下肚真满足。"),
    ("飞来飞去的蝴蝶", "一只蝴蝶飞过来，{p}跟着它转圈圈。扑棱扑棱，蝴蝶停在肩头。"),
    ("会唱歌的小溪", "小溪哗啦啦地唱歌，{p}蹲下来，把手伸进凉凉的水里。"),
    ("暖暖的阳光", "阳光暖暖地洒下来，{p}眯起眼睛，脸上暖洋洋的。"),
    ("高高的芦苇", "芦苇高高的，风一吹就弯下腰。{p}学它点点头，哈哈笑。"),
    ("圆圆的石头", "{p}捡到一块圆石头，摸一摸，滑溜溜的。咚，石头落进小口袋。"),
    ("小小的蘑菇", "树下有把小蘑菇，像小伞。{p}轻轻说：你好呀，小伞。"),
    ("弯弯的小路", "小路弯弯的，{p}一步一步往前走，哼着好听的歌。"),
    ("远远的彩虹", "天边挂着一道彩虹，{p}数一数：红、黄、蓝……真好看。"),
    ("轻轻的风", "风轻轻吹过，{p}的耳朵动了动。呼呼，风在耳边讲故事。"),
    ("闪闪的星星", "星星亮起来了，一闪一闪，{p}挥挥手：晚安，小星星。"),
    ("香香的花朵", "花朵香香的，{p}凑近闻一闻，鼻子都香啦。"),
    ("回家的路", "{p}回头看看走过的路，心里装得满满的。"),
)

_THEMES: tuple[dict[str, Any], ...] = (
    {
        "key": "autumn",
        "match": ("秋", "落叶", "丰收", "枫", "银杏", "颜色"),
        "protagonist": "小兔子",
        "aliases": ("小兔子", "兔兔"),
        "characters": ["小兔子", "兔妈妈", "枫树爷爷", "银杏姐姐"],
        "title": "秋天的颜色",
        "synopsis": "小兔子去树林里寻找秋天的颜色，把捡到的叶子做成一本小书送给妈妈。",
        "moral": "秋天是彩色的，和好朋友、家人分享会让快乐加倍。",
        "tone": "温暖明亮",
        "secret": "一片金黄的枫叶",
        "exclaim": "哇，好漂亮呀！",
        "interaction": "点击画面里的落叶，叶子会飘下来",
        "opening": (
            "出发去找颜色",
            "{p}背起小口袋走进树林。呼——一阵风吹来，树叶沙沙响。"
            "口袋里还悄悄藏着{secret}，{p}想留到最后再拿出来。",
        ),
        "finale": (
            "彩色的秋天",
            "{p}打开小口袋，把{secret}轻轻拿出来，贴在叶子小书的封面上。"
            "兔妈妈翻开小书笑了：秋天真好看！{p}也笑了：秋天是彩色的呀！",
        ),
        "items": (
            ("红红的枫叶", "{p}捡起一片红枫叶，像拍红的小手掌。啪嗒，叶子落进小口袋。"),
            ("黄黄的银杏叶", "银杏叶像小扇子，扇一扇，沙沙。{p}把它夹进小口袋。"),
            ("橙橙的柿子", "树上挂着橙柿子，像小灯笼。{p}踮起脚，够呀够。"),
            ("金金的稻穗", "稻田里金灿灿，稻穗弯着腰。{p}摸摸它：谢谢你，米饭真香。"),
            ("紫紫的葡萄", "葡萄一串串，紫得像宝石。咕嘟，{p}尝了一颗，好甜！"),
            ("绿绿的松果", "松果躺在草地上，一层一层像小塔。{p}把它抱起来，咯噔咯噔。"),
            ("红红的苹果", "红苹果圆圆胖胖，{p}推一推，咕噜噜滚了一小段路。"),
            ("棕棕的橡子", "小橡子戴着帽子，{p}捡起来摇了摇，咚咚响。"),
            ("白白的棉花", "棉花软软的，白得像云朵。{p}轻轻摸了摸：好软呀。"),
            ("彩色的落叶雨", "风一吹，叶子下雨啦。{p}张开手，哗啦啦，接住好多颜色。"),
        ),
    },
    {
        "key": "water",
        "match": ("水", "水滴", "雨", "云", "河", "海", "循环"),
        "protagonist": "小水滴",
        "aliases": ("小水滴", "小水珠"),
        "characters": ["小水滴", "太阳公公", "风伯伯", "小鱼"],
        "title": "小水滴的旅行",
        "synopsis": "一滴小水滴从大海升上天空，变成云、落成雨，又流回大海。",
        "moral": "水会旅行，从大海到天空再到大地，一直转着圈。",
        "tone": "轻快好奇",
        "secret": "一小片亮晶晶的彩虹",
        "exclaim": "咦，我又飞起来啦！",
        "interaction": "点击小水滴，它会咕噜噜滚一滚",
        "opening": (
            "大海里的小水滴",
            "{p}住在蓝蓝的大海里，浪花哗啦哗啦，它翻了个跟头。"
            "它悄悄把{secret}藏进怀里：等旅行回来再看。",
        ),
        "finale": (
            "回到大海",
            "{p}顺着小河哗啦啦流回大海。它摊开手，{secret}在浪花里一闪一闪。"
            "{p}笑呵呵地说：我旅行了一大圈，又回家啦！",
        ),
        "items": (
            ("暖暖的太阳", "太阳公公笑呵呵，把{p}晒得轻飘飘。呼——{p}飞起来了。"),
            ("白白的云朵", "{p}和伙伴们抱成一朵白云，软软的，像棉花糖。"),
            ("呼呼的大风", "风伯伯吹着口哨，云朵飘过高山，{p}有点晕乎乎的。"),
            ("细细的小雨", "云朵变重了，{p}跟着小雨点往下落。滴答，滴答，真像小鼓点。"),
            ("绿绿的小草", "{p}落在小草上，小草抬起头：谢谢你，我喝饱啦。"),
            ("清清的小河", "{p}流进清清的小河，和小鱼摆摆手，哗啦啦向前跑。"),
            ("圆圆的水花", "石头挡住了路，{p}啪地撞出圆圆的水花。"),
            ("高高的水车", "水车吱呀吱呀转，{p}坐了一趟小转椅，咯咯笑。"),
            ("亮亮的彩虹", "雨停了，天边挂起彩虹。{p}说：我看见弯弯的桥啦！"),
            ("热闹的田野", "田野咕咚咕咚喝水，{p}钻进泥土，听见种子在说悄悄话。"),
        ),
    },
    {
        "key": "lion",
        "match": ("狮", "挑食", "蔬菜", "吃肉", "身体棒", "饮食"),
        "protagonist": "小狮子壮壮",
        "aliases": ("小狮子壮壮", "壮壮"),
        "characters": ["小狮子壮壮", "小兔", "小猴", "狮子妈妈"],
        "title": "不挑食的小狮子",
        "synopsis": "只爱吃肉的小狮子壮壮在朋友帮助下尝了蔬菜，重新变得有力气。",
        "moral": "肉和蔬菜都要吃，身体才有力气，才跑得快。",
        "tone": "活泼幽默",
        "secret": "一颗绿油油的小菜籽",
        "exclaim": "嘿嘿，我有力气啦！",
        "interaction": "点击蔬菜，它会咔嚓一声",
        "opening": (
            "只爱吃肉的小狮子",
            "{p}只爱吃肉，看到青菜就摇摇头：不要不要。"
            "它的口袋里藏着一颗{secret}，是好朋友偷偷塞给它的。",
        ),
        "finale": (
            "跑得飞快",
            "{p}把{secret}埋进土里：等它长大，我们一起吃蔬菜！"
            "运动会上，它呼——地跑过终点，得了第一名。大家一起欢呼：壮壮真棒！",
        ),
        "items": (
            ("小兔的胡萝卜", "小兔送来胡萝卜：尝一口吧，脆脆的！壮壮咬了一口，咔嚓。"),
            ("小猴的青菜", "小猴举着青菜：试试这个，绿油油的！壮壮嚼呀嚼，咦，不苦。"),
            ("香香的南瓜", "南瓜甜甜的，蒸得软软的。壮壮吃了一大口：哇，像小太阳。"),
            ("圆圆的番茄", "番茄红红的，咔嚓一口，汁水甜甜。壮壮舔舔嘴巴：还要！"),
            ("脆脆的黄瓜", "黄瓜咔嚓咔嚓，壮壮吃得停不下来，尾巴都摇起来了。"),
            ("黄黄的玉米", "玉米一粒一粒，金灿灿的。壮壮数着吃：一粒、两粒、三粒……"),
            ("绿绿的西兰花", "西兰花像小树，壮壮咔嚓咬掉一半：我在吃小森林！"),
            ("紫紫的茄子", "茄子胖乎乎的，壮壮说：你像个小紫锤子。咔嚓，真好吃。"),
            ("甜甜的豌豆", "豌豆圆滚滚，壮壮一捏，咕噜噜滚进嘴里，甜丝丝。"),
            ("有力气的壮壮", "壮壮吃了好多蔬菜，跳得高高的，一声吼：我有力气啦！"),
        ),
    },
    {
        "key": "shadow",
        "match": ("影子", "光", "想象"),
        "protagonist": "朵朵",
        "aliases": ("朵朵",),
        "characters": ["朵朵", "小黑", "妈妈"],
        "title": "影子朋友",
        "synopsis": "朵朵发现影子会变长变短，还给它取名叫小黑，一起玩到天黑。",
        "moral": "影子是光变出来的朋友，只要用心看，哪里都有好玩的发现。",
        "tone": "好奇温暖",
        "secret": "一个小小的黑色影子",
        "exclaim": "小黑，你跟着我呀！",
        "interaction": "点击影子，它会变长变短",
        "opening": (
            "影子出现了",
            "{p}走到阳光下，脚边多了一个黑黑的朋友。"
            "它悄悄把{secret}揣在手心：这是我和小黑的秘密。",
        ),
        "finale": (
            "路灯下的朋友",
            "路灯亮起来，{p}又看见了小黑。{secret}在灯光里晃呀晃。"
            "{p}挥挥手：小黑，明天我们再一起玩！",
        ),
        "items": (
            ("影子变长", "傍晚太阳低低的，朵朵的影子变得长长的，像一根面条。"),
            ("影子变短", "中午太阳高高的，影子缩成一小团，朵朵笑了：你躲起来啦。"),
            ("影子学说话", "朵朵挥挥手，影子也挥挥手；朵朵弯弯腰，影子也弯弯腰。"),
            ("影子跳舞", "朵朵转圈圈，影子也跟着转，转呀转，像在跳圆圈舞。"),
            ("踩影子", "朵朵轻轻踩影子，影子一扭，躲开了：抓不到我！"),
            ("手影小兔", "朵朵用手比出一个小兔子，影子兔子的耳朵会动呢。"),
            ("影子朋友小黑", "朵朵给影子取名叫小黑，小黑一直跟着她，不吵也不闹。"),
            ("天黑找不到", "天黑了，小黑不见了。朵朵有点着急：小黑，你去哪儿啦？"),
            ("路灯下的光", "路灯亮起来，光把地面照得暖暖的，朵朵抬头找影子。"),
            ("影子的小秘密", "朵朵发现，只要转身，小黑就从脚边跑到前面去。真好玩！"),
        ),
    },
    {
        "key": "queue",
        "match": ("排队", "规则", "谦让", "轮流"),
        "protagonist": "小象",
        "aliases": ("小象",),
        "characters": ["小象", "小兔", "小猴", "大象老师"],
        "title": "快乐的排队日",
        "synopsis": "小动物们一开始抢着玩滑梯，后来学会排队轮流，发现一起玩更开心。",
        "moral": "排好队、说请和谢谢，大家一起玩才最开心。",
        "tone": "欢快友善",
        "secret": "一张写着“请”的小卡片",
        "exclaim": "请，你先玩！",
        "interaction": "点击队伍，小动物们会一个接一个往前走",
        "opening": (
            "挤成一团",
            "游乐场里，小动物们挤成一团，谁也滑不下去。"
            "小象口袋里藏着一张{secret}，它想等大家安静时拿出来。",
        ),
        "finale": (
            "笑声传很远",
            "小象摊开手，把{secret}贴在滑梯旁边：我们排队玩吧！"
            "一个接一个，哧溜哧溜，笑声传到很远很远的地方。",
        ),
        "items": (
            ("大象老师", "小象跟着大象老师，大象老师甩甩长鼻子：我们排成一队，一个接一个。"),
            ("小兔先说请", "小兔排在最前面，回头对小象说：请。小象笑得眼睛弯弯。"),
            ("一个接一个", "小象滑下去，哧溜，又爬上来排队，笑声一串串。"),
            ("小猴等一等", "小象等呀等，小猴也想玩，可小猴忍住了：我等一等，很快就到我。"),
            ("小象让一让", "小象让小鸟先玩，小鸟叽叽喳喳：谢谢你！"),
            ("谢谢和请", "小象学会了说请、谢谢、对不起，这些词像小糖果，说出来甜甜的。"),
            ("大家一起玩", "小象和大家一起排队玩，每个人都玩到了，谁也不生气。"),
            ("大象老师表扬", "小象听见大象老师拍拍手：你们学会排队啦，真棒！"),
            ("轮到小鸟", "小鸟轻轻落在滑梯口，小象说：你先来。小鸟啾啾说：谢谢！"),
            ("慢慢走不挤", "小象一步一步慢慢走，不推也不挤，队伍像一条小火车。"),
        ),
    },
)

_GENERIC_SECRET = "一颗亮晶晶的小星星"
_GENERIC_TITLE = "口袋里的小秘密"


def _generic_protagonist(theme: str) -> str:
    if "种子" in theme or "发芽" in theme or "植物" in theme:
        return "小种子"
    if "影子" in theme:
        return "朵朵"
    if "排队" in theme:
        return "小象"
    if "雨" in theme or "水" in theme:
        return "小水滴"
    if "秋" in theme or "叶" in theme:
        return "小兔子"
    if "狮" in theme or "蔬菜" in theme:
        return "小狮子壮壮"
    return "小豆豆"


def theme_profile(context: dict[str, Any]) -> dict[str, Any]:
    """Resolve the deterministic story profile for the context's theme."""
    theme = " ".join(
        str(context.get(key) or "")
        for key in ("theme", "course_title", "book_title", "topic", "summary")
    )
    for profile in _THEMES:
        if any(token in theme for token in profile["match"]):
            return profile
    protagonist = _generic_protagonist(theme)
    return {
        "key": "generic",
        "protagonist": protagonist,
        "aliases": (protagonist,),
        "characters": [protagonist, "妈妈", "小伙伴"],
        "title": _GENERIC_TITLE,
        "synopsis": f"{protagonist}带着小口袋出发，一路上发现了好多有趣的东西，最后把惊喜带回了家。",
        "moral": "用心观察，每天都有新发现；把快乐分享出去，快乐会变得更多。",
        "tone": "温暖好奇",
        "secret": _GENERIC_SECRET,
        "exclaim": "哇，又发现一个！",
        "interaction": "点击画面里的小发现，它会动一动",
        "opening": (
            "出发去发现",
            "{p}背上小口袋，出发啦。口袋里悄悄藏着{secret}，它想留到最后再打开。",
        ),
        "finale": (
            "口袋里的惊喜",
            "{p}打开小口袋，{secret}亮晶晶的。它转身跑到妈妈身边：今天真开心呀！",
        ),
        "items": (),
    }


# --- helpers -----------------------------------------------------------------


def _context_dict(context: dict[str, Any] | None) -> dict[str, Any]:
    return dict(context or {})


def _page_count(context: dict[str, Any]) -> int:
    try:
        total = int(context.get("page_count") or context.get("total_pages") or 8)
    except (TypeError, ValueError):
        total = 8
    return max(3, min(16, total))


def _page_index(context: dict[str, Any]) -> int:
    try:
        index = int(context.get("page_index") or context.get("index") or 1)
    except (TypeError, ValueError):
        index = 1
    return max(1, index)


def _items(profile: dict[str, Any]) -> list[tuple[str, str]]:
    items = list(profile.get("items") or ())
    if not items:
        return list(_FILLERS)
    padded = items + [item for item in _FILLERS if item not in items]
    return padded[:16]


def _format(template: str, profile: dict[str, Any]) -> str:
    return template.format(p=profile["protagonist"], secret=profile["secret"])


def _prev_title(context: dict[str, Any]) -> str:
    """Title of the previous page, read back from the rendered rolling summary."""
    memory = context.get("memory") if isinstance(context.get("memory"), dict) else {}
    summary = str((memory or {}).get("rolling_summary") or context.get("rolling_summary") or "")
    for line in reversed(summary.split("\n")):
        match = re.search(r"第(\d+)页《(.+?)》", line)
        if match:
            return match.group(2)
    return ""


def _style(context: dict[str, Any]) -> str:
    return str(context.get("style") or "温暖水彩")


def _aliases(profile: dict[str, Any]) -> tuple[str, ...]:
    """Accepted names of the protagonist (the short nickname counts as on-stage)."""
    aliases = profile.get("aliases")
    if aliases:
        return tuple(str(alias) for alias in aliases)
    return (str(profile["protagonist"]),)


def _illustration(profile: dict[str, Any], scene: str, context: dict[str, Any]) -> str:
    return (
        f"儿童绘本插画，{_style(context)}，{profile['protagonist']}，{scene}，"
        f"圆润可爱造型，暖色调，大块面，留白适合排版，画面中不要出现文字"
    )


def _interaction(profile: dict[str, Any], scene: str, context: dict[str, Any]) -> str:
    if not context.get("enable_interaction", True):
        return ""
    template = str(profile.get("interaction") or "")
    return f"{template}：{scene}" if template else f"点击画面里的{scene}，它会动一动"


# --- fixtures ----------------------------------------------------------------


@mock_json("story_outline")
def story_outline(context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministic outline: same protagonist, one concrete scene per page, planted secret."""
    context = _context_dict(context)
    profile = theme_profile(context)
    total = _page_count(context)
    protagonist = profile["protagonist"]
    characters = list(profile["characters"])
    items = _items(profile)
    pages: list[dict[str, Any]] = []
    for index in range(1, total + 1):
        if index == 1:
            pages.append(
                {
                    "index": 1,
                    "title": profile["opening"][0],
                    "goal": f"开场：{protagonist}出发，交代愿望与口袋里的秘密",
                    "beats": (
                        f"{protagonist}背起小口袋出发。"
                        f"埋下伏笔：{protagonist}的口袋里藏着{profile['secret']}"
                    ),
                    "characters": [protagonist],
                }
            )
        elif index >= total:
            pages.append(
                {
                    "index": index,
                    "title": profile["finale"][0],
                    "goal": "结局：完成心愿、回收秘密，与家人朋友分享",
                    "beats": (
                        f"回收伏笔：{protagonist}打开口袋，{profile['secret']}终于派上用场，"
                        f"大家一起笑起来。"
                    ),
                    "characters": characters,
                }
            )
        else:
            item_title, item_text = items[(index - 2) % len(items)]
            pages.append(
                {
                    "index": index,
                    "title": item_title,
                    "goal": f"情节推进：{protagonist}遇见{item_title}，收集一份新的发现",
                    "beats": _format(item_text, profile),
                    "characters": [protagonist] + [name for name in characters[1:2]],
                }
            )
    return {
        "title": f"{profile['title']}·绘本",
        "synopsis": profile["synopsis"],
        "moral": profile["moral"],
        "visual_style": _style(context),
        "characters_planned": characters,
        "pages": pages,
    }


@mock_json("story_page")
def story_page(context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministic one-page script derived from theme + page index + rolling summary."""
    context = _context_dict(context)
    profile = theme_profile(context)
    protagonist = profile["protagonist"]
    total = _page_count(context)
    index = _page_index(context)
    items = _items(profile)
    plan = context.get("outline_page") if isinstance(context.get("outline_page"), dict) else {}
    plan_title = str(plan.get("title") or "")

    if index <= 1:
        title, body = profile["opening"]
        text = _format(body, profile)
    elif index >= total:
        title, body = profile["finale"]
        text = _format(body, profile)
    else:
        item_title, item_text = items[(index - 2) % len(items)]
        title = plan_title or item_title
        lead = _prev_title(context)
        connector = f"刚才的《{lead}》还在眼前，" if lead else ""
        text = _format(connector + item_text, profile)

    # Guarantee the protagonist is visibly on stage on every page (continuity check).
    if not any(alias in text for alias in _aliases(profile)):
        text = f"{protagonist}又有了新发现。{text}"

    # A continuation page must never reuse the exact copy of a plain page that used to
    # sit at the same index: the ``mode=continue`` / ``continue_instruction`` context
    # drives a distinct, deterministic lead-in sentence.
    mode = str(context.get("mode") or ("continue" if context.get("continue_instruction") else "generate"))
    if mode == "continue":
        instruction = str(context.get("continue_instruction") or "").strip()
        if instruction:
            text = f"故事还没有结束，{protagonist}听完老师的话，又往前走了一大步。" + text
        else:
            text = f"故事还没有结束，{protagonist}继续往前走了一大步。" + text

    title = plan_title or title
    scene = title if index not in (1, total) else f"{title}，{protagonist}的大场景"
    dialogue = [f"{protagonist}：{profile['exclaim']}"]
    return {
        "title": title,
        "text": text,
        "illustration_prompt": _illustration(profile, scene, context),
        "character_names": [protagonist],
        "interaction_hint": _interaction(profile, title, context),
        "dialogue_lines": dialogue,
    }


@mock_json("story_page_rewrite")
def story_page_rewrite(context: dict[str, Any] | None = None) -> dict[str, Any]:
    """Deterministic rewrite: keeps the page's action, changes tone/wording/ending."""
    context = _context_dict(context)
    profile = theme_profile(context)
    protagonist = profile["protagonist"]
    page = context.get("page") if isinstance(context.get("page"), dict) else {}
    base_text = str(page.get("text") or "").strip()
    if not base_text:
        base_text = _format(profile["opening"][1], profile)
    instruction = str(context.get("instruction") or "")
    tone = str(context.get("tone") or "")
    endings = {
        "温暖": "阳光暖暖地照着，{p}把这份开心轻轻收进心里。",
        "幽默": "哎呀呀，{p}一不留神，差点被自己的小口袋绊个跟头，逗得大家哈哈笑。",
        "悬疑": "咦，前面好像有什么在轻轻晃动？{p}竖起耳朵，悄悄往前走。",
        "诗意": "风把这句话吹得很远很远，像一片羽毛轻轻落在心上。",
    }
    chosen = tone if tone in endings else ""
    if not chosen:
        chosen = next((key for key in endings if key in instruction), "温暖")
    ending = endings[chosen].format(p=protagonist)
    text = f"{base_text.rstrip('。！？!?；;')}。{ending}"
    title = str(page.get("title") or f"{protagonist}的新发现")
    keep_characters = context.get("keep_characters", True)
    character_names = (
        [str(name) for name in (page.get("character_names") or []) if str(name).strip()]
        if keep_characters
        else [protagonist]
    ) or [protagonist]
    return {
        "title": title,
        "text": text,
        "illustration_prompt": _illustration(profile, f"{title}（按老师要求重绘）", context),
        "character_names": character_names,
        "interaction_hint": str(page.get("interaction_hint") or _interaction(profile, title, context)),
        "dialogue_lines": [f"{protagonist}：{profile['exclaim']}"],
    }


__all__ = [
    "story_outline",
    "story_page",
    "story_page_rewrite",
    "theme_profile",
]
