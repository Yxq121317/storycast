/**
 * StoryCast API 客户端。
 *
 * - 统一 `fetch` 封装：错误体 `{code, detail}` → `ApiError`；
 * - **POST SSE**：`fetch` + `ReadableStream`，按 `\n\n` 切帧，解析 `event:` / `data:`；
 *   故事生成与角色对话都是 POST 流；
 * - 素材上传走 `multipart/form-data`。
 *
 * 开发期 Vite 把 `/api`、`/assets` 代理到 http://127.0.0.1:8000（见 vite.config.ts）。
 * 契约：docs/api.md。
 */

import type {
  AnimateResult,
  AnimateStatus,
  Asset,
  BookVoiceSettings,
  Book,
  BookCreatePayload,
  BookDetail,
  Character,
  CharacterExtractResult,
  CharacterUpdatePayload,
  ContinueResult,
  Course,
  CourseCreatePayload,
  CutoutResult,
  DialogueEvent,
  DialogueEventName,
  DialogueEventPayloads,
  DialogueMemory,
  DialogueSession,
  DialogueSessionDetail,
  EvalReport,
  GenerateAssetResult,
  HealthOut,
  InteractiveKind,
  InteractivePage,
  InteractivePreview,
  MetricsOverview,
  NarrationResult,
  NarrationVoiceCatalog,
  Page,
  PageReviewResult,
  PageUpdatePayload,
  PageVersion,
  RewriteResult,
  SpeakResult,
  StageBook,
  StoryEvent,
  StoryEventName,
  StoryEventPayloads,
  StoryRun,
  TraceOut,
  TrainingDatasetReport,
  UploadOut,
} from '../types';

const API_BASE: string = (import.meta.env.VITE_API_BASE as string | undefined) ?? '';

// ---------------------------------------------------------------------------
// 错误
// ---------------------------------------------------------------------------

export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly detail: string;

  constructor(status: number, detail: string, code = 'error') {
    super(detail);
    this.name = 'ApiError';
    this.status = status;
    this.detail = detail;
    this.code = code;
  }
}

export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException && error.name === 'AbortError') ||
    (error instanceof Error && error.name === 'AbortError')
  );
}

/** 统一错误文案：后端 detail → Error.message → 兜底。 */
export function errorText(error: unknown): string {
  if (error instanceof ApiError) return error.detail;
  if (error instanceof Error) return error.message || '请求失败';
  return '请求失败，请稍后重试';
}

export const OFFLINE_HINT =
  '无法连接后端服务。请确认已在 http://127.0.0.1:8000 启动 StoryCast 后端（uvicorn storycast.api.app:app）。';

async function toApiError(response: Response): Promise<ApiError> {
  let detail = `请求失败（HTTP ${response.status}）`;
  let code = 'error';
  try {
    const text = await response.text();
    if (text) {
      try {
        const body = JSON.parse(text) as { code?: unknown; detail?: unknown };
        if (typeof body.detail === 'string' && body.detail) detail = body.detail;
        if (typeof body.code === 'string' && body.code) code = body.code;
      } catch {
        detail = text.slice(0, 300);
      }
    }
  } catch {
    // 读取 body 失败时保留状态码文案
  }
  return new ApiError(response.status, detail, code);
}

async function fetchOrThrow(input: string, init: RequestInit): Promise<Response> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE}${input}`, init);
  } catch (error) {
    if (isAbortError(error)) throw error;
    throw new ApiError(0, `${OFFLINE_HINT}`, 'network_error');
  }
  if (!response.ok) throw await toApiError(response);
  return response;
}

// ---------------------------------------------------------------------------
// 基础请求
// ---------------------------------------------------------------------------

interface RequestOptions {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE';
  body?: unknown;
  signal?: AbortSignal;
}

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const { method = 'GET', body, signal } = options;
  const headers: Record<string, string> = { Accept: 'application/json' };
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetchOrThrow(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
    signal,
  });
  if (response.status === 204) return undefined as T;
  return (await response.json()) as T;
}

// ---------------------------------------------------------------------------
// SSE（POST 流）
// ---------------------------------------------------------------------------

interface RawSSEEvent {
  type: string;
  data: Record<string, unknown>;
  ts: string;
}

function parseFrame(raw: string): { event: string; data: string } | null {
  let event = '';
  const dataLines: string[] = [];
  for (const line of raw.replace(/\r\n/g, '\n').split('\n')) {
    if (!line || line.startsWith(':')) continue; // 空行 / keep-alive 注释
    const colon = line.indexOf(':');
    const field = colon === -1 ? line : line.slice(0, colon);
    let value = colon === -1 ? '' : line.slice(colon + 1);
    if (value.startsWith(' ')) value = value.slice(1);
    if (field === 'event') event = value;
    else if (field === 'data') dataLines.push(value);
  }
  if (dataLines.length === 0) return null;
  return { event, data: dataLines.join('\n') };
}

function frameToEvent(raw: string): RawSSEEvent | null {
  const frame = parseFrame(raw);
  if (!frame) return null;
  let payload: unknown;
  try {
    payload = JSON.parse(frame.data);
  } catch {
    return null;
  }
  if (!payload || typeof payload !== 'object') return null;
  const record = payload as Record<string, unknown>;
  // 后端约定 event: 行即事件名；兼容 payload.type 写法。
  const type =
    frame.event ||
    (typeof record.type === 'string' ? record.type : '') ||
    (typeof record.event === 'string' ? record.event : '');
  if (!type) return null;
  const body =
    record.data && typeof record.data === 'object' && !Array.isArray(record.data)
      ? (record.data as Record<string, unknown>)
      : record;
  const ts = typeof record.ts === 'string' ? record.ts : '';
  return { type, data: body, ts };
}

/**
 * POST 一个 SSE 接口并逐帧回调。
 * - `Accept: text/event-stream`，按 `\n\n` 分帧；
 * - `signal` 可中断（「停止生成」）；
 * - HTTP 非 2xx 抛 `ApiError`。
 */
async function streamSSE(
  path: string,
  body: unknown,
  onEvent: (event: RawSSEEvent) => void,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetchOrThrow(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', Accept: 'text/event-stream' },
    body: JSON.stringify(body),
    signal,
  });
  if (!response.body) throw new ApiError(0, '当前浏览器不支持流式响应', 'stream_unsupported');
  const reader = response.body.getReader();
  const decoder = new TextDecoder('utf-8');
  let buffer = '';

  const flush = (rawFrame: string): void => {
    if (!rawFrame.trim()) return;
    const event = frameToEvent(rawFrame);
    if (event) onEvent(event);
  };

  try {
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer = (buffer + decoder.decode(value, { stream: true })).replace(/\r\n/g, '\n');
      let boundary = buffer.indexOf('\n\n');
      while (boundary !== -1) {
        flush(buffer.slice(0, boundary));
        buffer = buffer.slice(boundary + 2);
        boundary = buffer.indexOf('\n\n');
      }
    }
    buffer += decoder.decode();
    flush(buffer);
  } finally {
    try {
      reader.releaseLock();
    } catch {
      // 已释放则忽略
    }
  }
}

type RawEventHandler = (event: RawSSEEvent) => void;

function storyHandler(onEvent: (event: StoryEvent) => void): RawEventHandler {
  return (raw) =>
    onEvent({
      type: raw.type as StoryEventName,
      data: raw.data as StoryEventPayloads[StoryEventName],
      ts: raw.ts,
    });
}

function dialogueHandler(onEvent: (event: DialogueEvent) => void): RawEventHandler {
  return (raw) =>
    onEvent({
      type: raw.type as DialogueEventName,
      data: raw.data as DialogueEventPayloads[DialogueEventName],
      ts: raw.ts,
    });
}

// ---------------------------------------------------------------------------
// 业务接口（docs/api.md 1:1）
// ---------------------------------------------------------------------------

export const api = {
  // --- 1. 健康检查 -----------------------------------------------------------
  health(signal?: AbortSignal): Promise<HealthOut> {
    return request<HealthOut>('/api/health', { signal });
  },

  // --- 2. 课程与绘本 ---------------------------------------------------------
  listCourses(signal?: AbortSignal): Promise<Course[]> {
    return request<Course[]>('/api/courses', { signal });
  },

  createCourse(payload: CourseCreatePayload, signal?: AbortSignal): Promise<Course> {
    return request<Course>('/api/courses', { method: 'POST', body: payload, signal });
  },

  getCourse(courseId: string, signal?: AbortSignal): Promise<Course> {
    return request<Course>(`/api/courses/${encodeURIComponent(courseId)}`, { signal });
  },

  updateCourse(courseId: string, payload: Partial<CourseCreatePayload>, signal?: AbortSignal): Promise<Course> {
    return request<Course>(`/api/courses/${encodeURIComponent(courseId)}`, {
      method: 'PUT',
      body: payload,
      signal,
    });
  },

  deleteCourse(courseId: string, signal?: AbortSignal): Promise<void> {
    return request<void>(`/api/courses/${encodeURIComponent(courseId)}`, { method: 'DELETE', signal });
  },

  listBooks(courseId: string, signal?: AbortSignal): Promise<Book[]> {
    return request<Book[]>(`/api/courses/${encodeURIComponent(courseId)}/books`, { signal });
  },

  createBook(courseId: string, payload: BookCreatePayload, signal?: AbortSignal): Promise<Book> {
    return request<Book>(`/api/courses/${encodeURIComponent(courseId)}/books`, {
      method: 'POST',
      body: payload,
      signal,
    });
  },

  getBook(bookId: string, signal?: AbortSignal): Promise<BookDetail> {
    return request<BookDetail>(`/api/books/${encodeURIComponent(bookId)}`, { signal });
  },

  updateBook(bookId: string, payload: Partial<BookCreatePayload> & { synopsis?: string; moral?: string }, signal?: AbortSignal): Promise<Book> {
    return request<Book>(`/api/books/${encodeURIComponent(bookId)}`, {
      method: 'PUT',
      body: payload,
      signal,
    });
  },

  deleteBook(bookId: string, signal?: AbortSignal): Promise<void> {
    return request<void>(`/api/books/${encodeURIComponent(bookId)}`, { method: 'DELETE', signal });
  },

  // --- 3. 故事生成（SSE） ----------------------------------------------------
  generateStory(
    bookId: string,
    payload: {
      page_count: number;
      style: string;
      extra_instruction: string;
      enable_interaction: boolean;
      review_each_page: boolean;
      language?: string;
    },
    onEvent: (event: StoryEvent) => void,
    signal?: AbortSignal,
  ): Promise<void> {
    return streamSSE(
      `/api/books/${encodeURIComponent(bookId)}/generate`,
      { language: 'zh', ...payload },
      storyHandler(onEvent),
      signal,
    );
  },

  listRuns(bookId: string, signal?: AbortSignal): Promise<StoryRun[]> {
    return request<StoryRun[]>(`/api/books/${encodeURIComponent(bookId)}/runs`, { signal });
  },

  getPage(pageId: string, signal?: AbortSignal): Promise<Page> {
    return request<Page>(`/api/pages/${encodeURIComponent(pageId)}`, { signal });
  },

  updatePage(pageId: string, payload: PageUpdatePayload, signal?: AbortSignal): Promise<Page> {
    return request<Page>(`/api/pages/${encodeURIComponent(pageId)}`, {
      method: 'PUT',
      body: payload,
      signal,
    });
  },

  approvePage(
    pageId: string,
    approved: boolean,
    note = '',
    signal?: AbortSignal,
  ): Promise<PageReviewResult> {
    return request<PageReviewResult>(`/api/pages/${encodeURIComponent(pageId)}/approve`, {
      method: 'POST',
      body: { approved, note },
      signal,
    });
  },

  rewritePage(
    pageId: string,
    payload: { instruction: string; tone?: string; keep_characters?: boolean },
    signal?: AbortSignal,
  ): Promise<RewriteResult> {
    return request<RewriteResult>(`/api/pages/${encodeURIComponent(pageId)}/rewrite`, {
      method: 'POST',
      body: payload,
      signal,
    });
  },

  continuePage(
    pageId: string,
    payload: { instruction?: string; count?: number },
    signal?: AbortSignal,
  ): Promise<ContinueResult> {
    return request<ContinueResult>(`/api/pages/${encodeURIComponent(pageId)}/continue`, {
      method: 'POST',
      body: payload,
      signal,
    });
  },

  listPageVersions(pageId: string, signal?: AbortSignal): Promise<PageVersion[]> {
    return request<PageVersion[]>(`/api/pages/${encodeURIComponent(pageId)}/versions`, { signal });
  },

  rollbackPage(pageId: string, version: number, signal?: AbortSignal): Promise<Page> {
    return request<Page>(`/api/pages/${encodeURIComponent(pageId)}/rollback`, {
      method: 'POST',
      body: { version },
      signal,
    });
  },

  // --- 4. 角色与素材 ---------------------------------------------------------
  uploadAsset(file: File, bookId?: string, signal?: AbortSignal): Promise<UploadOut> {
    const form = new FormData();
    form.append('file', file, file.name);
    if (bookId) form.append('book_id', bookId);
    return fetchOrThrow('/api/uploads', { method: 'POST', body: form, signal }).then(
      (response) => response.json() as Promise<UploadOut>,
    );
  },

  extractCharacters(
    bookId: string,
    payload: { text?: string; asset_ids?: string[]; max_characters?: number },
    signal?: AbortSignal,
  ): Promise<CharacterExtractResult> {
    return request<CharacterExtractResult>(
      `/api/books/${encodeURIComponent(bookId)}/characters/extract`,
      { method: 'POST', body: payload, signal },
    );
  },

  listCharacters(bookId: string, signal?: AbortSignal): Promise<Character[]> {
    return request<Character[]>(`/api/books/${encodeURIComponent(bookId)}/characters`, { signal });
  },

  updateCharacter(
    characterId: string,
    payload: CharacterUpdatePayload,
    signal?: AbortSignal,
  ): Promise<Character> {
    return request<Character>(`/api/characters/${encodeURIComponent(characterId)}`, {
      method: 'PUT',
      body: payload,
      signal,
    });
  },

  confirmCharacterPrompt(
    characterId: string,
    payload: { prompt?: string; negative_prompt?: string },
    signal?: AbortSignal,
  ): Promise<Character> {
    return request<Character>(
      `/api/characters/${encodeURIComponent(characterId)}/prompt/confirm`,
      { method: 'POST', body: payload, signal },
    );
  },

  generateCharacterAssets(
    characterId: string,
    payload: { size?: string; n?: number; background?: string },
    signal?: AbortSignal,
  ): Promise<GenerateAssetResult> {
    return request<GenerateAssetResult>(
      `/api/characters/${encodeURIComponent(characterId)}/assets/generate`,
      { method: 'POST', body: payload, signal },
    );
  },

  cutoutAsset(
    assetId: string,
    payload: { asset_id: string; tolerance?: number; feather?: number },
    signal?: AbortSignal,
  ): Promise<CutoutResult> {
    return request<CutoutResult>(`/api/assets/${encodeURIComponent(assetId)}/cutout`, {
      method: 'POST',
      body: payload,
      signal,
    });
  },

  listAssets(bookId: string, signal?: AbortSignal): Promise<Asset[]> {
    return request<Asset[]>(`/api/books/${encodeURIComponent(bookId)}/assets`, { signal });
  },

  // --- 5. 对话（SSE） --------------------------------------------------------
  createDialogueSession(
    bookId: string,
    payload: { character_id: string; title?: string },
    signal?: AbortSignal,
  ): Promise<DialogueSession> {
    return request<DialogueSession>(
      `/api/books/${encodeURIComponent(bookId)}/dialogue/sessions`,
      { method: 'POST', body: payload, signal },
    );
  },

  listDialogueSessions(bookId: string, signal?: AbortSignal): Promise<DialogueSession[]> {
    return request<DialogueSession[]>(
      `/api/books/${encodeURIComponent(bookId)}/dialogue/sessions`,
      { signal },
    );
  },

  getDialogueSession(sessionId: string, signal?: AbortSignal): Promise<DialogueSessionDetail> {
    return request<DialogueSessionDetail>(
      `/api/dialogue/sessions/${encodeURIComponent(sessionId)}`,
      { signal },
    );
  },

  chat(
    sessionId: string,
    payload: { message: string; top_k?: number; strict?: boolean },
    onEvent: (event: DialogueEvent) => void,
    signal?: AbortSignal,
  ): Promise<void> {
    return streamSSE(
      `/api/dialogue/sessions/${encodeURIComponent(sessionId)}/chat`,
      { strict: true, ...payload },
      dialogueHandler(onEvent),
      signal,
    );
  },

  getDialogueMemory(sessionId: string, signal?: AbortSignal): Promise<DialogueMemory> {
    return request<DialogueMemory>(
      `/api/dialogue/sessions/${encodeURIComponent(sessionId)}/memory`,
      { signal },
    );
  },

  // --- 6. 互动页 -------------------------------------------------------------
  generateInteractive(
    bookId: string,
    payload: { page_id?: string; kind: InteractiveKind; requirement?: string; title?: string },
    signal?: AbortSignal,
  ): Promise<InteractivePage> {
    return request<InteractivePage>(
      `/api/books/${encodeURIComponent(bookId)}/interactive/generate`,
      { method: 'POST', body: payload, signal },
    );
  },

  listInteractive(bookId: string, signal?: AbortSignal): Promise<InteractivePage[]> {
    return request<InteractivePage[]>(`/api/books/${encodeURIComponent(bookId)}/interactive`, { signal });
  },

  getInteractive(interactiveId: string, signal?: AbortSignal): Promise<InteractivePage> {
    return request<InteractivePage>(`/api/interactive/${encodeURIComponent(interactiveId)}`, { signal });
  },

  updateInteractive(
    interactiveId: string,
    payload: { title?: string; html?: string; css?: string; js?: string; status?: 'draft' | 'approved' },
    signal?: AbortSignal,
  ): Promise<InteractivePage> {
    return request<InteractivePage>(`/api/interactive/${encodeURIComponent(interactiveId)}`, {
      method: 'PUT',
      body: payload,
      signal,
    });
  },

  getInteractivePreview(interactiveId: string, signal?: AbortSignal): Promise<InteractivePreview> {
    return request<InteractivePreview>(
      `/api/interactive/${encodeURIComponent(interactiveId)}/preview`,
      { signal },
    );
  },

  insertInteractive(
    interactiveId: string,
    pageId: string,
    signal?: AbortSignal,
  ): Promise<InteractivePage> {
    return request<InteractivePage>(
      `/api/interactive/${encodeURIComponent(interactiveId)}/insert`,
      { method: 'POST', body: { page_id: pageId }, signal },
    );
  },

  // --- 7. 质量看板 / 评测 ----------------------------------------------------
  metricsOverview(signal?: AbortSignal): Promise<MetricsOverview> {
    return request<MetricsOverview>('/api/metrics/overview', { signal });
  },

  listTraces(params: { kind?: string; limit?: number } = {}, signal?: AbortSignal): Promise<TraceOut[]> {
    const query = new URLSearchParams();
    if (params.kind) query.set('kind', params.kind);
    if (params.limit) query.set('limit', String(params.limit));
    const suffix = query.toString() ? `?${query.toString()}` : '';
    return request<TraceOut[]>(`/api/metrics/traces${suffix}`, { signal });
  },

  evalLatest(signal?: AbortSignal): Promise<EvalReport> {
    return request<EvalReport>('/api/metrics/eval/latest', { signal });
  },

  evalRun(
    payload: { dataset?: string; provider?: string } = {},
    signal?: AbortSignal,
  ): Promise<EvalReport> {
    return request<EvalReport>('/api/metrics/eval/run', { method: 'POST', body: payload, signal });
  },

  buildTrainingDataset(
    payload: { min_cases?: number } = {},
    signal?: AbortSignal,
  ): Promise<TrainingDatasetReport> {
    return request<TrainingDatasetReport>('/api/training/dataset', {
      method: 'POST',
      body: payload,
      signal,
    });
  },

  // --- 11. 角色音色设置 -------------------------------------------------------
  getBookVoices(bookId: string, signal?: AbortSignal): Promise<BookVoiceSettings> {
    return request<BookVoiceSettings>(`/api/books/${encodeURIComponent(bookId)}/voices`, { signal });
  },

  setCharacterVoices(
    bookId: string,
    payload: { voices?: Record<string, string>; narrator_voice?: string },
    signal?: AbortSignal,
  ): Promise<BookVoiceSettings> {
    return request<BookVoiceSettings>(`/api/books/${encodeURIComponent(bookId)}/character-voices`, {
      method: 'PUT',
      body: payload,
      signal,
    });
  },

  // --- 10. 角色舞台 -----------------------------------------------------------
  getStage(bookId: string, signal?: AbortSignal): Promise<StageBook> {
    return request<StageBook>(`/api/books/${encodeURIComponent(bookId)}/stage`, { signal });
  },

  speakCharacter(characterId: string, text: string, signal?: AbortSignal): Promise<SpeakResult> {
    return request<SpeakResult>(`/api/characters/${encodeURIComponent(characterId)}/speak`, {
      method: 'POST',
      body: { text },
      signal,
    });
  },

  // --- 9. 页面动效（图生视频 / 本地循环动效） -------------------------------
  animateStatus(signal?: AbortSignal): Promise<AnimateStatus> {
    return request<AnimateStatus>('/api/animate/status', { signal });
  },

  animatePage(
    pageId: string,
    payload: { prompt?: string; duration?: number; force?: boolean } = {},
    signal?: AbortSignal,
  ): Promise<AnimateResult> {
    return request<AnimateResult>(`/api/pages/${encodeURIComponent(pageId)}/animate`, {
      method: 'POST',
      body: payload,
      signal,
    });
  },

  // --- 8. 动态绘本配音 -------------------------------------------------------
  narrationVoices(signal?: AbortSignal): Promise<NarrationVoiceCatalog> {
    return request<NarrationVoiceCatalog>('/api/narration/voices', { signal });
  },

  getNarration(bookId: string, signal?: AbortSignal): Promise<NarrationResult> {
    return request<NarrationResult>(`/api/books/${encodeURIComponent(bookId)}/narration`, { signal });
  },

  generateNarration(
    bookId: string,
    payload: {
      narrator_voice?: string;
      character_voices?: Record<string, string>;
      page_ids?: string[];
      force?: boolean;
    } = {},
    signal?: AbortSignal,
  ): Promise<NarrationResult> {
    return request<NarrationResult>(`/api/books/${encodeURIComponent(bookId)}/narration`, {
      method: 'POST',
      body: payload,
      signal,
    });
  },
};

export type Api = typeof api;
