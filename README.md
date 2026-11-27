# StoryCast · 幼师 AI 绘本工坊

> 从课程主题出发，生成**整本绘本故事**，把角色**抠成透明素材**，让角色**开口和学生对话**，
> 再把一页变成**可投屏的互动页**——故事、角色、互动页共用一套课程数据，老师不用在几个工具之间倒素材。

![status](https://img.shields.io/badge/status-runnable-success) ![python](https://img.shields.io/badge/python-3.11%2B-blue) ![react](https://img.shields.io/badge/react-19-61dafb) ![tests](https://img.shields.io/badge/backend%20tests-159%20passed-brightgreen) ![offline](https://img.shields.io/badge/offline-mock%20first-9cf)

**核心承诺**

- 长文本可控：大纲驱动 + 跨页记忆（设定/摘要/角色状态/伏笔），支持**逐页预审、续写、改写、版本回滚**；
- 角色可复用：LLM 抽取角色卡 → 教师确认 Prompt → AIGC 生图 → **一键抠图**得到透明底素材；
- 对话不跳脱：RAG 检索人设与情节，回复带**引用依据 + 忠实度评分**，可开进投屏课；
- 多模态闭环：LLM 直接生成互动页 HTML/JS，沙箱预览、按需插入绘本页；
- 效果可度量：本地追踪 + 可选 Langfuse，完成率 / 忠实度 / 修改率进看板，长尾问题进 LoRA 数据集。

**双模运行**：真实模型（DeepSeek / 通义万相 / DashScope embedding）与离线 Mock 可一键切换；
真实调用失败自动降级 Mock 并如实标记 `degraded`，演示永远不会挂。

---

## 为什么做这个项目

老师给课程配绘本，实际要干四件事：写故事、画角色、做课堂互动、把角色形象带进课堂。四件事分在四个工具里，
素材反复导，角色形象还容易前后不一致；通用大模型能写故事，但几十页的绘本会出现：

- 第 6 页忘了第 2 页埋的伏笔，角色忽然消失、两个角色被合并；
- 角色对话编造设定里没有的情节，"人设崩塌"；
- 生成的互动页依赖外部资源，投屏打不开；
- 生成完就结束，没有完成率、忠实度、修改率，无法迭代。

StoryCast 把这件事拆成四条**可干预、可度量**的链路，并在数据模型上统一到 `course → book`：

```
课程主题 ──► 故事长文（分页/预审/版本/记忆）
                ├──► 角色素材（抽取/Prompt 确认/生图/抠图）
                │        └──► 角色对话（RAG + 忠实度）
                └──► 互动页（HTML/JS + 沙箱预览 + 插入）
```

---

## 功能一览

| 模块 | 能力 |
|---|---|
| 故事长文生成 | 主题/年龄段/页数/画风 → 故事大纲 → 逐页文案（含插画提示词、角色、互动点）；SSE 流式进度 |
| 跨页记忆 | 全局设定（bible）+ 滚动摘要 + 角色当前状态 + 伏笔台账；每页生成注入记忆块，跨页不矛盾 |
| 逐页预审 | 一次生成一页、教师通过/退回后继续下一页；全部通过后绘本进入 ready |
| 改写 / 续写 | 带指令的 LLM 改写（保留角色与上下文）；任意页后插入 N 页并自动重排页码 |
| 版本管理 | 每次生成/改写/续写/手动修改都落版本；回滚 = 生成新版本，历史可审计 |
| 角色抽取 | 从故事全文（+ 教师上传画面）抽取角色与道具，按书去重；VLM 不可用时用画面主色/构图做降级上下文并如实说明 |
| Prompt 确认门 | 教师确认/微调生图 Prompt 后才允许 AIGC，避免浪费额度、形象跑偏 |
| AIGC 角色图 | 通义万相异步生图（缓存命中不重复计费）；无 Key 自动降级离线 SVG 角色画师 |
| 一键抠图 | 四边 flood fill + 羽化 + 裁切 → 透明底 PNG；已透明素材直接复用 |
| 角色扮演对话 | 每角色独立 RAG 索引（设定/性格/关系/情节/台词），混合检索 + 会话记忆 + 流式回复 |
| 忠实度审计 | 规则（人设/依据/无编造实体/状态一致）+ LLM 评审合成评分与结论；严格模式无依据先追问 |
| 动态绘本课堂 | 按页/按角色 TTS 配音（旁白 + 角色音色）、页级缓存增量重生成、FFmpeg 合成 720p 分节视频 |
| 分节放映厅 | React + Motion「一节一块」播放器：胶片条任选一节、任意页起播、连播/单节、字幕、投屏大字 |
| 互动页生成 | LLM 生成自包含 HTML/CSS/JS（6 种玩法），安全清洗 + 沙箱 iframe 预览 + 插入绘本页 |
| 质量看板 | 故事完成率/耗时/预审率/修改率、对话忠实度、素材与互动页成功率、追踪列表、评测重跑 |
| 微调数据 | 角色识别指令数据集（含漏角色/角色合并/别名/关系混淆长尾）+ QLoRA 训练脚本 + 抽取 F1 评测 |

---

## 架构

```mermaid
flowchart LR
    UI[React 19 教师端] --> API[FastAPI + SSE]
    API --> DB[(SQLite WAL)]
    API --> FS[/assets 素材/]
    API --> LLM[LLM<br/>DeepSeek / Mock]
    API --> IMG[生图<br/>通义万相 / SVG]
    API --> EMB[Embedding<br/>DashScope / hash]
    API --> TR[Trace<br/>本地 span + JSONL]
    TR -.可选.-> LF[Langfuse]
```

设计细节（记忆分区、混合检索、忠实度公式、降级矩阵、数据模型、选型权衡）见
[docs/architecture.md](docs/architecture.md)，接口/SSE 契约见 [docs/api.md](docs/api.md)。

---

## 界面预览

| 课程库 | 绘本工作台（生成 + 逐页预审） |
|---|---|
| ![课程库](docs/assets/courses.png) | ![工作台](docs/assets/workbench.png) |

| 角色工坊（抽取 / 确认 Prompt / 生图 / 抠图） | 角色对话舞台（引用 + 忠实度） |
|---|---|
| ![角色工坊](docs/assets/characters.png) | ![对话舞台](docs/assets/dialogue.png) |

| 质量看板 | 互动页沙箱预览 |
|---|---|
| ![质量看板](docs/assets/metrics.png) | ![互动页](docs/assets/interactive.png) |

---

## 绘本成品（导出 PDF）

生成的故事 + 每页插画提示词可以渲染成一本真正可翻的绘本 PDF（插画、标题、正文、页码），
由 `scripts/book_preview.py` 完成：逐页调用 AIGC 生图（通义万相 / 离线降级），
带上角色外貌设定做跨页一致性约束，再排版成 A4 绘本页。

```powershell
python scripts/book_preview.py --book-id <book_id>   # -> docs/assets/storybook.pdf
```

示例《秋天的颜色·绘本》（8 页，真实模型生成）：

[📕 打开完整 PDF 绘本](docs/assets/storybook.pdf)

| 第 1–4 页 | 第 5–8 页 |
|---|---|
| ![绘本 1-4](docs/assets/storybook-pages-1-4.jpg) | ![绘本 5-8](docs/assets/storybook-pages-5-8.jpg) |

故事线：小兔子想知道秋天是什么颜色 → 问枫树爷爷（红）、银杏姐姐（黄）、稻田叔叔（橙）
→ 发现秋天是彩色的 → 用妈妈给的红色毛线把叶子串成小书 → 送给妈妈。
插画由通义万相逐页生成，角色形象用「主角外貌设定 + 重复描述」做一致性约束；
无参考图约束下仍有轻微画风漂移（第 6 页），生产上可换 IP-Adapter / 参考图方案。

---

## 技术栈

| 层 | 选型 |
|---|---|
| 后端 | Python 3.11+ / FastAPI / Pydantic v2 / SSE（`StreamingResponse`） |
| 存储 | SQLite（WAL，stdlib `sqlite3`，通用仓储 + JSON 列） |
| 前端 | React 19 + TypeScript + Vite + Motion（动画），手写 CSS（无 UI 框架、无外链资源） |
| 生成 | LLM：任意 OpenAI 兼容端点（默认 DeepSeek）；生图：通义万相；向量：DashScope text-embedding |
| 检索 | 本地混合检索（中文 bigram BM25 + 余弦），可选 HTTP rerank，Milvus 预留接口 |
| 观测 | 本地 span store + JSONL；Langfuse ingestion API 可选 |
| 微调 | QLoRA（PEFT/transformers/trl）+ vLLM 部署说明；无 GPU 不执行训练 |
| 测试 | pytest（离线 Mock 全链路）/ 端到端 smoke / 前端 `tsc + vite build` |

---

## 快速开始

### 0. 环境

- Python 3.11+（开发验证于 3.13）
- Node.js 20+ / pnpm（前端）
- 可选：模型 Key（跳过则全离线 Mock 运行）

```powershell
cd backend
pip install -r requirements.txt
```

### 1. 后端（默认自动双模）

```powershell
cd backend
python -m uvicorn storycast.api.app:app --port 8000
# http://127.0.0.1:8000/docs  交互式 API 文档
# http://127.0.0.1:8000/api/health 查看 provider / 降级状态
```

没有 `.env` 也能跑：三个 provider 都是 `auto`，无 Key 时使用确定性 Mock，接口形状与真实模式完全一致。

### 2. 配置真实模型（可选）

```powershell
Copy-Item .env.example .env
# 填 API_KEY / MODEL_NAME / BASE_URL（DeepSeek 或任意 OpenAI 兼容端点）
# 填 IMAGE_API_KEY（DashScope，通义万相；也用于 text-embedding）
# 不想联网：LLM_MODE=mock IMAGE_MODE=mock EMBEDDING_MODE=mock
```

### 3. 前端

```powershell
cd frontend
pnpm install
pnpm dev      # http://127.0.0.1:5173，/api 与 /assets 已代理到 8000
```

生产模式：`pnpm build` 后由后端直接托管 `frontend/dist`（访问 http://127.0.0.1:8000）。

### 4. 一键验证

```powershell
python scripts/smoke.py --start-server        # 端到端 41 项检查（Mock，离线）
python scripts/smoke.py --start-server --real # 用 .env 真实模型跑同一套动线
powershell -ExecutionPolicy Bypass -File scripts/verify.ps1   # 编译 + 单测 + 前端构建 + 冒烟
```

### 5. 复现 README 截图

```powershell
# 终端 A：起一个演示后端（真实模型；数据目录独立，不污染默认库）
$env:STORYCAST_DATA_DIR="backend/.data/demo"; $env:STORYCAST_DB_PATH="backend/.data/demo/storycast.db"
cd backend; python -m uvicorn storycast.api.app:app --port 8020
# 终端 B：造演示数据（8 页绘本/4 角色/生图+抠图/2 个对话/2 个互动页），再用无头 Edge 截图
python scripts/demo_seed.py --base-url http://127.0.0.1:8020
node scripts/ui-shots.mjs --base-url http://127.0.0.1:8020 --book-id <book_id>
```

截图落在 `docs/assets/`；`ui-shots.mjs` 同时充当 UI 冒烟（壳层/工作区渲染不出来会失败）。

---

## 演示动线（3 分钟）

1. **课程库**：选择种子课程《秋天的颜色》→ 新建绘本（8 页、温暖水彩）；
2. **绘本工作台**：点击生成，观察时间线「大纲 → 第 1 页 → … → 记忆更新 → 全部完成」；
   右侧「跨页记忆」实时出现 bible / 摘要 / 角色状态 / 待回收伏笔；
3. 打开「逐页预审」再生成一次：每通过一页，点「生成下一页」，直到绘本 ready；
4. 选中第 1 页 →「改写」输入"把画面写得更明亮"→ 版本从 v1 变 v2；打开版本抽屉可回滚；
5. **角色工坊**：抽取角色 → 编辑/确认 Prompt → 「生成角色图」（真实模式约 10s，有 provider 标识）→
   「一键抠图」得到透明底素材（棋盘格预览）；
6. **对话舞台**：选角色开会话，问"你最喜欢秋天的什么颜色？"→ 流式回复 + 引用依据 + 忠实度评分，
   切到**投屏模式**（全屏大字）；
7. **工作台右侧**：生成互动页（tap/drag/quiz…）→ iframe 沙箱预览 → 插入到当前页；
8. **质量看板**：故事完成率、对话忠实度、教师修改率、追踪列表；一键重跑评测、构建微调数据集。

---

## 动态绘本课堂（分节视频 + 放映厅）

把绘本变成课堂上能直接放的东西，两条形态共用同一套「一节一块」分节：

**① 分节视频（可下载/投屏）**：按页拆成旁白 + 角色台词，按角色属性做音色映射
（旁白 / 主角 / 妈妈 / 爷爷各有音色，同页不撞音），逐段 TTS 后按 `sha256(voice+text)` 缓存；
FFmpeg 把每页合成 720p 视频（Ken Burns 推拉 + 文字面板 + 进度条 + 淡入淡出），并拼成整本。

```powershell
python scripts/book_video.py --book-id <book_id>          # 8 节 mp4 + 整本 mp4 + manifest.json
python scripts/book_video.py --book-id <book_id>          # 改一页后再跑：只重跑变化的那一节
```

| 整本视频 | 分节示例（第 1 节） |
|---|---|
| [storybook-full.mp4](docs/assets/video/storybook-full.mp4)（2:50，含旁白） | [lesson-01.mp4](docs/assets/video/lesson-01.mp4) · [lesson-08.mp4](docs/assets/video/lesson-08.mp4) |

**② 分节放映厅（浏览器内，Motion 动画）**：绘本工作台点「▶ 动态绘本」进入。
每页 = 一节 = 一块：底部胶片条点哪节放哪节；插画 Ken Burns 推拉、文字逐句浮现、
节与节之间方向感知转场；支持连播全片 / 单节播放、字幕开关、角色配音开关、投屏大字、键盘操作。

![分节放映厅](docs/assets/player-block-1.png)

**旁白音色可切换**：控制栏「旁白音色」下拉可选 7 种旁白（芊悦/苏瑶/千雪/阿珍/晴儿/晨煦/云健），
切换后自动按新音色重配合成整本配音（角色音色按姓名/属性自动匹配、同页不撞音，可接口覆盖），
段落级 `sha256(voice+text)` 缓存让只改一句/只换旁白时不会重跑整本。

![旁白音色切换 + 按角色配音](docs/assets/player-lion-block-4.png)

> 配音由 `qwen3-tts-flash` 生成并发布为 `assets.kind="narration"`，放映厅优先播放角色配音，
> 没有配音素材时自动退回浏览器语音合成；视频与放映厅共用同一套分节、插画与配音。

**示例：《不挑食的小狮子·绘本》**（8 页插画 + 4 个音色配音：旁白 Chelsie / 壮壮 Dylan / 小兔 Serena / 小猴 Ethan）

[📕 打开这本绘本 PDF](docs/assets/storybook-lion.pdf) · [第 1–4 页](docs/assets/storybook-lion-pages-1-4.jpg) · [第 5–8 页](docs/assets/storybook-lion-pages-5-8.jpg)

**旁白与角色音色是分开的**：音色映射按「角色姓名/外观/性别关键词」确定性分配，主角用孩童音
（男主角 Dylan / 女主角 Sunny），旁白单独一路；实测同一页旁白与角色对白的音高分别落在
≈198Hz 与 ≈274Hz 两个簇，听感明显区分。`character_voices` 可逐个覆盖。

### 让某一页动起来（图生视频 / 本地循环动效）

| 方案 | 说明 | 本项目 |
|---|---|---|
| ① AI 图生视频（Kling / Runway / SeaArt / 万相 i2v） | 静态图 + 提示词 → 3-5s 无声 MP4，质感最好、按次计费 | 已留 provider seam：`wanx-i2v` 异步任务实现，需公网图片 URL + Key |
| ② Lottie / 骨骼局部动效 | 画师分层做嘴/尾巴，效果精细 | 不适合批量绘本工作台（每页分层成本高），未采用 |
| ③ FFmpeg 后处理 | 静图 + Ken Burns + 配音 + BGM 合成导出 MP4 | **默认可用**：播放器动效用 Ken Burns 循环，导出用 `scripts/book_video.py` |

点播放器控制栏「🎬 让本页动起来」→ `POST /api/pages/{id}/animate`：

- 返回 `assets.kind="page_video"`，前端用 `<video autoplay muted loop playsinline>` 替换 `<img>`；
  视频本身**静音**，旁白/角色配音由独立音轨播放，二者叠加才是真正的动态绘本；
- 本地动效是 **ping-pong Ken Burns**（首尾帧一致，可无缝循环），3-5 秒、零成本、离线可用；
- **可灵 Kling 图生视频已接入**：`VIDEO_PROVIDER=kling` 时用首帧 **base64** 直接提交（不需要 OSS/公网图片 URL），
  异步任务轮询后把 mp4 转存为 `page_video` 素材，播放器用 `<video autoplay muted loop>` 播放；
  可换万相 i2v（需要公网图 URL）；调用失败时自动降级本地动效并在界面显示原因，不静默。
- 配置：`VIDEO_PROVIDER=kling`、`VIDEO_API_KEY=<可灵 API Key>`、`VIDEO_BASE_URL=https://api-beijing.klingai.com`、
  `VIDEO_MODEL=kling-2.6`、`VIDEO_MODE=auto|real`。

[第 1 页循环动效](docs/assets/video/page-01-loop.mp4) · [第 4 页循环动效](docs/assets/video/page-04-loop.mp4)（无声，配合旁白播放）

![页面动效](docs/assets/player-lion-video.png)

---

## 测试与验证

```powershell
cd backend
python -m pytest -q                     # 157 passed（离线 Mock，无外网）
python -m pytest -q -k "quality or training"
cd ..
python scripts/smoke.py --start-server  # 端到端：生成→预审→改写→续写→角色→对话→互动页→指标→评测
python scripts/smoke.py --start-server --real   # 真实模型同动线
cd frontend
pnpm build                              # tsc --noEmit && vite build
```

**Mock 基线评测（harness 自检，不代表模型质量）**：JSON 合规率 1.0、故事完成率 1.0、关键词覆盖率 0.958、
页数达标率 1.0、跨页角色一致性 1.0、对话忠实度达标率 1.0（6 个故事主题 / 8 组对话金标，共 42 次生成）。
详见 [docs/evaluation.md](docs/evaluation.md)。

---

## API 摘要

| 方法 | 路径 | 说明 |
|---|---|---|
| GET | `/api/health` | provider / 降级 / 存储状态 |
| GET/POST | `/api/courses` | 课程库（内置 5 个种子课程） |
| POST | `/api/courses/{id}/books` | 新建绘本 |
| GET | `/api/books/{id}` | 绘本详情（页/角色/道具/素材/互动页/记忆，一次返回） |
| POST | `/api/books/{id}/generate` | **SSE** 故事生成（预审模式逐页暂停） |
| PUT/POST | `/api/pages/{id}`、`/approve`、`/rewrite`、`/continue`、`/rollback` | 页级预审/改写/续写/版本 |
| POST | `/api/books/{id}/characters/extract` | 角色/道具抽取 |
| POST | `/api/characters/{id}/prompt/confirm`、`/assets/generate` | Prompt 确认、AIGC 生图 |
| POST | `/api/assets/{id}/cutout` | 一键抠图（透明底 PNG） |
| POST | `/api/dialogue/sessions/{id}/chat` | **SSE** 角色对话（引用 + 忠实度） |
| POST | `/api/books/{id}/interactive/generate`、`/interactive/{id}/preview`、`/insert` | 互动页生成/预览/插入 |
| GET | `/api/metrics/overview`、`/traces`、`/eval/latest` | 质量看板 |
| POST | `/api/training/dataset` | 构建 LoRA 长尾数据集 |

完整字段、SSE 事件与错误语义见 [docs/api.md](docs/api.md)。

---

## 目录结构

```
storycast_1/
├─ backend/
│  ├─ storycast/
│  │  ├─ story/          故事生成：orchestrator / memory / service
│  │  ├─ characters/     角色：extractor / imagegen / cutout / service
│  │  ├─ rag/            embedding / chunker / 混合检索 / rerank
│  │  ├─ dialogue/       角色扮演：engine / faithfulness / service
│  │  ├─ interactive/    互动页：templates / generator / service
│  │  ├─ quality/        tracer / metrics / evaluator / langfuse
│  │  ├─ training/       LoRA 数据集 / QLoRA / 抽取评测
│  │  ├─ llm/            provider 协议 / OpenAI 兼容 / Mock / auto 降级
│  │  ├─ prompts/        分特性 Prompt（JSON 契约由 Pydantic 渲染）
│  │  ├─ schemas/        API 契约（唯一事实来源）
│  │  ├─ storage/        SQLite 仓储 + 本地素材存储
│  │  └─ api/            FastAPI、SSE、路由
│  └─ tests/             157 项离线测试
├─ frontend/             React 19 + TS + Vite 教师端（五大工作区）
├─ docs/                 架构 / 接口 / 契约 / 评测 / 训练 / UI
├─ scripts/              smoke.py（端到端）、verify.ps1（一键验证）
└─ .env.example
```

---

## 关键设计

- **大纲 + 记忆双保险**：先定分页目标与角色规划，再逐页生成时注入「全局设定 + 前文摘要 + 角色状态 + 待回收伏笔」；
  记忆是确定性构建的，不额外花 LLM 调用。
- **预审即状态机**：`books.status` 与 `pages.status` 构成显式状态机，预审/退回/续写都以真实数据落库，刷新不丢；
  回滚是"追加历史版本"而不是删除，可审计。
- **Prompt 确认门**：角色生图前必须由教师确认 Prompt，这是唯一的人工质量闸门，避免额度浪费与形象跑偏。
- **RAG 分层**：角色设定（人设底线）、性格（说话方式）、关系（称呼态度）、情节（事实依据）、台词（语气样例）五类 chunk；
  BM25 + 向量混合，严格模式下无依据先追问。
- **忠实度可解释**：每个回复都带 citations 与 FaithfulnessReport（人设/依据/编造/状态四项检查），
  看板可看平均分与 off-character 率。
- **沙箱优先**：互动页一律 iframe `sandbox="allow-scripts"`，生成时清洗外链与网络调用，模板兜底保证可玩。
- **降级诚实**：任何真实调用失败都会在响应里标 `degraded=true` 并给出 provider，前端显式展示，绝不静默造假。
- **数据闭环**：教师每次修改落 `edits`，指标准确可算，同时成为 LoRA 长尾数据来源。

---

## 常见问题

**Q：没有 API Key 能跑吗？**
能。默认 `auto` 在无 Key 时直接使用 Mock：五条链路、SSE、抠图、看板、评测全部可跑；pytest 与 smoke 默认也走 Mock。

**Q：真实模式花钱吗？**
生图按张计费，但结果按 `sha256(model+prompt+size)` 缓存，重复生成不重复计费；故事/对话按 token 计费，演示成本很低。
`IMAGE_MODE=mock` 可完全关掉生图费用。

**Q：为什么抠图不用 rembg/SAM？**
演示要求零下载、可离线、可测试。白底生成图用 flood fill 足够稳；真实复杂背景可在 `cutout.py` 换 provider（接口已留）。

**Q：Milvus/PostgreSQL/Langfuse 呢？**
当前数据量与演示环境用 SQLite + 本地混合检索 + 本地 span store 更稳；三者都留了适配接口，配置即可切换。
Langfuse 未起服务时本地追踪等价可用，`LANGFUSE_ENABLED=true` 且可连通时自动上报。

**Q：微调效果如何？**
无 GPU 未实际训练。数据构建、QLoRA 脚本、抽取 P/R/F1 评测与 before/after 协议都已就绪；
文档里只写 mock 基线与预期区间，不写未实测数字。

---

## 文档

- [架构设计](docs/architecture.md)
- [接口与 SSE 契约](docs/api.md)
- [工程契约（并行开发边界）](docs/contracts.md)
- [故事生成链路](docs/story-pipeline.md)
- [角色素材链路](docs/character-pipeline.md)
- [RAG 角色对话](docs/dialogue-rag.md)
- [互动页生成](docs/interactive-pages.md)
- [质量评测与监控](docs/evaluation.md)
- [QLoRA 微调与部署](docs/training.md)
- [教师端界面与演示动线](docs/ui.md)

**角色舞台：角色能行动、能说话**

播放器把「一键抠图」产出的透明角色 PNG 叠加在页面上：入场弹簧、待机浮动、点击有反馈；
点角色时用**它自己的音色**说这一页的台词（旁白暂停、说完继续），气泡+chips 同步显示。
这套方案不需要 Lottie 手工分层，批量绘本也能自动跑——正是不采用方案②（局部骨骼动画）的原因。

![角色舞台：点壮壮说话](docs/assets/player-lion-stage.png)

接口：`GET /api/books/{id}/stage`（每页角色/台词/音色/抠图 URL）、
`POST /api/characters/{id}/speak`（角色专属音色 TTS，按句缓存）。
演示音频：[壮壮的台词（Dylan 音色）](docs/assets/audio/character-line-demo.wav)


**每个角色都能单独选音色**：控制栏「🎚 角色音色」给壮壮/小兔/小猴分别选音色，保存后自动按新音色
重配整本配音并刷新角色舞台；旁白与角色互不覆盖，配音行实时显示映射。

![角色音色面板](docs/assets/player-lion-voices.png)
