# 故事长文生成链路（story pipeline）

> 负责队友：`story-gen` · 代码范围：`backend/storycast/story/*`、`prompts/story.py`、
> `api/routes/story.py`、`tests/test_story_*.py` · 契约见 `docs/api.md` §3。

这条链路把一份课程数据生成成一本完整的中文绘本：**大纲 → 逐页正文（带跨页记忆）→
教师预审/改写/续写/回滚**。全程只依赖 `llm/` 的 provider 抽象，离线 Mock 模式下同样
可复现地跑通（pytest 即运行在 Mock 上）。

## 1. 模块划分

| 文件 | 职责 |
|---|---|
| `story/orchestrator.py` | SSE 生成管线：`run_started → outline_ready → (page_started → page_delta* → page_ready → memory_updated)* → [review_required] → book_ready → done`；错误转为 `error` 帧 |
| `story/memory.py` | 确定性跨页记忆：bible / rolling_summary / character_state / foreshadow，纯函数、不额外调用 LLM |
| `story/service.py` | 页面查询/修改/预审/改写/续写/版本/回滚/runs，以及 `generation_runs` 与版本化落库 |
| `story/mock.py` | `@mock_json` 注册 `story_outline` / `story_page` / `story_page_rewrite`，主题感知的确定性中文绘本 fixture |
| `prompts/story.py` | 大纲 / 单页 / 改写三套 prompt（统一走 `build_json_messages` 的 JSON 契约） |
| `api/routes/story.py` | HTTP/SSE 路由（`router = APIRouter(tags=["story"])`，路径不含 `/api`） |

数据形状全部由 `schemas/story.py`、`schemas/course.py` 定义（Lead-owned，只读）。

## 2. 生成链路（SSE）

`POST /api/books/{id}/generate`，请求体 `GenerateStoryRequest`：

```json
{"page_count": 8, "style": "温暖水彩", "extra_instruction": "结尾要有分享",
 "enable_interaction": true, "review_each_page": false, "language": "zh"}
```

路由层先做**流外校验**（校验失败返回 JSON 错误，不会开流）：

* 绘本不存在 → `404`；
* `book.status` 必须是 `draft` 或 `reviewing`，否则 `ValueError` → `400 validation_error`；
* 页数 3..16（`GenerateStoryRequest` 约束 + `settings.max_page_count`）。

开流后的事件顺序与语义：

| 事件 | data | 说明 |
|---|---|---|
| `run_started` | `{run_id, book_id, provider, degraded}` | 已写入 `generation_runs`（running） |
| `outline_ready` | `{outline}` | 大纲已生成/复用并写入 `books.outline_json` |
| `page_started` | `{index, title}` | 开始生成第 index 页 |
| `page_delta` | `{index, text}` | 该页正文按 ~14 字分块推送（打字机效果） |
| `page_ready` | `{page: Page}` | 该页已落库（含 `page_versions` v1，`source=generate`） |
| `memory_updated` | `{last_page_index, rolling_summary}` | 记忆已更新并写入 `books.memory_json` |
| `review_required` | `{page, pending:[page_id], degraded}` | 仅 `review_each_page=true`：本页待预审，流结束 |
| `book_ready` | `{book, pages, degraded}` | 全部页完成，`book.status=ready` |
| `error` | `{message, recoverable}` | 流内异常；先发 `error` 再发 `done`，不抛到 ASGI |
| `done` | `{}` | 流结束（成功、预审暂停、失败都会发） |

实现要点：

* **大纲只规划一次**：若 `books.outline_json` 已覆盖所需页数且已有页面，则复用，避免
  续跑时重新规划导致前文不一致；否则调用 `story_outline` 并归一化到 1..N 页。
* **逐页生成**：每页先 `complete_json(task="story_page", schema=PageScript)` 得到**已校验**
  的结构化结果，再把正文分块作为 `page_delta` 发送 —— 流式体验不牺牲 schema 校验。
* **断点续跑**：从「第一个缺失页码」开始生成，已存在的页不重复生成；页数缩短时清理
  多余页（连带 page_versions）。
* **记忆注入**：每页 prompt 都带上 `memory.render()`（全局设定/前文摘要/角色状态/待回收
  伏笔），因此第 N 页不会和第 1 页矛盾。
* **追踪与降级**：整条链路包在 `tracer.span("story.generate", kind="story")` 中，run 行记录
  `provider`/`degraded`/耗时/`meta_json.page_count`；响应与事件如实带 `degraded`
  （仅在 auto 模式真实调用失败降级 Mock 时为 true；纯 mock 模式为 false）。

### 逐页预审模式（review_each_page=true）

每次调用**只生成「下一页」**：

1. 生成一页 → `page_ready` → `memory_updated` → `review_required`（`book.status=reviewing`，
   该页 `status=reviewing`）→ `done`；
2. 教师 `POST /api/pages/{id}/approve` 预审通过；
3. 前端再次调用同一个 `generate` 接口，服务端从第一个缺失页继续，生成**下一页**；
4. 全部页生成且全部 approved 后，`book.status=ready`（approve 时即会置 ready）。

若所有页都已生成但仍存在未通过页，再次 `generate` 会直接返回 `review_required`（不再生成），
提示教师先完成预审。

## 3. 跨页记忆（`story/memory.py`）

`StoryMemory` 的四个块：

* `bible`：`theme / age_group / style / moral / tone`（生成开始时写入）；
* `rolling_summary`：每页追加一行 `第N页《标题》：首句`，最多保留 8 行，超出时把更早的
  合并为「（更早 K 页）：…」前缀。**确定性生成，不额外花 LLM 调用**；
* `character_state`：每页根据 `outline.pages[].characters` 与正文角色名更新
  `{name, role, state, last_seen_page}`；主角（大纲 `characters_planned[0]`）永远被追踪；
* `foreshadow`：从大纲 beats 的 **`埋下伏笔：…` / `回收伏笔：…`** 标记提取
  `ForeshadowItem`；回收页生成时状态自动置 `paid_off`，`render()` 只展示仍 `planted` 的伏笔。

记忆自愈：若 `books.memory_json` 缺失或落后（例如中断恢复），`replay_memory()` 会按已有页面
顺序重放确定性更新后再生成下一页，无需额外 LLM 调用。记忆整体存 `books.memory_json`，随
`GET /api/books/{id}` 以 `memory` 字段返回。

## 4. 页面操作与版本化

| 方法/路径 | 行为 |
|---|---|
| `GET /pages/{id}` | 单页 |
| `PUT /pages/{id}` | 教师手动修改：字段部分更新 → `pages.version + 1`、写 `page_versions(source=manual)`、逐字段写 `edits`（before/after） |
| `POST /pages/{id}/approve` | `{approved, note}`；通过置 `approved`，退回置 `pending`；`remaining = page_count - approved_count`，归零时 `book.status=ready` |
| `POST /pages/{id}/rewrite` | `{instruction, tone?, keep_characters?}` → LLM `story_page_rewrite` → 新版本 `source=rewrite`，返回 `{page, version, provider, degraded}` |
| `POST /pages/{id}/continue` | `{instruction?, count?}` → 在本页后生成 N 页（1..4），后续页 `index_no` 整体 +N，`books.page_count += N`（上限 `settings.max_page_count`），返回 `{pages, book, provider, degraded}` |
| `GET /pages/{id}/versions` | `page_versions` 历史，按 `version` 升序 |
| `POST /pages/{id}/rollback` | `{version}` → 以历史版本内容生成**新版本**（`source=rollback`，note=`回滚到 vN`） |
| `GET /books/{id}/runs` | `generation_runs` 最近记录（`limit` 默认 50，倒序），含 status/provider/degraded/耗时/error/page_count |

**乐观锁**：`PUT` 的期望版本可来自下列任一位置（优先级从高到低）：

1. query `expected_version`；
2. query `version`；
3. JSON body 的 `expected_version` / `version` 字段（`PageUpdateRequest` 扩展字段）；
4. `If-Match` 请求头。

携带的期望版本落后于数据库时，仓储抛 `ConcurrencyError`，`api.app` 统一映射为
`409 {"code": "version_conflict"}`。不携带版本时按当前版本写入（最后写入者胜）。

**`edits` 数据闭环**：手动修改 `source=teacher`、改写 `source=llm`、回滚 `source=rollback`；
`before_text/after_text` 为字段前后值（列表字段 JSON 序列化），供质量看板与 LoRA 数据集使用。

## 5. Mock 任务与主题覆盖

`story/mock.py` 通过 `@mock_json` 注册三个任务（`api.app` 启动时经 `storycast.mocks` 导入注册）：

| task | 产出 |
|---|---|
| `story_outline` | 书名/梗概/寓意/画风/角色表 + 每页 `{index,title,goal,beats,characters}`；第 1 页 beats 含「埋下伏笔：…」，最后一页含「回收伏笔：…」 |
| `story_page` | 单页正文/插画提示词/角色/互动点/台词；按 `theme` + `page_index` + `page_count` + `rolling_summary` 变化 |
| `story_page_rewrite` | 按 `instruction`/`tone` 重写原页（正文必然不同，可保持角色） |

主题库覆盖种子课程：《秋天的颜色》《小水滴的旅行》《不挑食的小狮子》《影子朋友》
《快乐的排队日》，其它主题走通用「小豆豆/小种子」模板（按 theme 关键词选主角）。约束：

* **同一主角连续出场**：每页正文都出现主角（或其昵称，如「壮壮」）；
* **不同页文案不同**：每页对应一个具体场景条目（主题 10 条 + 通用补充池，最多 16 页）；
* **结尾回收伏笔**：最后一页正文包含开篇埋下的 `secret`；
* **承前启后**：中间页从 `rolling_summary` 里读回上一页标题，以「刚才的《…》还在眼前，」衔接；
* **适龄**：短句 + 拟声词 + 重复句式，正向无恐怖内容。

## 6. 测试

```powershell
cd D:\Project\storycast_1\backend
$env:PYTHONIOENCODING='utf-8'
python -m pytest tests/test_story_*.py -q
```

覆盖：SSE 事件顺序/页数/页码单调/文案去重、跨页记忆四块与自愈、预审逐页循环与退回、
版本 +1 与 `edits` 落库、并发 409、续写重排与 `page_count`、回滚、404、流内 error 帧与
失败 run 记录、Mock 三个种子主题的连贯性。测试全部离线（conftest 的 `settings` fixture
强制 `llm_mode=mock`）。

## 7. 边界与已知限制

* 同一绘本的并发生成没有分布式锁：两个 generate 同时跑可能都从「第一个缺失页」开始。
  `book.status=generating` 只用于展示，不是互斥锁；demo 场景下老师单击触发，暂不引入锁。
* `review_each_page` 模式不强制「上一页已 approve」才能继续生成：允许教师先生成再统一预审，
  仅要求最终全部 approved 才把书置 ready。
* `page_versions` 不保存 `interaction_hint`/`status`（表结构由 Lead 定义），回滚只恢复
  标题/正文/插画提示词/角色名，互动点保留当前值、状态回到 `pending`。
* 纯 mock 模式下 `degraded=false`（这是预期离线模式，而非降级）；auto 模式真实调用失败降级
  时才置 true 并在事件/响应中透出。
