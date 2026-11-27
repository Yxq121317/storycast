# StoryCast 架构设计

> 幼师 AI 绘本工坊：从课程主题到「故事 → 角色素材 → 角色对话 → 互动页」的一体化生成平台。
> 一句话：**一份课程数据，四条 AIGC 链路，一套可度量的质量闭环。**

---

## 1. 问题与目标

幼儿园老师配绘本，要自己写故事、画角色、做教具。真实约束是：

1. **长文本难控**：一次生成整本绘本容易出现「第 5 页忘了第 1 页的设定」「角色忽然消失/合并」；
2. **角色形象不统一**：故事里的角色和后续课堂对话、插画里的形象对不上；
3. **对话跳脱**：直接让大模型扮演角色，会编造设定里没有的情节；
4. **多工具割裂**：故事、配图、互动课件分散在几个工具里，素材要反复倒腾；
5. **质量不可度量**：生成完就结束，没有完成率、忠实度、教师修改率的沉淀。

StoryCast 的解法是把生成拆成 **可编排、可干预、可度量** 的四条链路，并共用一套课程/绘本数据：

| 链路 | 输入 | 输出 | 关键机制 |
|---|---|---|---|
| 故事长文生成 | 课程主题 + 年龄段 + 页数 | 分页绘本（文案/插画提示/角色/互动点） | 大纲驱动 + 跨页记忆 + 逐页预审/改写/续写 + 版本 |
| 角色设定与素材 | 故事全文（+ 教师上传画面） | 角色卡 + 生图 Prompt + 展示图 + 透明底素材 | 抽取 → 教师确认 Prompt → AIGC → 一键抠图 |
| 角色扮演对话 | 角色卡 + 情节历史 + 提问 | 符合人设的流式回复 + 依据引用 + 忠实度 | 混合检索 RAG + 会话记忆 + 忠实度审计 |
| 互动页生成 | 绘本页内容 + 互动类型 | 自包含 HTML/CSS/JS 互动页 | LLM 生成 + 安全清洗 + 沙箱预览 + 模板降级 |

质量闭环：所有链路写 span → 指标看板（完成率/忠实度/修改率/耗时）→ 教师修改数据回流为 LoRA 长尾训练集 → 评测集回归。

---

## 2. 总体架构

```mermaid
flowchart LR
    UI[React 19 教师端<br/>课程库 / 工作台 / 角色工坊 / 对话舞台 / 看板]
    API[FastAPI<br/>REST + SSE]
    SEED[(示例课程库)]
    DB[(SQLite WAL<br/>课程/绘本/页/角色/素材/对话/追踪)]
    FS[(素材文件<br/>/assets)]
    TR[Trace 层<br/>本地 span + JSONL]
    LF[Langfuse<br/>可选]

    LLM[LLM Provider<br/>auto: OpenAI 兼容 / 离线 Mock]
    IMG[生图 Provider<br/>通义万相 / 离线 SVG]
    EMB[Embedding<br/>DashScope / 兼容端点 / hash]

    UI -->|fetch + POST SSE| API
    API --> DB
    API --> FS
    API --> SEED
    API --> LLM
    API --> IMG
    API --> EMB
    API --> TR
    TR -.批量上报.-> LF
```

**离线优先**是工程底线：三个 provider 各自 `auto | real | mock` 三态，`auto` 下真实调用失败会 **自动降级到确定性 Mock** 并把 `degraded` 传给前端。因此：

- 无网络/无 Key：全链路可跑、可演示、可测试（pytest 默认走 Mock）；
- 有 Key：同一套业务代码直连 DeepSeek + 通义万相 + DashScope embedding，无需改动；
- 演示中某个第三方抖动：只降级该次调用，不阻塞教师操作。

---

## 3. 链路一：故事长文生成与跨页记忆

### 3.1 流程

```mermaid
sequenceDiagram
    participant T as 教师端
    participant A as API
    participant O as StoryOrchestrator
    participant M as StoryMemory
    participant L as LLM

    T->>A: POST /books/{id}/generate (SSE)
    A->>O: run(book, req)
    O->>L: story_outline（主题/年龄/页数/风格）
    L-->>O: outline（分页目标 + 角色规划 + 伏笔）
    O->>M: init(bible, outline)
    O-->>T: outline_ready
    loop 每一页 i
        O->>M: render()（全局设定+前文摘要+角色状态+待回收伏笔）
        O->>L: story_page（页码/本页目标/记忆块/前页结尾）
        L-->>O: PageScript
        O-->>T: page_started / page_delta（打字机）/ page_ready
        O->>M: update(page, outline)（角色状态/摘要/伏笔回收）
        O-->>T: memory_updated
    end
    O-->>T: book_ready / done
```

### 3.2 跨页记忆（`backend/storycast/story/memory.py`）

LLM 上下文不是「把前文全塞进去」，而是四段结构化记忆，控制 token 且保留关键信息：

| 分区 | 内容 | 更新规则 |
|---|---|---|
| `bible` | 主题、年龄段、画风、寓意、语气 | 大纲产出时固定，后续页只读 |
| `rolling_summary` | 前文压缩摘要（每页一行「第 N 页：…」） | 每页生成后追加，超过预算截断最旧细节 |
| `character_state` | 角色当前处境、目标、最后出现页 | 本页 `character_names` 命中的角色更新状态 |
| `foreshadow` | 伏笔（setup_page → payoff_page → hint → status） | 大纲 beats 埋点；payoff 页出现后置 `paid_off` |

`memory.render()` 输出固定结构的「记忆块」注入下一页 prompt；每页完成后调用 `update()` 并发 `memory_updated` 事件，前端右侧面板可实时看到记忆演化——这是「LLM 上下文记忆机制」的可视化证据。

**为什么不用额外 LLM 做摘要**：每页多一次调用会翻倍成本与时延，而绘本每页文本很短，确定性滚动摘要（首句 + 角色出场）已足够；真需要摘要时 `memory.py` 里留了 LLM 摘要的扩展点。

### 3.3 逐页预审 / 改写 / 续写

- **预审**：`review_each_page=true` 时流水线一次只生成下一页并停在 `review_required`；教师「通过/退回/修改」后前端再调一次 generate 继续下一页。状态机落在 `pages.status ∈ pending|reviewing|approved` 与 `books.status ∈ draft|generating|reviewing|ready`。
- **改写**：`POST /pages/{id}/rewrite` 带教师指令与语气，LLM 重写本页，**保留角色与记忆上下文**，生成新版本 `source=rewrite`。
- **续写**：`POST /pages/{id}/continue` 在本页后插入 N 页，重排后续 `index_no`、更新 `page_count`，记忆随之延长。
- **版本**：每次写入（生成/改写/续写/手动/回滚）都落 `page_versions`；回滚不是删除历史，而是把目标版本复制为最新版本（`source=rollback`），保证可审计。
- **数据闭环**：教师每次手动修改写 `edits`（字段 + before/after），修改率进指标看板，同时成为 LoRA 数据来源。

---

## 4. 链路二：AIGC 角色设定与素材

```mermaid
flowchart LR
    P[故事全文] --> EX[角色/道具抽取<br/>LLM JSON]
    U[教师上传画面] --> PA[Pillow 主色/构图分析<br/>VLM 可插拔]
    PA --> EX
    EX --> C[角色卡<br/>外貌/性格/口头禅/关系/色板]
    C --> T{教师确认 Prompt}
    T -->|确认| G[AIGC 生图<br/>通义万相 / 离线 SVG]
    G --> K[一键抠图<br/>flood fill + 羽化]
    K --> A[透明底 PNG 素材]
    A --> D[角色对话头像 / 投屏素材]
```

- **多模态抽取**：文本是主输入；教师上传的画面会用 Pillow 提取主色板/尺寸作为视觉上下文（`appearance`/`color_palette`）。真正的 VLM（qwen-vl 等）在当前账号未开通，代码里是显式适配器 + `notes` 如实说明降级，不假装调用。
- **Prompt 确认门**：未确认 `prompt_status=draft` 时生图返回 400——对应「教师确认 Prompt 设定后调用 AIGC」的产品规则，避免浪费额度生成跑偏形象。
- **生图**：DashScope 通义万相异步任务（提交 task_id → 轮询 → 下载 URL），按 `sha256(model+prompt+size)` 缓存，重复生成不重复计费；失败降级离线 SVG 角色画师（白底、含角色名/物种/主色），保证无 Key 也能跑通后续抠图与对话。
- **一键抠图**：从四边 flood fill 背景色 → alpha=0 → 边缘羽化 → 按内容 bbox 裁切留边距 → RGBA PNG。对「白底角色图」效果稳定；已透明图直接复用；SVG 源直接渲染透明底 PNG。算法不依赖 GPU/下载模型，离线可测。

---

## 5. 链路三：角色扮演与 RAG 记忆检索

### 5.1 索引

每个 `(book, character)` 建一个 namespace，chunk 覆盖：

| ref_type | 内容 | 作用 |
|---|---|---|
| `profile` | 身份、外貌、物种、年龄段 | 人设底线 |
| `personality` | 性格、口头禅、动机 | 说话方式 |
| `relation` | 与其他角色关系 | 称呼与态度 |
| `plot` | 该角色出场页的情节原文 | 事实依据 |
| `line` | 历史台词示例 | 语气样本 |

chunk 存 `chunks` 表（文本 + 向量 + meta）；内容 hash 变化时重建索引。

### 5.2 混合检索

`BM25（中文 bigram）+ 余弦相似度` 加权融合，可选 HTTP rerank；离线时用词面重排兜底。纯本地实现，不依赖 Milvus——数据量是「一本书十几个角色、几百个 chunk」，SQLite + 内存打分完全够用，也避免演示机跑 Docker 向量库。Milvus 的接入点留在 `rag/store.py` 的检索接口后面。

### 5.3 回复与忠实度

```mermaid
flowchart LR
    Q[提问] --> R[混合检索 top-k]
    R --> M[会话记忆<br/>最近6轮+摘要+主题]
    M --> P[角色扮演 Prompt]
    P --> L[LLM 流式回复]
    L --> F[忠实度审计]
    R --> F
    F --> O[回复 + citations + FaithfulnessReport]
```

忠实度不是「让模型自评」就完事，而是 **规则 + LLM 评审** 合成：

| 检查 | 规则 |
|---|---|
| 人设一致 | 回复必须命中性格/口头禅/身份关键词，称呼符合关系 |
| 事实有据 | 回复中的情节陈述要能在 citations 里找到依据；出现上下文外的新命名实体判为 unsupported |
| 状态不矛盾 | 不得与本页/前文状态（如「已经收集了三种颜色」）冲突 |
| 严格模式 | 检索置信度低于阈值时输出追问（「你问的是哪一片叶子呀？」）而不是编造 |

`FaithfulnessReport.score` 进入 `dialogue_messages`、span 与指标看板（平均忠实度 / off-character 率），Langfuse 里同名字段可用于回归对比。

---

## 6. 链路四：LLM 驱动互动页生成

- **Prompt 契约**：给定本页文案/角色/互动点 + 互动类型（tap/drag/quiz/sort/reveal），要求输出 `{title, description, html, css, js}`。
- **安全清洗**：禁止外链（`http(s)://`）、`<script src>`、`fetch/XMLHttpRequest/WebSocket/eval/import`；内联脚本允许，因为渲染在 `sandbox="allow-scripts"` 的 iframe 里，拿不到宿主 origin。
- **降级**：LLM 输出不合法/超长/含外链资源 → 使用同 kind 的离线模板（也是真实可玩的 HTML/JS），响应标记 `degraded=true`。
- **教师闭环**：预览 → 编辑 → 通过 → 插入到指定绘本页；互动页与页数据同表关联，投屏时可从页直接打开。

---

## 7. 质量体系：追踪、指标、评测、微调

### 7.1 Span 与 Langfuse

`quality/tracer.py` 定义统一 span：`name / kind(story|character|dialogue|interactive|eval) / status / latency / provider / degraded / payload`。

- 始终写本地 `traces` 表 + `data/traces/traces.jsonl`（看板与故障复盘用）；
- `LANGFUSE_ENABLED=true` 且有 key 时，后台线程批量投递到 Langfuse ingestion API（trace-create / span-create），失败只记日志不影响业务；
- 演示机未启动 Langfuse 也能看到同等信息的「追踪列表」，这就是「监控体系」的离线等价物。

### 7.2 指标定义

| 指标 | 定义 | 数据来源 |
|---|---|---|
| 故事完成率 | `succeeded runs / 全部 runs` | `generation_runs` |
| 平均生成耗时 | 完成 run 的平均耗时 | `generation_runs` |
| 逐页预审率 | `approved pages / 全部 pages` | `pages.status` |
| 教师修改率 | 发生过 manual edit 的页 / 全部页 | `edits` |
| 改写/续写次数 | `page_versions.source` 计数 | `page_versions` |
| 对话完成率 | 有角色回复的会话 / 全部会话 | `dialogue_messages` |
| 平均忠实度 | 回复 `faithfulness.score` 均值 | `dialogue_messages` |
| off-character 率 | `verdict=off_character` 占比 | `dialogue_messages` |
| 生图成功率 / 抠图成功率 | 成功 / 尝试 | `metric_events` + `assets` |
| 互动页生成成功率 | 成功 / 尝试 | `metric_events` |

### 7.3 评测集

- 故事 golden：≥5 个主题的期望关键词/页数/角色一致性，指标 = JSON 合规率、完成率、关键词覆盖率、页数达标率、跨页角色一致性、重复率；
- 对话 golden：≥8 组问题 + 期望依据，指标 = Faithfulness 达标率；
- 报告写 `evals` 表与 `data/evals/latest.json`，前端看板可一键重跑。

### 7.4 LoRA 微调（长尾问题）

针对「漏角色 / 角色合并 / 别名混淆」构建角色识别指令数据集：

1. 来源：已确认角色卡 + 故事文本 → gold 抽取 JSON；
2. 长尾合成：漏角色（次要角色只在旁白出现）、角色合并（两个相似角色同场）、别名/关系混淆（「兔妈妈」vs「妈妈」）；
3. 输出 JSONL（messages 格式）→ QLoRA（PEFT，r=8/16，target_modules 全线性层）训练 adapter → vLLM 起 OpenAI 兼容服务 → 只改 `LLM_BASE_URL` 即接入；
4. 评测：字符级 P/R/F1 + JSON 合规率 before/after 对比，同一 golden 集回归。

> 说明：演示机无 GPU，训练脚本未实际执行；文档中的 mock 基线是实测值，微调后指标只给预期区间与复现步骤，**不编造实测数字**。

---

## 8. 数据模型

```mermaid
erDiagram
    courses ||--o{ books : has
    books ||--o{ pages : has
    pages ||--o{ page_versions : versions
    books ||--o{ characters : has
    books ||--o{ props : has
    books ||--o{ assets : owns
    characters ||--o{ assets : showcase
    pages ||--o{ interactive_pages : inserts
    books ||--o{ dialogue_sessions : has
    characters ||--o{ dialogue_sessions : plays
    dialogue_sessions ||--o{ dialogue_messages : contains
    books ||--o{ generation_runs : logs
    books ||--o{ edits : feedback
    books ||--o{ chunks : indexes
    books ||--o{ traces : observed
```

「故事、角色、互动页共用一套课程数据」在数据模型上就是：所有子资源都挂在 `books`（属于 `courses`）下，换工具不倒素材。

---

## 9. 技术选型与权衡

| 决策 | 选择 | 理由 | 代价/演进 |
|---|---|---|---|
| 编排 | 显式异步状态机（非 LangGraph） | 链路是有序的「大纲→逐页→组装」，页级中断点是业务状态而非图状态；代码可读、可单测 | 复杂分支增多时可换图编排 |
| 主库 | SQLite（WAL） | 单机演示零运维；课程/绘本数据量小 | 多租户/并发写需 PostgreSQL（适配层已隔离在 `storage/db.py`） |
| 检索 | 本地混合检索（BM25+余弦） | 数据量小、离线可跑、可解释 | 百万级 chunk 换 Milvus（`rag/store.py` 接口不变） |
| 生图 | 通义万相 + 离线 SVG | 真实 AIGC 效果 + 零 Key 可演示 | 可换 SD/即梦，接口在 `imagegen.py` |
| 前端 | React 19 + Vite + 手写 CSS | 无 UI 框架依赖、加载快、样式完全可控 | 组件多后可引入设计系统 |
| 可观测 | 本地 span + Langfuse 可选 | 演示环境不一定有 Langfuse，但指标口径一致 | 生产直接开 Langfuse |
| 测试 | pytest + Mock provider | 全链路离线、确定性、无外网 flaky | 真实模型效果用 golden 评测集单独跑 |

---

## 10. 目录结构

```
storycast_1/
├─ backend/
│  ├─ storycast/
│  │  ├─ story/          故事生成：orchestrator / memory / service
│  │  ├─ characters/     角色：extractor / imagegen / cutout / service
│  │  ├─ rag/            embedding / chunker / hybrid store / rerank
│  │  ├─ dialogue/       角色扮演：engine / faithfulness / service
│  │  ├─ interactive/    互动页：templates / generator / service
│  │  ├─ quality/        tracer / metrics / evaluator / langfuse
│  │  ├─ training/       LoRA 数据 / QLoRA 脚本 / 识别评测
│  │  ├─ llm/            provider 协议 / OpenAI 兼容 / Mock / auto 降级
│  │  ├─ prompts/        分特性的 Prompt（JSON 契约由 Pydantic 渲染）
│  │  ├─ schemas/        全部 API 契约（唯一事实来源）
│  │  ├─ storage/        SQLite 通用仓储 + 素材文件存储
│  │  ├─ api/            FastAPI app / SSE / 路由
│  │  └─ data/           种子课程、golden 评测集
│  └─ tests/             离线全链路 pytest
├─ frontend/             React 19 + TS + Vite 教师端
├─ docs/                 架构 / 接口 / 契约 / 评测 / 训练 / UI
└─ scripts/              端到端冒烟、验证脚本
```

---

## 11. 已知限制与下一步

1. **多模态只到「画面主色 + 文本」**：VLM 账号未开通，抽取以文本为主；开通后替换 `characters/extractor.py` 的视觉适配器即可。
2. **抠图算法面向生成图**：纯色背景效果最好；真实照片/复杂背景需要换 SAM/rembg（`cutout.py` 已预留 provider 分支）。
3. **Langfuse 未起服务**：本地 span 等价可用；`LANGFUSE_ENABLED=true` 即接入。
4. **LoRA 未实测**：无 GPU，训练/评测脚本与数据格式已就绪，指标口径明确。
5. **单教师单机**：无鉴权/多租户；课程数据模型已按 `course -> book` 分层，可平滑加 `teacher_id`。
