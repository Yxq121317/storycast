# 角色资产链路（Character Pipeline）

> Owner：后端队友 `character-assets`。契约出处：`docs/contracts.md` §5/§6、`docs/api.md` §4。
> 本文记录「多模态抽取 → Prompt 确认 → 通义万相生图 → 一键抠图」的实现细节与降级策略。

## 1. 总览

```
故事页文本 ─┐
教师补充文本 ─┼─► extractor ──► characters / props（按 book 去重）
上传画面 ────┘     │  Pillow 本地尺寸/主色板 + 可插拔 VLM seam
                   ▼
教师编辑角色卡 PUT /characters/{id}
                   ▼
教师确认 Prompt POST /prompt/confirm   (prompt_status=confirmed)
                   ▼
生图 POST /characters/{id}/assets/generate
      imagegen: auto+Key → DashScope 万相异步任务（缓存 sha256）
               失败/无 Key/mock → 离线 SVG 角色画师（512×512 白底）
                   ▼
assets(kind=character_image) + character.avatar_asset_id
                   ▼
抠图 POST /assets/{id}/cutout
      cutout: 四边 flood fill → alpha=0 → 羽化 → bbox+margin → RGBA PNG
                   ▼
assets(kind=cutout, transparent=true) + character.avatar_asset_id（抠图覆盖展示图）
```

## 2. 文件与职责

| 文件 | 职责 |
|---|---|
| `storycast/prompts/characters.py` | 抽取任务措辞、视觉上下文渲染、英文生图 prompt 组合、画风/负向词表 |
| `storycast/characters/extractor.py` | 拼故事文本 + 上传画面分析 + LLM JSON 抽取 + 去重落库 + VLM seam |
| `storycast/characters/imagegen.py` | `image_provider_status(settings)`、`async generate_image(...)`、Wanx 适配、SVG 画师、磁盘缓存 |
| `storycast/characters/cutout.py` | `cutout_image(src_path, ...)`：flood fill / 羽化 / 裁切 / SVG 栅格化 |
| `storycast/characters/service.py` | 角色卡 CRUD、确认、生图/抠图编排、assets 落库与 avatar 绑定、metric_events |
| `storycast/characters/mock.py` | `character_extract` 确定性 fixture（角色名取自故事文本） |
| `storycast/api/routes/characters.py` | 7 个 REST 端点、404/400 映射、组合响应模型 |

## 3. API 一览

| 方法 | 路径 | 说明 |
|---|---|---|
| POST | `/api/books/{book_id}/characters/extract` | `{text?, asset_ids?[], max_characters?}` → `CharacterExtractResult` |
| GET | `/api/books/{book_id}/characters` | `[Character]`（avatar_url 已解析） |
| PUT | `/api/characters/{character_id}` | 编辑角色卡；改 prompt 会把状态回退为 `draft` |
| POST | `/api/characters/{character_id}/prompt/confirm` | `{prompt?, negative_prompt?}` → `Character`，`prompt_status=confirmed` |
| POST | `/api/characters/{character_id}/assets/generate` | `{size?, n?, background?}` → `{assets, provider, degraded}` |
| POST | `/api/assets/{asset_id}/cutout` | `{asset_id?, tolerance?, feather?}` → `{asset, provider}` |
| GET | `/api/books/{book_id}/assets` | `[Asset]`（`created_at DESC`） |

错误语义：

- 不存在的 book / character / asset → 404；
- 未确认 prompt 就生图 → 400，`detail = "请先确认提示词"`；
- 抠图源文件丢失 → 404；抠图算法失败 → 400（`CutoutError`）；
- 请求体参数越界（tolerance/feather）→ FastAPI 422。

`asset_id` 两端都接受（路径参数为准），所以 `POST /api/assets/{id}/cutout` 可以带 `{}` 空对象调用。

## 4. 抽取（extractor）

输入拼装（有上限，避免超 prompt 预算）：

1. 该书全部 `pages.text`，按 `index_no ASC` 拼成 `第N页《标题》：正文`（clip 6000 字符）；
2. 请求里的 `text`（教师补充素材，clip 1500 字符）；
3. 若两者皆空，退回 `book.synopsis + book.title`，保证离线演示仍可抽出主题角色；
4. `asset_ids` 对应的 `uploads` 行：用 Pillow 打开本地文件，读尺寸、`quantize` 主色板（3–5 个 hex）、
   平均亮度，作为「上传画面视觉上下文」写进 prompt。**不会上传图片、也不会调用视觉大模型。**

多模态降级（诚实说明）：

- `extractor.vision_status(settings)` 返回 `configured=False`，`notes` 明确写出
  「视觉模型（VLM）未配置：未调用任何视觉大模型；已用 Pillow 本地提取尺寸与主色板」；
- 真实 VLM 是显式 seam：`register_vision_adapter(name, factory)` 注册 `VisionAdapter` 后，
  `extractor` 会调用 `adapter.describe(...)`（支持同步/异步），成功时角色 `source=vision_extract`，
  失败时降级为本地分析并在 notes 说明；
- 未知或不可读的 `asset_ids` 会被忽略并写入 notes，不会静默丢弃。

LLM 调用：

```python
data, response = await llm.complete_json(messages, task="character_extract",
                                         schema=CharacterExtractPayload,
                                         context={book, course_theme, story_text,
                                                  extra_text, max_characters, visual, ...})
```

内部 schema 字段：`name / role / species / gender / age / appearance / personality /
catchphrase / motivation / relations / color_palette / prompt / negative_prompt`，
props 为 `name / description / prompt`。缺英文 prompt 时用
`prompts.characters.build_image_prompt()` 本地补全（notes 会提示教师确认）。

持久化与去重：

- 以 `book_id + 归一化角色名` 为键；同名角色 **更新** 卡片而不是新增，重跑抽取幂等；
- 教师已确认（`prompt_status=confirmed`）或 `source=manual` 的 prompt 不会被覆盖；
  `avatar_asset_id` 永远保留；
- `color_palette` 合并 LLM 色板 + 画面主色板（最多 5 个，校验 hex），仍为空时按角色名
  sha256 选一套确定性兜底色板；
- props 同样按 `book_id + 名称` 去重。

## 5. 生图（imagegen）

契约导出：

```python
def image_provider_status(settings) -> dict
async def generate_image(prompt, *, size="", negative_prompt="", cache_key="",
                         character_name="", species="", palette=None, settings=None) -> GeneratedImage
```

`GeneratedImage`：`path / mime / width / height / provider / model / degraded / cached /
latency_ms / reason`，`read_bytes()` 供 service 写入 `/assets`。

### 5.1 provider 模式

| IMAGE_MODE | IMAGE_API_KEY | 行为 | `image_provider_status` |
|---|---|---|---|
| `mock` | 任意 | 离线 SVG 画师，无网络 | `offline-svg`, degraded=true |
| `auto` | 有 | Wanx 异步任务；失败/超时降级 SVG | `wanx`, degraded=false（失败后运行期 degraded） |
| `auto` | 无 | 直接 SVG | `offline-svg`, degraded=true, reason 说明缺 Key |
| `real` | 有 | Wanx，异常直接抛出 | `wanx` |
| `real` | 无 | 报错 | degraded=true, reason 说明缺 Key |

`/api/health` 通过 `image_provider_status` 展示 image 状态（name/model/mode/degraded/reason）。

### 5.2 万相异步协议

1. `POST {IMAGE_BASE_URL}/api/v1/services/aigc/text2image/image-synthesis`，
   header `Authorization: Bearer <IMAGE_API_KEY>`、`X-DashScope-Async: enable`，
   body `{model, input:{prompt, negative_prompt?}, parameters:{size, n:1}}`；
2. 轮询 `GET /api/v1/tasks/{task_id}`（间隔 `IMAGE_POLL_INTERVAL_S`，总超时
   `IMAGE_TIMEOUT_S` 默认 180s），直到 `task_status == SUCCEEDED`；
3. 取 `output.results[0].url` 下载图片。**下载使用 `httpx.AsyncClient(verify=False, timeout=120)`**：
   该 OSS bucket 域名与 urllib 的 TLS 不兼容（`SSL: UNEXPECTED_EOF_WHILE_READING`），httpx 实测可用；
4. `FAILED/CANCELED/UNKNOWN` 或 HTTP >= 400 → `ImageGenerationError`；
   `auto` 捕获后降级 SVG 并写明 `reason`，`real` 模式直接抛出。

提交/轮询全程 `await`（不阻塞事件循环）。

### 5.3 缓存

- key = `sha256(model + prompt + size + cache_key)`，落在 `settings.image_cache_dir`；
- 每个 key 保存 `<digest>.png|.svg` + `<digest>.json` 元数据（provider/degraded/尺寸/prompt）；
- 命中直接返回 `cached=True`，不再消耗额度（单测验证第二次调用不触发 `_generate_via_wanx`）。

### 5.4 离线 SVG 角色画师

- 真正的 `.svg` 文件（`image/svg+xml`），512×512、白底，包含角色名、物种、主色板色块；
- 结构只用 `rect / circle / line / text` + `data-background="true"` 标记白底，方便抠图模块
  在无 SVG 引擎依赖时确定性栅格化成透明 PNG；
- 画风/构图后缀由 `prompts.characters.compose_generation_prompt()` 统一追加
  （单角色、全身、居中、无文字），便于 Wanx 生成可直接抠图的白底图。

## 6. 抠图（cutout）

```python
cutout_image(src_path, *, tolerance=28, feather=2, margin=8, output_path=None) -> CutoutResult
```

- **SVG 源**：解析白底 SVG，跳过 `data-background` 矩形，在透明画布上用 Pillow 重绘
  `rect/circle/ellipse/line/text` → RGBA PNG（`method=svg-transparent`）；
- **已透明位图源**：alpha 最小值 < 250 时直接复用，转存 RGBA PNG（`method=reuse-alpha`），
  不做 flood fill，避免破坏已有的透明背景；
- **不透明位图源**：
  1. 四角取背景色均值，从 `(0,0)/(w-1,0)/(0,h-1)/(w-1,h-1)` 四边 `ImageDraw.floodfill`，
     `tolerance` 默认 28（实测 28~32 适合纯白背景）；
  2. 被填充的像素 alpha=0，其余 alpha=255；
  3. `feather>0` 时对 alpha 通道做 GaussianBlur 羽化；
  4. 取 `alpha>8` 的 bbox，向四周扩 `margin`（默认 8px，>羽化半径，保证四角仍透明），裁切保存；
- 输出一定是 RGBA PNG，四角 alpha=0（已由测试覆盖）。

## 7. 素材落库与 avatar 绑定

- 生图 → `assets`：`kind=character_image`、`owner_type=character`、`owner_id=character_id`、
  `provider`、`mime`（SVG 为 `image/svg+xml`）、`width/height`、`prompt`、`meta_json`
  （cached/degraded/reason/model/latency_ms/size），文件存 `assets/characters/<ch_id>/`；
- 抠图 → `assets`：`kind=cutout`、`transparent=1`、`source_asset_id`、`provider=pillow-<method>`，
  文件同目录；重复抠图同一张 cutout 直接 `provider=reuse` 返回原资产；
- 两种产物都会把角色的 `avatar_asset_id` 指向最新资产（抠图覆盖展示图）；
- 列表/详情的 `avatar_url` 由 `service.character_payload()` / `extractor.resolve_avatar_url()`
  解析：先取 `avatar_asset_id` 对应 url，缺失时回退该角色最新 `character_image|cutout` 资产。

## 8. 可观测性

| 类型 | 名称 | 说明 |
|---|---|---|
| span | `character.extract` | 抽取；payload 含 asset_ids/visuals/characters/props/created/updated |
| span | `character.image.generate` | 生图；payload 含 character_id/n/size/provider/degraded |
| span | `character.cutout` | 抠图；payload 含 source_asset_id/tolerance/feather/method/width/height |
| metric | `image.generated` | 每成功落库一张展示图 +1（labels: provider/degraded/cached） |
| metric | `image.degraded` | 使用离线 provider 时 +1 |
| metric | `image.cache_hit` | 命中图片缓存时 +1 |
| metric | `image.failed` | 生图异常 +1（与 `quality/metrics.py` 的失败别名对齐） |
| metric | `cutout.ok` | 抠图成功 +1（labels: method） |
| metric | `cutout.failed` | 抠图失败 +1（labels: reason；与 quality 看板别名对齐） |

`tracer` 本身还会写 `character.span / character.latency_ms / character.degraded` 等通用事件，
质量看板按 `metric_events.name` 聚合即可。

## 9. Mock 约定

- 任务名：`character_extract`，注册于 `storycast/characters/mock.py`；
- fixture 按 `context.story_text / extra_text / course_theme / book.title` 选择确定性角色：
  先按「角色名出现在故事文本」挑选（并保持文本出现顺序），不足时按主题补全
  （种子/秋天/夜晚/雪/海洋/恐龙/花丛），再退默认「小主人公/小伙伴/老师」；
- 每个角色带中文设定卡 + hex 色板 + 由 `build_image_prompt()` 生成的英文 prompt；
  道具按故事文本里的物件词（围巾/叶子/篮子/南瓜/蘑菇/风筝/雨伞/胡萝卜/蜂蜜罐/星星灯）识别，
  并按主题补默认道具；
- 生图/抠图在 mock 模式仍产出真实文件（SVG/PNG），不会返回假 URL。

## 10. 测试

```bash
cd D:\Project\storycast_1\backend
python -m pytest tests/test_characters_*.py -q
```

覆盖：

- 抽取落库、字段完整性、角色名与故事文本一致、props 识别、按 book 去重、确认后的 prompt 不被覆盖；
- 上传画面 → Pillow 本地分析 + notes 如实说明 VLM 未配置、未知 asset_id 被忽略；
- 编辑角色卡、确认/微调 prompt、编辑后状态回退 draft、404；
- 未确认 prompt 生图 400「请先确认提示词」；
- mock 生图真实 SVG 文件（512×512、含角色名/主色/物种）、avatar 回填、assets 列表、metric/span；
- imagegen 单测：mock SVG、Wanx 成功桩（缓存命中不重复调用）、Wanx 失败降级、provider 状态；
- 抠图：API 端到端 RGBA+四角 alpha=0+avatar 绑定、flood fill 合成图、透明源复用、SVG 源栅格化、404。

## 11. 已知边界 / 风险

1. **VLM 未实现**：仅提供 seam 与诚实 notes；真正多模态理解需要接入视觉模型后注册 adapter。
2. 离线 SVG 画师是占位图（几何角色卡），不是 AI 生成画面；界面/接口通过 `provider` 与
   `degraded` 明示。
3. Wanx 下载放宽 TLS 校验（`verify=False`）是为了兼容实测的 OSS bucket 域名；仅用于短期签名 URL。
4. `n>1` 的变体通过 prompt 追加 `variation k` 实现；离线 provider 下多张图内容相近但文件独立。
5. 抠图对复杂/渐变背景不保证效果；接口已暴露 tolerance/feather 供教师调节，默认值针对白色背景。
6. 角色重名按「归一化名称」合并；同名但确为不同角色时需教师手动改名后再抽取。
