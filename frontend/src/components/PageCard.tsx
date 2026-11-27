import { useEffect, useState } from 'react';
import { api, errorText } from '../api/client';
import type { PushToast } from '../hooks/useToasts';
import type { Page } from '../types';
import { TONE_OPTIONS } from '../types';
import { cn, fmtDate } from '../utils';
import { Modal } from './Modal';
import { Badge, EmptyState, PageStatusBadge, Spinner } from './ui';

export interface PageCardProps {
  page: Page | null;
  onReload: () => void;
  onOpenVersions: (page: Page) => void;
  push: PushToast;
  generating: boolean;
}

interface EditDraft {
  title: string;
  text: string;
  illustration_prompt: string;
  character_names: string;
  interaction_hint: string;
}

const EMPTY_DRAFT: EditDraft = {
  title: '',
  text: '',
  illustration_prompt: '',
  character_names: '',
  interaction_hint: '',
};

function toDraft(page: Page): EditDraft {
  return {
    title: page.title,
    text: page.text,
    illustration_prompt: page.illustration_prompt,
    character_names: page.character_names.join('、'),
    interaction_hint: page.interaction_hint,
  };
}

/** 中间页卡：正文 / 插画提示词 / 角色 chips / 互动点 + 预审、编辑、改写、续写、版本历史。 */
export function PageCard({ page, onReload, onOpenVersions, push, generating }: PageCardProps) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState<EditDraft>(() => (page ? toDraft(page) : EMPTY_DRAFT));
  const [saving, setSaving] = useState(false);
  const [approving, setApproving] = useState(false);
  const [rewriteOpen, setRewriteOpen] = useState(false);
  const [rewriting, setRewriting] = useState(false);
  const [rewriteForm, setRewriteForm] = useState({ instruction: '', tone: '', keep_characters: true });
  const [continueOpen, setContinueOpen] = useState(false);
  const [continuing, setContinuing] = useState(false);
  const [continueForm, setContinueForm] = useState({ instruction: '', count: 1 });
  const [rejectOpen, setRejectOpen] = useState(false);
  const [rejectNote, setRejectNote] = useState('');

  useEffect(() => {
    setEditing(false);
    setDraft(page ? toDraft(page) : EMPTY_DRAFT);
  }, [page?.id, page?.version]);

  if (!page) {
    return (
      <section className="panel page-card page-card--empty">
        <EmptyState
          icon="📄"
          title="还没有绘本页"
          description="在顶部生成面板设置页数与画风，点「开始生成故事」，SSE 时间线会实时展示大纲、每页文案与跨页记忆更新。"
        />
      </section>
    );
  }

  const save = async () => {
    setSaving(true);
    try {
      const updated = await api.updatePage(page.id, {
        title: draft.title.trim() || page.title,
        text: draft.text,
        illustration_prompt: draft.illustration_prompt,
        interaction_hint: draft.interaction_hint,
        character_names: draft.character_names
          .split(/[、,，\s]+/)
          .map((name) => name.trim())
          .filter(Boolean),
      });
      push(`第 ${updated.index} 页已保存（v${updated.version}，版本历史已记录）`, 'success');
      setEditing(false);
      onReload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setSaving(false);
    }
  };

  const approve = async (approved: boolean, note = '') => {
    setApproving(true);
    try {
      await api.approvePage(page.id, approved, note);
      push(approved ? `第 ${page.index} 页预审通过` : `第 ${page.index} 页已退回${note ? `：${note}` : ''}`, approved ? 'success' : 'info');
      setRejectOpen(false);
      setRejectNote('');
      onReload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setApproving(false);
    }
  };

  const submitRewrite = async () => {
    if (!rewriteForm.instruction.trim()) {
      push('请填写改写要求', 'error');
      return;
    }
    setRewriting(true);
    try {
      const result = await api.rewritePage(page.id, {
        instruction: rewriteForm.instruction.trim(),
        tone: rewriteForm.tone,
        keep_characters: rewriteForm.keep_characters,
      });
      push(
        `第 ${page.index} 页已改写为 v${result.version}（${result.degraded ? '降级离线示例' : '真实模型'} · ${result.provider}）`,
        'success',
      );
      setRewriteOpen(false);
      setRewriteForm({ instruction: '', tone: '', keep_characters: true });
      onReload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setRewriting(false);
    }
  };

  const submitContinue = async () => {
    setContinuing(true);
    try {
      const result = await api.continuePage(page.id, {
        instruction: continueForm.instruction.trim(),
        count: continueForm.count,
      });
      const indexes = result.pages.map((item) => `第 ${item.index} 页`).join('、');
      push(`已在本页后续写 ${result.pages.length} 页：${indexes}`, 'success');
      setContinueOpen(false);
      setContinueForm({ instruction: '', count: 1 });
      onReload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setContinuing(false);
    }
  };

  return (
    <section className="panel page-card">
      <header className="page-card__head">
        <div>
          <span className="page-card__eyebrow">第 {page.index} 页</span>
          <h2>{page.title || '未命名页'}</h2>
        </div>
        <div className="page-card__badges">
          <PageStatusBadge status={page.status} />
          <Badge tone="gray" title={`版本 v${page.version}`}>
            v{page.version}
          </Badge>
          {generating ? <Badge tone="amber">生成中</Badge> : null}
        </div>
      </header>

      {editing ? (
        <div className="page-card__editor form-grid">
          <label className="field field--full">
            <span>小标题</span>
            <input
              className="input"
              value={draft.title}
              maxLength={80}
              onChange={(event) => setDraft({ ...draft, title: event.target.value })}
            />
          </label>
          <label className="field field--full">
            <span>正文</span>
            <textarea
              className="textarea"
              rows={6}
              maxLength={4000}
              value={draft.text}
              onChange={(event) => setDraft({ ...draft, text: event.target.value })}
            />
          </label>
          <label className="field field--full">
            <span>插画提示词</span>
            <textarea
              className="textarea"
              rows={3}
              maxLength={1200}
              value={draft.illustration_prompt}
              onChange={(event) => setDraft({ ...draft, illustration_prompt: event.target.value })}
            />
          </label>
          <label className="field">
            <span>角色（用、分隔）</span>
            <input
              className="input"
              value={draft.character_names}
              onChange={(event) => setDraft({ ...draft, character_names: event.target.value })}
            />
          </label>
          <label className="field">
            <span>互动点</span>
            <input
              className="input"
              maxLength={400}
              value={draft.interaction_hint}
              onChange={(event) => setDraft({ ...draft, interaction_hint: event.target.value })}
            />
          </label>
          <div className="page-card__editor-actions">
            <button type="button" className="btn" onClick={() => setEditing(false)} disabled={saving}>
              取消
            </button>
            <button type="button" className="btn btn--primary" onClick={save} disabled={saving}>
              {saving ? <Spinner label="保存中…" /> : '保存新版本'}
            </button>
          </div>
        </div>
      ) : (
        <>
          <div className={cn('page-text', !page.text && 'is-empty')}>
            {page.text ? page.text.split(/\n+/).map((line, index) => <p key={index}>{line}</p>) : '（本页暂无正文）'}
          </div>

          <div className="illustration-block">
            <span className="illustration-block__label">插画提示词</span>
            <p>{page.illustration_prompt || '（尚未生成插画提示词，可手动编辑补充）'}</p>
          </div>

          <div className="page-card__meta">
            <div className="chip-row">
              <span className="chip-row__label">角色</span>
              {page.character_names.length > 0 ? (
                page.character_names.map((name) => (
                  <span key={name} className="chip chip--character">
                    👤 {name}
                  </span>
                ))
              ) : (
                <span className="muted">本页无角色标注</span>
              )}
            </div>
            <div className="chip-row">
              <span className="chip-row__label">互动点</span>
              {page.interaction_hint ? (
                <span className="chip chip--interaction">✨ {page.interaction_hint}</span>
              ) : (
                <span className="muted">本页暂无互动点</span>
              )}
            </div>
            <div className="page-card__updated">更新于 {fmtDate(page.updated_at)}</div>
          </div>
        </>
      )}

      <footer className="page-card__actions">
        <div className="action-group">
          <button
            type="button"
            className="btn btn--sm btn--success"
            onClick={() => approve(true)}
            disabled={approving}
          >
            ✓ 预审通过
          </button>
          <button type="button" className="btn btn--sm btn--ghost" onClick={() => setRejectOpen(true)} disabled={approving}>
            ↩ 退回
          </button>
        </div>
        <div className="action-group">
          <button type="button" className="btn btn--sm" onClick={() => setEditing(true)}>
            ✎ 手动编辑
          </button>
          <button type="button" className="btn btn--sm" onClick={() => setRewriteOpen(true)}>
            ✨ 改写
          </button>
          <button type="button" className="btn btn--sm" onClick={() => setContinueOpen(true)}>
            ＋ 续写
          </button>
          <button type="button" className="btn btn--sm btn--ghost" onClick={() => onOpenVersions(page)}>
            🕘 版本历史
          </button>
        </div>
      </footer>

      {rewriteOpen ? (
        <Modal
          title={`改写第 ${page.index} 页`}
          subtitle="LLM 会按你的要求重写本页，旧版本自动存档，可回滚"
          size="md"
          onClose={() => setRewriteOpen(false)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setRewriteOpen(false)} disabled={rewriting}>
                取消
              </button>
              <button type="button" className="btn btn--primary" onClick={submitRewrite} disabled={rewriting}>
                {rewriting ? <Spinner label="改写中…" /> : '开始改写'}
              </button>
            </>
          }
        >
          <div className="form-grid">
            <label className="field field--full">
              <span>改写要求 *</span>
              <textarea
                className="textarea"
                rows={3}
                maxLength={600}
                placeholder="例如：把结尾改得更温暖，让小兔子和妈妈一起分享叶子"
                value={rewriteForm.instruction}
                onChange={(event) => setRewriteForm({ ...rewriteForm, instruction: event.target.value })}
              />
            </label>
            <label className="field">
              <span>语气</span>
              <select
                className="select"
                value={rewriteForm.tone}
                onChange={(event) => setRewriteForm({ ...rewriteForm, tone: event.target.value })}
              >
                <option value="">保持原语气</option>
                {TONE_OPTIONS.map((tone) => (
                  <option key={tone} value={tone}>
                    {tone}
                  </option>
                ))}
              </select>
            </label>
            <label className="field field--inline">
              <input
                type="checkbox"
                checked={rewriteForm.keep_characters}
                onChange={(event) =>
                  setRewriteForm({ ...rewriteForm, keep_characters: event.target.checked })
                }
              />
              <span>保持本页角色不变</span>
            </label>
          </div>
        </Modal>
      ) : null}

      {continueOpen ? (
        <Modal
          title={`在第 ${page.index} 页后续写`}
          subtitle="续写会追加新页，并沿用跨页记忆保持前后一致"
          size="md"
          onClose={() => setContinueOpen(false)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setContinueOpen(false)} disabled={continuing}>
                取消
              </button>
              <button type="button" className="btn btn--primary" onClick={submitContinue} disabled={continuing}>
                {continuing ? <Spinner label="续写中…" /> : `续写 ${continueForm.count} 页`}
              </button>
            </>
          }
        >
          <div className="form-grid">
            <label className="field">
              <span>续写页数（1–4）</span>
              <input
                className="input"
                type="number"
                min={1}
                max={4}
                value={continueForm.count}
                onChange={(event) =>
                  setContinueForm({ ...continueForm, count: Math.max(1, Math.min(4, Number(event.target.value) || 1)) })
                }
              />
            </label>
            <label className="field field--full">
              <span>续写要求（可选）</span>
              <textarea
                className="textarea"
                rows={3}
                maxLength={600}
                placeholder="例如：让小兔子把叶子夹进书里，留住秋天"
                value={continueForm.instruction}
                onChange={(event) => setContinueForm({ ...continueForm, instruction: event.target.value })}
              />
            </label>
          </div>
        </Modal>
      ) : null}

      {rejectOpen ? (
        <Modal
          title={`退回第 ${page.index} 页`}
          subtitle="退回后仍可编辑或改写，备注会记录到预审信息里"
          size="sm"
          onClose={() => setRejectOpen(false)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setRejectOpen(false)} disabled={approving}>
                取消
              </button>
              <button
                type="button"
                className="btn btn--danger"
                onClick={() => approve(false, rejectNote.trim())}
                disabled={approving}
              >
                {approving ? <Spinner label="提交中…" /> : '确认退回'}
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
              placeholder="例如：这一页的用词对中班孩子偏难"
              value={rejectNote}
              onChange={(event) => setRejectNote(event.target.value)}
            />
          </label>
        </Modal>
      ) : null}
    </section>
  );
}
