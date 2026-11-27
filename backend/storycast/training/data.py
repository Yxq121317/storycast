"""Long-tail character-recognition dataset builder for the QLoRA fine-tune.

Goal
----
The product's weakest NER-like task is *character recognition* from a picture-book
story text: small models miss a minor character, merge a family into one entity,
or resolve an alias/relation to the wrong person.  This module turns the data the
product already owns into a ``messages``-format JSONL training set:

1. **Real cases** — every book that has characters (preferring
   ``prompt_status='confirmed'`` cards) becomes one instruction/response pair:
   story text → JSON list of characters with role/aliases/relation.
2. **Long-tail cases** — four deterministic augmentations per book, each marked
   with ``meta.long_tail`` so a trainer/evaluator can stratify on them:

   * ``missing_character``  — one character is hidden behind a pronoun; the label
     only contains characters that are actually present (learn *not* to hallucinate).
   * ``merged_characters``  — two characters are referred to by one collective
     noun; the label is the merged entity with its members as aliases.
   * ``alias_confusion``    — a nickname replaces the canonical name; the label
     keeps the canonical name plus the alias.
   * ``relation_confusion`` — a relation word ("妈妈") appears instead of a name;
     the label carries the resolved name and its ``relation`` string.

The output is deliberately simple (one JSON object per line with ``id``,
``messages`` and ``meta``) so it can feed ``trl.SFTTrainer``, ``datasets`` or a
plain loop without a schema adapter.  ``docs/training.md`` documents the full
pipeline; ``prepare_dataset.py`` is the CLI wrapper.
"""

from __future__ import annotations

import hashlib
import json
import logging
from pathlib import Path
from typing import Any

from ..config import Settings, get_settings
from ..prompts.quality import character_recognition_messages
from ..schemas.metrics import TrainingDatasetReport
from ..storage.db import Storage, get_storage

logger = logging.getLogger("storycast.training.data")

DATASET_FILENAME = "dataset.jsonl"
REPORT_FILENAME = "dataset_report.json"

#: Long-tail augmentation kinds (also used as ``meta.long_tail`` values).
LONG_TAIL_KINDS: tuple[str, ...] = (
    "missing_character",
    "merged_characters",
    "alias_confusion",
    "relation_confusion",
)

#: Fallback sources used when the database has no books/characters yet (fresh demo
#: install / empty test database).  Marked as synthetic in the report notes.
_BUILTIN_BOOKS: list[dict[str, Any]] = [
    {
        "book_id": "bk_builtin_autumn",
        "title": "秋天的颜色",
        "story": (
            "小兔子跳进树林，抬头看见金黄的枫叶。兔妈妈提着篮子走过来，"
            "和小兔子一起把落叶按颜色分类，红叶子一堆、黄叶子一堆。"
        ),
        "characters": [
            {"name": "小兔子", "role": "主角", "aliases": [], "relations": []},
            {"name": "兔妈妈", "role": "配角", "aliases": [], "relations": [{"name": "小兔子", "relation": "妈妈"}]},
        ],
    },
    {
        "book_id": "bk_builtin_seed",
        "title": "小种子发芽",
        "story": (
            "一颗小种子躺在泥土里，小雨点落下来给它浇水。"
            "小种子喝到雨水，晒到暖暖的阳光，慢慢发出了嫩芽。"
        ),
        "characters": [
            {"name": "小种子", "role": "主角", "aliases": [], "relations": []},
            {"name": "小雨点", "role": "配角", "aliases": [], "relations": [{"name": "小种子", "relation": "好朋友"}]},
        ],
    },
    {
        "book_id": "bk_builtin_teeth",
        "title": "爱护牙齿",
        "story": (
            "小熊每天早晚都认真刷牙，用草莓味的牙膏漱口。"
            "牙医叔叔夸奖小熊，说它的牙齿又白又亮。"
        ),
        "characters": [
            {"name": "小熊", "role": "主角", "aliases": [], "relations": []},
            {"name": "牙医叔叔", "role": "配角", "aliases": ["牙医"], "relations": [{"name": "小熊", "relation": "医生"}]},
        ],
    },
]


# --------------------------------------------------------------------------- #
# helpers
# --------------------------------------------------------------------------- #


def _training_dir(settings: Settings) -> Path:
    """Directory holding the generated dataset + latest report."""
    return Path(settings.data_dir) / "training"


def _case_id(*parts: Any) -> str:
    """Stable, readable case id derived from content."""
    digest = hashlib.sha256("|".join(str(part) for part in parts).encode("utf-8")).hexdigest()[:12]
    return f"lora_{digest}"


def _messages(system: str, user: str, assistant: str) -> list[dict[str, str]]:
    """The three-message conversation stored in every JSONL case."""
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
        {"role": "assistant", "content": assistant},
    ]


def _label_json(characters: list[dict[str, Any]], long_tail: str | None = None) -> str:
    """Serialize the assistant label (JSON string, sorted keys for reproducibility)."""
    payload = {"characters": characters, "long_tail": long_tail}
    return json.dumps(payload, ensure_ascii=False, sort_keys=True)


def _char(char: dict[str, Any], *, aliases: list[str] | None = None, relation: str = "") -> dict[str, Any]:
    """Normalize one character into the label shape used by every case."""
    raw_relations = char.get("relations") or []
    relation_text = relation
    if not relation_text and isinstance(raw_relations, list):
        for item in raw_relations:
            if isinstance(item, dict) and item.get("relation"):
                relation_text = str(item["relation"])
                break
    return {
        "name": str(char.get("name") or ""),
        "role": str(char.get("role") or "配角"),
        "aliases": sorted({str(alias) for alias in (aliases or char.get("aliases") or []) if str(alias)}),
        "relation": relation_text,
    }


def _resolve_output_path(settings: Settings, output_path: str | Path | None) -> Path:
    """Resolve the JSONL target and refuse to write outside ``settings.data_dir``."""
    base = Path(settings.data_dir).resolve()
    if output_path:
        candidate = Path(output_path).expanduser()
        if not candidate.is_absolute():
            candidate = base / candidate
    else:
        candidate = _training_dir(settings) / DATASET_FILENAME
    resolved = candidate.resolve()
    try:
        resolved.relative_to(base)
    except ValueError as exc:
        raise ValueError(f"数据集输出路径必须位于 STORYCAST_DATA_DIR 内：{resolved}") from exc
    return resolved


def _source_from_rows(book: dict[str, Any], characters: list[dict[str, Any]], story_text: str) -> dict[str, Any]:
    return {
        "book_id": str(book.get("id", "")),
        "title": str(book.get("title", "")),
        "story": story_text.strip(),
        "characters": characters,
    }


def _collect_sources(storage: Storage, book_id: str) -> tuple[list[dict[str, Any]], list[str]]:
    """Read books + characters + page texts from the database."""
    notes: list[str] = []
    if book_id:
        books = [row for row in [storage.get("books", book_id)] if row]
        if not books:
            raise ValueError(f"book not found: {book_id}")
    else:
        books = storage.find("books", order_by="created_at ASC", limit=50)

    sources: list[dict[str, Any]] = []
    total_characters = 0
    used_confirmed = 0
    for book in books:
        characters = storage.find("characters", {"book_id": book["id"]}, order_by="created_at ASC")
        if not characters:
            continue
        confirmed = [row for row in characters if str(row.get("prompt_status") or "") == "confirmed"]
        chosen = confirmed or characters
        used_confirmed += 1 if confirmed else 0
        pages = storage.find("pages", {"book_id": book["id"]}, order_by="index_no ASC", limit=200)
        story_text = "".join(str(page.get("text") or "") for page in pages)
        if not story_text.strip():
            story_text = str(book.get("synopsis") or "") + str(book.get("moral") or "")
        if not story_text.strip():
            notes.append(f"书籍 {book['id']} 没有页面正文或简介，已跳过")
            continue
        total_characters += len(chosen)
        sources.append(_source_from_rows(book, chosen, story_text))

    if sources:
        notes.append(f"从数据库读取 {len(sources)} 本书、{total_characters} 个角色生成指令样本（优先 confirmed 角色卡：{used_confirmed} 本）")
    return sources, notes


def _base_case(source: dict[str, Any]) -> dict[str, Any]:
    """One real instruction/response case: full story → character JSON."""
    characters = [_char(char) for char in source["characters"]]
    system_message, user_message = character_recognition_messages(story_text=source["story"])
    assistant = _label_json(characters)
    labels = _labels_of(characters)
    return {
        "id": _case_id(source["book_id"], source["story"], "base"),
        "messages": _messages(system_message["content"], user_message["content"], assistant),
        "meta": {
            "source": "database",
            "book_id": source["book_id"],
            "book_title": source["title"],
            "long_tail": None,
            "labels": labels,
            "notes": "已确认角色卡 → 全书角色识别标准样本",
        },
    }


def _labels_of(characters: list[dict[str, Any]]) -> list[str]:
    labels = {str(char.get("role") or "配角") for char in characters}
    return sorted(labels)


def _pick_pair(source: dict[str, Any]) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return ``(primary, secondary)`` from a source (falls back to duplicates)."""
    characters = source["characters"]
    primary = characters[0]
    secondary = characters[1] if len(characters) > 1 else characters[0]
    return primary, secondary


def _long_tail_cases(source: dict[str, Any]) -> list[dict[str, Any]]:
    """Build the four deterministic long-tail augmentations for one book."""
    primary, secondary = _pick_pair(source)
    primary_name = str(primary.get("name") or "主角")
    secondary_name = str(secondary.get("name") or "配角")
    story = str(source.get("story") or "")
    cases: list[dict[str, Any]] = []

    # 1) missing character: the secondary character is hidden behind a pronoun.
    hidden_story = story.replace(secondary_name, "那个朋友") if secondary_name else story
    missing_characters = [_char(primary)]
    system_message, user_message = character_recognition_messages(
        story_text=hidden_story,
        extra_instruction="只标注文本中真实出场的角色；被“那个朋友”指代、未点名的角色不要臆测。",
    )
    cases.append(
        {
            "id": _case_id(source["book_id"], "missing", story),
            "messages": _messages(
                system_message["content"],
                user_message["content"],
                _label_json(missing_characters, "missing_character"),
            ),
            "meta": {
                "source": "long_tail",
                "book_id": source["book_id"],
                "long_tail": "missing_character",
                "labels": _labels_of(missing_characters),
                "notes": f"刻意隐藏角色 {secondary_name}，标签只保留可见角色",
            },
        }
    )

    # 2) merged characters: one collective noun replaces both names.
    merged_name = f"{primary_name}和{secondary_name}一家"
    merged_story = story.replace(primary_name, merged_name).replace(secondary_name, merged_name)
    merged_characters = [
        {
            "name": merged_name,
            "role": "群像",
            "aliases": [primary_name, secondary_name],
            "relation": "一家人",
        }
    ]
    system_message, user_message = character_recognition_messages(
        story_text=merged_story,
        extra_instruction="如果多个角色被合并成一个群体称谓，请输出合并后的群体实体，并把成员名放进 aliases。",
    )
    cases.append(
        {
            "id": _case_id(source["book_id"], "merged", story),
            "messages": _messages(
                system_message["content"],
                user_message["content"],
                _label_json(merged_characters, "merged_characters"),
            ),
            "meta": {
                "source": "long_tail",
                "book_id": source["book_id"],
                "long_tail": "merged_characters",
                "labels": ["群像"],
                "notes": f"角色合并长尾：{primary_name} + {secondary_name} → {merged_name}",
            },
        }
    )

    # 3) alias confusion: a nickname replaces the canonical name.
    alias = f"{primary_name}的昵称{primary_name[-2:] if len(primary_name) >= 2 else primary_name}"
    alias_story = story.replace(primary_name, "小宝")
    alias_characters = [_char(primary, aliases=["小宝"])]
    if secondary_name and secondary_name != primary_name:
        alias_characters.append(_char(secondary))
    system_message, user_message = character_recognition_messages(
        story_text=alias_story,
        extra_instruction="识别到昵称时，输出标准名（规范名），并把昵称放进 aliases；关系与身份不要改变。",
    )
    cases.append(
        {
            "id": _case_id(source["book_id"], "alias", story),
            "messages": _messages(
                system_message["content"],
                user_message["content"],
                _label_json(alias_characters, "alias_confusion"),
            ),
            "meta": {
                "source": "long_tail",
                "book_id": source["book_id"],
                "long_tail": "alias_confusion",
                "labels": _labels_of(alias_characters),
                "notes": f"别名混淆长尾：小宝 = {primary_name}（参考昵称 {alias}）",
            },
        }
    )

    # 4) relation confusion: a relation word appears where a name is expected.
    relation_story = f"{story} 大家都说，{secondary_name}就是{primary_name}的家人。"
    relation_characters = [_char(primary), _char(secondary, relation=f"{primary_name} 的家人")]
    system_message, user_message = character_recognition_messages(
        story_text=relation_story,
        extra_instruction="当文中用亲属/关系称谓指代角色时，输出角色规范名，并在 relation 字段标注关系。",
    )
    cases.append(
        {
            "id": _case_id(source["book_id"], "relation", story),
            "messages": _messages(
                system_message["content"],
                user_message["content"],
                _label_json(relation_characters, "relation_confusion"),
            ),
            "meta": {
                "source": "long_tail",
                "book_id": source["book_id"],
                "long_tail": "relation_confusion",
                "labels": _labels_of(relation_characters),
                "notes": f"关系混淆长尾：{secondary_name} ←→ {primary_name} 的家人",
            },
        }
    )
    return cases


def _build_cases(sources: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], int]:
    """Build base + long-tail cases; return ``(cases, long_tail_count)``."""
    cases: list[dict[str, Any]] = []
    long_tail = 0
    for source in sources:
        cases.append(_base_case(source))
        tail = _long_tail_cases(source)
        long_tail += len(tail)
        cases.extend(tail)
    return cases, long_tail


# --------------------------------------------------------------------------- #
# public API
# --------------------------------------------------------------------------- #


def build_dataset(
    settings: Settings | None = None,
    storage: Storage | None = None,
    *,
    book_id: str = "",
    output_path: str | Path | None = None,
) -> TrainingDatasetReport:
    """Build the JSONL dataset + report and return the :class:`TrainingDatasetReport`.

    Args:
        settings: runtime settings (``data_dir`` bounds the output).
        storage: repository to read books/characters from.
        book_id: restrict to one book (empty = every book in the database).
        output_path: JSONL target; defaults to ``{data_dir}/training/dataset.jsonl``.
            Must stay inside ``settings.data_dir`` (path-traversal guard).

    Raises:
        ValueError: unknown book, output path outside the data dir, or empty data.
    """
    settings = settings or get_settings()
    storage = storage or get_storage(settings)
    resolved = _resolve_output_path(settings, output_path)

    sources, notes = _collect_sources(storage, book_id)
    used_fallback = False
    if not sources and not book_id:
        sources = list(_BUILTIN_BOOKS)
        used_fallback = True
        notes.append(
            "数据库暂无可用的书/角色，已回退到内置合成样本（仅用于打通长尾数据构建流程；真实训练前请先生成绘本并确认角色卡）"
        )

    if not sources:
        cases: list[dict[str, Any]] = []
        long_tail = 0
        notes.append("没有可构建的样本：请先为这本书抽取并确认角色")
    else:
        cases, long_tail = _build_cases(sources)

    resolved.parent.mkdir(parents=True, exist_ok=True)
    with resolved.open("w", encoding="utf-8") as handle:
        for case in cases:
            handle.write(json.dumps(case, ensure_ascii=False) + "\n")

    labels: set[str] = set()
    for case in cases:
        labels.update(str(label) for label in case["meta"].get("labels") or [])
    notes.append(f"长尾样本 {long_tail} 条，覆盖 {len(LONG_TAIL_KINDS)} 类：{' / '.join(LONG_TAIL_KINDS)}")
    notes.append("训练格式：messages(system/user/assistant)，assistant 内容为 JSON 字符串，可直接用于 trl SFTTrainer")
    if used_fallback:
        notes.append("提示：回退样本仅用于验证流程，训练效果不代表真实业务分布")

    report = TrainingDatasetReport(
        path=str(resolved),
        cases=len(cases),
        long_tail_cases=long_tail,
        labels=sorted(labels),
        notes=notes,
    )
    report_path = _training_dir(settings) / REPORT_FILENAME
    try:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(
            json.dumps(report.model_dump(mode="json"), ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
    except OSError:  # pragma: no cover - disk full / permissions
        logger.warning("dataset report write failed", exc_info=True)

    logger.info("training dataset built: %s cases=%d long_tail=%d", resolved, len(cases), long_tail)
    return report


def load_latest_report(settings: Settings | None = None) -> TrainingDatasetReport | None:
    """Read the last report written by :func:`build_dataset` (``None`` if never run)."""
    settings = settings or get_settings()
    report_path = _training_dir(settings) / REPORT_FILENAME
    if not report_path.exists():
        return None
    try:
        payload = json.loads(report_path.read_text(encoding="utf-8"))
        return TrainingDatasetReport.model_validate(payload)
    except (OSError, ValueError):  # pragma: no cover - corrupted report
        logger.warning("latest dataset report unreadable", exc_info=True)
        return None


def load_cases(path: str | Path) -> list[dict[str, Any]]:
    """Load and validate a generated JSONL dataset (raises ``ValueError`` when invalid)."""
    cases: list[dict[str, Any]] = []
    for line_no, line in enumerate(Path(path).read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            case = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"invalid JSON on line {line_no} of {path}: {exc}") from exc
        messages = case.get("messages")
        if not isinstance(messages, list) or [m.get("role") for m in messages] != ["system", "user", "assistant"]:
            raise ValueError(f"case on line {line_no} must contain system/user/assistant messages")
        cases.append(case)
    return cases


__all__ = [
    "DATASET_FILENAME",
    "LONG_TAIL_KINDS",
    "REPORT_FILENAME",
    "build_dataset",
    "load_cases",
    "load_latest_report",
]
