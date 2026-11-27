"""Cross-page memory + deterministic Mock fixture tests for the story pipeline.

These tests pin the two things that make long Chinese picture books coherent offline:
the deterministic memory engine (bible / rolling summary / character state /
foreshadow) and the theme-aware Mock fixtures, which must produce *different*,
continuous, age-appropriate page copy for every seed course.
"""

from __future__ import annotations

from storycast.prompts.story import page_messages
from storycast.schemas.story import StoryOutline
from storycast.story import memory as memory_engine
from storycast.story.mock import story_outline, story_page, story_page_rewrite, theme_profile

SEED_THEMES = (
    ("秋天的颜色、落叶、丰收", "中班", "小兔子"),
    ("水循环、云、雨", "大班", "小水滴"),
    ("饮食习惯、蔬菜、身体棒", "小班", "小狮子壮壮"),
)


def sample_outline(page_count: int = 5) -> StoryOutline:
    pages = []
    for index in range(1, page_count + 1):
        if index == 1:
            pages.append(
                {
                    "index": index,
                    "title": "出发啦",
                    "goal": "主角出发",
                    "beats": "埋下伏笔：小兔子的口袋里藏着一片金黄的叶子",
                    "characters": ["小兔子"],
                }
            )
        elif index == page_count:
            pages.append(
                {
                    "index": index,
                    "title": "回家",
                    "goal": "结局",
                    "beats": "回收伏笔：小兔子打开口袋，金黄的叶子派上了用场",
                    "characters": ["小兔子", "兔妈妈"],
                }
            )
        else:
            pages.append(
                {
                    "index": index,
                    "title": f"第{index}页的发现",
                    "goal": f"情节推进到第 {index} 页",
                    "beats": f"小兔子发现了新的颜色（{index}）",
                    "characters": ["小兔子"],
                }
            )
    return StoryOutline.model_validate(
        {
            "title": "秋天的颜色",
            "synopsis": "小兔子寻找秋天的颜色。",
            "moral": "分享让快乐加倍。",
            "visual_style": "温暖水彩",
            "characters_planned": ["小兔子", "兔妈妈"],
            "pages": pages,
        }
    )


def fill_memory(page_count: int = 5):
    outline = sample_outline(page_count)
    memory = memory_engine.init_memory(
        theme="秋天的颜色",
        age_group="中班",
        style="温暖水彩",
        moral="分享让快乐加倍。",
        outline=outline,
    )
    for index in range(1, page_count + 1):
        memory_engine.update_memory(
            memory,
            page_index=index,
            title=f"第{index}页",
            text=f"这是第{index}页的正文。小兔子很开心。",
            goal=f"情节推进到第 {index} 页",
            character_names=["小兔子", "兔妈妈"] if index == page_count else ["小兔子"],
            main_character_name="小兔子",
        )
    return memory, outline


# --- foreshadow --------------------------------------------------------------


def test_foreshadow_is_extracted_from_outline_markers():
    outline = sample_outline(5)
    items = memory_engine.extract_foreshadow(outline)
    assert len(items) == 1
    item = items[0]
    assert item.setup_page == 1
    assert item.payoff_page == 5
    assert item.status == "planted"
    assert "金黄的叶子" in item.hint


def test_foreshadow_becomes_paid_off_on_the_payoff_page():
    outline = sample_outline(5)
    memory = memory_engine.init_memory(outline=outline)
    assert memory.render().count("【待回收伏笔】") == 1
    for index in range(1, 5):
        memory_engine.update_memory(
            memory,
            page_index=index,
            title=f"第{index}页",
            text=f"第{index}页正文。",
            character_names=["小兔子"],
            main_character_name="小兔子",
        )
    assert memory.foreshadow[0].status == "planted"
    assert "【待回收伏笔】" in memory.render()

    memory_engine.update_memory(
        memory,
        page_index=5,
        title="回家",
        text="小兔子打开口袋。",
        character_names=["小兔子", "兔妈妈"],
        main_character_name="小兔子",
    )
    assert memory.foreshadow[0].status == "paid_off"
    assert "【待回收伏笔】" not in memory.render()


# --- bible / render / character state ---------------------------------------


def test_render_contains_bible_summary_and_character_state():
    memory, _ = fill_memory(5)
    rendered = memory.render()
    assert "【全局设定】" in rendered
    assert "主题: 秋天的颜色" in rendered or "theme: 秋天的颜色" in rendered
    assert "【前文摘要】" in rendered
    assert "第1页《第1页》" in rendered
    assert "【角色当前状态】" in rendered
    assert "小兔子（主角）" in rendered
    assert "最后出现于第 5 页" in rendered
    assert memory.last_page_index == 5
    assert memory.character_state["小兔子"].role == "主角"
    assert memory.character_state["兔妈妈"].role == "配角"


def test_rolling_summary_is_bounded_and_deterministic():
    first = memory_engine.init_memory()
    second = memory_engine.init_memory()
    for index in range(1, 13):
        for memory in (first, second):
            memory_engine.update_memory(
                memory,
                page_index=index,
                title=f"第{index}页",
                text=f"第{index}页发生的事情。",
                goal="推进",
                character_names=["小种子"],
                main_character_name="小种子",
            )
    lines = first.rolling_summary.split("\n")
    assert len(lines) <= memory_engine.MAX_SUMMARY_LINES
    assert lines[0].startswith("（更早")
    assert first.rolling_summary == second.rolling_summary
    assert first.model_dump(mode="json") == second.model_dump(mode="json")


def test_replay_memory_self_heals_missing_history_without_llm():
    outline = sample_outline(3)
    memory = memory_engine.init_memory(theme="秋天的颜色", outline=outline)
    assert memory.last_page_index == 0
    pages = [
        {
            "index_no": 1,
            "title": "出发啦",
            "text": "小兔子走出去第一步。",
            "character_names": ["小兔子"],
        },
        {
            "index_no": 2,
            "title": "黄叶",
            "text": "小兔子捡到一片黄叶。",
            "character_names": ["小兔子"],
        },
    ]
    memory = memory_engine.replay_memory(memory, pages, outline=outline, main_character_name="小兔子")
    assert memory.last_page_index == 2
    assert "第1页《出发啦》" in memory.rolling_summary
    assert "第2页《黄叶》" in memory.rolling_summary
    assert memory.character_state["小兔子"].last_seen_page == 2
    # replay is idempotent: already-recorded pages are not duplicated
    before = memory.rolling_summary
    memory = memory_engine.replay_memory(memory, pages, outline=outline)
    assert memory.rolling_summary == before


def test_memory_from_row_tolerates_junk():
    assert memory_engine.memory_from_row(None) is None
    assert memory_engine.memory_from_row({}) is None
    assert memory_engine.memory_from_row("not-a-dict") is None
    partial = memory_engine.memory_from_row({"bible": {"theme": "秋天"}, "last_page_index": 3})
    assert partial is not None
    assert partial.last_page_index == 3


# --- prompt injection --------------------------------------------------------


def test_page_prompt_injects_rendered_memory():
    outline = sample_outline(5)
    memory = memory_engine.init_memory(theme="秋天的颜色", outline=outline)
    for index in range(1, 5):  # pages 1-4 generated, page 5 (payoff) still ahead
        memory_engine.update_memory(
            memory,
            page_index=index,
            title=f"第{index}页",
            text=f"这是第{index}页的正文。小兔子很开心。",
            goal=f"情节推进到第 {index} 页",
            character_names=["小兔子"],
            main_character_name="小兔子",
        )
    messages = page_messages(
        course={"title": "秋天的颜色", "grade": "中班", "theme": "秋天的颜色"},
        book={"title": "秋天的颜色·绘本"},
        page_index=2,
        page_count=5,
        plan=outline.pages[1].model_dump(mode="json"),
        memory_text=memory.render(),
        style="温暖水彩",
    )
    assert "【跨页记忆】" in messages[1]["content"]
    assert "【前文摘要】" in messages[1]["content"]
    assert "第1页《第1页》" in messages[1]["content"]
    assert "【待回收伏笔】" in messages[1]["content"]
    assert "金黄的叶子" in messages[1]["content"]
    # the page plan is injected too
    assert "第2页的发现" in messages[1]["content"]


# --- mock fixtures -----------------------------------------------------------


def test_mock_fixtures_cover_seed_courses_with_coherent_pages():
    for theme, grade, protagonist in SEED_THEMES:
        context = {
            "theme": theme,
            "course_title": theme.split("、")[0],
            "grade": grade,
            "age_group": grade,
            "style": "温暖水彩",
            "page_count": 8,
        }
        profile = theme_profile(context)
        assert profile["protagonist"] == protagonist

        outline = story_outline(context)
        assert [page["index"] for page in outline["pages"]] == list(range(1, 9))
        assert outline["title"] and outline["synopsis"] and outline["moral"]
        assert protagonist in outline["characters_planned"]
        assert "伏笔" in outline["pages"][0]["beats"]
        assert "回收伏笔" in outline["pages"][-1]["beats"]

        summary = ""
        texts: list[str] = []
        titles: list[str] = []
        for index in range(1, 9):
            page_context = dict(
                context,
                page_index=index,
                outline_page=outline["pages"][index - 1],
                rolling_summary=summary,
                enable_interaction=True,
            )
            script = story_page(page_context)
            assert script["title"]
            assert script["illustration_prompt"]
            assert script["interaction_hint"]
            assert script["character_names"]
            assert any(alias in script["text"] for alias in profile["aliases"]), (
                f"page {index} of {theme} lost the protagonist"
            )
            texts.append(script["text"])
            titles.append(script["title"])
            summary += f"第{index}页《{script['title']}》：{script['text'][:16]}\n"

        # never the same copy twice; finale pays the planted secret off
        assert len(set(texts)) == 8
        assert len(set(titles)) == 8
        assert profile["secret"] in texts[-1]
        # later pages explicitly refer back to the previous one (memory context usage)
        assert outline["pages"][1]["title"] in texts[2]


def test_mock_rewrite_differs_from_original_page():
    context = {
        "theme": "秋天的颜色、落叶、丰收",
        "grade": "中班",
        "page_count": 8,
        "style": "温暖水彩",
        "page_index": 3,
        "instruction": "把结尾改得更温暖",
        "tone": "温暖",
        "keep_characters": True,
        "page": {
            "title": "红红的枫叶",
            "text": "小兔子捡起一片红枫叶，像拍红的小手掌。啪嗒，叶子落进小口袋。",
            "character_names": ["小兔子"],
            "interaction_hint": "点击枫叶",
        },
    }
    rewritten = story_page_rewrite(context)
    assert rewritten["text"] != context["page"]["text"]
    assert context["page"]["text"].rstrip("。") in rewritten["text"]
    assert rewritten["character_names"] == ["小兔子"]


def test_mock_continue_page_differs_from_plain_page_at_same_index():
    context = {
        "theme": "秋天的颜色、落叶、丰收",
        "grade": "中班",
        "page_count": 5,
        "style": "温暖水彩",
        "page_index": 2,
        "enable_interaction": True,
        "rolling_summary": "",
    }
    plain = story_page(context)
    continued = story_page({**context, "mode": "continue", "continue_instruction": "继续往前"})
    assert plain["text"] != continued["text"]
    assert continued["text"].startswith("故事还没有结束")
    # deterministic: same continuation context always yields the same copy
    assert story_page({**context, "mode": "continue", "continue_instruction": "继续往前"})["text"] == continued["text"]


# --- persisted memory after a real generation --------------------------------


def test_generation_persists_memory_snapshot_in_book_detail(client, book):
    response = client.post(f"/api/books/{book['id']}/generate", json={"page_count": 4})
    assert response.status_code == 200

    detail = client.get(f"/api/books/{book['id']}").json()
    memory = detail["memory"]
    assert memory is not None
    assert memory["last_page_index"] == 4
    assert memory["bible"]["theme"] == "种子发芽"
    assert memory["bible"]["age_group"] == "中班"
    assert memory["bible"]["style"] == "温暖水彩"
    assert memory["rolling_summary"]
    assert "第1页" in memory["rolling_summary"]
    assert "第4页" in memory["rolling_summary"]
    state = memory["character_state"]
    assert "小种子" in state
    assert state["小种子"]["role"] == "主角"
    assert state["小种子"]["last_seen_page"] == 4
    foreshadow = memory["foreshadow"]
    assert len(foreshadow) == 1
    assert foreshadow[0]["payoff_page"] == 4
    assert foreshadow[0]["status"] == "paid_off"
    # page text mentions the planted secret on both the setup and the payoff page
    bodies = [page["text"] for page in detail["pages"]]
    assert "小星星" in bodies[0] and "小星星" in bodies[-1]


def test_seed_course_generates_coherent_eight_page_story(client):
    courses = client.get("/api/courses").json()
    seed = next(item for item in courses if item["title"] == "秋天的颜色")
    book = client.post(
        f"/api/courses/{seed['id']}/books",
        json={"title": "秋天的颜色·绘本", "page_count": 8},
    ).json()

    response = client.post(f"/api/books/{book['id']}/generate", json={"page_count": 8})
    assert response.status_code == 200

    detail = client.get(f"/api/books/{book['id']}").json()
    assert detail["status"] == "ready"
    pages = detail["pages"]
    assert [page["index"] for page in pages] == list(range(1, 9))
    texts = [page["text"] for page in pages]
    assert len(set(texts)) == 8, "every page must tell a different beat"
    assert all("小兔子" in text for text in texts), "the same protagonist must appear on every page"
    assert "金黄的枫叶" in texts[0] and "金黄的枫叶" in texts[-1], "the planted secret is paid off"
    assert detail["memory"]["last_page_index"] == 8
    assert detail["memory"]["foreshadow"][0]["status"] == "paid_off"
