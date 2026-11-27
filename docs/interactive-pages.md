# 互动页生成（LLM → 自包含 HTML/JS → 沙箱预览 → 插入绘本）

> 模块 owner：interactive-pages 队友 · 契约见 `docs/api.md` §6
> 代码：`backend/storycast/interactive/`、`prompts/interactive.py`、
> `api/routes/interactive.py` · 测试：`tests/test_interactive_generate.py`、`tests/test_interactive_api.py`

## 1. 要解决的问题

幼师在绘本工作台里为某一页（或整本绘本）生成一个**可直接投屏玩**的互动页：
点击角色出题/台词、拖拽落叶到篮子、三选一问答、大小排序、翻牌发现（以及涂色）。
产物必须是**单文件、零外链、零网络请求**的 HTML 文档，前端用
`<iframe sandbox="allow-scripts">`（不带 `allow-same-origin`）预览，教师确认后可
`PUT` 编辑、`approve`，并 `insert` 绑定到绘本页。

离线演示是硬指标：没有网络/没有 API Key 时，Mock 与模板兜底也必须真的能点、能拖、
能判定成功并给出中文反馈，而不是一张静态占位图。

## 2. 数据流

```
绘本页（title/text/character_names/interaction_hint）
        │  service.generate_interactive(book_id, page_id?, kind, requirement)
        ▼
prompts/interactive.build_interactive_messages
        │  task="interactive_page" + Pydantic JSON 契约(title/description/html/css/js)
        ▼
LLM provider.complete_json（auto 模式失败会降级 Mock；Mock fixture 在 interactive/mock.py）
        ▼
generator.sanitize_parts  ── 有外链/网络调用 → 整页降级模板（degraded=true）
        ▼
generator.build_document  ── 拼装 <!DOCTYPE html> + <style> + <script>
        ▼
storage.insert("interactive_pages") + metric_events(interactive.generated)
        ▼
InteractivePageOut（含 provider/degraded） → 前端列表/预览/编辑/插入
```

`POST /interactive/{id}/preview` 不直接返回库里拼接好的字符串，而是每次用
`build_document` 重新组装（并再次 `sanitize_parts`），保证教师后来手动编辑过的片段
也不会把外链带进 iframe。

## 3. 五种（+涂色）自包含模板

`interactive/templates.py` 是离线降级产物，也是 Mock fixture 的单一实现来源。
所有模板共享一套响应式教室布局（`clamp()/vmin` 字号、≥64px 触控目标、浅底深字、
`prefers-reduced-motion` 支持），并针对投屏/平板放大热区。

| kind | 玩法 | 成功判定 | 参数化 |
|---|---|---|---|
| `tap` | 点击每个角色，气泡显示该角色台词 + 小问题 | 所有角色都被点过 → 庆祝语 | 角色名、本页正文逐句分配台词、互动点提示 |
| `drag` | 用 pointer 事件把落叶拖进篮子（键盘回车可收集） | 4 片落叶全部入篮 → 庆祝语 | 图形 emoji 由正文关键词推导、叶子标签取正文短语 |
| `quiz` | 3 道三选一（主人公 / 本页原句 / 绘本书名） | 逐题即时判定，最后显示得分 | 角色名、正文句子、页标题 |
| `sort` | 从大到小依次点击 4 个图形，点对锁定并编号 | 4 个全部按序锁定 → 成功反馈 | 图形 emoji、展示顺序由标题+正文哈希决定 |
| `reveal` | 4 张 3D 翻转卡，翻开显示角色/词语 | 4 张都翻开过 → 庆祝语 | 角色名、正文短语、填充图案 |
| `paint` | 小画布 + 6 色 + 清空（共享 schema 的 `paint`） | 落笔 >3 次给鼓励反馈 | 标题/正文决定展示文案 |

模板不返回完整文档，只返回 `html/css/js` 三个片段；文档外壳（charset、viewport、
inline `<style>/<script>`）统一由 `generator.build_document` 负责。用户文本在进入
HTML/JS 前全部做 HTML 转义与 `\u003c` 类 JSON 转义（`</script>` 无法逃逸）。

## 4. 生成 + 安全清洗规则

`generator.py` 的三道防线：

1. **Prompt 契约**：只输出 `<body>` 片段/内联 CSS/原生 JS，明确禁外链、禁
   `fetch/XMLHttpRequest/WebSocket/eval/import()`、禁框架。
2. **服务端清洗**（不信任模型输出）：
   - 删除 `<script src=...>`、`<link>`、`<iframe>`、`<base>`、带外链的
     `<img>/<video>/<audio>/<source>/<embed>/<object>`；
   - 删除 `http(s)://` 与协议相对 `//cdn...` URL；删除 CSS `@import`；
   - 任一 HTML/CSS/JS 片段包含 `fetch(`/`XMLHttpRequest`/`WebSocket`/`eval(`/
     `import(` → 整段丢弃并整页降级到模板（半截脚本不可玩，不如换成品）；
   - 片段内 `</script>`、CSS 内 `</style>` 视为逃逸，直接降级。
3. **尺寸/外壳防线**：html 20k / css 12k / js 20k 截断，整文档 64k 上限；最后再扫
   一遍成品文档，出现 `http(s)://` 或 `<script src` 一律换成模板。

只有内联 `<script>` 是允许的（沙箱 iframe 里执行，拿不到宿主 origin）。

### 降级语义

| 情况 | provider | degraded | 结果 |
|---|---|---|---|
| Mock 模式（`LLM_MODE=mock`，离线演示） | `mock` | `false` | Mock fixture 产出的可玩页面 |
| 真实模型成功 | 模型名（如 `deepseek-chat`） | `false` | LLM 页面 |
| 真实模型失败/JSON 不合法，auto 降级 Mock 后成功 | `mock` | `true` | Mock 页面（AutoProvider 标记） |
| LLM 输出含外链/网络调用/空片段 | `template` | `true` | 离线模板（真的可玩） |
| Provider 抛异常/无 fixture | `template` | `true` | 离线模板 |

前端需如实展示 `provider` 与 `degraded`（顶部“已降级离线示例”标识）。

## 5. 持久化

`interactive_pages`（Lead 维护的 DDL，模块不自建表）：

| 列 | 说明 |
|---|---|
| `id` | `ip_...`（服务层显式生成，契约前缀） |
| `book_id` / `page_id` | 所属绘本；插入前 `page_id` 可为空，`insert` 后绑定 |
| `title` / `kind` / `description` | 展示信息；`kind ∈ tap|drag|quiz|sort|reveal|paint` |
| `html` / `css` / `js` | 三个片段（不含文档外壳） |
| `status` | `draft` / `approved` |
| `provider` / `degraded` | 生成来源与降级标记 |
| `created_at` / `updated_at` | 仓储自动维护 |

`page_index` 不进库：响应时由 `service.page_index_map` 用 `pages.index_no` 实时解析，
所以列表、详情、书详情、插入后的返回始终一致。

## 6. API（前缀 `/api`）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/books/{book_id}/interactive/generate` | body `{page_id?, kind, requirement?, title?}`；返回 `Interactive`（201） |
| GET | `/books/{book_id}/interactive` | 列表，按 `created_at` 倒序 |
| GET | `/interactive/{id}` | 详情 |
| PUT | `/interactive/{id}` | `{title?, html?, css?, js?, status?}`，教师编辑；片段同样清洗；`approved` 记指标 |
| GET | `/interactive/{id}/preview` | `{id, document, sandbox:"allow-scripts", bytes}` |
| POST | `/interactive/{id}/insert` | `{page_id}`，校验存在且属于同一绘本，绑定后 `page_index` 正确 |

校验：`book_id` 不存在 404；`page_id` 不存在或不属于该绘本 404；互动页不存在 404；
`kind` 非法由 Pydantic 422 拒绝（`paint` 也是合法 kind）。

响应示例（`Interactive`）：

```json
{"id":"ip_1a2b3c4d5e6f","book_id":"bk_...","page_id":"pg_...","page_index":1,
 "title":"秋天的第一片叶子","kind":"drag","description":"拖一拖，把落叶放进篮子里。",
 "html":"<div class=\"stage\">…","css":".drag-field {…","js":"(function () {…",
 "status":"draft","provider":"mock","degraded":false,
 "created_at":"2026-11-25T07:12:41Z","updated_at":"2026-11-25T07:12:41Z"}
```

预览示例（前端直接塞 iframe）：

```tsx
<iframe sandbox="allow-scripts" srcDoc={preview.document} title="互动页预览" />
```

## 7. 观测

- 每个端点都包 `tracer.span(..., kind="interactive")`，失败路径同样落 `traces`
  （`status="error"`），span payload 带 `interactive_id`、`kind`、`bytes`、`degraded`；
- 业务指标写 `metric_events`：`interactive.generated`（生成成功）、
  `interactive.approved`（首次 approve）、`interactive.inserted`（绑定绘本页），
  labels 含 `kind`/`provider`/`degraded`/`page_id`/`page_index`；
- 质量看板 `interactive.generated/approved/inserted` 即来自这些事件。

## 8. Mock 与离线演示

`backend/storycast/interactive/mock.py` 注册 `@mock_json("interactive_page")`：
按调用方 `context`（`kind/title/text/character_names/interaction_hint/requirement`）
渲染对应模板并返回 schema 合法片段。同一 context 结果确定（可复现），不同页/角色
内容不同；`storycast/mocks.py` 在应用启动时导入完成注册。

## 9. 测试

```bash
cd D:\Project\storycast_1\backend
python -m pytest tests/test_interactive_generate.py tests/test_interactive_api.py -q
```

覆盖：6 种模板的完整文档/无外链/交互标记；Mock fixture 的 schema 合法与上下文变化；
清洗规则（script src、外链、protocol-relative、fetch/XMLHttpRequest/WebSocket/eval/
import、@import）；超长截断；异常/非法 JSON/脏输出的模板降级与 `provider/degraded`；
API 的生成/列表/详情/预览/PUT（含 approve 指标）/insert（page_index）/404/
跨绘本页拒绝/指标与 trace 落库。

## 10. 已知边界

- `paint` 模板为共享 schema 顺带提供的第 6 种，前端可不展示；
- 交互玩法固定为 6 种模板语义，LLM 只负责"换皮/换文案/换判定细节"，不做
  任意物理引擎；
- 教师 PUT 若粘贴含网络调用的 JS，会被整段丢弃（安全优先，页面可能失去交互），
  建议教师改文案/配色而不是贴脚本；
- 预览 iframe 不带 `allow-same-origin`，所以页面里不能读宿主 localStorage/cookie，
  模板与 Prompt 都按"零存储"设计。
