# StoryCast 评测与质量看板

> 本文覆盖：本地追踪 / Langfuse 对照、看板指标口径、golden 评测集、Langfuse 面板映射、
> 阈值与复现命令。**本文出现的所有 mock 数字都是本机实测值**（命令见 §8），
> 真实模型与 LoRA 效果必须在对应环境实测后替换，未实测的数字一律标注「预期」。

## 1. 数据流

```
业务链路                                 质量层
────────                                 ──────
story / characters / dialogue /          tracer.span(name, kind=...)  ──►  traces 表
interactive 各链路埋点                    │                          └─►  data/traces/traces.jsonl
                                          │                          └─►  metric_events（计数/延迟/faithfulness）
                                          └─ LANGFUSE_ENABLED=true 时异步转发 Langfuse ingestion

db: generation_runs / pages / page_versions / edits / dialogue_messages /
    assets / interactive_pages
        │
        ▼
quality/metrics.py  ──►  GET /api/metrics/overview
quality/evaluator.py ──►  GET /api/metrics/eval/latest + evals 表 + data/evals/latest.json
```

- 本地追踪**永远开启**，Langfuse 是可选镜像：没配 `LANGFUSE_*` 时完全不联网（`LANGFUSE_ENABLED` 默认 `false`）。
- 每个 span 都写 `traces` 表、JSONL 镜像和 `metric_events`（`<kind>.span`、`<kind>.error`、`<kind>.degraded`、`<kind>.latency_ms` 等）。
- 看板不自己记账：所有数字都从上面这些表聚合，口径见 §2–§4 与 `quality/metrics.py` 的 `METRIC_SOURCES`。

## 2. 故事指标（`MetricsOverview.story`）

| 字段 | 公式 | 数据源 |
|---|---|---|
| `runs` | 故事生成运行数 | `generation_runs` where `kind IN ('story','')` |
| `completed` | 状态为成功/完成的运行数 | `status ∈ {succeeded, completed, done, ready}` |
| `completion_rate` | `completed / runs`（分母 0 → 0） | 同上 |
| `avg_latency_ms` | 平均生成耗时 | 优先 `metric_events[name=story.latency_ms]`；无埋点时用 `finished_at - started_at` |
| `pages_generated` | 页数 | `COUNT(pages)` |
| `page_review_rate` | 已预审页 / 总页 | `pages.status='approved' / COUNT(pages)` |
| `edit_rate` | 教师手动改过的页 / 总页 | `DISTINCT(edits.target_id ∪ page_versions.page_id where source='manual') / COUNT(pages)` |
| `rewrite_count` | 改写次数 | `COUNT(page_versions where source='rewrite')` |
| `continue_count` | 续写次数 | `COUNT(page_versions where source='continue')` |

## 3. 对话指标（`MetricsOverview.dialogue`）

| 字段 | 公式 | 数据源 |
|---|---|---|
| `sessions` | 会话数 | `COUNT(dialogue_sessions)` |
| `messages` | 消息数（含用户消息） | `COUNT(dialogue_messages)` |
| `completion_rate` | 至少有一条角色回复的会话 / 会话数 | `DISTINCT session_id where role='character'` |
| `faithfulness_avg` | 角色消息忠实度均值 | 优先 `dialogue_messages.faithfulness_json.score`；无消息时退化为 `metric_events[dialogue.faithfulness]` |
| `off_character_rate` | 人设偏离消息 / 角色消息 | `verdict='off_character'`，或 `checks` 中「人设一致」判定失败 |
| `avg_latency_ms` | 角色消息平均延迟 | `dialogue_messages.latency_ms`；无消息时退化到 `metric_events[dialogue.latency_ms]` |

> 对话链路（dialogue 队友）在 span 里 `span.set("faithfulness", score)`，tracer 会自动写
> `metric_events[name=dialogue.faithfulness]`；看板与 Langfuse 面板因此都能独立聚合。

## 4. 素材 / 互动页指标

| 字段 | 公式 | 说明 |
|---|---|---|
| `assets.characters` | `COUNT(characters)` | 角色卡总数 |
| `assets.image_generated` | `max(COUNT(assets where kind='character_image'), Σ metric_events[image.generated])` | 生成成功数；两类来源取较大值避免漏计/重复 |
| `assets.image_success_rate` | `image_generated / (image_generated + 失败数)` | 失败数取「traces 中 name 含 image 的 character error」与 `metric_events[image.error/failed]` 的较大值 |
| `assets.cutout_count` | `max(COUNT(assets where kind='cutout'), Σ metric_events[cutout.ok])` | 抠图成功数 |
| `assets.cutout_success_rate` | `cutout_count / (cutout_count + 失败数)` | 失败数口径同上（name 含 cutout） |
| `assets.avg_generation_ms` | 平均生图耗时 | 优先 `metric_events[image.latency_ms]`；否则 traces 中 image span 的平均 `latency_ms` |
| `interactive.generated` | `max(COUNT(interactive_pages), Σ metric_events[interactive.generated])` | 互动页生成数 |
| `interactive.approved` | `COUNT(status='approved')` | 审核通过数 |
| `interactive.inserted` | `COUNT(page_id != '')` | 已插入绘本页数 |
| `interactive.generation_success_rate` | `generated / (generated + traces[interactive].error)` | 生成成功率 |

**空库与降级**：空库时所有计数为 `0`、所有比率为 `0.0`（分母为 0 的比率定义为 0，不会出现 `NaN`）；
`overview.degraded` 由「最近 50 条 traces 中是否出现 `degraded=true`」决定，并与当前 provider 的降级状态 OR。

## 5. Golden 评测集

| 数据集 | 文件 | 规模 | 内容 |
|---|---|---|---|
| 故事 | `backend/storycast/data/evals/golden_story.json` | 6 个主题 | 主题/领域/年龄/画风/期望页数/期望关键词/金标角色 |
| 对话 | `backend/storycast/data/evals/golden_dialogue.json` | 8 组 | 角色卡（人设锚点）+ 问题 + 已给依据（模拟 RAG 上下文）+ 期望依据/人设要点 + 禁忌词 |

故事 6 个主题：秋天的颜色、小种子发芽、爱护牙齿、分享的快乐、勇敢的夜晚、会变的水。
对话 8 组覆盖兔子/兔妈妈/小熊/小猴子/小狐狸/小种子/小水滴/小松鼠。

### 5.1 评测指标

`backend/storycast/quality/evaluator.py` 通过真实 provider 接口
（`complete_json` / `complete`）逐页生成，再离线计算：

| 指标 | 定义 | 目标方向 |
|---|---|---|
| `json_compliance_rate` | 返回合法 schema JSON 的调用 / 总调用 | 越高越好 |
| `story_completion_rate` | 所有期望页都生成成功的主题 / 主题数 | 越高越好 |
| `keyword_coverage` | 命中主题期望关键词数 / 期望关键词总数 | 越高越好 |
| `page_count_compliance` | 生成页数精确等于期望页数的主题 / 主题数 | 越高越好 |
| `character_consistency` | 每页角色集合 ⊆ 金标角色 的页占比 × 金标角色出场覆盖率，再按主题平均 | 越高越好 |
| `repetition_rate` | 重复页正文数 / 生成页数 | 越低越好 |
| `dialogue_faithfulness_pass_rate` | 规则忠实度 ≥ 阈值且无禁忌词的回复 / 对话组数 | 越高越好 |
| `dialogue_faithfulness_avg` | 规则忠实度均值（信息指标） | 越高越好 |

对话规则忠实度（`score_dialogue_reply`）：回复命中「期望依据 + 人设要点」的比例；出现禁忌词时分数封顶 0.5 且直接判失败。
阈值取 `DIALOGUE_FAITHFULNESS_THRESHOLD`（默认 0.75）。该评分器确定性、可审计；后续可加 LLM judge 而不改报告结构。

### 5.2 mock 基线（本机实测）

命令见 §8；2026-11-25 在本机（Windows / Python 3.13 / `provider=storycast-mock-v1` / 空库）实测：

| 指标 | 实测值 | 说明 |
|---|---|---|
| `json_compliance_rate` | **1.0**（42/42） | 6 主题 × 页数 = 42 次故事页生成全部通过 schema 校验 |
| `story_completion_rate` | **1.0**（6/6） | 全部主题逐页生成成功 |
| `keyword_coverage` | **0.9583**（23/24） | 仅「会变的水」缺期望词「云朵」（mock 素材库未覆盖，用来证明该指标不是恒为 1） |
| `page_count_compliance` | **1.0**（6/6） | 页数与金标一致 |
| `character_consistency` | **1.0** | 每页角色 ⊆ 金标角色，且金标角色全部出场 |
| `repetition_rate` | **0.0**（0/42） | 没有重复页 |
| `dialogue_faithfulness_pass_rate` | **1.0**（8/8） | mock 回复基于给定依据与人设生成 |
| `dialogue_faithfulness_avg` | **1.0** | 规则命中率均值 |

> ⚠️ **这是 harness 自检基线，不代表真实模型质量**：mock provider 的回复内容由确定性 fixture
> 生成，只验证「prompt 装配 → provider 调用 → JSON 校验 → 指标计算 → 报告落库/落盘」整条链路。
> 真实模型、Langfuse 在线 judge、LoRA 前后的对比数字必须用同一脚本在对应环境实测后再写入，
> 不得把预期值当作实测值。

## 6. Langfuse 面板对照

`quality/langfuse.py` 负责 status 与「本地 trace → Langfuse trace/generation」映射；
`quality/tracer.py` 在 `LANGFUSE_ENABLED=true` 且配置了 key 时异步转发 ingestion。
本地与云端语义一致，看板在无 Langfuse 环境也可用。

| Langfuse 面板 | 本地来源 | 映射字段 |
|---|---|---|
| Trace 列表 / 耗时 | `traces`（`trace_id/name/kind/status/latency_ms/provider/degraded`） | `trace-create` body：`id/name/timestamp/input/output/metadata/tags` |
| Generation 模型与延迟 | 同上 | `generation-create` body：`model`（provider）、`startTime/endTime`、`level`（error→ERROR）、`metadata.latency_ms` |
| Completion Rate | `generation_runs` / `traces[kind=story].status` | story 运行状态 / trace 状态 |
| Faithfulness（对话） | `dialogue_messages.faithfulness_json.score` 或 `metric_events[dialogue.faithfulness]` | generation 的 `output.payload.faithfulness`（tracer 透传 span payload） |
| Edit Rate（教师修改） | `edits` + `page_versions[source=manual]` vs `pages` | 看板 `story.edit_rate` |
| 降级率 | `traces.degraded`、`metric_events[<kind>.degraded]` | trace `metadata.degraded` / tags |

启用方式（可选，演示默认关闭）：

```bash
# .env（不要提交真实 key）
LANGFUSE_ENABLED=true
LANGFUSE_PUBLIC_KEY=pk-lf-...
LANGFUSE_SECRET_KEY=sk-lf-...
LANGFUSE_HOST=https://cloud.langfuse.com
```

自检（不联网）：`langfuse_status(settings)`；联网探测需显式 `probe=True`，失败只告警、不影响业务。
配置缺失时 `langfuse_status` 返回 `mode="local"` 并给出原因，前端/健康检查可展示。

## 7. 阈值与验收（工程目标）

下表是**工程验收目标**，不是本机实测值；mock 基线见 §5.2，真实模型请在目标环境实测后填写。

| 指标 | 目标 |
|---|---|
| 故事 JSON 合规率 | ≥ 0.99 |
| 故事完成率 | ≥ 0.90 |
| 主题关键词覆盖率 | ≥ 0.85 |
| 页数达标率 | 1.0（提示词强约束页数） |
| 跨页角色一致性 | ≥ 0.95 |
| 重复率 | ≤ 0.02 |
| 对话 Faithfulness 达标率（阈值 0.75） | ≥ 0.90 |
| off_character 率 | ≤ 0.05 |
| 生图成功率（auto 真实模式） | ≥ 0.90；失败自动降级 SVG 不阻断流程 |
| 抠图成功率 | ≥ 0.95（透明底原图直接复用） |

## 8. 复现命令

```bash
cd backend

# 1) 质量/训练测试（离线，全绿）
python -m pytest tests/test_quality_metrics.py tests/test_quality_eval.py tests/test_quality_langfuse.py \
    tests/test_training_dataset.py tests/test_training_evaluate.py -q
# 或全量：python -m pytest -q
# 注意：PowerShell 不展开通配符，直接写 tests/test_quality_*.py 会报 file not found；
#       bash/zsh 下可以写成 tests/test_quality_*.py tests/test_training_*.py。

# 2) 直接跑一次 mock 基线评测（不需要启动服务）
python -c "from storycast.quality.evaluator import run_evaluation; r = run_evaluation(dataset='all'); print([(m.name, m.value) for m in r.metrics])"

# 3) 通过 API（需已启动后端；以下为 curl 示例）
curl -X POST http://127.0.0.1:8000/api/metrics/eval/run -H "Content-Type: application/json" \
     -d '{"dataset":"all","provider":"mock"}'
curl http://127.0.0.1:8000/api/metrics/eval/latest
curl "http://127.0.0.1:8000/api/metrics/traces?kind=story&limit=20"
curl http://127.0.0.1:8000/api/metrics/overview

# 4) 报告落盘位置
#    <STORYCAST_DATA_DIR>/evals/latest.json
#    SQLite evals 表（id / run_id / dataset / provider / metrics_json / cases_json）
```

> 评测写 `evals` 表与 `latest.json` 两份，`GET /api/metrics/eval/latest` 读表，重启后仍可展示；
> 首次运行前该接口返回 404。

## 9. 已知限制

- mock 基线只验证链路，不代表模型效果；真实模型需要网络/额度，失败会自动降级 mock（评测报告 provider 会如实写成模型名）。
- 生图/抠图失败率依赖 trace 命名约定（name 含 `image` / `cutout`）；若后续链路改名，需同步 `quality/metrics.py`。
- `character_consistency` 只检查「不越界 + 全部出场」，不检查每个角色的出场顺序/状态是否连贯；跨页情节一致性属于故事 memory 的职责。
- Langfuse 转发是 fire-and-forget 线程，网络慢不会阻塞请求，但也不会重试；离线演示以本地 traces 为准。
- 若本机 `.env` 遗留 `LANGFUSE_ENABLED=true` 但本地没有 Langfuse 服务，tracer 每条 span 仍会起一个转发线程去做连接（失败只打 debug 日志，不影响业务）；演示前建议把 `LANGFUSE_ENABLED=false`，或真的启动 Langfuse（默认 `LANGFUSE_HOST=http://localhost:3000`）。`langfuse_status()` 不 probe 时完全不联网，可用于健康检查/看板展示。
- 质量/训练测试统一使用 `tests/conftest.py` 的 `settings` fixture（强制 `llm_mode=image_mode=embedding_mode=mock`、`langfuse_enabled=False`）；测试不应依赖仓库根 `.env` 的真实 key。
