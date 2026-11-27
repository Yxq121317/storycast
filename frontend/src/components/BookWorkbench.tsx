import { useEffect, useMemo, useRef, useState } from 'react';
import { AnimatePresence } from 'motion/react';
import { api, errorText, isAbortError } from '../api/client';
import { useAsyncData } from '../hooks/useAsyncData';
import { useElapsedSeconds } from '../hooks/useElapsedSeconds';
import type { PushToast } from '../hooks/useToasts';
import type {
  Book,
  BookDetail,
  BookReadyData,
  MemoryUpdatedData,
  OutlineReadyData,
  Page,
  PageDeltaData,
  PageReadyData,
  PageStartedData,
  ReviewRequiredData,
  RunStartedData,
  StoryErrorData,
  StoryEvent,
  StoryOutline,
} from '../types';
import {
  BOOK_STATUS_LABELS,
  PAGE_STATUS_LABELS,
  STYLE_OPTIONS,
} from '../types';
import { clip, cn, fmtClock, fmtDate, mergeById, sortPages } from '../utils';
import { Modal } from './Modal';
import { PageCard } from './PageCard';
import { StoryPlayer } from './StoryPlayer';
import { VersionDrawer } from './VersionDrawer';
import {
  Badge,
  BookStatusBadge,
  DegradedBadge,
  ErrorBlock,
  LoadingBlock,
  Spinner,
} from './ui';
import { InteractivePanel, MemoryPanel, OutlinePanel } from './WorkbenchSide';

export interface BookWorkbenchProps {
  bookId: string;
  push: PushToast;
  onBackToLibrary: () => void;
  onBookSummary: (book: Book) => void;
  onOpenCharacters: () => void;
  onOpenDialogue: () => void;
}

type TimelineTone = 'run' | 'ok' | 'warn' | 'error';

interface TimelineEntry {
  key: number;
  type: string;
  title: string;
  detail: string;
  tone: TimelineTone;
  clock: string;
}

interface GenConfig {
  page_count: number;
  style: string;
  extra_instruction: string;
  enable_interaction: boolean;
  review_each_page: boolean;
}

interface RunInfo {
  provider: string;
  degraded: boolean;
  runId: string;
}

interface LivePage {
  index: number;
  title: string;
  text: string;
}

interface ReviewGate {
  page: Page;
  pending: string[];
  streamClosed: boolean;
}

const TIMELINE_TONE_ICON: Record<TimelineTone, string> = {
  run: '▶',
  ok: '✓',
  warn: '!',
  error: '✕',
};

/** 绘本工作台：页列表 + 页卡（预审/编辑/改写/续写/版本）+ 生成面板与 SSE 时间线 + 大纲/记忆/互动页。 */
export function BookWorkbench({
  bookId,
  push,
  onBackToLibrary,
  onBookSummary,
  onOpenCharacters,
  onOpenDialogue,
}: BookWorkbenchProps) {
  const detail = useAsyncData<BookDetail>((signal) => api.getBook(bookId, signal), [bookId]);
  const book = detail.data;
  const pages = useMemo(() => sortPages(book?.pages ?? []), [book?.pages]);

  const [selectedPageId, setSelectedPageId] = useState('');
  const [versionsPageId, setVersionsPageId] = useState<string | null>(null);
  const [config, setConfig] = useState<GenConfig>({
    page_count: 8,
    style: '温暖水彩',
    extra_instruction: '',
    enable_interaction: true,
    review_each_page: false,
  });
  const [timeline, setTimeline] = useState<TimelineEntry[]>([]);
  const [running, setRunning] = useState(false);
  const [runInfo, setRunInfo] = useState<RunInfo | null>(null);
  const [live, setLive] = useState<LivePage | null>(null);
  const [outline, setOutline] = useState<StoryOutline | null>(null);
  const [genError, setGenError] = useState<string | null>(null);
  const [reviewGate, setReviewGate] = useState<ReviewGate | null>(null);
  const [gateBusy, setGateBusy] = useState(false);
  const [gateRejectOpen, setGateRejectOpen] = useState(false);
  const [gateRejectNote, setGateRejectNote] = useState('');
  const [nextBusy, setNextBusy] = useState(false);
  const [playerOpen, setPlayerOpen] = useState(false);

  const elapsed = useElapsedSeconds(running);
  const abortRef = useRef<AbortController | null>(null);
  const seqRef = useRef(1);
  const initRef = useRef('');
  const autoSelectRef = useRef<{ bookId: string; count: number }>({ bookId: '', count: 0 });

  const selectedPage = pages.find((page) => page.id === selectedPageId) ?? null;
  const versionsPage = versionsPageId
    ? pages.find((page) => page.id === versionsPageId) ?? null
    : null;

  // 绘本切换时，把生成参数同步为绘本设置（只同步一次，避免覆盖教师修改）。
  useEffect(() => {
    if (!book) return;
    if (initRef.current === book.id) return;
    initRef.current = book.id;
    setConfig({
      page_count: Math.min(16, Math.max(3, book.page_count || 8)),
      style: book.style || '温暖水彩',
      extra_instruction: '',
      enable_interaction: true,
      review_each_page: false,
    });
    setOutline(null);
    setTimeline([]);
    setRunInfo(null);
    setGenError(null);
    setLive(null);
    setReviewGate(null);
  }, [book]);

  // 通知 App 更新「当前绘本」摘要。
  useEffect(() => {
    if (book) onBookSummary(book);
  }, [book]);

  // 自动选中：首次进入选第 1 页；生成出新页时选最新页。
  useEffect(() => {
    if (!book) return;
    if (pages.length === 0) {
      if (selectedPageId) setSelectedPageId('');
      return;
    }
    const auto = autoSelectRef.current;
    if (auto.bookId !== book.id) {
      autoSelectRef.current = { bookId: book.id, count: pages.length };
      setSelectedPageId(pages[0].id);
      return;
    }
    if (pages.length > auto.count) {
      autoSelectRef.current = { bookId: book.id, count: pages.length };
      setSelectedPageId(pages[pages.length - 1].id);
      return;
    }
    autoSelectRef.current = { bookId: book.id, count: pages.length };
    if (!pages.some((page) => page.id === selectedPageId)) {
      setSelectedPageId(pages[0].id);
    }
  }, [book?.id, pages, selectedPageId]);

  const addTimeline = (type: string, title: string, detail: string, tone: TimelineTone = 'ok') => {
    const entry: TimelineEntry = {
      key: seqRef.current++,
      type,
      title,
      detail,
      tone,
      clock: fmtClock(),
    };
    setTimeline((prev) => [...prev, entry].slice(-90));
  };

  const mergePage = (page: Page) => {
    detail.setData((prev) => (prev ? { ...prev, pages: mergeById(prev.pages, page) } : prev));
  };

  const handleEvent = (event: StoryEvent) => {
    switch (event.type) {
      case 'run_started': {
        const data = event.data as RunStartedData;
        setRunInfo({ provider: data.provider, degraded: Boolean(data.degraded), runId: data.run_id });
        addTimeline(
          'run_started',
          '开始生成',
          `provider=${data.provider || '未知'}${data.degraded ? ' · 已降级离线示例' : ''}`,
          data.degraded ? 'warn' : 'run',
        );
        break;
      }
      case 'outline_ready': {
        const data = event.data as OutlineReadyData;
        setOutline(data.outline);
        addTimeline(
          'outline_ready',
          '大纲已生成',
          `${data.outline.title || '未命名'} · ${data.outline.pages?.length ?? 0} 页`,
        );
        break;
      }
      case 'page_started': {
        const data = event.data as PageStartedData;
        setLive({ index: data.index, title: data.title || '', text: '' });
        addTimeline('page_started', `第 ${data.index} 页开始生成`, data.title || '', 'run');
        break;
      }
      case 'page_delta': {
        const data = event.data as PageDeltaData;
        setLive((prev) =>
          prev && prev.index === data.index
            ? { ...prev, text: prev.text + data.text }
            : { index: data.index, title: prev?.title ?? '', text: data.text },
        );
        break;
      }
      case 'page_ready': {
        const data = event.data as PageReadyData;
        mergePage(data.page);
        setLive(null);
        setSelectedPageId(data.page.id);
        addTimeline('page_ready', `第 ${data.page.index} 页完成`, clip(data.page.title, 40));
        break;
      }
      case 'memory_updated': {
        const data = event.data as MemoryUpdatedData;
        detail.setData((prev) =>
          prev
            ? {
                ...prev,
                memory: prev.memory
                  ? {
                      ...prev.memory,
                      last_page_index: data.last_page_index,
                      rolling_summary: data.rolling_summary,
                    }
                  : {
                      bible: {},
                      character_state: {},
                      rolling_summary: data.rolling_summary,
                      foreshadow: [],
                      last_page_index: data.last_page_index,
                    },
              }
            : prev,
        );
        addTimeline('memory_updated', '跨页记忆已更新', `前 ${data.last_page_index} 页摘要刷新`);
        break;
      }
      case 'review_required': {
        const data = event.data as ReviewRequiredData;
        mergePage(data.page);
        setReviewGate({ page: data.page, pending: data.pending ?? [], streamClosed: false });
        setSelectedPageId(data.page.id);
        addTimeline(
          'review_required',
          `等待预审：第 ${data.page.index} 页`,
          '逐页预审模式暂停，通过 / 退回后继续',
          'warn',
        );
        break;
      }
      case 'book_ready': {
        const data = event.data as BookReadyData;
        detail.setData((prev) => (prev ? { ...prev, ...data.book, pages: data.pages ?? prev.pages } : prev));
        addTimeline(
          'book_ready',
          '全书生成完成',
          `共 ${data.pages?.length ?? 0} 页${data.degraded ? ' · 已降级离线示例' : ''}`,
        );
        break;
      }
      case 'error': {
        const data = event.data as StoryErrorData;
        setGenError(data.message || '生成失败');
        addTimeline('error', '生成出错', data.message || '', 'error');
        push(data.message || '生成失败', 'error');
        break;
      }
      case 'done': {
        addTimeline('done', 'SSE 流结束', '可继续预审、改写或续写', 'ok');
        break;
      }
      default:
        break;
    }
  };

  const startGeneration = async () => {
    if (running) return;
    const controller = new AbortController();
    abortRef.current = controller;
    setRunning(true);
    setLive(null);
    setGenError(null);
    setReviewGate(null);
    setTimeline([]);
    addTimeline('client_start', '提交生成任务', `页数 ${config.page_count} · ${config.style}`, 'run');
    try {
      await api.generateStory(
        bookId,
        {
          page_count: config.page_count,
          style: config.style,
          extra_instruction: config.extra_instruction,
          enable_interaction: config.enable_interaction,
          review_each_page: config.review_each_page,
        },
        handleEvent,
        controller.signal,
      );
    } catch (caught) {
      if (isAbortError(caught)) {
        push('已停止生成', 'info');
        addTimeline('client_abort', '已停止生成', '已保留已完成的页面', 'warn');
      } else {
        const message = errorText(caught);
        setGenError(message);
        addTimeline('error', '生成中断', message, 'error');
        push(message, 'error');
      }
    } finally {
      setRunning(false);
      setLive(null);
      abortRef.current = null;
      // 流结束后标记预审暂停点，展示「生成下一页」循环。
      setReviewGate((prev) => (prev ? { ...prev, streamClosed: true } : prev));
      detail.reload();
    }
  };

  const stopGeneration = () => {
    abortRef.current?.abort();
  };

  const handleGateReview = async (approved: boolean, note = '') => {
    if (!reviewGate) return;
    setGateBusy(true);
    try {
      await api.approvePage(reviewGate.page.id, approved, note);
      push(
        approved
          ? `第 ${reviewGate.page.index} 页预审通过`
          : `第 ${reviewGate.page.index} 页已退回${note ? `：${note}` : ''}`,
        approved ? 'success' : 'info',
      );
      const closed = reviewGate.streamClosed;
      setReviewGate(null);
      setGateRejectOpen(false);
      setGateRejectNote('');
      detail.reload();
      if (closed) await generateNextPage();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setGateBusy(false);
    }
  };

  const generateNextPage = async () => {
    const last = pages[pages.length - 1];
    if (!last) {
      push('还没有页面可续写，请先生成故事', 'error');
      return;
    }
    setNextBusy(true);
    addTimeline('next_start', '逐页预审：生成下一页', `从第 ${last.index} 页续写 1 页`, 'run');
    try {
      const result = await api.continuePage(last.id, {
        instruction: config.extra_instruction,
        count: 1,
      });
      const added = result.pages ?? [];
      const newest = added[added.length - 1];
      push(
        added.length > 0
          ? `已生成第 ${added.map((item) => item.index).join('、')} 页，请继续预审`
          : '已生成下一页',
        'success',
      );
      if (newest) {
        mergePage(newest);
        setSelectedPageId(newest.id);
        setReviewGate({ page: newest, pending: [], streamClosed: true });
        addTimeline('page_ready', `第 ${newest.index} 页完成`, clip(newest.title, 40));
      }
      detail.reload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setNextBusy(false);
    }
  };

  const selectPageById = (pageId: string) => {
    if (pages.some((page) => page.id === pageId)) setSelectedPageId(pageId);
  };

  if (!book) {
    return (
      <div className="workspace-page">
        {detail.loading ? (
          <LoadingBlock label="加载绘本书详情…" rows={5} />
        ) : (
          <ErrorBlock message={detail.error ?? '绘本不存在'} onRetry={detail.reload} />
        )}
      </div>
    );
  }

  const approvedCount = pages.filter((page) => page.status === 'approved').length;
  const pendingCount = pages.filter((page) => page.status === 'pending').length;
  const reviewingCount = pages.filter((page) => page.status === 'reviewing').length;

  return (
    <div className="workspace-page workbench">
      <header className="workbench-head">
        <button type="button" className="btn btn--ghost btn--sm" onClick={onBackToLibrary}>
          ← 课程库
        </button>
        <div className="workbench-head__title">
          <span className="eyebrow">绘本工作台</span>
          <h1>{book.title}</h1>
          <div className="workbench-head__meta">
            <Badge tone="amber">{book.style}</Badge>
            <BookStatusBadge status={book.status} />
            <span>
              {book.page_ready_count}/{book.page_count} 页就绪
            </span>
            <span>{book.character_count} 个角色</span>
            <span>更新于 {fmtDate(book.updated_at)}</span>
            {book.synopsis ? <span className="workbench-head__synopsis">梗概：{clip(book.synopsis, 42)}</span> : null}
          </div>
        </div>
        <div className="workbench-head__actions">
          <button
            type="button"
            className="btn btn--sm btn--primary"
            onClick={() => setPlayerOpen(true)}
            disabled={pages.length === 0}
            title={pages.length === 0 ? '先生成故事页，再放映动态绘本' : '把整本绘本按节播放成动态绘本'}
            data-testid="open-story-player"
          >
            ▶ 动态绘本
          </button>
          <button type="button" className="btn btn--sm" onClick={detail.reload} disabled={detail.loading}>
            ↻ 刷新
          </button>
          <button type="button" className="btn btn--sm" onClick={onOpenCharacters}>
            🐰 角色工坊
          </button>
          <button type="button" className="btn btn--sm" onClick={onOpenDialogue}>
            🎭 对话舞台
          </button>
        </div>
      </header>

      <div className="workbench-grid">
        <aside className="workbench-left">
          <section className="panel page-list-panel">
            <header className="side-panel__head">
              <h2>
                <span aria-hidden="true">📑</span> 页面
              </h2>
              <Badge tone="gray">{pages.length} 页</Badge>
            </header>
            {pages.length === 0 ? (
              <p className="side-panel__hint">还没有页，先在顶部生成故事。</p>
            ) : (
              <ol className="page-list">
                {pages.map((page) => (
                  <li key={page.id}>
                    <button
                      type="button"
                      className={cn('page-list__item', page.id === selectedPageId && 'is-active')}
                      onClick={() => setSelectedPageId(page.id)}
                      title={page.title}
                    >
                      <span className="page-list__no">{page.index}</span>
                      <span className={`page-state-dot page-state-dot--${page.status}`} aria-hidden="true" />
                      <span className="page-list__body">
                        <strong>{clip(page.title, 12) || '未命名'}</strong>
                        <small>
                          v{page.version} · {PAGE_STATUS_LABELS[page.status]}
                        </small>
                      </span>
                      {running && live?.index === page.index ? <span className="page-list__live">…</span> : null}
                    </button>
                  </li>
                ))}
              </ol>
            )}
          </section>

          <section className="panel page-list-panel">
            <header className="side-panel__head">
              <h2>
                <span aria-hidden="true">✅</span> 预审进度
              </h2>
            </header>
            <div className="review-stats">
              <div className="review-stats__item review-stats__item--green">
                <strong>{approvedCount}</strong>
                <span>已通过</span>
              </div>
              <div className="review-stats__item review-stats__item--amber">
                <strong>{reviewingCount}</strong>
                <span>预审中</span>
              </div>
              <div className="review-stats__item review-stats__item--gray">
                <strong>{pendingCount}</strong>
                <span>待审核</span>
              </div>
            </div>
            <p className="side-panel__hint">
              书本状态：{BOOK_STATUS_LABELS[book.status] ?? book.status}
              {config.review_each_page ? ' · 逐页预审已开启' : ''}
            </p>
          </section>
        </aside>

        <main className="workbench-center">
          <section className="panel generate-panel">
            <header className="generate-panel__head">
              <div>
                <h2>故事生成</h2>
                <p>SSE 实时事件：大纲 → 逐页生成 → 记忆更新 → 预审/完成</p>
              </div>
              <div className="generate-panel__status">
                {runInfo ? <DegradedBadge degraded={runInfo.degraded} provider={runInfo.provider} /> : null}
                {running ? <Spinner label={`生成中 ${elapsed}s`} /> : null}
                {!running && !runInfo ? <Badge tone="gray">尚未运行</Badge> : null}
              </div>
            </header>

            <div className="generate-form">
              <label className="field field--xs">
                <span>页数</span>
                <input
                  className="input"
                  type="number"
                  min={3}
                  max={16}
                  value={config.page_count}
                  disabled={running}
                  onChange={(event) =>
                    setConfig({
                      ...config,
                      page_count: Math.max(3, Math.min(16, Number(event.target.value) || 8)),
                    })
                  }
                />
              </label>
              <label className="field">
                <span>画风</span>
                <select
                  className="select"
                  value={config.style}
                  disabled={running}
                  onChange={(event) => setConfig({ ...config, style: event.target.value })}
                >
                  {STYLE_OPTIONS.map((style) => (
                    <option key={style} value={style}>
                      {style}
                    </option>
                  ))}
                </select>
              </label>
              <label className="field field--grow">
                <span>补充要求</span>
                <input
                  className="input"
                  maxLength={600}
                  value={config.extra_instruction}
                  disabled={running}
                  placeholder="例如：结尾要有分享环节；主角是好奇的小兔子"
                  onChange={(event) => setConfig({ ...config, extra_instruction: event.target.value })}
                />
              </label>
              <label className="field field--check">
                <input
                  type="checkbox"
                  checked={config.enable_interaction}
                  disabled={running}
                  onChange={(event) =>
                    setConfig({ ...config, enable_interaction: event.target.checked })
                  }
                />
                <span>生成互动点</span>
              </label>
              <label className="field field--check">
                <input
                  type="checkbox"
                  checked={config.review_each_page}
                  disabled={running}
                  onChange={(event) =>
                    setConfig({ ...config, review_each_page: event.target.checked })
                  }
                />
                <span>逐页预审</span>
              </label>
              <div className="generate-form__actions">
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={startGeneration}
                  disabled={running}
                >
                  {running ? (
                    <Spinner label="生成中…" />
                  ) : pages.length > 0 ? (
                    '↻ 重新生成故事'
                  ) : (
                    '✨ 开始生成故事'
                  )}
                </button>
                {running ? (
                  <button type="button" className="btn btn--ghost" onClick={stopGeneration}>
                    ■ 停止
                  </button>
                ) : null}
                {!running && config.review_each_page && pages.length > 0 ? (
                  <button type="button" className="btn" onClick={generateNextPage} disabled={nextBusy}>
                    {nextBusy ? <Spinner label="生成中…" /> : '生成下一页 →'}
                  </button>
                ) : null}
              </div>
            </div>

            {genError ? <ErrorBlock message={genError} onRetry={startGeneration} compact /> : null}

            {timeline.length === 0 ? (
              <p className="generate-panel__placeholder">
                点击「开始生成故事」后，这里会按 SSE 事件顺序出现：outline_ready → page_started / page_delta /
                page_ready → memory_updated → review_required → book_ready。
              </p>
            ) : (
              <ol className="timeline" aria-label="生成时间线">
                {timeline.map((entry) => (
                  <li key={entry.key} className={`timeline__item timeline__item--${entry.tone}`}>
                    <span className="timeline__dot" aria-hidden="true">
                      {TIMELINE_TONE_ICON[entry.tone]}
                    </span>
                    <span className="timeline__body">
                      <strong>{entry.title}</strong>
                      {entry.detail ? <em>{entry.detail}</em> : null}
                    </span>
                    <span className="timeline__meta">
                      <code>{entry.type}</code>
                      <time>{entry.clock}</time>
                    </span>
                  </li>
                ))}
              </ol>
            )}
          </section>

          {reviewGate ? (
            <div className="review-banner" role="alert">
              <div className="review-banner__body">
                <Badge tone="amber">逐页预审</Badge>
                <div>
                  <strong>
                    第 {reviewGate.page.index} 页《{reviewGate.page.title}》已完成
                  </strong>
                  <p>
                    {reviewGate.streamClosed
                      ? '通过 / 退回后，点「生成下一页」继续循环，直到全书完成。'
                      : '通过 / 退回后，生成会自动继续到下一页。'}
                  </p>
                </div>
              </div>
              <div className="review-banner__actions">
                <button
                  type="button"
                  className="btn btn--sm btn--success"
                  onClick={() => handleGateReview(true)}
                  disabled={gateBusy}
                >
                  ✓ 通过
                </button>
                <button
                  type="button"
                  className="btn btn--sm btn--ghost"
                  onClick={() => setGateRejectOpen(true)}
                  disabled={gateBusy}
                >
                  ↩ 退回
                </button>
                {reviewGate.streamClosed ? (
                  <button
                    type="button"
                    className="btn btn--sm btn--primary"
                    onClick={generateNextPage}
                    disabled={nextBusy || gateBusy}
                  >
                    {nextBusy ? <Spinner label="生成中…" /> : '生成下一页 →'}
                  </button>
                ) : (
                  <Spinner label="等待继续…" />
                )}
              </div>
            </div>
          ) : null}

          {live ? (
            <section className="panel streaming-card">
              <header className="streaming-card__head">
                <Spinner label={`正在生成第 ${live.index} 页`} />
                {live.title ? <strong>{live.title}</strong> : null}
              </header>
              <div className="streaming-text">
                {live.text || '等待文案增量…'}
                <span className="streaming-caret" aria-hidden="true" />
              </div>
            </section>
          ) : null}

          <PageCard
            page={selectedPage}
            onReload={detail.reload}
            onOpenVersions={(page) => setVersionsPageId(page.id)}
            push={push}
            generating={running}
          />
        </main>

        <aside className="workbench-right">
          <OutlinePanel
            outline={outline}
            book={book}
            onSelectPageIndex={(index) => {
              const target = pages.find((page) => page.index === index);
              if (target) setSelectedPageId(target.id);
              else push(`第 ${index} 页还没有生成`, 'info');
            }}
          />
          <MemoryPanel memory={book.memory} />
          <InteractivePanel
            bookId={bookId}
            pages={pages}
            interactivePages={book.interactive_pages ?? []}
            selectedPage={selectedPage}
            onReload={detail.reload}
            onSelectPage={selectPageById}
            push={push}
          />
        </aside>
      </div>

      {gateRejectOpen && reviewGate ? (
        <Modal
          title={`退回第 ${reviewGate.page.index} 页`}
          subtitle="退回会记录预审意见，并可继续生成下一页"
          size="sm"
          onClose={() => setGateRejectOpen(false)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setGateRejectOpen(false)}>
                取消
              </button>
              <button
                type="button"
                className="btn btn--danger"
                onClick={() => handleGateReview(false, gateRejectNote.trim())}
                disabled={gateBusy}
              >
                {gateBusy ? <Spinner label="提交中…" /> : '确认退回'}
              </button>
            </>
          }
        >
          <label className="field field--full">
            <span>退回原因（可选）</span>
            <textarea
              className="textarea"
              rows={3}
              maxLength={200}
              placeholder="例如：这一页缺少互动点 / 语言对中班偏难"
              value={gateRejectNote}
              onChange={(event) => setGateRejectNote(event.target.value)}
            />
          </label>
        </Modal>
      ) : null}

      {versionsPage ? (
        <VersionDrawer
          page={versionsPage}
          onClose={() => setVersionsPageId(null)}
          onRolledBack={detail.reload}
          push={push}
        />
      ) : null}

      <AnimatePresence>
        {playerOpen && book ? <StoryPlayer book={book} onClose={() => setPlayerOpen(false)} /> : null}
      </AnimatePresence>
    </div>
  );
}
