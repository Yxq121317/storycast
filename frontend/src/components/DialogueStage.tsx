import { useEffect, useMemo, useRef, useState } from 'react';
import { api, errorText, isAbortError } from '../api/client';
import type { BookOptionsState, BookOption } from '../hooks/useBookOptions';
import { useAsyncData } from '../hooks/useAsyncData';
import type { PushToast } from '../hooks/useToasts';
import type {
  BookDetail,
  Citation,
  DialogueEvent,
  DialogueFaithfulnessData,
  DialogueMessage,
  DialogueSession,
  DialogueSessionDetail,
  FaithfulnessReport,
} from '../types';
import { QUICK_QUESTIONS, VERDICT_LABELS } from '../types';
import { assetSrc, clip, cn, fmtDate, fmtMs, initials, pct, scorePercent } from '../utils';
import { BookPicker } from './BookPicker';
import {
  Badge,
  EmptyState,
  ErrorBlock,
  KeyValue,
  LoadingBlock,
  ProgressBar,
  ScoreGauge,
  Spinner,
} from './ui';

export interface DialogueStageProps {
  bookId: string;
  bookOptions: BookOptionsState;
  onPickBook: (option: BookOption) => void;
  push: PushToast;
  onOpenWorkbench: () => void;
}

interface StreamingReply {
  content: string;
  citations: Citation[];
  faithfulness: FaithfulnessReport | null;
}

const VERDICT_TONE: Record<string, 'green' | 'amber' | 'rose'> = {
  faithful: 'green',
  minor_drift: 'amber',
  off_character: 'rose',
};

/** 对话舞台：会话列表 + 流式聊天气泡 + 引用依据 + 忠实度仪表 + 投屏模式。 */
export function DialogueStage({
  bookId,
  bookOptions,
  onPickBook,
  push,
  onOpenWorkbench,
}: DialogueStageProps) {
  const detail = useAsyncData<BookDetail | null>(
    (signal) => (bookId ? api.getBook(bookId, signal) : Promise.resolve(null)),
    [bookId],
  );
  const book = detail.data;
  const characters = book?.characters ?? [];

  const sessions = useAsyncData<DialogueSession[]>(
    (signal) => (bookId ? api.listDialogueSessions(bookId, signal) : Promise.resolve([])),
    [bookId],
  );

  const [activeSessionId, setActiveSessionId] = useState('');
  const sessionDetail = useAsyncData<DialogueSessionDetail | null>(
    (signal) => (activeSessionId ? api.getDialogueSession(activeSessionId, signal) : Promise.resolve(null)),
    [activeSessionId],
  );

  const [messages, setMessages] = useState<DialogueMessage[]>([]);
  const [streaming, setStreaming] = useState<StreamingReply | null>(null);
  const [selectedMessageId, setSelectedMessageId] = useState<string | null>(null);
  const [input, setInput] = useState('');
  const [sending, setSending] = useState(false);
  const [creating, setCreating] = useState(false);
  const [newCharacterId, setNewCharacterId] = useState('');
  const [newTitle, setNewTitle] = useState('');
  const [projection, setProjection] = useState(false);

  const chatEndRef = useRef<HTMLDivElement | null>(null);
  const projectionEndRef = useRef<HTMLDivElement | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  const pendingRef = useRef<{ citations: Citation[]; faithfulness: FaithfulnessReport | null }>({
    citations: [],
    faithfulness: null,
  });

  const session = sessionDetail.data?.session ?? sessions.data?.find((item) => item.id === activeSessionId) ?? null;

  // 切换绘本：重置会话选择。
  useEffect(() => {
    setActiveSessionId('');
    setMessages([]);
    setStreaming(null);
    setSelectedMessageId(null);
    setProjection(false);
    setNewCharacterId('');
    setNewTitle('');
  }, [bookId]);

  // 自动选择第一个会话；会话列表更新后做一次校验。
  useEffect(() => {
    const list = sessions.data ?? [];
    if (list.length === 0) return;
    if (!list.some((item) => item.id === activeSessionId)) {
      setActiveSessionId(list[0].id);
    }
  }, [sessions.data, activeSessionId]);

  // 载入会话消息（含刷新后的服务端真值）。
  useEffect(() => {
    if (!sessionDetail.data) return;
    setMessages(sessionDetail.data.messages ?? []);
    const lastCharacter = [...(sessionDetail.data.messages ?? [])]
      .reverse()
      .find((item) => item.role === 'character');
    setSelectedMessageId(lastCharacter?.id ?? null);
  }, [sessionDetail.data]);

  // 聊天 / 投屏自动滚到底部。
  useEffect(() => {
    chatEndRef.current?.scrollIntoView({ block: 'end', behavior: 'smooth' });
  }, [messages.length, streaming?.content, sending]);

  useEffect(() => {
    if (!projection) return;
    projectionEndRef.current?.scrollIntoView({ block: 'end' });
  }, [projection, messages.length, streaming?.content]);

  // 投屏模式 Esc 退出。
  useEffect(() => {
    if (!projection) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setProjection(false);
    };
    document.addEventListener('keydown', onKeyDown);
    const previous = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.removeEventListener('keydown', onKeyDown);
      document.body.style.overflow = previous;
    };
  }, [projection]);

  const selectedMessage = useMemo(() => {
    if (selectedMessageId) {
      const found = messages.find((item) => item.id === selectedMessageId);
      if (found) return found;
    }
    return [...messages].reverse().find((item) => item.role === 'character') ?? null;
  }, [messages, selectedMessageId]);

  const createSession = async () => {
    if (!bookId) return;
    const characterId = newCharacterId || characters[0]?.id;
    if (!characterId) {
      push('请先在角色工坊抽取角色', 'error');
      return;
    }
    setCreating(true);
    try {
      const created = await api.createDialogueSession(bookId, {
        character_id: characterId,
        title: newTitle.trim(),
      });
      push(`已与「${created.character_name}」开启新会话`, 'success');
      setNewTitle('');
      sessions.reload();
      setActiveSessionId(created.id);
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setCreating(false);
    }
  };

  const handleDialogueEvent = (event: DialogueEvent) => {
    switch (event.type) {
      case 'started': {
        setStreaming((prev) => prev ?? { content: '', citations: [], faithfulness: null });
        break;
      }
      case 'delta': {
        const data = event.data as { text: string };
        setStreaming((prev) => ({
          content: (prev?.content ?? '') + (data.text ?? ''),
          citations: prev?.citations ?? [],
          faithfulness: prev?.faithfulness ?? null,
        }));
        break;
      }
      case 'citations': {
        const data = event.data as { citations: Citation[] };
        pendingRef.current.citations = data.citations ?? [];
        setStreaming((prev) => ({
          content: prev?.content ?? '',
          citations: data.citations ?? [],
          faithfulness: prev?.faithfulness ?? null,
        }));
        break;
      }
      case 'faithfulness': {
        const data = event.data as DialogueFaithfulnessData;
        pendingRef.current.faithfulness = data.faithfulness ?? null;
        setStreaming((prev) => ({
          content: prev?.content ?? '',
          citations: prev?.citations ?? [],
          faithfulness: data.faithfulness ?? null,
        }));
        break;
      }
      case 'message': {
        const data = event.data as { message: DialogueMessage };
        const message = data.message;
        if (!message) break;
        const merged: DialogueMessage = {
          ...message,
          citations:
            message.citations && message.citations.length > 0
              ? message.citations
              : pendingRef.current.citations,
          faithfulness: message.faithfulness ?? pendingRef.current.faithfulness,
        };
        setMessages((prev) => (prev.some((item) => item.id === merged.id) ? prev : [...prev, merged]));
        setSelectedMessageId(merged.id);
        setStreaming(null);
        break;
      }
      case 'error': {
        const data = event.data as { message?: string };
        push(data.message || '对话失败', 'error');
        setStreaming(null);
        break;
      }
      case 'done':
        break;
      default:
        break;
    }
  };

  const send = async (raw?: string) => {
    const text = (raw ?? input).trim();
    if (!text || sending || !activeSessionId) return;
    setInput('');
    setSending(true);
    pendingRef.current = { citations: [], faithfulness: null };
    const localUser: DialogueMessage = {
      id: `local-user-${Date.now()}`,
      session_id: activeSessionId,
      role: 'user',
      content: text,
      citations: [],
      faithfulness: null,
      latency_ms: 0,
      provider: '',
      created_at: new Date().toISOString(),
    };
    setMessages((prev) => [...prev, localUser]);
    setStreaming({ content: '', citations: [], faithfulness: null });
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      await api.chat(activeSessionId, { message: text, strict: true }, handleDialogueEvent, controller.signal);
    } catch (caught) {
      if (isAbortError(caught)) {
        push('已停止回复', 'info');
      } else {
        push(errorText(caught), 'error');
      }
      setStreaming(null);
    } finally {
      setSending(false);
      abortRef.current = null;
      sessions.reload();
      sessionDetail.reload();
    }
  };

  const stopReply = () => {
    abortRef.current?.abort();
  };

  if (!bookId) {
    return (
      <div className="workspace-page dialogue-stage">
        <BookPicker
          options={bookOptions.options}
          value=""
          onChange={onPickBook}
          loading={bookOptions.loading}
          error={bookOptions.error}
          onRetry={bookOptions.reload}
          className="book-picker--hero"
        />
        <EmptyState
          icon="🎭"
          title="选一本绘本，进入对话舞台"
          description="用 RAG 让故事角色「活」起来：流式回复、引用依据、忠实度判定，还能一键投影到大屏。"
        >
          <button
            type="button"
            className="btn"
            onClick={onOpenWorkbench}
            disabled={!bookOptions.options.length}
          >
            去绘本工作台
          </button>
        </EmptyState>
      </div>
    );
  }

  return (
    <div className="workspace-page dialogue-stage">
      <header className="studio-head">
        <div>
          <span className="eyebrow">对话舞台</span>
          <h1>{book?.title ?? '角色对话'} · 角色扮演</h1>
          <p>角色台词来自故事记忆与角色卡检索；每条回复都带引用依据与忠实度判定，可投屏给全班。</p>
        </div>
        <div className="studio-head__right">
          <BookPicker
            options={bookOptions.options}
            value={bookId}
            onChange={onPickBook}
            loading={bookOptions.loading}
            error={bookOptions.error}
            onRetry={bookOptions.reload}
          />
          <button
            type="button"
            className="btn btn--sm"
            onClick={() => setProjection(true)}
            disabled={messages.length === 0 && !streaming}
            title="全屏大字投屏"
          >
            📺 投屏模式
          </button>
          <button type="button" className="btn btn--sm" onClick={onOpenWorkbench}>
            ← 回工作台
          </button>
        </div>
      </header>

      <div className="dialogue-layout">
        <aside className="dialogue-sessions">
          <section className="panel">
            <header className="side-panel__head">
              <h2>
                <span aria-hidden="true">💬</span> 角色会话
              </h2>
              <Badge tone="gray">{sessions.data?.length ?? 0}</Badge>
            </header>

            {sessions.loading ? (
              <LoadingBlock label="加载会话…" rows={3} />
            ) : sessions.error ? (
              <ErrorBlock message={sessions.error} onRetry={sessions.reload} compact />
            ) : (sessions.data ?? []).length === 0 ? (
              <p className="side-panel__hint">还没有会话，先从下方选角色开启一段对话。</p>
            ) : (
              <ul className="session-list">
                {(sessions.data ?? []).map((item) => (
                  <li key={item.id}>
                    <button
                      type="button"
                      className={cn('session-item', item.id === activeSessionId && 'is-active')}
                      onClick={() => setActiveSessionId(item.id)}
                    >
                      {item.avatar_url ? (
                        <img className="session-item__avatar" src={assetSrc(item.avatar_url)} alt={item.character_name} />
                      ) : (
                        <span className="session-item__avatar session-item__avatar--ph" aria-hidden="true">
                          {initials(item.character_name)}
                        </span>
                      )}
                      <span className="session-item__body">
                        <strong>{item.character_name || item.title || '未命名会话'}</strong>
                        <small>
                          {item.turn_count} 轮 · {fmtDate(item.updated_at)}
                        </small>
                        {item.summary ? <em>{clip(item.summary, 30)}</em> : null}
                      </span>
                    </button>
                  </li>
                ))}
              </ul>
            )}

            <div className="session-create">
              <h3>开启新会话</h3>
              {characters.length === 0 ? (
                <p className="side-panel__hint">
                  当前绘本还没有角色，先去
                  <button type="button" className="link-btn" onClick={onOpenWorkbench}>
                    工作台生成故事
                  </button>
                  或角色工坊抽取角色。
                </p>
              ) : (
                <>
                  <label className="field">
                    <span>角色</span>
                    <select
                      className="select"
                      value={newCharacterId || characters[0]?.id || ''}
                      onChange={(event) => setNewCharacterId(event.target.value)}
                    >
                      {characters.map((character) => (
                        <option key={character.id} value={character.id}>
                          {character.name}（{character.role}）
                        </option>
                      ))}
                    </select>
                  </label>
                  <label className="field">
                    <span>会话标题（可选）</span>
                    <input
                      className="input"
                      maxLength={80}
                      value={newTitle}
                      placeholder="例如：和小兔子聊秋天"
                      onChange={(event) => setNewTitle(event.target.value)}
                    />
                  </label>
                  <button
                    type="button"
                    className="btn btn--primary btn--block"
                    onClick={createSession}
                    disabled={creating}
                  >
                    {creating ? <Spinner label="创建中…" /> : '＋ 开始对话'}
                  </button>
                </>
              )}
            </div>
          </section>
        </aside>

        <main className="dialogue-main">
          <section className="panel chat-panel">
            <header className="chat-panel__head">
              {session ? (
                <div className="chat-character">
                  {session.avatar_url ? (
                    <img className="chat-character__avatar" src={assetSrc(session.avatar_url)} alt={session.character_name} />
                  ) : (
                    <span className="chat-character__avatar chat-character__avatar--ph" aria-hidden="true">
                      {initials(session.character_name)}
                    </span>
                  )}
                  <div>
                    <h2>{session.character_name || '角色'}</h2>
                    <p>
                      {session.title || '角色扮演会话'} · {session.turn_count} 轮
                    </p>
                  </div>
                </div>
              ) : (
                <div>
                  <h2>角色对话</h2>
                  <p>选择左侧会话，或新建一段对话。</p>
                </div>
              )}
              <div className="chat-panel__actions">
                {sending ? (
                  <button type="button" className="btn btn--sm btn--ghost" onClick={stopReply}>
                    ■ 停止
                  </button>
                ) : null}
                <button
                  type="button"
                  className="btn btn--sm btn--ghost"
                  onClick={() => sessionDetail.reload()}
                  disabled={!activeSessionId || sending}
                >
                  ↻ 刷新
                </button>
              </div>
            </header>

            <div className="chat-messages">
              {!activeSessionId ? (
                <EmptyState
                  icon="🎭"
                  title="还没有选中的会话"
                  description="在左侧「开启新会话」里选一个角色，故事里的角色就会用第一人称和孩子们聊天。"
                />
              ) : sessionDetail.loading && messages.length === 0 ? (
                <LoadingBlock label="加载对话记录…" rows={3} />
              ) : sessionDetail.error && messages.length === 0 ? (
                <ErrorBlock message={sessionDetail.error} onRetry={sessionDetail.reload} />
              ) : messages.length === 0 && !streaming ? (
                <EmptyState
                  icon="👋"
                  title={`来和${session?.character_name ?? '角色'}打个招呼吧`}
                  description="试试下面的快捷提问，或直接输入问题；回复会流式显示，并附带引用依据。"
                />
              ) : (
                <>
                  {messages.map((message) => {
                    const isUser = message.role === 'user';
                    const active = selectedMessage?.id === message.id;
                    return (
                      <div
                        key={message.id}
                        className={cn(
                          'chat-bubble-row',
                          isUser ? 'chat-bubble-row--user' : 'chat-bubble-row--character',
                          active && !isUser && 'is-selected',
                        )}
                      >
                        {!isUser ? (
                          <span className="chat-bubble__avatar" aria-hidden="true">
                            {initials(session?.character_name ?? '角色')}
                          </span>
                        ) : null}
                        <button
                          type="button"
                          className={cn('chat-bubble', isUser ? 'chat-bubble--user' : 'chat-bubble--character')}
                          onClick={() => setSelectedMessageId(message.id)}
                          title="点击查看这条回复的引用依据与忠实度"
                        >
                          <span className="chat-bubble__content">{message.content}</span>
                          <span className="chat-bubble__meta">
                            {fmtDate(message.created_at)}
                            {message.latency_ms > 0 ? ` · ${fmtMs(message.latency_ms)}` : ''}
                            {message.faithfulness
                              ? ` · 忠实度 ${pct(message.faithfulness.score)}`
                              : ''}
                            {message.citations.length > 0 ? ` · ${message.citations.length} 条引用` : ''}
                          </span>
                        </button>
                      </div>
                    );
                  })}
                  {streaming ? (
                    <div className="chat-bubble-row chat-bubble-row--character">
                      <span className="chat-bubble__avatar" aria-hidden="true">
                        {initials(session?.character_name ?? '角色')}
                      </span>
                      <div className="chat-bubble chat-bubble--character chat-bubble--streaming">
                        <span className="chat-bubble__content">
                          {streaming.content || '正在检索故事记忆…'}
                          <span className="streaming-caret" aria-hidden="true" />
                        </span>
                        <span className="chat-bubble__meta">流式回复中…</span>
                      </div>
                    </div>
                  ) : null}
                  <div ref={chatEndRef} />
                </>
              )}
            </div>

            <footer className="chat-input">
              <div className="quick-chips">
                {QUICK_QUESTIONS.map((question) => (
                  <button
                    key={question}
                    type="button"
                    className="chip chip--quick"
                    onClick={() => send(question)}
                    disabled={!activeSessionId || sending}
                  >
                    {question}
                  </button>
                ))}
              </div>
              <div className="chat-input__row">
                <textarea
                  className="textarea chat-input__textarea"
                  rows={1}
                  maxLength={2000}
                  placeholder={activeSessionId ? '问角色一个问题…（Enter 发送，Shift+Enter 换行）' : '请先选择或新建会话'}
                  value={input}
                  disabled={!activeSessionId || sending}
                  onChange={(event) => setInput(event.target.value)}
                  onKeyDown={(event) => {
                    if (event.key === 'Enter' && !event.shiftKey) {
                      event.preventDefault();
                      void send();
                    }
                  }}
                />
                <button
                  type="button"
                  className="btn btn--primary"
                  onClick={() => send()}
                  disabled={!activeSessionId || sending || !input.trim()}
                >
                  {sending ? <Spinner label="回复中…" /> : '发送'}
                </button>
              </div>
            </footer>
          </section>
        </main>

        <aside className="dialogue-insights">
          <section className="panel">
            <header className="side-panel__head">
              <h2>
                <span aria-hidden="true">📎</span> 引用依据
              </h2>
              {selectedMessage ? <Badge tone="blue">{selectedMessage.citations.length} 条</Badge> : null}
            </header>
            {!selectedMessage ? (
              <p className="side-panel__hint">发送一条消息后，这里会展示角色回复所依据的角色卡 / 情节 / 页面片段。</p>
            ) : selectedMessage.citations.length === 0 ? (
              <EmptyState
                icon="📎"
                title="这条回复没有显式引用"
                description="严格模式下检索不到依据时角色会先追问而不是编造。"
              />
            ) : (
              <ul className="citation-list">
                {selectedMessage.citations.map((citation, index) => (
                  <li key={`${citation.ref_type}-${citation.ref_id}-${index}`} className="citation-item">
                    <div className="citation-item__head">
                      <Badge tone="amber">{citation.ref_type}</Badge>
                      <span className="citation-item__id">{citation.ref_id || '—'}</span>
                      <span className="citation-item__score">{pct(citation.score)}</span>
                    </div>
                    <p>“{citation.quote}”</p>
                    <ProgressBar value={citation.score} tone="green" />
                  </li>
                ))}
              </ul>
            )}
          </section>

          <section className="panel">
            <header className="side-panel__head">
              <h2>
                <span aria-hidden="true">🎯</span> 忠实度
              </h2>
              {selectedMessage?.faithfulness ? (
                <Badge tone={VERDICT_TONE[selectedMessage.faithfulness.verdict] ?? 'gray'}>
                  {VERDICT_LABELS[selectedMessage.faithfulness.verdict] ?? selectedMessage.faithfulness.verdict}
                </Badge>
              ) : null}
            </header>
            {!selectedMessage?.faithfulness ? (
              <p className="side-panel__hint">选择一条角色回复，查看忠实度分数、逐项检查与无依据声明。</p>
            ) : (
              <div className="faithfulness">
                <div className="faithfulness__top">
                  <ScoreGauge
                    score={selectedMessage.faithfulness.score}
                    verdict={selectedMessage.faithfulness.verdict}
                  />
                  <dl className="faithfulness__kv">
                    <KeyValue label="判定">
                      {VERDICT_LABELS[selectedMessage.faithfulness.verdict] ?? selectedMessage.faithfulness.verdict}
                    </KeyValue>
                    <KeyValue label="判定来源">{selectedMessage.faithfulness.judge || 'rule+llm'}</KeyValue>
                    <KeyValue label="延迟">{fmtMs(selectedMessage.latency_ms)}</KeyValue>
                    <KeyValue label="provider">{selectedMessage.provider || '—'}</KeyValue>
                  </dl>
                </div>

                <div className="faithfulness__checks">
                  <h3>逐项检查</h3>
                  {selectedMessage.faithfulness.checks.length === 0 ? (
                    <p className="muted">暂无检查项</p>
                  ) : (
                    <ul>
                      {selectedMessage.faithfulness.checks.map((check) => (
                        <li key={check.name} className={check.passed ? 'is-pass' : 'is-fail'}>
                          <span aria-hidden="true">{check.passed ? '✓' : '✕'}</span>
                          <div>
                            <strong>{check.name}</strong>
                            {check.detail ? <small>{check.detail}</small> : null}
                          </div>
                        </li>
                      ))}
                    </ul>
                  )}
                </div>

                {selectedMessage.faithfulness.unsupported_claims.length > 0 ? (
                  <div className="faithfulness__unsupported">
                    <h3>无依据声明</h3>
                    <ul>
                      {selectedMessage.faithfulness.unsupported_claims.map((claim) => (
                        <li key={claim}>{claim}</li>
                      ))}
                    </ul>
                  </div>
                ) : (
                  <p className="faithfulness__ok">✓ 没有发现无依据声明</p>
                )}
                <div className="faithfulness__score-bar">
                  <ProgressBar value={selectedMessage.faithfulness.score} tone="green" />
                  <span>{scorePercent(selectedMessage.faithfulness.score)} / 100</span>
                </div>
              </div>
            )}
          </section>
        </aside>
      </div>

      {projection ? (
        <div className="projection" role="dialog" aria-modal="true" aria-label="投屏模式">
          <header className="projection__head">
            <div>
              <span className="projection__eyebrow">StoryCast · 投屏模式</span>
              <h2>
                {session?.character_name ?? '角色'} 和孩子们聊天
                {book ? ` · 《${clip(book.title, 20)}》` : ''}
              </h2>
            </div>
            <button type="button" className="btn btn--sm" onClick={() => setProjection(false)}>
              ✕ 退出投屏（Esc）
            </button>
          </header>
          <div className="projection__messages">
            {messages.map((message) => (
              <div
                key={message.id}
                className={cn(
                  'projection-bubble',
                  message.role === 'user' ? 'projection-bubble--user' : 'projection-bubble--character',
                )}
              >
                <span className="projection-bubble__role">
                  {message.role === 'user' ? '老师' : session?.character_name ?? '角色'}
                </span>
                <p>{message.content}</p>
                {message.citations.length > 0 ? (
                  <small>依据 {message.citations.length} 条 · 忠实度 {pct(message.faithfulness?.score)}</small>
                ) : null}
              </div>
            ))}
            {streaming ? (
              <div className="projection-bubble projection-bubble--character">
                <span className="projection-bubble__role">{session?.character_name ?? '角色'}</span>
                <p>
                  {streaming.content || '…'}
                  <span className="streaming-caret" aria-hidden="true" />
                </p>
              </div>
            ) : null}
            <div ref={projectionEndRef} />
          </div>
          <footer className="projection__foot">
            <span>点击「退出投屏」或按 Esc 返回教师工作台</span>
            <button type="button" className="btn btn--ghost" onClick={() => setProjection(false)}>
              退出投屏
            </button>
          </footer>
        </div>
      ) : null}
    </div>
  );
}
