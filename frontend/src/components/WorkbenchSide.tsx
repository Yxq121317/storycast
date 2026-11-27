import { useState } from 'react';
import { api, errorText } from '../api/client';
import { useElapsedSeconds } from '../hooks/useElapsedSeconds';
import type { PushToast } from '../hooks/useToasts';
import type {
  BookDetail,
  InteractiveKind,
  InteractivePage,
  InteractivePreview,
  Page,
  StoryMemory,
  StoryOutline,
} from '../types';
import { INTERACTIVE_KIND_LABELS } from '../types';
import { clip, cn, fmtDate } from '../utils';
import { Modal } from './Modal';
import {
  Badge,
  EmptyState,
  ErrorBlock,
  LoadingBlock,
  Spinner,
} from './ui';

const BIBLE_LABELS: Record<string, string> = {
  theme: '主题',
  age_group: '年龄段',
  style: '画风',
  moral: '寓意',
  tone: '语气',
  title: '书名',
};

function bibleValue(value: unknown): string {
  if (value === null || value === undefined || value === '') return '—';
  if (typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean') {
    return String(value);
  }
  try {
    return JSON.stringify(value);
  } catch {
    return String(value);
  }
}

// ---------------------------------------------------------------------------
// 故事大纲
// ---------------------------------------------------------------------------

export function OutlinePanel({
  outline,
  book,
  onSelectPageIndex,
}: {
  outline: StoryOutline | null;
  book: BookDetail;
  onSelectPageIndex: (index: number) => void;
}) {
  const bible = book.memory?.bible ?? {};
  return (
    <section className="panel side-panel">
      <header className="side-panel__head">
        <h2>
          <span aria-hidden="true">🗺️</span> 故事大纲
        </h2>
        {outline ? <Badge tone="green">{outline.pages.length} 页</Badge> : null}
      </header>

      {outline ? (
        <div className="outline">
          <h3>{outline.title}</h3>
          <p className="outline__synopsis">{outline.synopsis || '（无梗概）'}</p>
          <div className="outline__tags">
            {outline.visual_style ? <Badge tone="amber">{outline.visual_style}</Badge> : null}
            {outline.moral ? <Badge tone="green">寓意：{outline.moral}</Badge> : null}
          </div>
          {outline.characters_planned.length > 0 ? (
            <div className="chip-row">
              <span className="chip-row__label">计划角色</span>
              {outline.characters_planned.map((name) => (
                <span key={name} className="chip chip--character">
                  👤 {name}
                </span>
              ))}
            </div>
          ) : null}
          <ol className="outline-pages">
            {outline.pages.map((item) => (
              <li key={`${item.index}-${item.title}`}>
                <button type="button" onClick={() => onSelectPageIndex(item.index)} title="跳到对应页卡">
                  <span className="outline-pages__no">{item.index}</span>
                  <span className="outline-pages__body">
                    <strong>{item.title}</strong>
                    {item.goal ? <em>情节功能：{item.goal}</em> : null}
                    {item.beats ? <small>{clip(item.beats, 64)}</small> : null}
                    {item.characters.length > 0 ? (
                      <small className="outline-pages__chars">{item.characters.join(' · ')}</small>
                    ) : null}
                  </span>
                </button>
              </li>
            ))}
          </ol>
        </div>
      ) : book.synopsis || bible.theme ? (
        <div className="outline">
          <h3>{book.title}</h3>
          <p className="outline__synopsis">{book.synopsis || '（暂无梗概，生成故事后会写入）'}</p>
          <div className="outline__tags">
            {bible.theme ? <Badge tone="amber">主题：{bibleValue(bible.theme)}</Badge> : null}
            {book.moral || bible.moral ? (
              <Badge tone="green">寓意：{book.moral || bibleValue(bible.moral)}</Badge>
            ) : null}
          </div>
          <p className="side-panel__hint">分页大纲会在生成故事时通过 SSE「outline_ready」事件写入本面板。</p>
        </div>
      ) : (
        <EmptyState
          icon="🗺️"
          title="还没有故事大纲"
          description="点击顶部「开始生成故事」，SSE 时间线会先产出大纲（outline_ready），再逐页生成。"
        />
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------
// 跨页记忆快照
// ---------------------------------------------------------------------------

export function MemoryPanel({ memory }: { memory: StoryMemory | null }) {
  const bibleEntries = memory ? Object.entries(memory.bible ?? {}) : [];
  const states = memory ? Object.values(memory.character_state ?? {}) : [];
  const foreshadows = memory?.foreshadow ?? [];
  return (
    <section className="panel side-panel">
      <header className="side-panel__head">
        <h2>
          <span aria-hidden="true">🧠</span> 跨页记忆
        </h2>
        {memory ? <Badge tone="gray">前 {memory.last_page_index} 页</Badge> : null}
      </header>

      {!memory ? (
        <EmptyState
          icon="🧠"
          title="暂无记忆快照"
          description="生成到第 1 页后，rolling_summary 与角色状态会实时更新，保证后续页面不跑偏。"
        />
      ) : (
        <div className="memory">
          {bibleEntries.length > 0 ? (
            <div className="memory__block">
              <h3>全局设定 bible</h3>
              <dl className="kv-list">
                {bibleEntries.map(([key, value]) => (
                  <div className="kv" key={key}>
                    <dt>{BIBLE_LABELS[key] ?? key}</dt>
                    <dd>{bibleValue(value)}</dd>
                  </div>
                ))}
              </dl>
            </div>
          ) : null}

          <div className="memory__block">
            <h3>前文摘要 rolling_summary</h3>
            <p className={cn('memory__summary', !memory.rolling_summary && 'muted')}>
              {memory.rolling_summary || '（还没有摘要，生成下一页后刷新）'}
            </p>
          </div>

          <div className="memory__block">
            <h3>角色当前状态</h3>
            {states.length === 0 ? (
              <p className="muted">暂无角色状态</p>
            ) : (
              <ul className="state-list">
                {states.map((state) => (
                  <li key={state.name}>
                    <strong>{state.name}</strong>
                    <span className="muted">{state.role}</span>
                    <p>{state.state || '（无状态描述）'}</p>
                    <small>最后出现：第 {state.last_seen_page || '—'} 页</small>
                  </li>
                ))}
              </ul>
            )}
          </div>

          <div className="memory__block">
            <h3>伏笔 foreshadow</h3>
            {foreshadows.length === 0 ? (
              <p className="muted">暂无伏笔记录</p>
            ) : (
              <ul className="foreshadow-list">
                {foreshadows.map((item) => (
                  <li key={item.id}>
                    <Badge
                      tone={
                        item.status === 'paid_off' ? 'green' : item.status === 'dropped' ? 'rose' : 'amber'
                      }
                    >
                      {item.status === 'paid_off' ? '已回收' : item.status === 'dropped' ? '已丢弃' : '待回收'}
                    </Badge>
                    <span>{item.hint}</span>
                    <small>
                      埋于第 {item.setup_page} 页
                      {item.payoff_page ? ` · 回收于第 ${item.payoff_page} 页` : ''}
                    </small>
                  </li>
                ))}
              </ul>
            )}
          </div>
        </div>
      )}
    </section>
  );
}

// ---------------------------------------------------------------------------
// 互动页
// ---------------------------------------------------------------------------

const KIND_OPTIONS: InteractiveKind[] = ['tap', 'drag', 'quiz', 'sort', 'reveal', 'paint'];

export function InteractivePanel({
  bookId,
  pages,
  interactivePages,
  selectedPage,
  onReload,
  onSelectPage,
  push,
}: {
  bookId: string;
  pages: Page[];
  interactivePages: InteractivePage[];
  selectedPage: Page | null;
  onReload: () => void;
  onSelectPage: (pageId: string) => void;
  push: PushToast;
}) {
  const [kind, setKind] = useState<InteractiveKind>('tap');
  const [requirement, setRequirement] = useState('');
  const [generating, setGenerating] = useState(false);
  const elapsed = useElapsedSeconds(generating);
  const [preview, setPreview] = useState<{
    title: string;
    document: string;
    loading: boolean;
    error: string | null;
  } | null>(null);
  const [insertingId, setInsertingId] = useState<string | null>(null);

  const generate = async () => {
    if (pages.length === 0) {
      push('请先生成绘本页，再生成互动页', 'error');
      return;
    }
    setGenerating(true);
    try {
      const created = await api.generateInteractive(bookId, {
        page_id: selectedPage?.id ?? '',
        kind,
        requirement: requirement.trim(),
        title: selectedPage ? `第 ${selectedPage.index} 页 · ${INTERACTIVE_KIND_LABELS[kind]}互动` : '',
      });
      push(
        `互动页《${created.title}》已生成（${created.degraded ? '降级离线模板' : created.provider || 'LLM'}）`,
        'success',
      );
      setRequirement('');
      onReload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setGenerating(false);
    }
  };

  const openPreview = async (item: InteractivePage) => {
    setPreview({ title: item.title, document: '', loading: true, error: null });
    try {
      const data: InteractivePreview = await api.getInteractivePreview(item.id);
      setPreview({ title: item.title, document: data.document, loading: false, error: null });
    } catch (caught) {
      setPreview({ title: item.title, document: '', loading: false, error: errorText(caught) });
    }
  };

  const insert = async (item: InteractivePage) => {
    if (!selectedPage) {
      push('请先在左侧选择要插入的绘本页', 'error');
      return;
    }
    setInsertingId(item.id);
    try {
      await api.insertInteractive(item.id, selectedPage.id);
      push(`互动页《${item.title}》已插入第 ${selectedPage.index} 页`, 'success');
      onReload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setInsertingId(null);
    }
  };

  return (
    <section className="panel side-panel">
      <header className="side-panel__head">
        <h2>
          <span aria-hidden="true">🎮</span> 互动页
        </h2>
        <Badge tone="gray">{interactivePages.length} 个</Badge>
      </header>

      <div className="interactive-form">
        <div className="form-grid form-grid--tight">
          <label className="field">
            <span>互动类型</span>
            <select className="select" value={kind} onChange={(event) => setKind(event.target.value as InteractiveKind)}>
              {KIND_OPTIONS.map((value) => (
                <option key={value} value={value}>
                  {INTERACTIVE_KIND_LABELS[value]}
                </option>
              ))}
            </select>
          </label>
          <label className="field">
            <span>关联页</span>
            <select
              className="select"
              value={selectedPage?.id ?? ''}
              disabled={pages.length === 0}
              onChange={(event) => {
                if (event.target.value) onSelectPage(event.target.value);
              }}
            >
              {pages.length === 0 ? <option value="">暂无可关联页</option> : null}
              {pages.map((page) => (
                <option key={page.id} value={page.id}>
                  第 {page.index} 页 · {clip(page.title, 16)}
                </option>
              ))}
            </select>
          </label>
        </div>
        <label className="field field--full">
          <span>补充要求（可选）</span>
          <input
            className="input"
            maxLength={600}
            placeholder="例如：点击树叶会飘落并播放颜色名称"
            value={requirement}
            onChange={(event) => setRequirement(event.target.value)}
          />
        </label>
        <button type="button" className="btn btn--primary btn--block" onClick={generate} disabled={generating}>
          {generating ? <Spinner label={`生成互动页… ${elapsed}s`} /> : '✨ 生成互动页'}
        </button>
        <p className="side-panel__hint">
          单文件、无外链、无网络请求；预览走 <code>iframe sandbox="allow-scripts"</code>，不会碰到教师端页面。
        </p>
      </div>

      {interactivePages.length === 0 ? (
        <EmptyState
          icon="🎮"
          title="还没有互动页"
          description="选一个互动类型，为当前页生成可点击/拖拽/问答的互动小游戏。"
        />
      ) : (
        <ul className="interactive-list">
          {interactivePages.map((item) => (
            <li key={item.id} className="interactive-item">
              <div className="interactive-item__head">
                <strong>{item.title}</strong>
                <div className="interactive-item__badges">
                  <Badge tone="amber">{INTERACTIVE_KIND_LABELS[item.kind]}</Badge>
                  <Badge tone={item.status === 'approved' ? 'green' : 'gray'}>
                    {item.status === 'approved' ? '已通过' : '草稿'}
                  </Badge>
                  {item.degraded ? <Badge tone="rose">离线模板</Badge> : null}
                </div>
              </div>
              {item.description ? <p className="interactive-item__desc">{clip(item.description, 90)}</p> : null}
              <div className="interactive-item__meta">
                {item.page_index ? <span>绑定第 {item.page_index} 页</span> : <span>未绑定页</span>}
                <span>{fmtDate(item.created_at)}</span>
              </div>
              <div className="interactive-item__actions">
                <button type="button" className="btn btn--sm" onClick={() => openPreview(item)}>
                  👁 沙箱预览
                </button>
                <button
                  type="button"
                  className="btn btn--sm btn--ghost"
                  onClick={() => insert(item)}
                  disabled={insertingId === item.id || !selectedPage}
                  title={selectedPage ? `插入到第 ${selectedPage.index} 页` : '请先选择页卡'}
                >
                  {insertingId === item.id ? <Spinner label="插入中…" /> : '＋ 插入到当前页'}
                </button>
              </div>
            </li>
          ))}
        </ul>
      )}

      {preview ? (
        <Modal
          title={`沙箱预览 · ${preview.title}`}
          subtitle='iframe sandbox="allow-scripts"（无 allow-same-origin，脚本隔离在当前页）'
          size="xl"
          onClose={() => setPreview(null)}
        >
          {preview.loading ? (
            <LoadingBlock label="加载互动页文档…" rows={2} />
          ) : preview.error ? (
            <ErrorBlock
              message={preview.error}
              onRetry={() => {
                const item = interactivePages.find((entry) => entry.title === preview.title);
                if (item) void openPreview(item);
              }}
            />
          ) : (
            <iframe
              className="interactive-frame"
              title={`互动页预览：${preview.title}`}
              sandbox="allow-scripts"
              srcDoc={preview.document}
            />
          )}
        </Modal>
      ) : null}
    </section>
  );
}
