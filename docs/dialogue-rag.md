# RAG 角色对话引擎（`rag/` + `dialogue/`）

> Owner：dialogue-rag 队友 · 契约：`docs/contracts.md` §5 / `docs/api.md` §5
> 目标：让绘本角色以既定人设、基于故事原文进行**有依据**的流式对话，并给出可解释的
> citations 与忠实度审计（FaithfulnessReport），全程可离线运行。

## 1. 模块地图

| 文件 | 职责 |
|---|---|
| `storycast/rag/embed.py` | DashScope text-embedding-v4 → 自定义 OpenAI 兼容 `/embeddings` → 确定性 sha256 特征哈希；维度恒为 `settings.embedding_dim`（默认 1024）；`embedding_provider_status(settings)` 供 `/api/health` |
| `storycast/rag/chunker.py` | 为 `(book, character)` 生成 6 类 chunk：角色档案 / 性格 / 动机与口头禅 / 人物关系 / 出场页情节原文 / 历史台词；计算内容指纹 |
| `storycast/rag/store.py` | 写 `chunks` 表、内容 hash 失效重建、混合检索（中文 bigram BM25 + 余弦）、`has_evidence` |
| `storycast/rag/rerank.py` | 可选 HTTP rerank（`RERANK_BASE_URL` / `RERANK_MODEL_NAME` / `RERANK_API_KEY`），不可用时降级为词面重排；返回 rerank 前后分数 |
| `storycast/prompts/dialogue.py` | 角色扮演 system prompt、证据块/记忆块装配、严格模式追问模板、LLM judge 的 JSON 契约 |
| `storycast/dialogue/engine.py` | 一轮对话的完整编排：建索引 → 检索 →（严格模式无依据则追问）→ 流式生成 → 审计 → 落库 → 记忆滚动 |
| `storycast/dialogue/faithfulness.py` | 规则审计（人设一致 / 上下文依据 / 无编造实体 / 无状态矛盾）+ 可选 LLM judge → `FaithfulnessReport` |
| `storycast/dialogue/service.py` | 会话/消息持久化、会话列表与详情映射、滚动记忆（最近 6 轮 + summary + 主题） |
| `storycast/dialogue/mock.py` | 注册 `dialogue_reply`、`dialogue_faithfulness` 两个确定性 Mock fixture |
| `storycast/api/routes/dialogue.py` | 5 个 HTTP 端点，chat 为 POST SSE；`tracer.span(kind="dialogue")` 并写入 `faithfulness` |
| `backend/tests/test_dialogue_rag.py` | 向量/索引/检索/rerank/审计离线测试 |
| `backend/tests/test_dialogue_api.py` | 会话、SSE 顺序、citations、严格追问、落库、记忆、404、health 测试 |

边界：不修改 `storage/`、`llm/`、`schemas/`、`prompts/base.py`、`quality/tracer.py` 等 Lead
文件；chunk 写入只走 `storage.insert/delete_where/find/find_one/update`，不自建表/列。

## 2. 向量服务（`rag/embed.py`）

```python
from storycast.rag.embed import embedding_provider_status, embed_texts

status = embedding_provider_status(settings)   # {"name","model","mode","degraded","reason"}
vectors = await embed_texts(["小兔子捡起枫叶"]) # list[list[float]]，长度恒 = settings.embedding_dim
```

- **auto 顺序**：
  1. DashScope `text-embedding-v4`（`POST {EMBEDDING_BASE_URL}/api/v1/services/embeddings/text-embedding/text-embedding`，
     body `{"model","input":{"texts":[...]},"parameters":{"dimension":<dim>}}`，每批 ≤ 10）；
  2. 自定义 OpenAI 兼容端点（`EMB_BASE_URL`，`POST {base}/embeddings`，每批 ≤ 32）；
  3. 确定性 sha256 特征哈希向量（离线可用、可复现）。
- **维度对齐**：真实服务返回的向量先截断/补零到 `settings.embedding_dim` 再 L2 归一化，
  因此 `chunks.embedding_json` 宽度始终一致；DashScope 会额外传 `dimension` 参数。
- **降级策略**：任一 provider 异常（网络/超时/结构不符/鉴权）→ 记一次 warning、冷却 120s
  后跳过该 provider，直接落到 hash；`EmbeddingProviderStatus.degraded` 会在下次健康检查中体现。
- **hash 向量**：对中文 bigram/英文词做特征哈希（sha256 取模 + 符号）后归一化。它不是语义
  向量，但与 BM25 使用同一套 token，离线检索仍然可用且完全确定。
- `EMBEDDING_MODE=mock`（测试默认）直接走 hash，不发任何网络请求。

## 3. 索引与混合检索

### 3.1 Namespaces 与 chunk

`namespace = dialogue:<book_id>:<character_id>:<kind>`，`kind ∈ profile|personality|motivation|relations|plot|lines`；另有 `…:index` 标记 chunk。

| kind | 内容 | ref_type |
|---|---|---|
| profile | 角色档案（身份/物种/性别/年龄/外貌） | `character` |
| personality | 性格 | `character` |
| motivation | 动机 + 口头禅 | `character` |
| relations | 关系（如「兔妈妈（妈妈）」） | `character` |
| plot | 该角色出场页的整页原文（含「第 N 页《标题》」） | `page` |
| lines | 该角色历史台词（每角色最近 10 条） | `line` |

### 3.2 重建判定

`ensure_book_index(book_id, character_id)` 先对「角色卡 + 书信息 + 全部页 + 历史台词」做
规范化 JSON 的 sha256 指纹，与 `…:index` chunk 的 `meta_json.fingerprint`、chunk 数量比对：
一致则不重建；否则先按 namespace 精确删除旧 chunk，再批量 embed 后重写。返回值：

```json
{"rebuilt": true, "chunks": 7, "fingerprint": "…", "embedded": "hash", "counts": {"profile": 1, "plot": 2}}
```

注意：`lines` 会让指纹随每轮角色回复变化，因此**产生新台词后的下一轮会重建一次索引**；
对 demo 规模（~10 chunks）成本可接受。若接入真实 embedding，可只在会话创建时调用
`ensure_book_index`，或把 `lines` 纳入增量写入（后续优化）。

### 3.3 打分

```text
bm25  = OKAPI BM25(中文 bigram, k1=1.5, b=0.75)  —— 按短名单最大值归一化
cos   = cosine(query_vec, chunk_vec)             —— 取 max(0, ·)
hybrid = 0.5 * bm25_norm + 0.5 * cos
```

- 候选按 hybrid 排序取 `top_k*3` 进入 rerank（`settings.rag_rerank=true` 时），最终返回
  `settings.rag_top_k`（默认 6，接口可用 `top_k` 覆盖，1–12）。
- 离线/`RAG_RERANK=false`：`rerank.py` 直接用词面分
  `0.7 * query-bigram coverage + 0.3 * phrase` 与归一化 hybrid 混合，仍返回 `before_score`/`score`。
- 有依据判定：`has_evidence` 使用 **rerank 前 hybrid 分或词面分** 是否 ≥ `0.12`，
  避免「弱候选被 rerank 归一化放大」造成误判。

## 4. 一轮对话（engine）

```text
prepare:
  session/book/character 校验 → ensure_book_index（hash 失效重建）
  → retrieve(top_k) → citations（过滤零相关 chunk）→ prior_messages（最近 12 条）
run_turn:
  1. 落库 user message
  2. strict 且无依据 → 不调用 LLM，流式输出角色口吻的追问（provider="rule"）
     否则 → build prompt（人设 + 已知情节 + 记忆）→ llm.stream(task="dialogue_reply")
  3. audit_reply(...) → FaithfulnessReport
  4. 落库 character message（citations / faithfulness / latency / provider）
  5. 滚动记忆：turn_count+1、topics 追加、最近 6 轮 summary、last_messages
  6. yield citations → faithfulness → message
```

- Prompt 注入：角色设定、书 synopsis、检索证据（带 kind 标签）、滚动 summary/topics/最近
  6 轮；严格模式明确要求「没有依据就追问，不得编造」。
- 记忆结构（`dialogue_sessions.memory_json`）：

```json
{"summary":"…", "topics":["枫叶"], "turn_count":2,
 "recent_turns":[{"user":"…","reply":"…"}], "last_messages":[...]}
```

`GET /memory` 返回 `summary/topics/turn_count/last_messages`。

## 5. 忠实度审计（faithfulness）

四条规则检查（离线可跑）+ 可选 LLM judge（`task="dialogue_faithfulness"`，JSON 契约
`FaithfulnessJudgeOutput`）：

| check | 规则 |
|---|---|
| 人设一致 | 回复命中角色名/身份/性格/口头禅/关系 token，或为追问 |
| 上下文依据 | 回复与检索文本有 token 重合（追问/严格追问豁免） |
| 无编造实体 | 「我叫 X / 我的名字是 X / 来自 X / 我的朋友 X」等新出现的实体必须在角色卡、检索文本、历史对话中出现过 |
| 无状态矛盾 | 回复含否定词且与「已经/正在…」的既有状态共享内容词 |

最终分 = `0.7 * 规则分 + 0.3 * judge分`（无 judge 时取规则分）；阈值
`settings.dialogue_faithfulness_threshold`（默认 0.75）：

- `score ≥ threshold` → `faithful`
- `score ≥ threshold-0.25` → `minor_drift`
- 否则 → `off_character`（存在 `unsupported_claims` 时不会判为 `faithful`）

Mock judge 为确定性：追问 0.95、有 citations 0.92、无依据 0.55。

## 6. API（`docs/api.md` §5）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/books/{id}/dialogue/sessions` | `{character_id,title?}` → 201 `DialogueSessionOut`；book/character 不存在或不属于该书 → 404 |
| GET | `/api/books/{id}/dialogue/sessions` | 最近 100 条，按 `created_at` 倒序 |
| GET | `/api/dialogue/sessions/{id}` | `{session, messages}`，消息按时间正序 |
| POST | `/api/dialogue/sessions/{id}/chat` | **SSE**；body `{message, top_k?, strict?}` |
| GET | `/api/dialogue/sessions/{id}/memory` | `DialogueMemoryOut` |

SSE 事件顺序固定：

```
started      {session_id, character_name, provider, degraded}
delta *      {text}
citations    {citations:[{ref_type,ref_id,quote,score}]}
faithfulness {faithfulness:{score,verdict,unsupported_claims,checks,judge}}
message      {message:DialogueMessageOut}
done         {}
```

失败时输出 `error {message,recoverable:false}` 后接 `done`，不会抛到 ASGI 层。
每轮包 `tracer.span("dialogue.chat", kind="dialogue", book_id=…)`，并 `span.set("faithfulness", score)`，
`quality/tracer.py` 会自动写 `dialogue.faithfulness` 指标事件供质量看板聚合。

## 7. Mock 任务

| task | 类型 | 行为 |
|---|---|---|
| `dialogue_reply` | text | 按角色物种（兔/猫/熊…）给出口吻、引 top citation 的 quote、带口头禅；同一 `(角色,消息,turn)` 输出恒定；strict 无依据返回追问 |
| `dialogue_faithfulness` | json | 按回复是否为追问 / 是否带 citations 返回确定性分数与 unsupported_claims |

注册位置 `storycast/dialogue/mock.py`，由 `storycast/mocks.py` 在应用启动时 import；`dialogue/engine.py`
也会 import 一次，保证脱离 app 直接使用 engine 时 fixture 仍已注册。

## 8. 配置项（`.env`，均已有默认值）

| 变量 | 默认 | 用途 |
|---|---|---|
| `EMBEDDING_MODE` | `auto` | auto / real / mock |
| `EMBEDDING_API_KEY` | 空（回退 `DASHSCOPE_API_KEY`/`ASR_API_KEY`） | DashScope 鉴权 |
| `EMBEDDING_BASE_URL` | `https://dashscope.aliyuncs.com` | DashScope 基地址 |
| `EMBEDDING_MODEL` | `text-embedding-v4` | 模型名 |
| `EMBEDDING_DIM` | `1024` | 向量维度（恒定输出） |
| `EMBEDDING_TIMEOUT_S` | `20` | 实际连接 ≤3s、总 ≤10s |
| `EMB_BASE_URL` / `EMB_MODEL_NAME` / `EMB_API_KEY` | 空 | 自定义 OpenAI 兼容 embedding |
| `RAG_TOP_K` | `6` | 检索返回数量 |
| `RAG_RERANK` | `true` | 是否启用 rerank 阶段 |
| `RERANK_BASE_URL` / `RERANK_MODEL_NAME` / `RERANK_API_KEY` | 空 | HTTP rerank 服务（离线自动降级词面） |
| `DIALOGUE_FAITHFULNESS_THRESHOLD` | `0.75` | faithful/minor_drift 阈值 |

## 9. 测试

```powershell
cd D:\Project\storycast_1\backend
python -m pytest tests/test_dialogue_*.py -q     # 本 scope（离线，约数秒）
python -m pytest -q                             # 合并前全量
```

覆盖：hash 向量维度/确定性/归一化、provider 状态、chunk 落库与 hash 重建、中文检索命中
相关页与关系、无关问题无依据、rerank 前后分数、faithfulness 形状与 off-character 识别、
建会话/列表/详情/记忆、chat SSE 顺序、citations 非空、严格模式追问、消息落库、
span 指标、health embedding 状态、404。

## 10. 已知限制与后续优化

1. **hash 向量无语义**：离线仅靠 bigram 词面召回；配置真实 embedding 后语义召回才生效。
2. **历史台词索引重建**：每产生新角色台词，下一轮会重建该角色索引（demo 规模足够；接入
   真实向量服务时建议改为增量写入或会话创建时建索引）。
3. **中文 tokenizer 为 bigram**：不做分词，同义改写（如「捡到」vs「捡起」）依赖真实向量召回。
4. **规则审计是启发式**：命名实体/状态矛盾检查覆盖常见句式，不是 NER；LLM judge 失败时
   自动只用规则（`judge="rule"`），不会阻塞对话。
5. **rerank 端点探测**：首次请求会尝试 `/rerank`、`/v1/rerank`（各 3s 超时），失败后
   进程内冷却并降级；完全离线（三个 provider 均 mock）时直接使用词面重排，不发生网络请求。
