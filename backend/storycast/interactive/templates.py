"""Offline interactive-page templates — the deterministic, dependency-free fallback.

Every template returns the same three fragments the LLM is asked for (``html`` /
``css`` / ``js``) and never a full document: assembling the sandboxed document is
:mod:`storycast.interactive.generator`'s job, so LLM output and this library share
one security envelope (charset, viewport, inline ``<style>``/``<script>``).

The six kinds are all *really playable* offline (the demo machine may have no
network and the mock LLM fixture reuses these templates):

* ``tap``    — click each character to hear its line plus a small question,
* ``drag``   — drag leaves into a basket (pointer events + keyboard fallback),
* ``quiz``   — three-option comprehension questions with right/wrong feedback,
* ``sort``   — tap the shapes biggest-to-smallest, with lock-in and shake hints,
* ``reveal`` — flip cards to discover the page's characters and images,
* ``paint``  — a small finger/mouse canvas with colours and a clear button.

Everything is parameterised from the picture-book page (``text``,
``character_names``, ``interaction_hint``, title) and is deterministic, which keeps
tests and recorded demos reproducible.  All user-provided text is HTML/JS escaped
before it is embedded.
"""

from __future__ import annotations

import hashlib
import html as _html
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

#: Kinds with a dedicated playable template (``paint`` comes from the shared schema).
TEMPLATE_KINDS: tuple[str, ...] = ("tap", "drag", "quiz", "sort", "reveal", "paint")

#: Kinds the product documentation promises (the task's five core interactions).
REQUIRED_KINDS: tuple[str, ...] = ("tap", "drag", "quiz", "sort", "reveal")


@dataclass(frozen=True)
class TemplateParts:
    """The three snippets (plus metadata) that make up one template instance."""

    kind: str
    title: str
    description: str
    html: str
    css: str
    js: str

    def as_payload(self) -> dict[str, str]:
        """Return the same keys the LLM JSON schema produces."""
        return {
            "title": self.title,
            "description": self.description,
            "html": self.html,
            "css": self.css,
            "js": self.js,
        }


# ---------------------------------------------------------------------------
# text helpers
# ---------------------------------------------------------------------------

_CLAUSE_SPLIT = re.compile(r"[，,。！？!?；;\n、]+")
_SENTENCE_SPLIT = re.compile(r"[。！？!?\n]+")

_PALETTE: tuple[str, ...] = ("#ffe3b3", "#ffd6c2", "#d9f0cf", "#cfe8f7", "#f3d8ea", "#e6dcff")

_EMOJI_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (("叶", "枫", "秋"), "🍁"),
    (("花", "春"), "🌸"),
    (("星", "夜"), "⭐"),
    (("鱼", "海", "河"), "🐟"),
    (("兔",), "🐰"),
    (("熊",), "🐻"),
    (("鸟", "鸽"), "🐦"),
    (("果", "苹果"), "🍎"),
    (("树", "林", "森"), "🌳"),
    (("太阳", "阳光", "晴"), "☀️"),
    (("雨",), "🌧️"),
    (("雪", "冬"), "❄️"),
    (("虫", "毛毛虫", "蝴蝶"), "🐛"),
    (("猫",), "🐱"),
    (("狗",), "🐶"),
    (("车",), "🚗"),
    (("船",), "⛵"),
    (("飞机",), "✈️"),
    (("月", "夜"), "🌙"),
    (("云",), "☁️"),
    (("山",), "⛰️"),
)


def _esc(value: Any) -> str:
    """HTML-escape any value for element text / attribute content."""
    return _html.escape(str(value if value is not None else ""), quote=True)


def _js(value: Any) -> str:
    """Serialise a Python value into safe inline-script JSON."""
    raw = json.dumps(value, ensure_ascii=False)
    return (
        raw.replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _clip(value: Any, limit: int) -> str:
    """Trim a text block to ``limit`` characters, keeping a visible ellipsis."""
    text = str(value or "").strip()
    if limit <= 0 or len(text) <= limit:
        return text
    return text[: max(0, limit - 1)] + "…"


def _sentences(text: str) -> list[str]:
    parts = _SENTENCE_SPLIT.split(str(text or ""))
    return [part.strip(" ，,；;、") for part in parts if part.strip(" ，,；;、")]


def _clauses(text: str) -> list[str]:
    parts = _CLAUSE_SPLIT.split(str(text or ""))
    return [part.strip() for part in parts if len(part.strip()) >= 2]


def _seed(*parts: Any) -> int:
    digest = hashlib.sha256("|".join(str(part) for part in parts).encode("utf-8")).hexdigest()
    return int(digest[:8], 16)


def _rotate(items: Sequence[Any], seed: int) -> list[Any]:
    values = list(items)
    if not values:
        return []
    offset = seed % len(values)
    return values[offset:] + values[:offset]


def _names(values: Sequence[str] | None) -> list[str]:
    cleaned: list[str] = []
    for value in values or []:
        name = str(value or "").strip()
        if name and name not in cleaned:
            cleaned.append(name)
    if not cleaned:
        cleaned = ["小主人公", "小伙伴"]
    return cleaned[:4]


def _emoji_for(*terms: str, default: str = "🍂") -> str:
    haystack = "".join(str(term or "") for term in terms)
    for keywords, emoji in _EMOJI_RULES:
        if any(keyword in haystack for keyword in keywords):
            return emoji
    return default


def _card_color(index: int) -> str:
    return _PALETTE[index % len(_PALETTE)]


def _display_title(title: str, text: str, kind_label: str) -> str:
    if str(title or "").strip():
        return _clip(title, 40)
    sentences = _sentences(text)
    if sentences:
        return _clip(sentences[0], 18)
    return _clip(kind_label, 24)


def _lead(display_title: str, play_label: str, interaction_hint: str = "") -> str:
    lead = f"《{display_title}》· {play_label}"
    hint = _clip(interaction_hint, 40)
    if hint:
        lead += f" · 互动点：{hint}"
    return lead


def _first_sentence(text: str) -> str:
    sentences = _sentences(text)
    return _clip(sentences[0], 90) if sentences else ""


# ---------------------------------------------------------------------------
# shared envelope (all templates share one responsive classroom layout)
# ---------------------------------------------------------------------------

_BASE_CSS = """
* { box-sizing: border-box; }
html, body { margin: 0; padding: 0; }
body {
  min-height: 100vh;
  display: flex;
  align-items: center;
  justify-content: center;
  padding: clamp(12px, 3vmin, 34px);
  font-family: "PingFang SC", "Microsoft YaHei", "Noto Sans SC", "Segoe UI", system-ui, sans-serif;
  color: #3c2f21;
  background: linear-gradient(150deg, #fff9ec 0%, #ffe9c6 55%, #ffd9a3 100%);
  -webkit-tap-highlight-color: transparent;
  user-select: none;
  -webkit-user-select: none;
  touch-action: manipulation;
  overflow-x: hidden;
}
.stage {
  width: min(1000px, 96vw);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: clamp(8px, 1.5vh, 18px);
}
h1 {
  margin: 0;
  font-size: clamp(22px, 3.8vmin, 42px);
  line-height: 1.25;
  text-align: center;
  letter-spacing: .04em;
  color: #7a4a12;
}
.lead {
  margin: 0;
  max-width: 58em;
  text-align: center;
  font-size: clamp(14px, 2.1vmin, 21px);
  line-height: 1.5;
  color: #7d6a52;
}
.playfield {
  position: relative;
  width: 100%;
  padding: clamp(14px, 3vmin, 34px);
  border-radius: clamp(18px, 3vmin, 30px);
  background: rgba(255, 255, 255, .84);
  box-shadow: 0 18px 44px rgba(126, 86, 32, .18), inset 0 0 0 1px rgba(255, 255, 255, .7);
}
.feedback {
  min-height: 2.2em;
  margin: 0;
  display: flex;
  align-items: center;
  justify-content: center;
  text-align: center;
  font-size: clamp(15px, 2.3vmin, 22px);
  font-weight: 700;
  color: #2c7a4b;
  transition: color .2s ease;
}
.feedback[data-tone="hint"] { color: #b26312; }
.feedback[data-tone="win"] { color: #1f7a4d; animation: pop .45s ease; }
.hintbar {
  display: flex;
  flex-wrap: wrap;
  gap: 10px 22px;
  align-items: center;
  justify-content: center;
  font-size: clamp(13px, 1.9vmin, 18px);
  color: #8a7357;
}
.progress { font-weight: 800; color: #b26312; }
button { font: inherit; color: inherit; border: 0; background: none; cursor: pointer; }
button:focus-visible { outline: 3px solid #e08b2c; outline-offset: 4px; }
@keyframes pop { 0% { transform: scale(.92); } 60% { transform: scale(1.05); } 100% { transform: scale(1); } }
@keyframes shake { 0%, 100% { transform: translateX(0); } 25% { transform: translateX(-7px); } 75% { transform: translateX(7px); } }
@keyframes floaty { 0%, 100% { transform: translateY(0); } 50% { transform: translateY(-6px); } }
@media (prefers-reduced-motion: reduce) {
  *, *::before, *::after {
    animation-duration: .001s !important;
    animation-iteration-count: 1 !important;
    transition-duration: .001s !important;
  }
}
"""

_BASE_JS = """
  function byId(id) { return document.getElementById(id); }
  function say(text, tone) {
    var el = byId("feedback");
    if (!el) { return; }
    el.textContent = text;
    el.setAttribute("data-tone", tone || "ok");
  }
  function setProgress(done, total) {
    var el = byId("progress");
    if (el) { el.textContent = "已完成 " + done + " / " + total; }
  }
  function celebrate(text) {
    say(text || "太棒啦，全部完成！", "win");
  }
"""


def _wrap_html(*, title: str, lead: str, playfield: str, instruction: str, initial: str) -> str:
    """Compose the body-inner HTML shared by every template."""
    return (
        '<div class="stage">\n'
        f'  <h1>{_esc(title)}</h1>\n'
        f'  <p class="lead">{_esc(lead)}</p>\n'
        '  <div class="playfield">\n'
        f'{playfield}\n'
        '  </div>\n'
        f'  <p class="feedback" id="feedback" role="status" aria-live="polite">{_esc(initial)}</p>\n'
        '  <div class="hintbar">\n'
        f'    <span>{_esc(instruction)}</span>\n'
        '    <span class="progress" id="progress" aria-live="polite"></span>\n'
        '  </div>\n'
        '</div>'
    )


def _compose(
    *,
    kind: str,
    title: str,
    description: str,
    html: str,
    css: str,
    js: str,
) -> TemplateParts:
    return TemplateParts(
        kind=kind,
        title=_clip(title, 80),
        description=_clip(description, 300),
        html=html,
        css=_BASE_CSS + css,
        js='(function () {\n  "use strict";\n' + _BASE_JS + js + '\n})();\n',
    )


# ---------------------------------------------------------------------------
# tap: click characters to hear their line / question
# ---------------------------------------------------------------------------

_TAP_CSS = """
.tap-field { display: flex; flex-direction: column; align-items: center; gap: clamp(14px, 2.4vmin, 26px); }
.bubble {
  width: min(660px, 100%);
  min-height: clamp(100px, 15vmin, 158px);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 6px;
  padding: clamp(12px, 2vmin, 22px);
  border: 3px solid #f0c674;
  border-radius: 22px;
  background: #fffdf7;
  box-shadow: 0 10px 24px rgba(150, 104, 32, .14);
  text-align: center;
  transition: transform .25s ease;
}
.bubble.pulse { animation: pop .4s ease; }
.bubble-name { font-size: clamp(16px, 2.2vmin, 23px); font-weight: 800; color: #b26312; }
.bubble-line { font-size: clamp(17px, 2.7vmin, 27px); line-height: 1.5; }
.bubble-question { font-size: clamp(13px, 1.9vmin, 18px); color: #5d7f45; }
.cast { display: flex; flex-wrap: wrap; gap: clamp(12px, 2.6vmin, 30px); justify-content: center; }
.actor {
  position: relative;
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 6px;
  width: clamp(112px, 20vmin, 192px);
  padding: clamp(12px, 2vmin, 22px) 10px;
  border-radius: 26px;
  background: var(--card, #ffe9c9);
  box-shadow: 0 10px 22px rgba(126, 86, 32, .18);
  transition: transform .18s ease, box-shadow .18s ease;
}
.actor:hover, .actor:focus-visible { transform: translateY(-6px) scale(1.03); }
.actor:active { transform: scale(.96); }
.actor-emoji { font-size: clamp(46px, 9vmin, 88px); line-height: 1; animation: floaty 3.4s ease-in-out infinite; }
.actor-name { font-size: clamp(16px, 2.2vmin, 23px); font-weight: 800; }
.actor-check {
  position: absolute;
  top: 8px;
  right: 10px;
  width: 30px;
  height: 30px;
  border-radius: 50%;
  background: #3aa866;
  color: #fff;
  font-size: 18px;
  line-height: 30px;
  opacity: 0;
  transform: scale(.6);
  transition: opacity .2s ease, transform .2s ease;
}
.actor.found { box-shadow: 0 0 0 4px rgba(58, 168, 102, .35), 0 10px 22px rgba(126, 86, 32, .18); }
.actor.found .actor-check { opacity: 1; transform: scale(1); }
"""

_TAP_JS = """
  var LINES = __LINES__;
  var found = {};
  var total = LINES.length;

  function selectActor(index) {
    var data = LINES[index];
    var bubble = byId("bubble");
    byId("bubble-name").textContent = data.name;
    byId("bubble-line").textContent = data.line;
    byId("bubble-question").textContent = "小问题：" + data.question;
    if (bubble) {
      bubble.classList.remove("pulse");
      void bubble.offsetWidth;
      bubble.classList.add("pulse");
    }
    var actor = document.querySelector('.actor[data-index="' + index + '"]');
    if (actor) { actor.classList.add("found"); }
    found[index] = true;
    var done = Object.keys(found).length;
    setProgress(done, total);
    if (done >= total) {
      celebrate("每个角色都打过招呼啦，你观察得真仔细！");
    } else {
      say("你听到" + data.name + "的声音啦！");
    }
  }

  var actors = document.querySelectorAll(".actor");
  for (var i = 0; i < actors.length; i++) {
    (function (button, index) {
      button.addEventListener("click", function () { selectActor(index); });
    })(actors[i], i);
  }
  setProgress(0, total);
  say("点一点角色，听听它说什么～");
"""


def render_tap(
    *,
    title: str = "",
    text: str = "",
    character_names: Sequence[str] | None = None,
    interaction_hint: str = "",
    requirement: str = "",
) -> TemplateParts:
    """Clickable-character template: every tap reveals a line and a small question."""
    names = _names(character_names)
    display = _display_title(title, text, f"{names[0]}想说话")
    play_label = "点一点角色，听听他们的台词和小问题"
    description = f"{play_label}。{_first_sentence(text)}"[:300]
    sentences = _sentences(text)
    questions = ("你在这页里找到我了吗？", "猜猜我接下来要做什么？", "这一页里我最喜欢什么呢？", "你能形容一下我的样子吗？")
    lines: list[dict[str, str]] = []
    for index, name in enumerate(names):
        line = ""
        if index == 0 and interaction_hint.strip():
            line = _clip(interaction_hint, 70)
        elif index < len(sentences):
            line = _clip(sentences[index], 70)
        if not line:
            line = f"我是{name}，我们一起做游戏吧！"
        lines.append(
            {
                "name": _clip(name, 20),
                "line": line,
                "question": questions[index % len(questions)],
            }
        )
    cast = []
    for index, item in enumerate(lines):
        cast.append(
            '      <button class="actor" type="button" data-index="{index}" style="--card:{color}" '
            'aria-label="和{name}打招呼">\n'
            '        <span class="actor-emoji" aria-hidden="true">{emoji}</span>\n'
            '        <span class="actor-name">{name}</span>\n'
            '        <span class="actor-check" aria-hidden="true">✓</span>\n'
            '      </button>'.format(
                index=index,
                color=_card_color(index),
                name=_esc(item["name"]),
                emoji=_esc(_emoji_for(item["name"], text, default="🐣")),
            )
        )
    playfield = (
        '    <div class="tap-field">\n'
        '      <div class="bubble" id="bubble" role="status" aria-live="polite">\n'
        '        <span class="bubble-name" id="bubble-name">点一点角色</span>\n'
        '        <span class="bubble-line" id="bubble-line">看看他们会说什么～</span>\n'
        '        <span class="bubble-question" id="bubble-question"></span>\n'
        '      </div>\n'
        '      <div class="cast">\n' + "\n".join(cast) + "\n      </div>\n"
        '    </div>'
    )
    html = _wrap_html(
        title=display,
        lead=_lead(display, play_label, interaction_hint),
        playfield=playfield,
        instruction="点一点每个角色，把他们都请出来吧",
        initial="点一点角色，听听它说什么～",
    )
    if requirement.strip():
        html += f'\n<p class="lead">老师的要求：{_esc(_clip(requirement, 60))}</p>'
    js = _TAP_JS.replace("__LINES__", _js(lines))
    return _compose(kind="tap", title=display, description=description, html=html, css=_TAP_CSS, js=js)


# ---------------------------------------------------------------------------
# drag: move leaves into the basket
# ---------------------------------------------------------------------------

_DRAG_CSS = """
.drag-field { display: flex; flex-direction: column; align-items: center; gap: clamp(16px, 2.6vmin, 30px); }
.leaves { display: flex; flex-wrap: wrap; justify-content: center; gap: clamp(12px, 2.4vmin, 28px); min-height: clamp(90px, 14vmin, 150px); align-items: center; }
.leaf {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 2px;
  min-width: 84px;
  min-height: 84px;
  padding: clamp(8px, 1.6vmin, 16px);
  border-radius: 22px;
  background: var(--card, #ffe3b3);
  box-shadow: 0 10px 20px rgba(126, 86, 32, .18);
  touch-action: none;
  transition: box-shadow .18s ease, opacity .25s ease;
}
.leaf:hover, .leaf:focus-visible { box-shadow: 0 0 0 4px rgba(224, 139, 44, .35), 0 10px 20px rgba(126, 86, 32, .18); }
.leaf.dragging { z-index: 5; box-shadow: 0 18px 34px rgba(126, 86, 32, .3); cursor: grabbing; }
.leaf-emoji { font-size: clamp(42px, 8vmin, 78px); line-height: 1; pointer-events: none; }
.leaf-label { font-size: clamp(12px, 1.7vmin, 16px); color: #7d6a52; pointer-events: none; }
.leaf.done { opacity: .28; transform: none !important; }
.basket {
  width: min(320px, 74%);
  min-height: clamp(112px, 17vmin, 168px);
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 4px;
  border: 4px dashed #c58a3b;
  border-radius: 26px;
  background: repeating-linear-gradient(45deg, #fff3dd, #fff3dd 12px, #ffe8c7 12px, #ffe8c7 24px);
  transition: border-color .2s ease, transform .2s ease;
}
.basket.pop { animation: pop .32s ease; border-color: #3aa866; }
.basket-emoji { font-size: clamp(38px, 6.6vmin, 62px); line-height: 1; }
.basket-label { font-size: clamp(14px, 2vmin, 19px); font-weight: 700; color: #8a5a1c; }
"""

_DRAG_JS = """
  var leaves = document.querySelectorAll(".leaf");
  var basket = byId("basket");
  var collected = 0;
  var total = leaves.length;

  function collect(leaf) {
    if (leaf.classList.contains("done")) { return; }
    leaf.classList.add("done");
    collected += 1;
    if (basket) {
      basket.classList.remove("pop");
      void basket.offsetWidth;
      basket.classList.add("pop");
    }
    setProgress(collected, total);
    if (collected >= total) {
      celebrate("落叶都回家啦，篮子满满当当！");
    } else {
      say("收到一片" + (leaf.getAttribute("data-label") || "落叶") + "，继续加油！");
    }
  }

  function insideBasket(event) {
    if (!basket) { return false; }
    var rect = basket.getBoundingClientRect();
    return event.clientX >= rect.left - 26 && event.clientX <= rect.right + 26 &&
      event.clientY >= rect.top - 26 && event.clientY <= rect.bottom + 26;
  }

  for (var i = 0; i < leaves.length; i++) {
    (function (leaf) {
      var startX = 0;
      var startY = 0;
      var dragging = false;
      leaf.addEventListener("pointerdown", function (event) {
        if (leaf.classList.contains("done")) { return; }
        dragging = true;
        startX = event.clientX;
        startY = event.clientY;
        leaf.classList.add("dragging");
        if (leaf.setPointerCapture) { leaf.setPointerCapture(event.pointerId); }
        event.preventDefault();
      });
      leaf.addEventListener("pointermove", function (event) {
        if (!dragging) { return; }
        leaf.style.transform = "translate(" + (event.clientX - startX) + "px," + (event.clientY - startY) + "px) scale(1.08)";
      });
      leaf.addEventListener("pointerup", function (event) {
        if (!dragging) { return; }
        dragging = false;
        leaf.classList.remove("dragging");
        leaf.style.transform = "";
        if (insideBasket(event)) { collect(leaf); }
        else { say("再拖近一点，把落叶放进篮子里～", "hint"); }
      });
      leaf.addEventListener("pointercancel", function () {
        dragging = false;
        leaf.classList.remove("dragging");
        leaf.style.transform = "";
      });
      leaf.addEventListener("keydown", function (event) {
        if (event.key === "Enter" || event.key === " ") {
          event.preventDefault();
          collect(leaf);
        }
      });
    })(leaves[i]);
  }
  setProgress(0, total);
  say("把落叶拖进篮子里吧～");
"""


def render_drag(
    *,
    title: str = "",
    text: str = "",
    character_names: Sequence[str] | None = None,
    interaction_hint: str = "",
    requirement: str = "",
) -> TemplateParts:
    """Drag-and-drop template: collect every leaf into the basket."""
    names = _names(character_names)
    display = _display_title(title, text, f"{names[0]}捡落叶")
    play_label = "拖一拖，把落叶放进篮子里"
    description = f"{play_label}。{_first_sentence(text)}"[:300]
    shape = _emoji_for(text, title, interaction_hint, default="🍂")
    labels = [_clip(clause, 6) for clause in _clauses(text) if _clip(clause, 6)]
    fallback_labels = ["金黄的", "火红的", "橙色的", "褐色的"]
    while len(labels) < 4:
        labels.append(fallback_labels[len(labels) % len(fallback_labels)])
    leaves = []
    for index in range(4):
        leaves.append(
            f'      <button class="leaf" type="button" data-index="{index}" data-label="{_esc(labels[index])}" '
            f'style="--card:{_card_color(index)}" aria-label="拖动落叶：{_esc(labels[index])}">\n'
            f'        <span class="leaf-emoji" aria-hidden="true">{_esc(shape)}</span>\n'
            f'        <span class="leaf-label">{_esc(labels[index])}</span>\n'
            '      </button>'
        )
    playfield = (
        '    <div class="drag-field">\n'
        '      <div class="leaves">\n' + "\n".join(leaves) + "\n      </div>\n"
        '      <div class="basket" id="basket">\n'
        '        <span class="basket-emoji" aria-hidden="true">🧺</span>\n'
        '        <span class="basket-label">落叶篮子</span>\n'
        '      </div>\n'
        '    </div>'
    )
    html = _wrap_html(
        title=display,
        lead=_lead(display, play_label, interaction_hint),
        playfield=playfield,
        instruction="用鼠标或手指拖动，也可以按回车键把落叶送进篮子",
        initial="把落叶拖进篮子里吧～",
    )
    if requirement.strip():
        html += f'\n<p class="lead">老师的要求：{_esc(_clip(requirement, 60))}</p>'
    return _compose(kind="drag", title=display, description=description, html=html, css=_DRAG_CSS, js=_DRAG_JS)


# ---------------------------------------------------------------------------
# quiz: three-option comprehension questions
# ---------------------------------------------------------------------------

_QUIZ_CSS = """
.quiz-field { display: flex; flex-direction: column; align-items: center; gap: clamp(16px, 2.6vmin, 30px); }
.question {
  margin: 0;
  min-height: 2.4em;
  font-size: clamp(19px, 3vmin, 30px);
  font-weight: 800;
  line-height: 1.4;
  text-align: center;
  color: #6b3c0d;
}
.options { width: 100%; display: flex; flex-direction: column; gap: clamp(10px, 1.8vmin, 18px); align-items: stretch; }
.option {
  padding: clamp(14px, 2.2vmin, 24px);
  border-radius: 18px;
  background: #fffdf7;
  box-shadow: inset 0 0 0 2px #f0d9b5, 0 6px 16px rgba(126, 86, 32, .12);
  font-size: clamp(17px, 2.5vmin, 25px);
  line-height: 1.4;
  text-align: left;
  transition: transform .15s ease, box-shadow .2s ease, background .2s ease;
}
.option:hover:not(:disabled), .option:focus-visible:not(:disabled) { transform: translateY(-3px); box-shadow: inset 0 0 0 2px #e08b2c, 0 10px 20px rgba(126, 86, 32, .18); }
.option.correct { background: #dff4e4; box-shadow: inset 0 0 0 3px #3aa866; }
.option.wrong { background: #ffe4dc; box-shadow: inset 0 0 0 3px #d0644c; animation: shake .35s ease; }
.option:disabled { cursor: default; }
.score { margin: 0; font-size: clamp(22px, 3.6vmin, 36px); font-weight: 800; color: #2c7a4b; }
"""

_QUIZ_JS = """
  var QUESTIONS = __QUESTIONS__;
  var index = 0;
  var score = 0;
  var locked = false;

  function renderQuestion() {
    locked = false;
    var data = QUESTIONS[index];
    byId("question").textContent = (index + 1) + ". " + data.question;
    var box = byId("options");
    box.textContent = "";
    for (var i = 0; i < data.options.length; i++) {
      (function (option, position) {
        var button = document.createElement("button");
        button.type = "button";
        button.className = "option";
        button.textContent = option;
        button.addEventListener("click", function () { answer(button, position); });
        box.appendChild(button);
      })(data.options[i], i);
    }
    setProgress(index, QUESTIONS.length);
    say("读一读本页内容，选出你认为正确的答案～");
  }

  function answer(button, position) {
    if (locked) { return; }
    locked = true;
    var data = QUESTIONS[index];
    var buttons = byId("options").querySelectorAll(".option");
    for (var i = 0; i < buttons.length; i++) {
      if (i === data.answer) { buttons[i].classList.add("correct"); }
      buttons[i].disabled = true;
    }
    if (position === data.answer) {
      score += 1;
      say(data.explain || "答对啦！", "ok");
    } else {
      button.classList.add("wrong");
      say("再读一遍绘本，正确答案已经标出来啦～", "hint");
    }
    setProgress(index + 1, QUESTIONS.length);
    window.setTimeout(function () {
      index += 1;
      if (index >= QUESTIONS.length) { showScore(); }
      else { renderQuestion(); }
    }, 1100);
  }

  function showScore() {
    byId("question").textContent = "闯关完成！";
    var box = byId("options");
    box.textContent = "";
    var result = document.createElement("p");
    result.className = "score";
    result.textContent = "你答对了 " + score + " / " + QUESTIONS.length + " 题";
    box.appendChild(result);
    celebrate(score === QUESTIONS.length ? "全对！你读得真仔细！" : "完成啦，再读一遍绘本会记得更牢～");
  }

  renderQuestion();
"""


def _mcq(question: str, answer: str, distractors: Sequence[str]) -> dict[str, Any]:
    """Build a three-option question with an explicitly tracked correct answer."""
    options: list[str] = []
    for option in [answer, *distractors]:
        text = _clip(option, 40)
        if text and text not in options:
            options.append(text)
    fillers = ["小星星", "红苹果", "大风车", "花蝴蝶"]
    while len(options) < 3:
        options.append(fillers[len(options) % len(fillers)])
    options = options[:3]
    return {
        "question": question,
        "options": options,
        "answer": options.index(_clip(answer, 40)),
        "explain": f"就是「{_clip(answer, 20)}」呀！",
    }


def _quiz_questions(display: str, text: str, names: Sequence[str]) -> list[dict[str, Any]]:
    main = names[0]
    other_names: list[str] = []
    for name in list(names[1:]) + ["小乌龟", "小松鼠", "小刺猬"]:
        if name != main and name not in other_names:
            other_names.append(name)
    questions = [
        _mcq("这一页里，故事的主人公是谁呢？", main, other_names[:2]),
    ]
    clauses = [clause for clause in _clauses(text) if 3 <= len(clause) <= 22]
    sentence = clauses[0] if clauses else (_first_sentence(text) or f"{main}在树林里散步")
    questions.append(
        _mcq("下面哪一句是这一页里写到的？", sentence, ["去海边捡贝壳", "在雪地里堆雪人", "坐着火箭去旅行"])
    )
    questions.append(_mcq("这本绘本的名字是？", display, [f"{main}的生日会", "月亮掉进池塘里", "会飞的小房子"]))
    rotated: list[dict[str, Any]] = []
    for position, item in enumerate(questions):
        seed = _seed(display, text, str(position))
        order = _rotate(item["options"], seed)
        rotated.append(
            {
                "question": item["question"],
                "options": order,
                "answer": order.index(item["options"][item["answer"]]),
                "explain": item["explain"],
            }
        )
    return rotated


def render_quiz(
    *,
    title: str = "",
    text: str = "",
    character_names: Sequence[str] | None = None,
    interaction_hint: str = "",
    requirement: str = "",
) -> TemplateParts:
    """Three-option quiz template with immediate right/wrong feedback."""
    names = _names(character_names)
    display = _display_title(title, text, f"{names[0]}的问答")
    play_label = "三选一问答：读一读本页，选出正确答案"
    description = f"{play_label}。{_first_sentence(text)}"[:300]
    questions = _quiz_questions(display, text, names)
    playfield = (
        '    <div class="quiz-field">\n'
        '      <p class="question" id="question" aria-live="polite"></p>\n'
        '      <div class="options" id="options"></div>\n'
        '    </div>'
    )
    html = _wrap_html(
        title=display,
        lead=_lead(display, play_label, interaction_hint),
        playfield=playfield,
        instruction="每题只有 3 个选项，点一点选出答案吧",
        initial="读一读本页内容，选出你认为正确的答案～",
    )
    if requirement.strip():
        html += f'\n<p class="lead">老师的要求：{_esc(_clip(requirement, 60))}</p>'
    js = _QUIZ_JS.replace("__QUESTIONS__", _js(questions))
    return _compose(kind="quiz", title=display, description=description, html=html, css=_QUIZ_CSS, js=js)


# ---------------------------------------------------------------------------
# sort: order shapes from biggest to smallest
# ---------------------------------------------------------------------------

_SORT_CSS = """
.sort-field { display: flex; flex-direction: column; align-items: center; gap: clamp(16px, 2.6vmin, 30px); }
.sort-prompt { margin: 0; font-size: clamp(17px, 2.5vmin, 24px); font-weight: 700; color: #6b3c0d; text-align: center; }
.sort-row { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: clamp(12px, 2.4vmin, 28px); min-height: clamp(120px, 18vmin, 190px); }
.leaf-sort {
  position: relative;
  display: flex;
  align-items: center;
  justify-content: center;
  width: var(--leaf-size, 72px);
  height: var(--leaf-size, 72px);
  font-size: var(--leaf-size, 72px);
  line-height: 1;
  border-radius: 50%;
  background: rgba(255, 255, 255, .55);
  box-shadow: inset 0 0 0 3px rgba(255, 255, 255, .85), 0 8px 18px rgba(126, 86, 32, .16);
  transition: transform .16s ease, box-shadow .2s ease;
}
.leaf-sort:hover, .leaf-sort:focus-visible { transform: translateY(-5px) scale(1.04); }
.leaf-sort.locked { background: #dff4e4; box-shadow: inset 0 0 0 3px #3aa866, 0 8px 18px rgba(126, 86, 32, .16); }
.leaf-sort.nope { animation: shake .35s ease; }
.badge {
  position: absolute;
  top: -4px;
  right: -4px;
  width: 32px;
  height: 32px;
  border-radius: 50%;
  background: #3aa866;
  color: #fff;
  font-family: inherit;
  font-size: 17px;
  font-weight: 800;
  line-height: 32px;
  text-align: center;
  opacity: 0;
  transform: scale(.5);
  transition: opacity .18s ease, transform .18s ease;
}
.leaf-sort.locked .badge { opacity: 1; transform: scale(1); }
"""

_SORT_JS = """
  var leaves = document.querySelectorAll(".leaf-sort");
  var total = leaves.length;
  var locked = {};
  var count = 0;

  function expectedRank() {
    for (var rank = total; rank >= 1; rank--) {
      if (!locked[rank]) { return rank; }
    }
    return 0;
  }

  function pick(button, rank) {
    if (button.classList.contains("locked")) { return; }
    if (rank === expectedRank()) {
      locked[rank] = true;
      count += 1;
      button.classList.add("locked");
      button.querySelector(".badge").textContent = String(count);
      setProgress(count, total);
      if (count === total) { celebrate("从大到小排好啦，你真是排序小能手！"); }
      else { say("排对啦，再找一找下一片落叶～"); }
    } else {
      button.classList.remove("nope");
      void button.offsetWidth;
      button.classList.add("nope");
      say("这一片还不是最大的哦，先找大一点的吧～", "hint");
    }
  }

  for (var i = 0; i < leaves.length; i++) {
    (function (button, rank) {
      button.addEventListener("click", function () { pick(button, rank); });
    })(leaves[i], Number(leaves[i].getAttribute("data-rank")));
  }
  setProgress(0, total);
  say("从大到小，依次点击落叶吧！");
"""


def render_sort(
    *,
    title: str = "",
    text: str = "",
    character_names: Sequence[str] | None = None,
    interaction_hint: str = "",
    requirement: str = "",
) -> TemplateParts:
    """Size-ordering template: tap the shapes biggest-to-smallest."""
    names = _names(character_names)
    display = _display_title(title, text, f"{names[0]}来排序")
    play_label = "从大到小依次点击，把图形排好队"
    description = f"{play_label}。{_first_sentence(text)}"[:300]
    shape = _emoji_for(text, title, interaction_hint, default="🍂")
    sizes = (
        "clamp(72px, 11.5vmin, 122px)",
        "clamp(58px, 9.2vmin, 98px)",
        "clamp(46px, 7.2vmin, 78px)",
        "clamp(36px, 5.6vmin, 61px)",
    )
    seed = _seed(display, text)
    order = _rotate([1, 2, 3, 4], seed)
    items = []
    for position, rank in enumerate(order):
        items.append(
            f'      <button class="leaf-sort" type="button" data-rank="{rank}" '
            f'style="--leaf-size:{sizes[4 - rank]}; --card:{_card_color(position)}" aria-label="一片落叶">\n'
            f'        <span aria-hidden="true">{_esc(shape)}</span>\n'
            '        <span class="badge" aria-hidden="true"></span>\n'
            '      </button>'
        )
    playfield = (
        '    <div class="sort-field">\n'
        '      <p class="sort-prompt">从大到小，把落叶排好队！</p>\n'
        '      <div class="sort-row">\n' + "\n".join(items) + "\n      </div>\n"
        '    </div>'
    )
    html = _wrap_html(
        title=display,
        lead=_lead(display, play_label, interaction_hint),
        playfield=playfield,
        instruction="看一看大小，从最大的开始点，点对会贴上序号哦",
        initial="从大到小，依次点击落叶吧！",
    )
    if requirement.strip():
        html += f'\n<p class="lead">老师的要求：{_esc(_clip(requirement, 60))}</p>'
    return _compose(kind="sort", title=display, description=description, html=html, css=_SORT_CSS, js=_SORT_JS)


# ---------------------------------------------------------------------------
# reveal: flip cards to discover the page's characters / words
# ---------------------------------------------------------------------------

_REVEAL_CSS = """
.reveal-field { display: flex; flex-direction: column; align-items: center; gap: clamp(16px, 2.6vmin, 30px); }
.cards { display: flex; flex-wrap: wrap; justify-content: center; gap: clamp(14px, 2.4vmin, 26px); }
.flip-card {
  width: clamp(118px, 21vmin, 196px);
  aspect-ratio: 3 / 4;
  padding: 0;
  border-radius: 22px;
  perspective: 900px;
  background: none;
  box-shadow: 0 12px 24px rgba(126, 86, 32, .2);
}
.flip-inner { position: relative; display: block; width: 100%; height: 100%; transition: transform .5s ease; transform-style: preserve-3d; }
.flip-card.flipped .flip-inner { transform: rotateY(180deg); }
.flip-face {
  position: absolute;
  inset: 0;
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  gap: 8px;
  padding: clamp(8px, 1.6vmin, 16px);
  border-radius: 22px;
  backface-visibility: hidden;
  -webkit-backface-visibility: hidden;
}
.flip-back {
  background: linear-gradient(160deg, #f3b761, #e08b2c);
  color: #fff8ea;
  font-size: clamp(46px, 8vmin, 82px);
  font-weight: 800;
}
.flip-front { background: #fffdf7; box-shadow: inset 0 0 0 3px #f0d9b5; transform: rotateY(180deg); }
.flip-emoji { font-size: clamp(38px, 6.8vmin, 70px); line-height: 1; }
.flip-label { font-size: clamp(15px, 2.1vmin, 21px); font-weight: 700; text-align: center; color: #6b3c0d; }
"""

_REVEAL_JS = """
  var cards = document.querySelectorAll(".flip-card");
  var seen = {};
  var total = cards.length;

  function flip(button, index) {
    var flipped = button.classList.toggle("flipped");
    button.setAttribute("aria-pressed", flipped ? "true" : "false");
    if (!flipped) { return; }
    seen[index] = true;
    var done = Object.keys(seen).length;
    setProgress(done, total);
    if (done >= total) { celebrate("所有卡片都翻开啦，你发现了这一页的小秘密！"); }
    else { say("翻开了一张，继续找找看～"); }
  }

  for (var i = 0; i < cards.length; i++) {
    (function (button, index) {
      button.addEventListener("click", function () { flip(button, index); });
    })(cards[i], i);
  }
  setProgress(0, total);
  say("点一点卡片，把背面的图画翻出来吧～");
"""


def render_reveal(
    *,
    title: str = "",
    text: str = "",
    character_names: Sequence[str] | None = None,
    interaction_hint: str = "",
    requirement: str = "",
) -> TemplateParts:
    """Flip-card template: reveal four characters/words from the current page."""
    names = _names(character_names)
    display = _display_title(title, text, f"{names[0]}的小秘密")
    play_label = "翻一翻卡片，看看藏着什么"
    description = f"{play_label}。{_first_sentence(text)}"[:300]
    fronts: list[dict[str, str]] = []
    for name in names:
        fronts.append({"emoji": _emoji_for(name, text, default="🐣"), "label": _clip(name, 10)})
    for clause in _clauses(text):
        label = _clip(clause, 10)
        if label and all(item["label"] != label for item in fronts):
            fronts.append({"emoji": _emoji_for(clause, default="🍁"), "label": label})
    fillers = (
        ("🍁", "秋天的叶子"),
        ("☀️", "暖暖的阳光"),
        ("🍃", "轻轻的风"),
        ("⭐", "亮亮的星星"),
    )
    filler_index = 0
    while len(fronts) < 4:
        emoji, label = fillers[filler_index % len(fillers)]
        if all(item["label"] != label for item in fronts):
            fronts.append({"emoji": emoji, "label": label})
        filler_index += 1
    cards = []
    for index, item in enumerate(fronts[:4]):
        cards.append(
            '      <button class="flip-card" type="button" data-index="{index}" aria-pressed="false" '
            'aria-label="翻开第 {human} 张卡片">\n'
            '        <span class="flip-inner">\n'
            '          <span class="flip-face flip-back" aria-hidden="true">?</span>\n'
            '          <span class="flip-face flip-front">\n'
            '            <span class="flip-emoji" aria-hidden="true">{emoji}</span>\n'
            '            <span class="flip-label">{label}</span>\n'
            '          </span>\n'
            '        </span>\n'
            '      </button>'.format(
                index=index,
                human=index + 1,
                emoji=_esc(item["emoji"]),
                label=_esc(item["label"]),
            )
        )
    playfield = (
        '    <div class="reveal-field">\n'
        '      <div class="cards">\n' + "\n".join(cards) + "\n      </div>\n"
        '    </div>'
    )
    html = _wrap_html(
        title=display,
        lead=_lead(display, play_label, interaction_hint),
        playfield=playfield,
        instruction="点一点卡片翻面，四张都翻开就成功啦",
        initial="点一点卡片，把背面的图画翻出来吧～",
    )
    if requirement.strip():
        html += f'\n<p class="lead">老师的要求：{_esc(_clip(requirement, 60))}</p>'
    return _compose(kind="reveal", title=display, description=description, html=html, css=_REVEAL_CSS, js=_REVEAL_JS)


# ---------------------------------------------------------------------------
# paint: a small free-drawing canvas
# ---------------------------------------------------------------------------

_PAINT_CSS = """
.paint-field { display: flex; flex-direction: column; align-items: center; gap: clamp(12px, 2vmin, 20px); width: 100%; }
.paint-tools { display: flex; flex-wrap: wrap; align-items: center; justify-content: center; gap: clamp(8px, 1.6vmin, 16px); }
.swatch {
  width: clamp(38px, 6vmin, 56px);
  height: clamp(38px, 6vmin, 56px);
  border-radius: 50%;
  border: 3px solid #fff;
  box-shadow: 0 4px 10px rgba(0, 0, 0, .16);
  transition: transform .15s ease;
}
.swatch:hover, .swatch:focus-visible { transform: scale(1.1); }
.swatch.active { outline: 3px solid #7a4a12; outline-offset: 3px; }
.paint-canvas {
  width: 100%;
  height: clamp(260px, 46vh, 480px);
  border-radius: 20px;
  background: #fff;
  box-shadow: inset 0 0 0 2px #f0d9b5, 0 8px 20px rgba(126, 86, 32, .14);
  touch-action: none;
  cursor: crosshair;
}
.clear-btn {
  padding: clamp(8px, 1.4vmin, 14px) clamp(16px, 2.4vmin, 26px);
  border-radius: 999px;
  background: #fffdf7;
  box-shadow: inset 0 0 0 2px #f0d9b5, 0 4px 10px rgba(126, 86, 32, .12);
  font-size: clamp(14px, 2vmin, 19px);
  font-weight: 700;
  color: #7a4a12;
}
"""

_PAINT_JS = """
  var canvas = byId("paint-canvas");
  var ctx = canvas.getContext("2d");
  var current = "#e25822";
  var strokes = 0;
  var drawing = false;
  var lastX = 0;
  var lastY = 0;

  function fitCanvas() {
    var rect = canvas.getBoundingClientRect();
    var ratio = window.devicePixelRatio || 1;
    canvas.width = Math.max(1, Math.round(rect.width * ratio));
    canvas.height = Math.max(1, Math.round(rect.height * ratio));
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.lineWidth = 10;
    ctx.strokeStyle = current;
    ctx.fillStyle = current;
  }

  function pointOf(event) {
    var rect = canvas.getBoundingClientRect();
    return { x: event.clientX - rect.left, y: event.clientY - rect.top };
  }

  canvas.addEventListener("pointerdown", function (event) {
    drawing = true;
    if (canvas.setPointerCapture) { canvas.setPointerCapture(event.pointerId); }
    var point = pointOf(event);
    lastX = point.x;
    lastY = point.y;
    ctx.fillStyle = current;
    ctx.beginPath();
    ctx.arc(lastX, lastY, 5, 0, Math.PI * 2);
    ctx.fill();
    strokes += 1;
    event.preventDefault();
  });
  canvas.addEventListener("pointermove", function (event) {
    if (!drawing) { return; }
    var point = pointOf(event);
    ctx.strokeStyle = current;
    ctx.beginPath();
    ctx.moveTo(lastX, lastY);
    ctx.lineTo(point.x, point.y);
    ctx.stroke();
    lastX = point.x;
    lastY = point.y;
  });
  function stopDrawing() {
    if (!drawing) { return; }
    drawing = false;
    if (strokes > 3) { celebrate("画得真棒！可以换一种颜色继续～"); }
  }
  canvas.addEventListener("pointerup", stopDrawing);
  canvas.addEventListener("pointerleave", stopDrawing);
  canvas.addEventListener("pointercancel", stopDrawing);

  var swatches = document.querySelectorAll(".swatch");
  for (var i = 0; i < swatches.length; i++) {
    (function (button) {
      button.addEventListener("click", function () {
        var list = document.querySelectorAll(".swatch");
        for (var j = 0; j < list.length; j++) { list[j].classList.remove("active"); }
        button.classList.add("active");
        current = button.getAttribute("data-color") || current;
        ctx.strokeStyle = current;
        ctx.fillStyle = current;
      });
    })(swatches[i]);
  }

  byId("clear").addEventListener("click", function () {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    strokes = 0;
    say("画布擦干净啦，再画一幅吧！");
  });

  window.addEventListener("resize", fitCanvas);
  fitCanvas();
  say("用手指或鼠标在画布上涂色吧～");
"""


def render_paint(
    *,
    title: str = "",
    text: str = "",
    character_names: Sequence[str] | None = None,
    interaction_hint: str = "",
    requirement: str = "",
) -> TemplateParts:
    """Free-drawing canvas template (paint kind from the shared schema)."""
    names = _names(character_names)
    display = _display_title(title, text, f"{names[0]}的画板")
    play_label = "拿起画笔，给这一页涂上你喜欢的颜色"
    description = f"{play_label}。{_first_sentence(text)}"[:300]
    colors = ("#e25822", "#f2a93b", "#3f9d63", "#3d7fc4", "#8a5db8", "#d2508a")
    swatches = []
    for index, color in enumerate(colors):
        active = " active" if index == 0 else ""
        swatches.append(
            '        <button class="swatch{active}" type="button" data-color="{color}" '
            'style="background:{color}" aria-label="颜色 {human}" aria-pressed="{pressed}"></button>'.format(
                active=active,
                color=_esc(color),
                human=index + 1,
                pressed="true" if index == 0 else "false",
            )
        )
    playfield = (
        '    <div class="paint-field">\n'
        '      <div class="paint-tools">\n' + "\n".join(swatches) + "\n"
        '        <button class="clear-btn" id="clear" type="button">清空画布</button>\n'
        '      </div>\n'
        '      <canvas class="paint-canvas" id="paint-canvas" aria-label="涂色画布"></canvas>\n'
        '    </div>'
    )
    html = _wrap_html(
        title=display,
        lead=_lead(display, play_label, interaction_hint),
        playfield=playfield,
        instruction="选一种颜色，按住鼠标或手指就能画",
        initial="用手指或鼠标在画布上涂色吧～",
    )
    if requirement.strip():
        html += f'\n<p class="lead">老师的要求：{_esc(_clip(requirement, 60))}</p>'
    return _compose(kind="paint", title=display, description=description, html=html, css=_PAINT_CSS, js=_PAINT_JS)


# ---------------------------------------------------------------------------
# dispatcher
# ---------------------------------------------------------------------------

_RENDERERS = {
    "tap": render_tap,
    "drag": render_drag,
    "quiz": render_quiz,
    "sort": render_sort,
    "reveal": render_reveal,
    "paint": render_paint,
}


def render(
    kind: str,
    *,
    title: str = "",
    text: str = "",
    character_names: Sequence[str] | None = None,
    interaction_hint: str = "",
    requirement: str = "",
) -> TemplateParts:
    """Render ``kind`` from page parameters (unknown kinds fall back to ``tap``)."""
    renderer = _RENDERERS.get(str(kind or "").strip(), render_tap)
    return renderer(
        title=title,
        text=text,
        character_names=character_names,
        interaction_hint=interaction_hint,
        requirement=requirement,
    )


__all__ = [
    "REQUIRED_KINDS",
    "TEMPLATE_KINDS",
    "TemplateParts",
    "render",
    "render_drag",
    "render_paint",
    "render_quiz",
    "render_reveal",
    "render_sort",
    "render_tap",
]
