# StoryCast 工程契约（并行开发须知）

本文件是所有并行开发者（人类或 Agent）必须遵守的接口与边界约定。**契约先于实现**：
先读本文件与 `docs/api.md`，再动代码；发现契约缺口先改本文件并通知 Lead，不要各自发明。

## 1. 目录与所有权

```
backend/storycast/
├─ config.py            [Lead]       Settings / .env 解析 / 三种 provider 模式
├─ seed.py              [Lead]       示例课程库
├─ mapping.py           [Lead]       行数据 -> API 模型
├─ storage/db.py        [Lead]       通用 SQLite 仓储（只读使用，勿改）
├─ storage/files.py     [Lead]       本地素材存储（/assets）
├─ llm/                 [Lead]       provider 协议 / OpenAI 兼容实现 / Mock 派发 / auto 降级
├─ prompts/base.py      [Lead]       人设、消息装配、JSON 契约生成
├─ quality/tracer.py    [Lead]       span 记录（本地 + 可选 Langfuse）
├─ api/app.py           [Lead]       应用装配、路由注册、异常映射
├─ api/deps.py          [Lead]       Depends 助手
├─ api/sse.py           [Lead]       SSE 帧
├─ api/routes/health.py, courses.py, uploads.py   [Lead]
├─ schemas/             [Lead]       全部 Pydantic 契约（只读使用）
├─ story/               [故事队友]   orchestrator / memory / service / mock
├─ characters/          [角色队友]   extractor / imagegen / cutout / service / mock
├─ rag/ + dialogue/     [对话队友]   embed / chunker / store / rerank / engine / faithfulness
├─ interactive/         [对话队友]   generator / templates / service / mock
├─ quality/metrics.py   [质量队友]   metrics / evaluator
├─ quality/langfuse.py  [质量队友]   Langfuse 适配补充
├─ training/            [质量队友]   dataset builder / QLoRA / eval
├─ api/routes/{story,characters,dialogue,interactive,metrics,training}.py  [各自队友]
├─ prompts/{story,characters,dialogue,interactive,quality}.py               [各自队友]
```

**只读文件**（需要修改时发消息给 Lead，不要直接编辑）：`config.py`、`mapping.py`、
`storage/`、`llm/`、`prompts/base.py`、`quality/tracer.py`、`api/app.py`、`api/deps.py`、
`api/sse.py`、`api/routes/{health,courses,uploads}.py`、`schemas/`、`seed.py`、`tests/conftest.py`。

## 2. 存储约定

使用 `get_storage()` 返回的通用仓储，**不要手写建表/迁移**：

```python
storage.insert("pages", {"book_id": book_id, "index_no": 1, "title": ..., "text": ...})
storage.get("pages", page_id)
storage.find("pages", {"book_id": book_id}, order_by="index_no ASC", limit=100)
storage.update("pages", page_id, {"text": "..."}, expected_version=page["version"])  # 乐观锁
storage.count("characters", {"book_id": book_id})
storage.query("SELECT ...", params)          # 聚合/联表逃生口
storage.delete_where("pages", {"book_id": book_id})
```

- 列名以 `storage/db.py` 的 DDL 为唯一事实来源；JSON 列（`*_json`、`character_names`、
  `relations`、`color_palette`）直接传 `dict/list`，仓储自动编解码。
- 时间戳、id 自动生成（`cr_/bk_/pg_/ch_/pr_/as_/ip_/ds_/dm_/up_`），不要自己造。
- `pages.version` 必须用 `expected_version` 更新；冲突抛 `ConcurrencyError`（API 层已映射 409）。
- 每页编辑都要写 `page_versions`（新版本号）与 `edits`（字段前后值，数据闭环/微调数据来源）。

## 3. LLM 调用与 Mock 约定

```python
from ..llm.registry import get_provider     # 实际从 app.state.llm 经 Depends 注入
from ..prompts.base import build_json_messages

messages = build_json_messages(task="page_script", system=..., user=..., schema=PageScript)
data, response = await llm.complete_json(
    messages, task="page_script", schema=PageScript,
    context={"book": {...}, "page_index": 3, "memory": memory.model_dump(), "theme": "..."},
)
```

- **任务名（`task=`）是 Mock 分发键**，各队友在自己模块 `mock.py` 里用
  `@mock_json("page_script")` 注册确定性 fixture；fixture 收到的 `context` 就是调用方
  传的 dict，必须能按 `context` 变化（不同页/不同角色不能返回同一段文案）。
- 文本任务用 `@mock_text("dialogue_reply")`；流式场景也走 `complete`/`stream`。
- 真实调用失败时 `AutoProvider` 自动降级 Mock 并置 `degraded=True`；返回值
  `LLMResponse.provider` 为 `mock` 即说明已降级，**接口响应里要如实带 `degraded` 字段**。
- 不要绕过 provider 直接 `httpx` 调大模型；生图/向量/抠图等非 chat 能力除外（见 §5/§6）。

## 4. 追踪与指标

```python
with tracer.span("story.generate", kind="story", book_id=book_id, provider=llm.model) as span:
    span.set("pages", 8)
    span.mark_degraded()
```

- 所有对外链路（故事生成、改写、角色抽取、生图、抠图、对话、互动页）必须包 span；
  `kind ∈ story|character|dialogue|interactive|eval`。
- 失败路径也要记录（span 会捕获异常并上报 error），不要吞异常。
- 额外业务计数用 `span.count("assets", 2)`；对话 span 用
  `span.set("faithfulness", score)` 让指标自动聚合。

## 5. 生图与向量服务

`characters/imagegen.py` 必须导出：

```python
def image_provider_status(settings) -> dict   # {"name","model","mode","degraded","reason"}
async def generate_image(prompt, *, size, negative_prompt="", cache_key="") -> GeneratedImage
```

- auto 模式：有 `IMAGE_API_KEY`（DashScope）则调用万相异步任务并轮询，失败/超时降级为
  离线 SVG 角色画师；结果写 `settings.image_cache_dir` 缓存，命中不重复消耗额度。
- 离线 SVG 产物必须是**真正可用的图片文件**（512×512，白底，含角色名与主色），
  抠图链路对 SVG 要有确定性兜底（直接产出透明底 PNG）。

`rag/embed.py` 必须导出：

```python
def embedding_provider_status(settings) -> dict
async def embed_texts(texts: list[str]) -> list[list[float]]   # 长度恒为 settings.embedding_dim
```

- auto 顺序：DashScope `text-embedding-v4` → 自定义 `EMB_BASE_URL /embeddings` → 确定性 hash；
  任何异常降级并打印一次 warning；**离线结果也必须可复现**（hash 由文本 sha256 派生）。

## 6. 素材文件

```python
from ..storage.files import get_file_store
files = get_file_store(settings)          # 或由 Depends 注入 app.state.files
stored = files.save_bytes(png_bytes, name=f"{character_id}.png", subdir=f"characters/{character_id}")
# stored.url -> /assets/characters/ch_x/ch_x.png
```

- 不要往 `data_dir` 以外写文件；不要提交任何生成物到 git。
- 角色展示图 `kind=character_image`，抠图结果 `kind=cutout`（`transparent=true`）。
- 生成资产后：写 `assets` 表，并把角色 `avatar_asset_id` 指向最新展示图/抠图。

## 7. 路由与响应

- 每个队友只写自己那个 `api/routes/*.py`，`router = APIRouter(tags=[...])`，路径**不带** `/api` 前缀。
- 响应一律用 `schemas/` 里的模型（`response_model=`），行数据用 `mapping.py` 的 `*_out()`。
- 404 用 `HTTPException(404)`；参数错误抛 `ValueError`；冲突用仓储的 `ConcurrencyError`。
- SSE：`from ..sse import frame, sse_response`；每条帧带 `ts`（`frame()` 自动补）。
  流里任何异常都要先 `yield frame("error", {...})` 再结束，不能抛到 ASGI 层。
- 阻塞型操作（生图轮询、抠图）用 `await asyncio.to_thread(...)` 包，避免卡事件循环。

## 8. 前端

- React 19 + TS + Vite，手写 CSS（无 UI 框架），`src/api/client.ts` 统一请求封装 + SSE 解析。
- 类型与 `docs/api.md` 一一对应；`degraded` / `mode` 必须在界面上可见。
- 五个工作区：课程库 → 绘本工作台（页卡/预审/版本/续写改写）→ 角色工坊（抽取/确认 Prompt/生图/抠图）→
  角色对话舞台（投屏模式）→ 质量看板；互动页在绘本工作台内预览和插入。
- 构建必须通过 `pnpm build`（`tsc --noEmit && vite build`）。

## 9. 测试

- 每个后端队友至少覆盖：happy path、Mock 降级数据形状、错误/边界（404、版本冲突、空输入）。
- 使用 `client` / `book` / `storage` fixtures；不要新建真实网络调用（`settings` fixture 强制 mock）。
- 测试文件按特性命名：`tests/test_story_*.py`、`test_characters_*.py`、`test_dialogue_*.py`、
  `test_interactive_*.py`、`test_quality_*.py`、`test_training_*.py`，避免同名冲突。
- 合并前跑：`cd backend && python -m pytest -q`；前端 `cd frontend && pnpm build`。

## 10. 并行协作规则

1. 只改自己 scope 内的文件；跨 scope 需求发消息给 Lead（Lead 串行修改共享文件）。
2. 新增 Mock task 名以特性前缀命名：`story_*`、`character_*`、`dialogue_*`、`interactive_*`、`quality_*`。
3. 新增依赖前先问 Lead（默认只用 requirements.txt 已有依赖；生图/抠图用 stdlib + Pillow）。
4. 需要新增表/列：不要自建，发消息给 Lead 说明字段与用途。
5. 完成后跑通本 scope 测试，在共享任务板 `complete`，并在最终消息里报告：改了哪些文件、
   新增 task 名、测试结果、遗留问题。
