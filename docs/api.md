# StoryCast API 契约

> 版本 0.1.0 · 所有路径前缀 `/api` · 响应 JSON 为 UTF-8
> 交互式文档：`http://127.0.0.1:8000/docs`

## 0. 约定

| 项 | 约定 |
|---|---|
| 资源 id | 字符串前缀：`cr_` 课程、`bk_` 绘本、`pg_` 页、`ch_` 角色、`pr_` 道具、`as_` 素材、`ip_` 互动页、`ds_` 对话会话、`up_` 上传 |
| 时间 | ISO-8601 UTC，如 `2026-11-25T06:00:00Z` |
| 素材 URL | 相对路径 `/assets/...`，由后端静态托管 |
| 错误体 | `{"code": "...", "detail": "..."}`：`validation_error` 400 / `version_conflict` 409 / `llm_error`、`llm_json_invalid` 502 / `not_found` 404 |
| 分页 | 列表接口默认返回最近 100 条（`limit` 可选） |

## 1. 健康检查

### `GET /api/health`

```json
{
  "status": "ok",                 // ok | degraded
  "app": "StoryCast", "version": "0.1.0",
  "llm":     {"name": "deepseek-chat", "model": "deepseek-chat", "mode": "auto", "degraded": false, "reason": ""},
  "image":   {"name": "wanx",   "model": "wanx2.1-t2i-turbo", "mode": "auto", "degraded": false, "reason": ""},
  "embedding": {"name": "dashscope", "model": "text-embedding-v4", "mode": "auto", "degraded": false, "reason": ""},
  "db_path": "D:/.../storycast.db",
  "offline": false,
  "checks": {"llm": "ok", "image": "ok", "embedding": "ok", "db": "ok"}
}
```

前端顶部状态条：`status=degraded` 或任一 `*.degraded=true` 时显示「已降级离线示例」。

## 2. 课程与绘本（共享课程数据）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/courses` | 课程列表（含 `book_count`） |
| POST | `/api/courses` | 新建课程 |
| GET | `/api/courses/{id}` | 课程详情 |
| PUT | `/api/courses/{id}` | 更新课程 |
| DELETE | `/api/courses/{id}` | 删除课程及其绘本 |
| GET | `/api/courses/{id}/books` | 课程下的绘本 |
| POST | `/api/courses/{id}/books` | 新建绘本（空壳，待生成） |
| GET | `/api/books/{id}` | **绘本书详情：一次返回全部子资源** |
| PUT | `/api/books/{id}` | 更新书名/画风/页数/简介 |
| DELETE | `/api/books/{id}` | 删除绘本 |

`Course`：

```json
{"id":"cr_1a2b","title":"秋天的颜色","subject":"语言","grade":"中班",
 "theme":"秋天的颜色、落叶、丰收","summary":"...","story_idea":"...",
 "cover_url":"","book_count":2,"created_at":"...","updated_at":"..."}
```

创建课程请求：

```json
{"title":"秋天的颜色","subject":"语言","grade":"中班",
 "theme":"秋天的颜色、落叶、丰收","summary":"...","story_idea":"可选素材"}
```

`Book`：

```json
{"id":"bk_9f8e","course_id":"cr_1a2b","title":"秋天的颜色·绘本","style":"温暖水彩",
 "page_count":8,"status":"draft",          // draft | generating | reviewing | ready
 "synopsis":"","moral":"","cover_url":"",
 "page_ready_count":0,"character_count":0,"created_at":"...","updated_at":"..."}
```

创建绘本请求：`{"title":"","style":"温暖水彩","page_count":8,"synopsis_hint":""}`（`title` 留空自动命名）

`BookDetail = Book & {...}`：

```json
{"pages":[Page],"characters":[Character],"props":[Prop],"assets":[Asset],
 "interactive_pages":[Interactive],"memory":StoryMemory|null}
```

`Page`：

```json
{"id":"pg_...","book_id":"bk_...","index":1,"title":"秋天的第一片叶子",
 "text":"小兔子跳进树林……","illustration_prompt":"水彩插画，小兔子抬头看枫叶……",
 "character_names":["小兔子"],"interaction_hint":"点击枫叶，叶子会飘落",
 "status":"pending","version":1,"created_at":"...","updated_at":"..."}
```

`Character`：

```json
{"id":"ch_...","book_id":"bk_...","name":"小兔子","role":"主角","species":"兔子",
 "gender":"女","age":"5 岁","appearance":"米白色绒毛，长耳朵，红色围巾",
 "personality":"好奇、有点急性子","catchphrase":"哇，好漂亮呀！","motivation":"找到秋天的颜色",
 "relations":[{"name":"兔妈妈","relation":"妈妈"}],
 "color_palette":["#F5E6D3","#E8A87C"],
 "prompt":"children picture book illustration, cute white rabbit ...",
 "negative_prompt":"blurry, extra limbs","prompt_status":"draft",   // draft | confirmed
 "source":"llm_extract","avatar_asset_id":"","avatar_url":"","created_at":"...","updated_at":"..."}
```

`Prop`：`{id,book_id,name,description,prompt,prompt_status,source,created_at}`

`Asset`：

```json
{"id":"as_...","book_id":"bk_...","owner_type":"character","owner_id":"ch_...",
 "kind":"character_image",     // character_image | cutout | illustration | narration | prop_image | cover
 "url":"/assets/characters/ch_x/a1.png","path":"...","mime":"image/png",
 "width":1024,"height":1024,"transparent":false,"provider":"wanx",
 "prompt":"...","source_asset_id":"","created_at":"..."}
```

`StoryMemory`：

```json
{"bible":{"theme":"...","age_group":"中班","style":"温暖水彩","moral":"...","tone":"..."},
 "character_state":{"小兔子":{"name":"小兔子","role":"主角","state":"已经收集了三种颜色","last_seen_page":4}},
 "rolling_summary":"前四页发生了什么……",
 "foreshadow":[{"id":"fs_1","setup_page":2,"payoff_page":0,"hint":"口袋里的金叶子","status":"planted"}],
 "last_page_index":4}
```

## 3. 故事生成（SSE）

### `POST /api/books/{id}/generate`

请求：

```json
{"page_count":8,"style":"温暖水彩","extra_instruction":"结尾要有分享",
 "enable_interaction":true,"review_each_page":false,"language":"zh"}
```

响应 `text/event-stream`（注意：POST 流，前端用 `fetch` + `ReadableStream` 解析，
`event:` 行是事件名，`data:` 行是 JSON）：

| 事件 | data | 说明 |
|---|---|---|
| `run_started` | `{run_id, book_id, provider, degraded}` | 开始，前端进入生成态 |
| `outline_ready` | `{outline:{title,synopsis,moral,visual_style,characters_planned,pages:[{index,title,goal,beats,characters}]}}` | 故事大纲 |
| `page_started` | `{index,title}` | 某页开始生成 |
| `page_delta` | `{index,text}` | 该页文案增量（打字机效果） |
| `page_ready` | `{page:Page}` | 该页完成（含插画提示词与角色） |
| `memory_updated` | `{last_page_index,rolling_summary}` | 记忆摘要更新 |
| `review_required` | `{page:Page,pending:[page_id]}` | 仅 `review_each_page=true`：暂停等教师预审 |
| `book_ready` | `{book:Book,pages:[Page],degraded}` | 全部完成 |
| `error` | `{message,recoverable}` | 失败（可恢复时已降级 Mock） |
| `done` | `{}` | 流结束 |

### 逐页预审 / 续写 / 改写

| 方法 | 路径 | 请求 | 说明 |
|---|---|---|---|
| GET | `/api/pages/{page_id}` | - | 单页 |
| PUT | `/api/pages/{page_id}` | `{title?,text?,illustration_prompt?,character_names?,interaction_hint?,status?}` | 教师手动修改，自动 +1 版本、记 `edits` |
| POST | `/api/pages/{page_id}/approve` | `{approved,note?}` | 预审通过/退回 |
| POST | `/api/pages/{page_id}/rewrite` | `{instruction,tone?,keep_characters?}` | LLM 改写本页，返回 `{page,version,provider,degraded}` |
| POST | `/api/pages/{page_id}/continue` | `{instruction?,count?}` | 在本页后续写 N 页，返回 `{pages:[Page],book:Book}` |
| GET | `/api/pages/{page_id}/versions` | - | 版本历史 `[PageVersion]` |
| POST | `/api/pages/{page_id}/rollback` | `{version}` | 回滚到指定版本 |

`PageVersion`：`{id,page_id,version,title,text,illustration_prompt,source,note,created_at}`，
`source ∈ generate|rewrite|continue|manual|rollback`。

响应体：

| 端点 | 响应 |
|---|---|
| `PUT /pages/{id}` | `Page`（版本 +1） |
| `POST /approve` | `StoryReviewOut` `{book_id,page_id,page_index,status,approved,remaining}` |
| `POST /rewrite` | `{page:Page, version:int, provider, degraded}` |
| `POST /continue` | `{pages:[Page], book:Book, provider, degraded}` |
| `POST /rollback` | `Page`（回滚生成的新版本） |
| `GET /versions` | `[PageVersion]` |

**逐页预审的实现约定**：`review_each_page=true` 时流在 `review_required` 后结束，绘本进入
`status=reviewing`；教师对当前页调用 `approve`（或先 `PUT` 修改），然后**再次调用同一个 generate
接口**继续生成下一页，直到最后一页完成、`book.status=ready`。前端据此实现「通过 → 生成下一页」循环。
`review_each_page=false` 时一次流式生成全部页，页面初始状态为 `reviewing`（仍可逐页预审）。

### `GET /api/books/{id}/runs`

最近生成运行：`[{run_id,book_id,status,provider,degraded,started_at,finished_at,page_count,error}]`

## 4. 角色与素材

| 方法 | 路径 | 请求/说明 |
|---|---|---|
| POST | `/api/books/{id}/characters/extract` | `{text?,asset_ids?[],max_characters?}` → `{characters:[Character],props:[Prop],provider,degraded,notes}` |
| GET | `/api/books/{id}/characters` | `[Character]` |
| PUT | `/api/characters/{id}` | 编辑角色卡（字段同 Character 可编辑项） |
| POST | `/api/characters/{id}/prompt/confirm` | `{prompt?,negative_prompt?}` → Character（`prompt_status=confirmed`） |
| POST | `/api/characters/{id}/assets/generate` | `{size?,n?,background?}` → `{assets:[Asset],provider,degraded}`（角色展示图） |
| POST | `/api/assets/{id}/cutout` | `{asset_id,tolerance?,feather?}` → `{asset:Asset,provider}`（透明 PNG，`kind=cutout`） |
| GET | `/api/books/{id}/assets` | `[Asset]` |

上传画面素材（多模态抽取用）：`POST /api/uploads`，`multipart/form-data`：
`file`（png/jpg/webp/gif）+ 可选 `book_id` → `{id,url,mime,bytes,width,height}`。

## 5. 角色扮演对话（RAG）

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/books/{id}/dialogue/sessions` | `{character_id,title?}` → `DialogueSession` |
| GET | `/api/books/{id}/dialogue/sessions` | `[DialogueSession]` |
| GET | `/api/dialogue/sessions/{id}` | `{session, messages:[DialogueMessage]}` |
| POST | `/api/dialogue/sessions/{id}/chat` | **SSE** 流式回复 |
| GET | `/api/dialogue/sessions/{id}/memory` | 滚动记忆快照 |

`DialogueMessage`：

```json
{"id":"dm_...","session_id":"ds_...","role":"character","content":"我最喜欢那片金黄的叶子！",
 "citations":[{"ref_type":"character","ref_id":"ch_...","quote":"喜欢收集叶子","score":0.87}],
 "faithfulness":{"score":0.92,"verdict":"faithful","unsupported_claims":[],
   "checks":[{"name":"人设一致","passed":true,"detail":"..."}],"judge":"rule+llm"},
 "latency_ms":840,"provider":"deepseek-chat","created_at":"..."}
```

`chat` SSE 事件：

| 事件 | data |
|---|---|
| `started` | `{session_id,character_name}` |
| `delta` | `{text}` |
| `citations` | `{citations:[Citation]}` |
| `faithfulness` | `{faithfulness:FaithfulnessReport}` |
| `message` | `{message:DialogueMessage}` |
| `error` / `done` | `{...}` / `{}` |

## 6. 互动页生成

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/books/{id}/interactive/generate` | `{page_id?,kind,requirement?,title?}` → **201** `Interactive`（`kind ∈ tap|drag|quiz|sort|reveal|paint`） |
| GET | `/api/books/{id}/interactive` | `[Interactive]` |
| GET | `/api/interactive/{id}` | `Interactive` |
| PUT | `/api/interactive/{id}` | 教师编辑 `{title?,html?,css?,js?,status?}` |
| GET | `/api/interactive/{id}/preview` | `{id,document,sandbox,bytes}`，`document` 直接塞进 `<iframe sandbox="allow-scripts" srcdoc={document}>` |
| POST | `/api/interactive/{id}/insert` | `{page_id}` → `Interactive`（绑定到绘本页） |

`Interactive`：`{id,book_id,page_id,page_index,title,kind,description,html,css,js,status,provider,degraded,created_at,updated_at}`。
生成约束：单文件、无外链、无网络请求；预览走 sandbox iframe。

## 7. 质量看板 / 评测

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/metrics/overview` | 故事/对话/素材/互动页四组指标 |
| GET | `/api/metrics/traces?kind=&limit=` | 追踪列表（本地 span store，镜像 Langfuse） |
| GET | `/api/metrics/eval/latest` | 最近一次 golden 评测报告；未跑过评测时返回 **404** |
| POST | `/api/metrics/eval/run` | `{dataset?,provider?}` 立即评测（`provider=mock` 可离线跑，约 10s） |
| POST | `/api/training/dataset` | 生成 LoRA 长尾数据集并返回统计 |

`MetricsOverview`：

```json
{"story":{"runs":12,"completed":11,"completion_rate":0.92,"avg_latency_ms":18000,
   "pages_generated":88,"page_review_rate":0.5,"edit_rate":0.14,"rewrite_count":6,"continue_count":2},
 "dialogue":{"sessions":9,"messages":64,"completion_rate":0.98,"faithfulness_avg":0.9,
   "off_character_rate":0.03,"avg_latency_ms":900},
 "assets":{"characters":14,"image_generated":12,"image_success_rate":0.86,
   "cutout_count":10,"cutout_success_rate":0.83,"avg_generation_ms":7200},
 "interactive":{"generated":5,"approved":4,"inserted":3,"generation_success_rate":1.0},
 "provider":"deepseek-chat","degraded":false,"generated_at":"..."}
```

## 8. 动态绘本配音（旁白/角色音色）

按页（旁白 + 角色台词）合成配音，发布为 `assets.kind="narration"`；放映厅与导出视频共用同一套音频。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/narration/voices` | 音色目录：`{narrator_voices, character_voices, default_narrator, provider}` |
| GET | `/api/books/{id}/narration` | 现有配音：`{book_id, narrator_voice, voice_map, pages:[{page_id,page_index,url,duration,speakers,cached}], cached}` |
| POST | `/api/books/{id}/narration` | 按选定音色生成/重配：`{narrator_voice?, character_voices?, page_ids?, force?}` → 同上结果 + `generated/cached/degraded/reason` |

- 音色 id：`Cherry/Serena/Chelsie/Jada/Sunny`（女声）、`Ethan/Dylan/Peter`（男声）；`narrator_voice` 留空用 `Chelsie`。
- 角色音色由 `storycast.narration.build_voice_map` 按角色姓名/属性关键词确定性映射，同页不撞音；`character_voices` 可覆盖。
- 段落级缓存：`sha256(voice+text)`，改一句只重合成该句；页级签名（音色映射 hash）不变时整本直接命中。
- 未配置 DashScope Key 时返回 503；单页合成失败时 `degraded=true` 并给出 `reason`，成功页照常返回。
- 放映厅读取 `assets.kind="narration"` 自动播放；`?` 无需缓存参数（文件名带音色签名）。

## 9. 页面动效（图生视频 / 本地循环动效）

把某一页插画变成 3-5 秒无声循环 MP4，播放器用 `<video autoplay muted loop playsinline>` 播放，
旁白/角色配音仍走独立音轨。

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/animate/status` | provider 状态：`{name, model, mode, degraded, reason}` |
| POST | `/api/pages/{page_id}/animate` | `{prompt?, duration?, force?}` → `AnimateResult` |

`AnimateResult`：

```json
{"asset": {"id":"as_...","kind":"page_video","url":"/assets/videos/<book>/page-04-<hash>.mp4",
           "mime":"video/mp4","width":1280,"height":720,"provider":"local-kenburns"},
 "provider":"local-kenburns",           // local-kenburns | wanx-i2v
 "degraded": true,
 "reason":"页插画为本地素材，图生视频 API 需要公网 URL；已用本地 Ken Burns 循环动效兜底",
 "duration": 4.0, "reused": false}
```

- `VIDEO_MODE=auto|real|mock`、`VIDEO_PROVIDER=auto|kling|dashscope`；
  - **Kling**（`VIDEO_PROVIDER=kling`）：`POST /image-to-video/kling-2.6`，首帧支持 **base64**（无需公网 URL），
    异步任务用 `GET /tasks?task_ids=` 轮询，成功后下载 mp4 转存为 `page_video`；
  - 万相 i2v（`dashscope`）：需要页插画为公网 URL；
  - 失败时 auto 模式自动降级本地 Ken Burns，并在 `reason` 里返回真实错误（如余额不足）；
- 本地动效：Pillow 渲染 ping-pong Ken Burns（首尾帧一致）→ FFmpeg H.264，无声、可无缝循环；
- 缓存键 = 页 + 提示词 + 时长 + 源图 mtime；`reused=true` 表示直接复用；
- 错误语义：页不存在 404；无插画 400；`VIDEO_MODE=real` 但无公网图/Key 时 503。

## 10. 角色舞台（角色行动 + 角色说话）

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/books/{book_id}/stage` | 每页登场角色：`{cutout_url, voice, lines[], catchphrase}`，含页插画/动效 URL |
| POST | `/api/characters/{character_id}/speak` | `{text}` → `{url, voice, duration}`，用角色分配音色 TTS（按 text+voice 缓存） |
| GET | `/api/books/{book_id}/voices` | 角色音色设置：每个角色的当前/默认音色 + 旁白音色 + 可选音色目录 |
| PUT | `/api/books/{book_id}/character-voices` | `{voices:{character_id:voice}, narrator_voice?}` 保存；持久化到 `book_voices`，stage/speak/配音生成都会读取 |

- 角色台词来自页文案的引号句，按 `split_narration` 的说话人归属；同一页多个角色各拿各的台词；
- 音色来自 `build_voice_map`（旁白单独一路，主角按性别用孩童音，同页不撞音）；
- 前端把 `cutout_url` 作为透明精灵叠加在插画/动效上，Motion 负责入场、待机浮动、点击反馈；
  点击角色时播放该角色语音并显示气泡，旁白暂停、说完恢复；
- 返回 404（角色不存在、绘本不存在）/ 400（空台词、角色不属于该绘本、未知音色）/ 503（未配置 DashScope Key）；
- 角色音色保存后，`GET /stage`、`POST /speak` 与 `POST /narration` 都按新音色工作；放映厅里改音色会自动重配整本配音。

## 11. 前端接入要点

1. 开发期 `vite.config.ts` 把 `/api`、`/assets` 代理到 `http://127.0.0.1:8000`；
2. SSE 统一封装：`fetch(url, {method:"POST"})` 读 `response.body`，按 `\n\n` 切帧，解析 `event:` / `data:`；
3. 互动页 `iframe` 必须 `sandbox="allow-scripts"`，不要 `allow-same-origin`；
4. 抠图/生图是慢接口（数秒），按钮进入 loading 并显示 provider 与 degraded 标识；
5. 所有列表按 `created_at` 倒序，绘本页按 `index` 正序。
