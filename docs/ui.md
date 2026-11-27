# StoryCast 教师端 UI 说明

> React 19 + TypeScript + Vite 7，手写 CSS（无 UI 框架、无外部字体/CDN、无图片依赖，离线可跑）。
> 唯一接口契约：`docs/api.md`；产品契约：`docs/contracts.md` §8。

## 1. 目录与启动

```
frontend/
├─ index.html                 标题 / 内联 SVG favicon（无外部资源）
├─ package.json               仅 react/react-dom 运行时依赖
├─ vite.config.ts             /api、/assets 代理到 http://127.0.0.1:8000
├─ tsconfig.json              strict + noUnusedLocals
├─ pnpm-workspace.yaml        allowBuilds: esbuild（pnpm 12 默认阻止依赖构建脚本）
└─ src/
   ├─ main.tsx                StrictMode + createRoot
   ├─ App.tsx                 全局外壳/工作区路由/当前绘本/localStorage 恢复
   ├─ styles.css              绘本风设计系统 + 所有工作区样式（约 2900 行）
   ├─ types.ts                与 docs/api.md 一一对应的类型与中文枚举
   ├─ utils.ts                类名/时间/百分比/素材地址/列表合并
   ├─ api/client.ts           fetch 封装 + POST SSE 解析 + multipart 上传
   ├─ hooks/
   │  ├─ useAsyncData.ts      loading / error / reload / AbortController
   │  ├─ useToasts.ts         全局 Toast 队列
   │  ├─ useBookOptions.ts    跨工作区「课程 → 绘本」选项
   │  └─ useElapsedSeconds.ts 慢接口计时（生图/抠图/评测/建数据集）
   └─ components/
      ├─ BrandBar.tsx         品牌 + /api/health 状态胶囊 + 五工作区导航 + 当前绘本
      ├─ Toast.tsx / Modal.tsx / ui.tsx（徽章/空态/骨架/进度/仪表/分段器）
      ├─ BookPicker.tsx       跨工坊绘本选择器（按课程分组）
      ├─ CourseLibrary.tsx    课程库
      ├─ BookWorkbench.tsx    绘本工作台（SSE 生成/预审循环/三栏）
      ├─ PageCard.tsx         页卡（预审/编辑/改写/续写/版本入口）
      ├─ WorkbenchSide.tsx    大纲 / 跨页记忆 / 互动页（含 iframe 沙箱预览）
      ├─ VersionDrawer.tsx    版本历史 + 回滚
      ├─ CharacterStudio.tsx  角色工坊
      ├─ DialogueStage.tsx    对话舞台 + 投屏模式
      └─ QualityBoard.tsx     质量看板 / 评测 / 微调数据集
```

```bash
cd frontend
pnpm install          # 首次安装（pnpm 12 需要 pnpm-workspace.yaml 放行 esbuild 构建）
pnpm dev              # http://localhost:5173，/api 代理到 127.0.0.1:8000
pnpm build            # tsc --noEmit && vite build → dist/
```

后端启动后访问 http://127.0.0.1:8000 时会直接托管 `frontend/dist`（同源，无需代理）。

## 2. 视觉与布局

- **配色**：奶油底 `#fbf5ea`、纸面 `#fffdf7`、赭石橙 `#c87f42`、森绿 `#2f6152`、陶土红 `#b25f4a`；
  正文墨色 `#332c22`，描边 `#e9dcc7`。背景叠加两处极淡径向渐变，形成纸张暖光。
- **字体**：系统字体栈；标题/绘本正文使用本机衬线栈（Noto Serif SC / Songti SC / STSong / SimSun），
  离线、无网络请求。
- **形状**：16px 主圆角、10px 控件圆角、6% 透明度柔和阴影；卡片 1px 细边。
- **主布局宽度**：`1280–1600px` 三栏可用。绘本工作台 `218px | 1fr | 356px`，
  对话舞台 `262px | 1fr | 360px`；≤1240px 右栏换行成 3/2 列，≤1080px 单列堆叠。
- **微交互**：骨架流光、Toast 滑入、SSE 时间线逐条出现、流式文本闪烁光标、生图/抠图慢接口秒表。

## 3. 全局外壳（`components/BrandBar.tsx`）

| 区域 | 内容 |
|---|---|
| 品牌 | 「StoryCast · 幼师 AI 绘本工坊」+ 一句产品副标题；内联 CSS 书本图标 |
| 健康胶囊 | `GET /api/health`：`ok` 且无 provider 降级 → 绿色「真实模型 · <llm.model>」；`status=degraded` / 任一 `*.degraded` / `offline` → 琥珀色「已降级离线示例」；请求失败 → 红色「后端未连接 · 点击重试」。悬停 title 展示 LLM/图像/向量 model+mode+降级原因、db_path、checks；点击刷新。 |
| 工作区导航 | 课程库 / 绘本工作台 / 角色工坊 / 对话舞台 / 质量看板；需要绘本的工作区在未选绘本时会提示并回到课程库。 |
| 当前绘本 | 显示书名 + `book.status` 徽章 + 「更换」；从 localStorage 恢复上次选择（刷新不丢上下文）。 |
| 全局 Toast | success / error / info，4.2s / 7s 自动消失，可手动关闭。 |

`App.tsx` 负责：health、courses 拉取，`activeBook` 状态，工作区切换，课程库新建后刷新。

## 4. 工作区结构

### 4.1 课程库（`CourseLibrary`）

- **页头**：标题、说明、统计（课程数 / 绘本数 / 领域数 / 已有绘本课程数）、「＋ 新建课程」。
- **课程卡片网格**（`auto-fill minmax(310px,1fr)`）：按领域配色的封面（emoji + 纯 CSS 渐变）、
  领域·年龄段徽章、主题词、简介、绘本数、更新时间；操作「绘本（n）」「＋ 建绘本」。
- **展开绘本**：按需 `GET /api/courses/{id}/books`，展示书名/画风/`page_ready_count/page_count`/角色数/
  状态徽章与「进入工作台 →」；空态直接引导「建第一本绘本」。
- **新建课程模态框**：课程名*、领域、年龄段、主题词、简介、原始素材（`POST /api/courses`）。
- **建绘本模态框**：书名（留空自动）、画风（温暖水彩/国风剪纸/蜡笔手绘/3D 卡通）、页数 3–16、
  补充要求（`POST /api/courses/{id}/books`）；创建后自动展开并刷新列表。
- 每次加载均有骨架屏 / 错误重试 / 空态。

### 4.2 绘本工作台（`BookWorkbench`，核心）

三栏布局：左侧页列表、中间页卡与生成、右侧故事资产；页头含书名、画风、状态徽章、进度与快捷入口。

**顶部生成面板**
- 表单：页数（3–16）、画风、补充要求、`生成互动点`、`逐页预审` 开关；
- 按钮：`开始生成故事 / 重新生成故事`、运行中显示 `停止`、逐页预审模式下额外显示 `生成下一页 →`；
- `POST /api/books/{id}/generate` 走 **POST SSE**，逐帧解析后：
  - 时间线：`run_started`（provider / degraded）→ `outline_ready` → `page_started` / `page_delta` /
    `page_ready` → `memory_updated` → `review_required` → `book_ready` → `done`；
  - 逐帧渲染「开始 / 完成 / 记忆更新 / 待预审 / 全书完成」条目，附事件名与时钟；
  - `page_delta` 增量进入流式卡片（打字机 + 光标）；
  - 运行中显示 provider/degraded 徽章与秒表；`停止` 通过 AbortController 中断；
  - 流结束自动刷新 `GET /api/books/{id}`，保持服务端真值。

**逐页预审循环**（`review_each_page=true`）
- 实测后端行为：`page_ready` 后发 `review_required`，页面状态 `reviewing`，SSE 以 `done` 结束。
- 因此 UI 在流结束后固定显示琥珀色预审横幅：`通过` / `退回（可填原因）` + `生成下一页 →`；
  通过/退回调用 `POST /api/pages/{id}/approve`，再对最后一页调用
  `POST /api/pages/{id}/continue {count:1}` 生成下一页，形成「生成 → 预审 → 下一页」的循环，
  直到教师主动结束或页数满足。
- 普通模式（`review_each_page=false`）一次性生成全书，`book_ready` 后展示完成时间线。

**左侧页列表**
- 页码徽章、状态点（pending 灰 / reviewing 琥珀 / approved 绿）、标题、`v{version}`、状态文字；
- 当前流式生成的页显示省略高亮；下方「预审进度」统计已通过 / 预审中 / 待审核。

**中间页卡（`PageCard`）**
- 页头：第 N 页、标题、`PageStatusBadge`、`v{version}`；
- 正文（衬线体，首字下沉）、插画提示词块（虚线上框）、角色 chips、互动点 chip、更新时间；
- 操作：
  - `预审通过` / `退回`（退回可填备注）→ `POST /api/pages/{id}/approve`；
  - `手动编辑`：标题 / 正文 / 插画提示词 / 角色（、分隔）/ 互动点 → `PUT /api/pages/{id}`（版本 +1）；
  - `改写`：要求*、语气（温暖/幽默/悬疑/诗意/保持原语气）、保持角色 → `POST /api/pages/{id}/rewrite`，
    成功提示返回的 version / provider / degraded；
  - `续写`：页数 1–4 + 要求 → `POST /api/pages/{id}/continue`，返回新增页；
  - `版本历史`：右侧抽屉列出全部版本（version/source/标题/正文/插画/时间），两步确认后
    `POST /api/pages/{id}/rollback`。
- 无页时为空态，引导先生成故事。所有请求均有按钮级 loading 与 toast。

**右侧三块面板（`WorkbenchSide`）**
1. **故事大纲**：来自 `outline_ready`（标题/梗概/画风/寓意/计划角色 + 逐页 goal/beats/角色），
   点击任一页跳转页卡；无大纲时展示 book.synopsis + memory.bible 摘要与提示。
2. **跨页记忆快照**：`memory.bible` 键值、`rolling_summary`、`character_state`（名字/定位/状态/最后出现页）、
   `foreshadow`（埋下页 / 回收页 / 状态：待回收 / 已回收 / 已丢弃）。
3. **互动页**：类型（点击/拖拽/问答/分类/翻翻/涂色）、关联页、补充要求 →
   `POST /api/books/{id}/interactive/generate`（慢接口，显示秒表与 provider/degraded）；
   列表展示标题/类型/状态/绑定页；`沙箱预览` 调 `GET /api/interactive/{id}/preview`，
   在模态框中渲染 **`<iframe sandbox="allow-scripts" srcdoc={document}>`**（无 allow-same-origin）；
   `插入到当前页` → `POST /api/interactive/{id}/insert`。

### 4.3 角色工坊（`CharacterStudio`）

- 顶栏：当前绘本选择器（按课程分组）、回工作台。
- **抽取面板**：补充文本（≤8000）、最多角色数 1–8、上传画面素材
  （`POST /api/uploads` multipart，可多张缩略图/移除）→
  `POST /api/books/{id}/characters/extract {text, asset_ids, max_characters}`；
  展示 provider / degraded / notes（多模态不可用时的降级说明）。
- **角色卡网格**：头像（有则显示素材，无则色板底色 + 名字缩写）、名字、定位/物种/性别/年龄、
  Prompt 状态徽章（待确认/已确认）、口头禅引用块、性格/外貌摘要、色板色块、关系 chips、Prompt 摘要；
  操作：
  - `编辑卡`：名字/定位/物种/性别/年龄/色板/外貌/性格/口头禅/目标/Prompt/Negative →
    `PUT /api/characters/{id}`；
  - `确认 Prompt`：弹窗编辑 prompt/negative → `POST /api/characters/{id}/prompt/confirm`；
  - `AIGC 生图`（慢接口）：`POST /api/characters/{id}/assets/generate`，按钮内秒表，
    完成 toast 标注「真实模型 / 已降级离线示例」与 provider；
  - `一键抠图`（慢接口）：取该角色最新 `character_image` 资产 →
    `POST /api/assets/{id}/cutout`，完成后弹出**棋盘格透明底预览**。
- **素材库**：全部资产网格（`GET /api/books/{id}/assets`），`cutout`/`transparent` 使用棋盘格底，
  展示类型、尺寸、provider；点击看大图 + prompt + 路径。
- **道具列表**：名称、描述、Prompt 摘要、Prompt 状态、创建时间。

### 4.4 对话舞台（`DialogueStage`）

- 顶栏：绘本选择器、`投屏模式`、回工作台。
- **左栏会话列表**：头像/角色名/轮数/更新时间/摘要，当前会话高亮；底部「开启新会话」：
  选角色（来自 book.characters）+ 标题 → `POST /api/books/{id}/dialogue/sessions`。
- **中间聊天区**：`GET /api/dialogue/sessions/{id}` 载入历史；气泡流式渲染
  （`POST /api/dialogue/sessions/{id}/chat` SSE：`started → delta → citations → faithfulness → message → done`）；
  发送后先插入教师气泡 + 流式角色气泡，`message` 事件落定并选中该条；`停止` 可中断；
  快捷提问 chips（5 个通用问题）；Enter 发送 / Shift+Enter 换行。
- **右栏引用依据**：点击任意角色气泡查看该条 `citations`（ref_type / ref_id / quote / score + 进度条）。
- **右栏忠实度**：圆环仪表（score + verdict：忠实人设 / 轻微漂移 / 明显跳脱）、judge、延迟、provider、
  逐项 checks（✓/✕ + 说明）、`unsupported_claims` 无依据声明列表。
- **投屏模式**：全屏暗底（森绿/赭石光晕）+ 超大衬线字气泡，老师/角色分侧；Esc 或按钮退出；
  流式回复也在投屏中实时增长。

### 4.5 质量看板（`QualityBoard`）

- **指标总览**：`GET /api/metrics/overview`，四组卡片：
  - 故事：完成率、平均耗时、生成页数、页预审率、教师编辑率、改写/续写次数；
  - 对话：完成率、平均忠实度、角色跳脱率、消息数、平均延迟；
  - 素材：生图/抠图成功率与数量、平均生成耗时；
  - 互动页：生成成功率、已通过、已插入。
  provider / degraded / generated_at 徽章可见。
- **运行追踪**：`GET /api/metrics/traces?kind=&limit=80`，类型筛选（全部/故事/角色/对话/互动页/评测），
  表格列：时间/链路/类型/状态/耗时/provider/降级/book；空态引导先跑一次生成。
- **最近评测**：`GET /api/metrics/eval/latest`（404 视为「还没有报告」空态）；报告展示 run_id、
  数据集、provider、时间、指标卡与样例表；`运行评测` → `POST /api/metrics/eval/run`（慢接口秒表），
  完成后直接展示本次结果。
- **微调数据集**：`构建微调数据集` → `POST /api/training/dataset`，展示输出路径、样本数、
  长尾样本数、标签、备注。

## 5. 数据接入约定

- `src/api/client.ts` 统一 `fetch`：非 2xx 解析 `{code, detail}` → `ApiError`；网络错误提示后端地址。
- **SSE**：`fetch` + `ReadableStream`，按 `\n\n` 切帧，解析 `event:` / `data:`（多行 data 拼接），
  `POST` 流用于故事生成与对话；AbortSignal 支持「停止」。
- 类型与 `docs/api.md` 字段一一对应；`degraded`、`mode`、`provider` 在每个相关界面可见。
- 每个请求都有 loading / 空态 / 失败重试；慢接口（生图、抠图、互动页生成、评测、数据集、抽取）
  显示运行中秒表；`useElapsedSeconds` 统一计时。
- 互动页预览强制 `sandbox="allow-scripts"`，不加载 `allow-same-origin`，脚本与教师端隔离。

## 6. 3 分钟演示动线

> 前提：`cd backend && python -m uvicorn storycast.api.app:app --port 8000`；
> 前端 `cd frontend && pnpm dev` 打开 http://localhost:5173。
> 若未配置真实模型 Key，顶部胶囊会显示「已降级离线示例」，全链路仍可完整跑通（Mock 确定性产出）。

| 时间 | 工作区 | 操作与看点 |
|---|---|---|
| 0:00–0:20 | 课程库 | 展示 5 门种子课程卡片（主题/领域/年龄段/绘本数）；点「＋ 新建课程」填「秋天的颜色 · 语言 · 中班」创建；在卡片上「＋ 建绘本」（温暖水彩 / 8 页），展开后「进入工作台」。 |
| 0:20–0:55 | 绘本工作台 | 顶部确认页数/画风/补充要求，开启「逐页预审」→「开始生成故事」：右侧时间线实时滚动 outline_ready → page_started/page_delta/page_ready → memory_updated → review_required；中间流式正文打字机；右栏大纲与跨页记忆随之出现。 |
| 0:55–1:20 | 绘本工作台 | 预审横幅点「通过」→「生成下一页 →」循环一页；在页卡上演示「退回（备注）」「手动编辑」保存 v+1、「改写」（温暖）与「版本历史 → 回滚」；右栏互动页选「点击」生成 → 沙箱预览树叶互动 → 插入到当前页。 |
| 1:20–1:45 | 角色工坊 | 「抽取角色」（可上传一张画面素材）→ 角色卡出现；「确认 Prompt」→「AIGC 生图」（秒表 + provider/降级标识）→「一键抠图」展示棋盘格透明底；素材库与道具列表可见。 |
| 1:45–2:20 | 对话舞台 | 选角色「开始对话」→ 快捷 chip 提问，流式回复逐字出现；点击回复查看右栏引用依据（ref_type/quote/score）与忠实度圆环 + checks + 无依据声明；点「投屏模式」切换全屏大字，Esc 退出。 |
| 2:20–2:50 | 质量看板 | 四组指标卡（故事/对话/素材/互动页）展示刚才的链路数据；追踪列表按类型筛选；「运行评测」展示 golden 指标与样例；「构建微调数据集」展示样本数/长尾样本/标签。 |
| 2:50–3:00 | 全局 | 回课程库；顶部健康胶囊展示真实模型或降级原因；Toast 记录全流程操作。 |

## 7. 联调状态（截至交付）

**已与本地后端真实联调通过**（mock provider 下逐端点验证请求/响应形状）：

- `GET /api/health`、`GET/POST/DELETE /api/courses`、`GET/POST /api/courses/{id}/books`、`GET /api/books/{id}`；
- `POST /api/books/{id}/generate`（POST SSE，事件名与 data 字段逐一核对）；
- `GET /api/pages/{id}`、`PUT /api/pages/{id}`、`POST /api/pages/{id}/approve`、`/rewrite`、`/continue`、
  `/versions`、`/rollback`；
- `POST /api/books/{id}/characters/extract`、`PUT /api/characters/{id}`、`POST /api/characters/{id}/prompt/confirm`、
  `POST /api/characters/{id}/assets/generate`、`POST /api/assets/{id}/cutout`、`GET /api/books/{id}/assets`；
- `POST /api/books/{id}/interactive/generate`、`GET /api/interactive/{id}/preview`、`POST /api/interactive/{id}/insert`；
- `GET/POST /api/books/{id}/dialogue/sessions`、`GET /api/dialogue/sessions/{id}`、
  `POST /api/dialogue/sessions/{id}/chat`（SSE）、`GET .../memory`；
- `GET /api/metrics/overview`、`GET /api/metrics/traces`、`POST /api/metrics/eval/run`、
  `POST /api/training/dataset`；`GET /api/metrics/eval/latest` 无报告时 404（UI 显示空态）。

**未逐条联调 / 已知风险**

- `POST /api/uploads`（multipart 上传）：前端使用标准 `FormData`，后端路由已存在，但本轮联调环境
  未完成一次真实上传验证；失败时抽取面板会 toast 错误且不阻塞纯文本抽取。
- 逐页预审的「生成下一页」采用契约内的 `POST /api/pages/{id}/continue` 实现（`docs/api.md` 未定义
  独立的续跑 SSE 端点）；若后端后续提供 resume 接口，可在 `BookWorkbench.generateNextPage` 一处替换。
- `docs/api.md` 约定 id 前缀 `cr_/bk_/pg_`，实测后端返回 `co_/bo_/pa_` 等；前端把 id 当不透明字符串，
  不影响功能，建议 Lead 统一文档或后端。
- 真实模型（非 mock）模式下的长耗时/降级行为依赖后端 `auto` 策略；前端已有秒表与 degraded 标识。

## 动态绘本放映厅（StoryPlayer）

绘本工作台的「▶ 动态绘本」入口打开全屏放映厅（`frontend/src/components/StoryPlayer.tsx`）：

- **一节一块**：每页一节，底部胶片条点哪节放哪节；`layoutId` 指示当前块，`AnimatePresence` 做方向感知转场；
- **画面**：插画 Ken Burns 推拉（Motion `animate` 的 scale/x/y 关键帧），无插画时降级为角色头像/色块；
- **文字**：按句切分后 stagger 逐句浮现；标题上浮、角色 chips 与互动点延迟出现；
- **配音**：优先播放 `assets.kind="narration"`（按页/按角色 TTS 合成，见 `scripts/book_video.py`），
  无配音素材时退回 Web Speech API；播放进度条与旁白同步，暂停即暂停；
- **课堂控制**：连播全片 / 单节播放、字幕开关、投屏大字、键盘（空格/←→/Esc）；
- **无障碍**：`useReducedMotion` 下关闭 Ken Burns 与位移，只保留淡入。

导出的分节 mp4 与放映厅使用同一套分节、同一套插画与配音，课堂投屏和离线分发保持一致。

### 旁白音色切换（配音）

控制栏的「旁白音色」下拉来自 `GET /api/narration/voices`（7 种旁白），当前值从
`GET /api/books/{id}/narration` 读取（教师手动改过后存 localStorage，优先保留）；
切换会调用 `POST /api/books/{id}/narration {narrator_voice}`，返回后把整本 `narration` 素材 URL
热替换进播放器（文件名含音色签名，天然绕过浏览器缓存），并刷新每节时长。
播放器同时展示角色音色映射：「配音：旁白 Serena · 壮壮 Cherry · 小兔 Chelsie · 小猴 Peter」；
无配音素材或接口失败时自动退回浏览器语音合成，并在控制栏提示错误。

## 页面动起来（图生视频 / 本地循环动效）

播放器控制栏的「🎬 让本页动起来」把当前页插画变成 **3-5 秒无声循环视频**，前端用
`<video autoplay muted loop playsinline>` 替换 `<img>`；旁白仍由独立音轨播放，所以视频本身静音。

- **接口**：`POST /api/pages/{page_id}/animate {prompt?, duration?, force?}` →
  `{asset(kind=page_video), provider, degraded, reason, duration, reused}`
- **provider**：
  - `wanx-i2v`：DashScope 图生视频异步任务（可换 Kling / Runway / SeaArt），需要页插画是**公网 URL**；
    未配置 Key 或图片为本地 `/assets` 时自动降级；
  - `local-kenburns`：本地 Pillow + FFmpeg 渲染 ping-pong 缓慢推拉（首尾帧一致，可无缝循环），
    3-5 秒无声 mp4，零成本、离线可用。
- **缓存**：按「页 + 提示词 + 时长 + 源图 mtime」哈希，重复点击直接复用。
- **播放器**：已有 page_video 素材自动播放动效；新生成后热替换。降级原因会以提示文字显示（不静默）。

> 说明：本机演示用本地动效兜底，因为素材是本地 `/assets`、且未配置可灵/Runway 的 Key；
> 真实图生视频只需把 provider seam 指向对应 API 并把插画上传到 OSS/公网 URL。

### 角色舞台：角色能行动、能说话

这一层不依赖 AI 视频 API：**一键抠图（已有能力）→ Motion 精灵编排 → 角色专属音色 TTS**。

- 播放器读取 `GET /api/books/{id}/stage`：每页返回登场的抠图角色（`cutout_url`）、角色在这页的台词、
  以及该角色分配到的音色（与旁白音色分开）；
- 角色以透明 PNG 叠加在页面上，入场有弹簧动画，待机时轻微上下浮动/摇摆；点击角色：
  停住当前旁白 → `POST /api/characters/{id}/speak {text}` 用**角色自己的音色**合成台词（按句缓存）
  → 播放 + 弹出对话气泡 → 说完恢复播放；
- 不采用 Lottie/Rive 的原因：每页手工分层成本太高；而“抠图 + 代码驱动位移/浮动/点击反馈”
  零额外美术成本，批量绘本也能跑。真需要精细嘴型时，可对个别页接入 Lottie/Rive，舞台层不用改。


### 角色音色（🎚 角色音色面板）

控制栏「🎚 角色音色」打开面板，按角色逐个选音色（8 种，含性别/风格说明）。选择后：

1. `PUT /api/books/{id}/character-voices` 持久化到 `book_voices`；
2. 自动调用 `POST /api/books/{id}/narration` 按新音色重配整本配音，并热替换播放器音轨；
3. 刷新 `/stage`，之后点角色说话立即使用新音色（其气泡/台词同步）。

旁白音色仍在「旁白音色」下拉里单独选，两者互不覆盖；「配音：…」一行实时显示当前全部角色音色映射。
