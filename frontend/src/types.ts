/**
 * StoryCast 前端类型定义。
 *
 * 唯一契约来源：`docs/api.md`（字段名/可枚举值/SSE 事件均一一对应）。
 * 后端 Pydantic 模型：`backend/storycast/schemas/*.py`。
 */

// ---------------------------------------------------------------------------
// 通用 / 基础设施
// ---------------------------------------------------------------------------

export type PageStatus = 'pending' | 'reviewing' | 'approved';
export type BookStatus = 'draft' | 'generating' | 'reviewing' | 'ready';
export type PromptStatus = 'draft' | 'confirmed';
export type AssetKind =
  | 'character_image'
  | 'cutout'
  | 'illustration'
  | 'narration'
  | 'page_video'
  | 'prop_image'
  | 'cover';
export type OwnerType = 'character' | 'prop' | 'page' | 'book';
export type InteractiveKind = 'tap' | 'drag' | 'quiz' | 'sort' | 'reveal' | 'paint';
export type InteractiveStatus = 'draft' | 'approved';
export type MessageRole = 'user' | 'character' | 'system';
export type TraceKind = 'story' | 'dialogue' | 'character' | 'interactive' | 'eval';
export type TraceStatus = 'ok' | 'error' | 'running';
export type Verdict = 'faithful' | 'minor_drift' | 'off_character';
export type ToastKind = 'success' | 'error' | 'info';

export interface ToastItem {
  id: number;
  kind: ToastKind;
  message: string;
}

export interface ApiErrorBody {
  code?: string;
  detail?: string;
  request_id?: string;
}

export interface ProviderInfo {
  name: string;
  model: string;
  mode: string;
  degraded: boolean;
  reason: string;
}

export interface HealthOut {
  status: 'ok' | 'degraded';
  app: string;
  version: string;
  llm: ProviderInfo;
  image: ProviderInfo;
  embedding: ProviderInfo;
  db_path: string;
  offline: boolean;
  checks: Record<string, string>;
}

export interface UploadOut {
  id: string;
  url: string;
  mime: string;
  bytes: number;
  width: number;
  height: number;
  created_at?: string;
}

// ---------------------------------------------------------------------------
// 课程 / 绘本 / 页
// ---------------------------------------------------------------------------

export interface Course {
  id: string;
  title: string;
  subject: string;
  grade: string;
  theme: string;
  summary: string;
  story_idea: string;
  cover_url: string;
  book_count: number;
  created_at: string;
  updated_at: string;
}

export interface CourseCreatePayload {
  title: string;
  subject: string;
  grade: string;
  theme?: string;
  summary?: string;
  story_idea?: string;
}

export interface Book {
  id: string;
  course_id: string;
  title: string;
  style: string;
  page_count: number;
  status: BookStatus;
  synopsis: string;
  moral: string;
  cover_url: string;
  page_ready_count: number;
  character_count: number;
  created_at: string;
  updated_at: string;
}

export interface BookCreatePayload {
  title?: string;
  style?: string;
  page_count?: number;
  synopsis_hint?: string;
}

export interface Page {
  id: string;
  book_id: string;
  index: number;
  title: string;
  text: string;
  illustration_prompt: string;
  character_names: string[];
  interaction_hint: string;
  status: PageStatus;
  version: number;
  created_at: string;
  updated_at: string;
}

export interface PageUpdatePayload {
  title?: string;
  text?: string;
  illustration_prompt?: string;
  character_names?: string[];
  interaction_hint?: string;
  status?: PageStatus;
}

export interface PageVersion {
  id: string;
  page_id: string;
  version: number;
  title: string;
  text: string;
  illustration_prompt: string;
  source: string;
  note: string;
  created_at: string;
}

export interface RewriteResult {
  page: Page;
  version: number;
  provider: string;
  degraded: boolean;
}

export interface PageReviewResult {
  book_id: string;
  page_id: string;
  page_index: number;
  status: PageStatus;
  approved: boolean;
  remaining: number;
}

export interface ContinueResult {
  pages: Page[];
  book: Book;
}

export interface StoryRun {
  run_id: string;
  book_id: string;
  status: string;
  provider: string;
  degraded: boolean;
  started_at: string;
  finished_at: string;
  page_count: number;
  error: string;
}

// ---------------------------------------------------------------------------
// 故事记忆 / 大纲
// ---------------------------------------------------------------------------

export interface ForeshadowItem {
  id: string;
  setup_page: number;
  payoff_page: number;
  hint: string;
  status: 'planted' | 'paid_off' | 'dropped';
}

export interface CharacterState {
  name: string;
  role: string;
  state: string;
  last_seen_page: number;
}

export interface StoryMemory {
  bible: Record<string, unknown>;
  character_state: Record<string, CharacterState>;
  rolling_summary: string;
  foreshadow: ForeshadowItem[];
  last_page_index: number;
}

export interface OutlinePage {
  index: number;
  title: string;
  goal: string;
  beats: string;
  characters: string[];
}

export interface StoryOutline {
  title: string;
  synopsis: string;
  moral: string;
  visual_style: string;
  characters_planned: string[];
  pages: OutlinePage[];
}

// ---------------------------------------------------------------------------
// 角色 / 道具 / 素材
// ---------------------------------------------------------------------------

export interface CharacterRelation {
  name: string;
  relation: string;
}

export interface Character {
  id: string;
  book_id: string;
  name: string;
  role: string;
  species: string;
  gender: string;
  age: string;
  appearance: string;
  personality: string;
  catchphrase: string;
  motivation: string;
  relations: CharacterRelation[];
  color_palette: string[];
  prompt: string;
  negative_prompt: string;
  prompt_status: PromptStatus;
  source: string;
  avatar_asset_id: string;
  avatar_url: string;
  created_at: string;
  updated_at: string;
}

export interface CharacterUpdatePayload {
  name?: string;
  role?: string;
  species?: string;
  gender?: string;
  age?: string;
  appearance?: string;
  personality?: string;
  catchphrase?: string;
  motivation?: string;
  relations?: CharacterRelation[];
  color_palette?: string[];
  prompt?: string;
  negative_prompt?: string;
}

export interface Prop {
  id: string;
  book_id: string;
  name: string;
  description: string;
  prompt: string;
  prompt_status: PromptStatus;
  source: string;
  created_at: string;
}

export interface Asset {
  id: string;
  book_id: string;
  owner_type: OwnerType;
  owner_id: string;
  kind: AssetKind;
  url: string;
  path: string;
  mime: string;
  width: number;
  height: number;
  transparent: boolean;
  provider: string;
  prompt: string;
  source_asset_id: string;
  created_at: string;
}

export interface CharacterExtractResult {
  characters: Character[];
  props: Prop[];
  provider: string;
  degraded: boolean;
  notes: string;
}

export interface GenerateAssetResult {
  assets: Asset[];
  provider: string;
  degraded: boolean;
}

export interface CutoutResult {
  asset: Asset;
  provider: string;
}

// ---------------------------------------------------------------------------
// 互动页
// ---------------------------------------------------------------------------

export interface InteractivePage {
  id: string;
  book_id: string;
  page_id: string;
  page_index: number;
  title: string;
  kind: InteractiveKind;
  description: string;
  html: string;
  css: string;
  js: string;
  status: InteractiveStatus;
  provider: string;
  degraded: boolean;
  created_at: string;
  updated_at: string;
}

export interface InteractivePreview {
  id: string;
  document: string;
  sandbox: string;
  bytes: number;
}

// ---------------------------------------------------------------------------
// 绘本书详情
// ---------------------------------------------------------------------------

export interface BookDetail extends Book {
  pages: Page[];
  characters: Character[];
  props: Prop[];
  assets: Asset[];
  interactive_pages: InteractivePage[];
  memory: StoryMemory | null;
}

// ---------------------------------------------------------------------------
// 对话 / RAG / 忠实度
// ---------------------------------------------------------------------------

export interface Citation {
  ref_type: string;
  ref_id: string;
  quote: string;
  score: number;
}

export interface FaithfulnessCheck {
  name: string;
  passed: boolean;
  detail: string;
}

export interface FaithfulnessReport {
  score: number;
  verdict: Verdict;
  unsupported_claims: string[];
  checks: FaithfulnessCheck[];
  judge: string;
}

export interface DialogueSession {
  id: string;
  book_id: string;
  character_id: string;
  character_name: string;
  avatar_url: string;
  title: string;
  turn_count: number;
  summary: string;
  created_at: string;
  updated_at: string;
}

export interface DialogueMessage {
  id: string;
  session_id: string;
  role: MessageRole;
  content: string;
  citations: Citation[];
  faithfulness: FaithfulnessReport | null;
  latency_ms: number;
  provider: string;
  created_at: string;
}

export interface DialogueSessionDetail {
  session: DialogueSession;
  messages: DialogueMessage[];
}

export interface DialogueMemory {
  summary: string;
  topics: string[];
  turn_count: number;
  last_messages: Array<Record<string, unknown>>;
}

// ---------------------------------------------------------------------------
// 指标 / 追踪 / 评测 / 训练数据
// ---------------------------------------------------------------------------

export interface StoryMetrics {
  runs: number;
  completed: number;
  completion_rate: number;
  avg_latency_ms: number;
  pages_generated: number;
  page_review_rate: number;
  edit_rate: number;
  rewrite_count: number;
  continue_count: number;
}

export interface DialogueMetrics {
  sessions: number;
  messages: number;
  completion_rate: number;
  faithfulness_avg: number;
  off_character_rate: number;
  avg_latency_ms: number;
}

export interface AssetMetrics {
  characters: number;
  image_generated: number;
  image_success_rate: number;
  cutout_count: number;
  cutout_success_rate: number;
  avg_generation_ms: number;
}

export interface InteractiveMetrics {
  generated: number;
  approved: number;
  inserted: number;
  generation_success_rate: number;
}

export interface MetricsOverview {
  story: StoryMetrics;
  dialogue: DialogueMetrics;
  assets: AssetMetrics;
  interactive: InteractiveMetrics;
  provider: string;
  degraded: boolean;
  generated_at: string;
}

export interface TraceOut {
  trace_id: string;
  name: string;
  kind: string;
  status: TraceStatus;
  book_id: string;
  latency_ms: number;
  provider: string;
  degraded: boolean;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface EvalMetric {
  name: string;
  value: number;
  detail: string;
}

export interface EvalReport {
  run_id: string;
  dataset: string;
  provider: string;
  metrics: EvalMetric[];
  cases: Array<Record<string, unknown>>;
  created_at: string;
}

export interface TrainingDatasetReport {
  path: string;
  cases: number;
  long_tail_cases: number;
  labels: string[];
  notes: string[];
}

// ---------------------------------------------------------------------------
// SSE 事件（POST + fetch/ReadableStream）
// ---------------------------------------------------------------------------

export interface RunStartedData {
  run_id: string;
  book_id: string;
  provider: string;
  degraded: boolean;
}

export interface OutlineReadyData {
  outline: StoryOutline;
}

export interface PageStartedData {
  index: number;
  title: string;
}

export interface PageDeltaData {
  index: number;
  text: string;
}

export interface PageReadyData {
  page: Page;
}

export interface MemoryUpdatedData {
  last_page_index: number;
  rolling_summary: string;
}

export interface ReviewRequiredData {
  page: Page;
  pending: string[];
}

export interface BookReadyData {
  book: Book;
  pages: Page[];
  degraded: boolean;
}

export interface StoryErrorData {
  message: string;
  recoverable: boolean;
}

export interface StoryEventPayloads {
  run_started: RunStartedData;
  outline_ready: OutlineReadyData;
  page_started: PageStartedData;
  page_delta: PageDeltaData;
  page_ready: PageReadyData;
  memory_updated: MemoryUpdatedData;
  review_required: ReviewRequiredData;
  book_ready: BookReadyData;
  error: StoryErrorData;
  done: Record<string, never>;
}

export type StoryEventName = keyof StoryEventPayloads;

export interface StoryEvent {
  type: StoryEventName;
  data: StoryEventPayloads[StoryEventName];
  ts: string;
}

export interface DialogueStartedData {
  session_id: string;
  character_name: string;
}

export interface DialogueDeltaData {
  text: string;
}

export interface DialogueCitationsData {
  citations: Citation[];
}

export interface DialogueFaithfulnessData {
  faithfulness: FaithfulnessReport;
}

export interface DialogueMessageData {
  message: DialogueMessage;
}

export interface DialogueErrorData {
  message: string;
}

export interface DialogueEventPayloads {
  started: DialogueStartedData;
  delta: DialogueDeltaData;
  citations: DialogueCitationsData;
  faithfulness: DialogueFaithfulnessData;
  message: DialogueMessageData;
  error: DialogueErrorData;
  done: Record<string, never>;
}

export type DialogueEventName = keyof DialogueEventPayloads;

export interface DialogueEvent {
  type: DialogueEventName;
  data: DialogueEventPayloads[DialogueEventName];
  ts: string;
}

// ---------------------------------------------------------------------------
// 工作区 / 枚举中文映射
// ---------------------------------------------------------------------------

export type Workspace = 'library' | 'workbench' | 'characters' | 'dialogue' | 'quality';

export interface WorkspaceMeta {
  id: Workspace;
  label: string;
  short: string;
  icon: string;
  hint: string;
  needsBook: boolean;
}

export const WORKSPACES: WorkspaceMeta[] = [
  { id: 'library', label: '课程库', short: '课程库', icon: '📚', hint: '按主题建课程与绘本', needsBook: false },
  { id: 'workbench', label: '绘本工作台', short: '工作台', icon: '📖', hint: '生成/预审/改写/互动页', needsBook: true },
  { id: 'characters', label: '角色工坊', short: '角色工坊', icon: '🐰', hint: '抽角色 · Prompt · 生图抠图', needsBook: true },
  { id: 'dialogue', label: '对话舞台', short: '对话舞台', icon: '🎭', hint: '角色扮演 · 引用 · 忠实度', needsBook: true },
  { id: 'quality', label: '质量看板', short: '质量看板', icon: '📊', hint: '指标 · 追踪 · 评测 · 微调数据', needsBook: false },
];

export const SUBJECT_OPTIONS = ['语言', '科学', '艺术', '健康', '社会'] as const;
export const GRADE_OPTIONS = ['小班', '中班', '大班'] as const;
export const STYLE_OPTIONS = ['温暖水彩', '国风剪纸', '蜡笔手绘', '3D 卡通'] as const;
export const TONE_OPTIONS = ['温暖', '幽默', '悬疑', '诗意'] as const;
export const CHARACTER_ROLE_OPTIONS = ['主角', '配角', '反派', '向导'] as const;

export const SUBJECT_ICONS: Record<string, string> = {
  语言: '📖',
  科学: '🔬',
  艺术: '🎨',
  健康: '🍎',
  社会: '🤝',
};

export const BOOK_STATUS_LABELS: Record<BookStatus, string> = {
  draft: '草稿',
  generating: '生成中',
  reviewing: '预审中',
  ready: '已完成',
};

export const PAGE_STATUS_LABELS: Record<PageStatus, string> = {
  pending: '待审核',
  reviewing: '预审中',
  approved: '已通过',
};

export const PROMPT_STATUS_LABELS: Record<PromptStatus, string> = {
  draft: '待确认',
  confirmed: '已确认',
};

export const ASSET_KIND_LABELS: Record<AssetKind, string> = {
  character_image: '角色展示图',
  cutout: '透明抠图',
  illustration: '页插画',
  narration: '分页配音',
  page_video: '页动效',
  prop_image: '道具图',
  cover: '封面',
};

export const INTERACTIVE_KIND_LABELS: Record<InteractiveKind, string> = {
  tap: '点击',
  drag: '拖拽',
  quiz: '问答',
  sort: '分类',
  reveal: '翻翻',
  paint: '涂色',
};

export const VERDICT_LABELS: Record<Verdict, string> = {
  faithful: '忠实人设',
  minor_drift: '轻微漂移',
  off_character: '明显跳脱',
};

export const TRACE_KIND_LABELS: Record<string, string> = {
  story: '故事',
  character: '角色',
  dialogue: '对话',
  interactive: '互动页',
  eval: '评测',
};

export const QUICK_QUESTIONS = [
  '你最喜欢什么颜色？',
  '带我看看你生活的地方吧',
  '今天发生的最开心的事是什么？',
  '遇到困难的时候你会怎么办？',
  '你能形容一下秋天的样子吗？',
];

// ---------------------------------------------------------------------------
// 动态绘本配音（旁白/角色音色）
// ---------------------------------------------------------------------------

export interface VoiceOption {
  id: string;
  label: string;
  gender: string;
  style: string;
  description: string;
}

export interface NarrationVoiceCatalog {
  narrator_voices: VoiceOption[];
  character_voices: VoiceOption[];
  default_narrator: string;
  provider: string;
}

export interface NarrationSpeaker {
  speaker: string;
  voice: string;
}

export interface NarrationPage {
  page_id: string;
  page_index: number;
  url: string;
  duration: number;
  speakers: NarrationSpeaker[];
  cached: boolean;
}

export interface NarrationResult {
  book_id: string;
  narrator_voice: string;
  voice_map: Record<string, string>;
  pages: NarrationPage[];
  generated: number;
  cached: number;
  provider: string;
  degraded: boolean;
  reason: string;
}

// ---------------------------------------------------------------------------
// 页面动效（图生视频 / 本地 Ken Burns 循环）
// ---------------------------------------------------------------------------

export interface AnimateStatus {
  name: string;
  model: string;
  mode: string;
  degraded: boolean;
  reason: string;
}

export interface AnimateResult {
  asset: Asset;
  provider: string;
  degraded: boolean;
  reason: string;
  duration: number;
  reused: boolean;
}

// ---------------------------------------------------------------------------
// 角色舞台（抠图精灵 + 角色说话）
// ---------------------------------------------------------------------------

export interface StageCharacter {
  character_id: string;
  name: string;
  role: string;
  cutout_url: string;
  avatar_url: string;
  voice: string;
  catchphrase: string;
  personality: string;
  lines: string[];
}

export interface StagePage {
  page_id: string;
  page_index: number;
  title: string;
  text: string;
  interaction_hint: string;
  illustration_url: string;
  video_url: string;
  characters: StageCharacter[];
}

export interface StageBook {
  book_id: string;
  title: string;
  style: string;
  narrator_voice: string;
  pages: StagePage[];
  provider: string;
  degraded: boolean;
  reason: string;
}

export interface SpeakResult {
  character_id: string;
  name: string;
  voice: string;
  url: string;
  duration: number;
  provider: string;
  degraded: boolean;
  created_at: string;
}

// ---------------------------------------------------------------------------
// 角色音色设置
// ---------------------------------------------------------------------------

export interface CharacterVoiceSetting {
  character_id: string;
  name: string;
  role: string;
  voice: string;
  default_voice: string;
}

export interface BookVoiceSettings {
  book_id: string;
  narrator_voice: string;
  characters: CharacterVoiceSetting[];
  narrator_options: VoiceOption[];
  character_options: VoiceOption[];
}
