"""Golden-set evaluation harness for story generation and role-play dialogue.

The evaluation runs **through the real provider contract** (``complete_json`` /
``complete`` on :class:`storycast.llm.base.BaseLLMProvider`) so the same code path
works for the offline Mock provider, a real OpenAI-compatible model and a
fine-tuned adaptor served by vLLM.  In offline mode it is a full end-to-end
smoke test of the harness: prompt assembly → provider call → JSON validation →
metric computation → ``evals`` table + ``settings.eval_dir/latest.json``.

Measured metrics
----------------
Story (per golden case, 6 themes in ``data/evals/golden_story.json``):

* ``json_compliance_rate``    — valid schema-valid JSON responses / calls
* ``story_completion_rate``   — cases where every expected page was generated
* ``keyword_coverage``        — golden theme keywords found in generated text
* ``page_count_compliance``   — cases generating exactly the expected page count
* ``character_consistency``   — pages whose character list ⊆ golden cast, weighted
  by how much of the golden cast actually appears across pages
* ``repetition_rate``         — duplicate page texts / generated pages

Dialogue (8 cases in ``data/evals/golden_dialogue.json``):

* ``dialogue_faithfulness_pass_rate`` — replies scoring ≥ ``threshold`` without
  forbidden terms
* ``dialogue_faithfulness_avg``       — information metric, mean rule score

The rule scorer used for dialogue is :func:`score_dialogue_reply`: it checks that
the reply contains the expected evidence/persona points (groundedness) and none
of the forbidden terms.  It is deterministic, offline and easy to audit — an LLM
judge can be added later without changing the report shape.

The result is persisted twice (table + JSON file) so ``GET /metrics/eval/latest``
works after a restart and the demo can show a stable, reproducible baseline.
"""

from __future__ import annotations

import asyncio
import json
import logging
import statistics
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from ..config import PACKAGE_DIR, Settings, get_settings
from ..llm.base import BaseLLMProvider
from ..llm.mock import mock_json, mock_text
from ..llm.registry import get_provider
from ..prompts.quality import (
    EVAL_DIALOGUE_TASK,
    EVAL_STORY_TASK,
    dialogue_reply_messages,
    story_page_messages,
)
from ..schemas.common import new_id, utc_now
from ..schemas.metrics import EvalMetric, EvalReport
from ..schemas.story import PageScript
from ..storage.db import Storage, get_storage

logger = logging.getLogger("storycast.quality.evaluator")

GOLDEN_DIR = PACKAGE_DIR / "data" / "evals"
GOLDEN_STORY_PATH = GOLDEN_DIR / "golden_story.json"
GOLDEN_DIALOGUE_PATH = GOLDEN_DIR / "golden_dialogue.json"

VALID_DATASETS = frozenset({"all", "story", "dialogue"})


# --------------------------------------------------------------------------- #
# golden contracts
# --------------------------------------------------------------------------- #


class GoldenStoryCase(BaseModel):
    """One expected picture-book structure."""

    id: str
    theme: str
    subject: str = "语言"
    grade: str = "中班"
    style: str = "温暖水彩"
    page_count: int = Field(default=8, ge=3, le=16)
    keywords: list[str] = Field(default_factory=list)
    characters: list[str] = Field(default_factory=list)
    notes: str = ""


class GoldenDialogueCharacter(BaseModel):
    """Character-card subset used as the persona anchor."""

    name: str
    species: str = ""
    personality: str = ""
    catchphrase: str = ""
    motivation: str = ""


class GoldenDialogueCase(BaseModel):
    """One expected grounded role-play reply."""

    id: str
    character: GoldenDialogueCharacter
    question: str
    background: str = ""
    evidence: list[str] = Field(default_factory=list)
    persona_points: list[str] = Field(default_factory=list)
    forbidden: list[str] = Field(default_factory=list)
    notes: str = ""


def _load_golden(path: Path, model: type[BaseModel]) -> list[Any]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    cases = raw.get("cases") if isinstance(raw, dict) else raw
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"golden dataset is empty or malformed: {path}")
    return [model.model_validate(case) for case in cases]


def load_golden_story(path: Path | str | None = None) -> list[GoldenStoryCase]:
    """Load and validate the story golden set."""
    return _load_golden(Path(path) if path else GOLDEN_STORY_PATH, GoldenStoryCase)


def load_golden_dialogue(path: Path | str | None = None) -> list[GoldenDialogueCase]:
    """Load and validate the dialogue golden set."""
    return _load_golden(Path(path) if path else GOLDEN_DIALOGUE_PATH, GoldenDialogueCase)


# --------------------------------------------------------------------------- #
# deterministic mock fixtures (used when LLM_MODE=mock)
# --------------------------------------------------------------------------- #

#: Independent keyword/character bank for the mock story writer.  It deliberately
#: does *not* read the golden file: the evaluation compares the generated pages
#: against the golden expectations, so keyword coverage stays a real measurement
#: (e.g. the fixture never learned the expected word 云朵 for 会变的水).
_STORY_BANK: dict[str, dict[str, list[str]]] = {
    "秋天的颜色": {
        "keywords": ["落叶", "枫叶", "金黄", "丰收"],
        "characters": ["小兔子", "兔妈妈"],
        "places": ["树林", "落叶堆", "果园"],
    },
    "小种子发芽": {
        "keywords": ["种子", "发芽", "阳光", "浇水"],
        "characters": ["小种子", "小雨点"],
        "places": ["泥土里", "花园", "窗台"],
    },
    "爱护牙齿": {
        "keywords": ["刷牙", "牙齿", "牙膏", "漱口"],
        "characters": ["小熊", "牙医"],
        "places": ["浴室", "镜子前", "洗手台"],
    },
    "分享的快乐": {
        "keywords": ["分享", "苹果", "朋友", "开心"],
        "characters": ["小猴子", "小松鼠"],
        "places": ["大树下", "草地上", "果园"],
    },
    "勇敢的夜晚": {
        "keywords": ["夜晚", "月亮", "星星", "勇敢"],
        "characters": ["小狐狸", "月亮"],
        "places": ["森林", "小山坡", "窗边"],
    },
    "会变的水": {
        "keywords": ["水", "冰", "融化", "水蒸气"],
        "characters": ["小水滴", "太阳"],
        "places": ["小溪", "天空", "杯子"],
    },
}

_GENERIC_BANK: dict[str, list[str]] = {
    "keywords": ["故事", "颜色", "朋友"],
    "characters": ["小朋友", "老师"],
    "places": ["幼儿园", "花园"],
}


@mock_json(EVAL_STORY_TASK)
def _mock_story_page(context: dict[str, Any]) -> dict[str, Any]:
    """Deterministic one-page picture-book fixture driven only by the prompt context."""
    theme = str(context.get("theme") or "秋天的颜色")
    bank = _STORY_BANK.get(theme, _GENERIC_BANK)
    page_count = max(1, int(context.get("page_count") or 6))
    index = max(1, min(int(context.get("page_index") or 1), page_count))

    keywords = list(bank["keywords"]) + [theme]
    characters = list(bank["characters"])
    places = list(bank["places"])
    primary = characters[0]
    secondary = characters[1] if len(characters) > 1 else primary

    first = keywords[(index - 1) % len(keywords)]
    second = keywords[index % len(keywords)]
    place = places[(index - 1) % len(places)]
    # Both cast members must appear at least once so cross-page consistency has
    # something to verify; the other pages focus on the protagonist.
    names = [primary, secondary] if index % 3 == 0 else [primary]
    text = (
        f"第{index}页，{primary}来到{place}。"
        f"{primary}看见了{first}，又发现了{second}，忍不住说：“哇，{theme}真有趣！”"
    )
    return {
        "title": f"{theme}·{first}",
        "text": text,
        "illustration_prompt": f"温暖水彩绘本插画：{primary}在{place}里观察{first}，画面明亮、构图简洁",
        "character_names": names,
        "interaction_hint": f"点击{first}，它会轻轻动一下",
        "dialogue_lines": [f"{primary}：{first}真好看！", f"{secondary}：我们一起去看{second}吧。"],
    }


@mock_text(EVAL_DIALOGUE_TASK)
def _mock_dialogue_reply(context: dict[str, Any]) -> str:
    """Deterministic role-play reply grounded in the supplied background/persona."""
    character = context.get("character") or {}
    name = str(character.get("name") or "角色")
    personality = str(character.get("personality") or "友好")
    catchphrase = str(character.get("catchphrase") or "你好呀！")
    background = str(context.get("background") or "")
    question = str(context.get("question") or "")
    return f"{catchphrase}{background}我{personality}，所以听到「{question}」就想马上和你分享这些。"


# --------------------------------------------------------------------------- #
# rule scoring
# --------------------------------------------------------------------------- #


def _round(value: float) -> float:
    """Round a metric to 4 decimals (stable JSON contract)."""
    return round(float(value), 4)


def score_dialogue_reply(
    reply: str,
    case: GoldenDialogueCase,
    *,
    threshold: float = 0.75,
) -> dict[str, Any]:
    """Score one reply against a golden dialogue case (deterministic, offline).

    The score is the fraction of expected evidence + persona points present in
    the reply; forbidden (off-character) terms cap the score at 0.5 and force
    the case to fail.  Returns a JSON-safe dict used both for the aggregate
    metric and for the per-case report row.
    """
    text = (reply or "").strip()
    missing_evidence = [item for item in case.evidence if item and item not in text]
    missing_persona = [item for item in case.persona_points if item and item not in text]
    forbidden_hits = [item for item in case.forbidden if item and item in text]

    total = len(case.evidence) + len(case.persona_points)
    matched = total - len(missing_evidence) - len(missing_persona)
    score = _round(matched / total) if total else 0.0
    if forbidden_hits:
        score = _round(min(score, 0.5))
    passed = score >= threshold and not forbidden_hits
    if passed:
        verdict = "faithful"
    elif forbidden_hits:
        verdict = "off_character"
    else:
        verdict = "minor_drift"
    return {
        "score": score,
        "passed": passed,
        "verdict": verdict,
        "missing_evidence": missing_evidence,
        "missing_persona": missing_persona,
        "forbidden_hits": forbidden_hits,
        "reply_chars": len(text),
    }


# --------------------------------------------------------------------------- #
# evaluation
# --------------------------------------------------------------------------- #


def _provider_label(provider: BaseLLMProvider) -> str:
    """Best-effort provider label for reports (model name when available)."""
    try:
        describe = provider.describe()
    except Exception:  # pragma: no cover - provider must not break reporting
        describe = {}
    return str(describe.get("model") or describe.get("name") or getattr(provider, "name", ""))


def _metric(name: str, value: float, detail: str = "") -> EvalMetric:
    return EvalMetric(name=name, value=_round(value), detail=detail)


async def _evaluate_story(
    provider: BaseLLMProvider,
    cases: list[GoldenStoryCase],
) -> tuple[list[EvalMetric], list[dict[str, Any]], dict[str, Any]]:
    """Generate every golden book page-by-page and aggregate the story metrics."""
    calls = 0
    valid_calls = 0
    completed = 0
    keyword_matched = 0
    keyword_total = 0
    page_compliant = 0
    consistency_scores: list[float] = []
    duplicate_pages = 0
    pages_total = 0
    rows: list[dict[str, Any]] = []

    for case in cases:
        pages: list[dict[str, Any]] = []
        json_ok = True
        error = ""
        for index in range(1, case.page_count + 1):
            calls += 1
            messages = story_page_messages(
                theme=case.theme,
                page_index=index,
                page_count=case.page_count,
                grade=case.grade,
                style=case.style,
            )
            try:
                data, _response = await provider.complete_json(
                    messages,
                    task=EVAL_STORY_TASK,
                    schema=PageScript,
                    context={
                        "case_id": case.id,
                        "theme": case.theme,
                        "grade": case.grade,
                        "page_index": index,
                        "page_count": case.page_count,
                    },
                )
            except Exception as exc:
                json_ok = False
                error = f"{type(exc).__name__}: {exc}"[:200]
                break
            valid_calls += 1
            pages.append(data)

        if json_ok and len(pages) == case.page_count:
            completed += 1

        generated_text = "".join(str(page.get("text") or "") for page in pages)
        matched_keywords = [keyword for keyword in case.keywords if keyword in generated_text]
        missing_keywords = [keyword for keyword in case.keywords if keyword not in generated_text]
        keyword_matched += len(matched_keywords)
        keyword_total += len(case.keywords)
        page_ok = len(pages) == case.page_count
        page_compliant += 1 if page_ok else 0

        expected_cast = set(case.characters)
        seen_cast: set[str] = set()
        inconsistent_pages = 0
        for page in pages:
            names = {str(name) for name in page.get("character_names") or []}
            if not names.issubset(expected_cast):
                inconsistent_pages += 1
            seen_cast |= names
        if pages and expected_cast:
            page_fraction = 1.0 - inconsistent_pages / len(pages)
            cast_fraction = len(seen_cast & expected_cast) / len(expected_cast)
            consistency = _round(page_fraction * cast_fraction)
        elif not expected_cast:
            consistency = 1.0
        else:
            consistency = 0.0
        consistency_scores.append(consistency)

        texts = [str(page.get("text") or "").strip() for page in pages]
        duplicates = len(texts) - len(set(texts)) if texts else 0
        duplicate_pages += duplicates
        pages_total += len(texts)

        rows.append(
            {
                "kind": "story",
                "case_id": case.id,
                "theme": case.theme,
                "expected_page_count": case.page_count,
                "actual_page_count": len(pages),
                "json_ok": json_ok,
                "error": error,
                "keywords_matched": matched_keywords,
                "keywords_missing": missing_keywords,
                "character_consistency": consistency,
                "missing_characters": sorted(expected_cast - seen_cast),
                "duplicate_pages": duplicates,
            }
        )

    metrics = [
        _metric(
            "json_compliance_rate",
            valid_calls / calls if calls else 0.0,
            f"{valid_calls}/{calls} 次生成返回了合法 JSON（故事页）",
        ),
        _metric(
            "story_completion_rate",
            completed / len(cases) if cases else 0.0,
            f"{completed}/{len(cases)} 个主题全部页面生成成功",
        ),
        _metric(
            "keyword_coverage",
            keyword_matched / keyword_total if keyword_total else 0.0,
            f"{keyword_matched}/{keyword_total} 个主题期望关键词出现在正文中",
        ),
        _metric(
            "page_count_compliance",
            page_compliant / len(cases) if cases else 0.0,
            f"{page_compliant}/{len(cases)} 个案例页数精确达标",
        ),
        _metric(
            "character_consistency",
            statistics.fmean(consistency_scores) if consistency_scores else 0.0,
            "跨页角色集合 ⊆ 金标角色，并按金标角色出场覆盖率加权",
        ),
        _metric(
            "repetition_rate",
            duplicate_pages / pages_total if pages_total else 0.0,
            f"{duplicate_pages}/{pages_total} 页正文与其他页完全重复（越低越好）",
        ),
    ]
    aggregate = {
        "calls": calls,
        "valid_calls": valid_calls,
        "metric_values": {metric.name: metric.value for metric in metrics},
    }
    return metrics, rows, aggregate


async def _evaluate_dialogue(
    provider: BaseLLMProvider,
    cases: list[GoldenDialogueCase],
    *,
    threshold: float,
) -> tuple[list[EvalMetric], list[dict[str, Any]]]:
    """Generate one reply per golden question and score its faithfulness."""
    scores: list[float] = []
    passed = 0
    rows: list[dict[str, Any]] = []
    for case in cases:
        messages = dialogue_reply_messages(
            character=case.character.model_dump(),
            question=case.question,
            background=case.background,
        )
        reply = ""
        error = ""
        try:
            response = await provider.complete(
                messages,
                task=EVAL_DIALOGUE_TASK,
                context={
                    "case_id": case.id,
                    "character": case.character.model_dump(),
                    "question": case.question,
                    "background": case.background,
                },
            )
            reply = response.text
        except Exception as exc:
            error = f"{type(exc).__name__}: {exc}"[:200]

        scored = score_dialogue_reply(reply, case, threshold=threshold)
        scores.append(scored["score"])
        passed += 1 if scored["passed"] else 0
        rows.append(
            {
                "kind": "dialogue",
                "case_id": case.id,
                "character": case.character.name,
                "question": case.question,
                "score": scored["score"],
                "passed": scored["passed"],
                "verdict": scored["verdict"],
                "missing_evidence": scored["missing_evidence"],
                "missing_persona": scored["missing_persona"],
                "forbidden_hits": scored["forbidden_hits"],
                "error": error,
            }
        )

    metrics = [
        _metric(
            "dialogue_faithfulness_pass_rate",
            passed / len(cases) if cases else 0.0,
            f"{passed}/{len(cases)} 条回复达到阈值 {threshold:.2f} 且无禁忌词",
        ),
        _metric(
            "dialogue_faithfulness_avg",
            statistics.fmean(scores) if scores else 0.0,
            "规则忠实度的平均值（依据点 + 人设点命中率，禁忌词封顶 0.5）",
        ),
    ]
    return metrics, rows


# --------------------------------------------------------------------------- #
# persistence
# --------------------------------------------------------------------------- #


def _persist_report(settings: Settings, storage: Storage, report: EvalReport) -> None:
    """Write the report to the ``evals`` table and ``eval_dir/latest.json``."""
    try:
        storage.insert(
            "evals",
            {
                "run_id": report.run_id,
                "dataset": report.dataset,
                "provider": report.provider,
                "metrics_json": [metric.model_dump() for metric in report.metrics],
                "cases_json": report.cases,
            },
        )
    except Exception:  # pragma: no cover - a broken DB must not lose the report
        logger.warning("evals row insert failed", exc_info=True)
    try:
        settings.eval_dir.mkdir(parents=True, exist_ok=True)
        payload = report.model_dump(mode="json")
        (settings.eval_dir / "latest.json").write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
    except OSError:  # pragma: no cover - disk full / permissions
        logger.warning("eval latest.json write failed", exc_info=True)


def load_latest_report(storage: Storage) -> EvalReport | None:
    """Return the most recent persisted :class:`EvalReport` (``None`` if empty)."""
    row = storage.find_one("evals", {}, order_by="created_at DESC")
    if row is None:
        return None
    metrics: list[EvalMetric] = []
    for item in row.get("metrics_json") or []:
        try:
            metrics.append(EvalMetric.model_validate(item))
        except Exception:  # pragma: no cover - tolerate old rows
            continue
    return EvalReport(
        run_id=row.get("run_id", ""),
        dataset=row.get("dataset", ""),
        provider=row.get("provider", ""),
        metrics=metrics,
        cases=row.get("cases_json") or [],
        created_at=row.get("created_at", ""),
    )


# --------------------------------------------------------------------------- #
# entry points
# --------------------------------------------------------------------------- #


async def run_evaluation_async(
    *,
    settings: Settings | None = None,
    storage: Storage | None = None,
    provider: BaseLLMProvider | None = None,
    dataset: str = "all",
    threshold: float | None = None,
) -> EvalReport:
    """Awaitable evaluation run (use from async code / tests)."""
    settings = settings or get_settings()
    storage = storage or get_storage(settings)
    provider = provider or get_provider(settings)
    dataset = (dataset or "all").strip().lower()
    if dataset not in VALID_DATASETS:
        raise ValueError(f"unknown eval dataset {dataset!r}; expected one of {sorted(VALID_DATASETS)}")
    threshold = settings.dialogue_faithfulness_threshold if threshold is None else float(threshold)

    metrics: list[EvalMetric] = []
    cases: list[dict[str, Any]] = []
    aggregates: dict[str, Any] = {}

    if dataset in {"all", "story"}:
        story_metrics, story_rows, story_aggregate = await _evaluate_story(provider, load_golden_story())
        metrics.extend(story_metrics)
        cases.extend(story_rows)
        aggregates.update(story_aggregate)

    if dataset in {"all", "dialogue"}:
        dialogue_metrics, dialogue_rows = await _evaluate_dialogue(
            provider, load_golden_dialogue(), threshold=threshold
        )
        metrics.extend(dialogue_metrics)
        cases.extend(dialogue_rows)

    report = EvalReport(
        run_id=new_id("ev"),
        dataset=dataset,
        provider=_provider_label(provider),
        metrics=metrics,
        cases=cases,
        created_at=utc_now(),
    )
    _persist_report(settings, storage, report)

    # One eval span so the run shows up in the local trace dashboard (and in
    # Langfuse when configured) next to the generation/dialogue spans.
    try:
        from .tracer import get_tracer

        with get_tracer(settings).span(
            "quality.eval",
            kind="eval",
            provider=report.provider,
            payload={"dataset": dataset, "cases": len(cases)},
        ) as span:
            for metric in metrics:
                span.set(metric.name, metric.value)
            span.set("run_id", report.run_id)
    except Exception:  # pragma: no cover - tracing must never break the eval
        logger.warning("eval trace failed", exc_info=True)

    return report


def run_evaluation(
    *,
    settings: Settings | None = None,
    storage: Storage | None = None,
    provider: BaseLLMProvider | None = None,
    dataset: str = "all",
    threshold: float | None = None,
) -> EvalReport:
    """Synchronous evaluation entry point (the route runs this via ``asyncio.to_thread``).

    Passing ``provider`` explicitly is how the API forces ``provider="mock"`` for a
    deterministic offline run while keeping the same evaluator code.
    """
    return asyncio.run(
        run_evaluation_async(
            settings=settings,
            storage=storage,
            provider=provider,
            dataset=dataset,
            threshold=threshold,
        )
    )


__all__ = [
    "GOLDEN_DIALOGUE_PATH",
    "GOLDEN_STORY_PATH",
    "GoldenDialogueCase",
    "GoldenDialogueCharacter",
    "GoldenStoryCase",
    "VALID_DATASETS",
    "load_golden_dialogue",
    "load_golden_story",
    "load_latest_report",
    "run_evaluation",
    "run_evaluation_async",
    "score_dialogue_reply",
]
