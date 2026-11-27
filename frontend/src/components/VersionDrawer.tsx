import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';
import { api, errorText } from '../api/client';
import { useAsyncData } from '../hooks/useAsyncData';
import type { PushToast } from '../hooks/useToasts';
import type { Page } from '../types';
import { fmtDate } from '../utils';
import { Badge, EmptyState, ErrorBlock, LoadingBlock, Spinner } from './ui';

const SOURCE_LABELS: Record<string, string> = {
  generate: '生成',
  rewrite: '改写',
  continue: '续写',
  manual: '手动编辑',
  rollback: '回滚',
};

export interface VersionDrawerProps {
  page: Page;
  onClose: () => void;
  onRolledBack: () => void;
  push: PushToast;
}

/** 版本历史抽屉：列出所有页版本，可回滚到任意历史版本。 */
export function VersionDrawer({ page, onClose, onRolledBack, push }: VersionDrawerProps) {
  const versions = useAsyncData((signal) => api.listPageVersions(page.id, signal), [page.id]);
  const [rollbackTarget, setRollbackTarget] = useState<number | null>(null);
  const [rolling, setRolling] = useState(false);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') onClose();
    };
    document.addEventListener('keydown', onKeyDown);
    return () => document.removeEventListener('keydown', onKeyDown);
  }, [onClose]);

  const rollback = async (version: number) => {
    setRolling(true);
    try {
      await api.rollbackPage(page.id, version);
      push(`第 ${page.index} 页已回滚到 v${version}`, 'success');
      setRollbackTarget(null);
      onRolledBack();
      versions.reload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setRolling(false);
    }
  };

  return createPortal(
    <div
      className="drawer-backdrop"
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <aside className="drawer" role="dialog" aria-modal="true" aria-label="版本历史">
        <header className="drawer__head">
          <div>
            <span className="eyebrow">版本历史</span>
            <h2>
              第 {page.index} 页 · {page.title}
            </h2>
            <p>当前 v{page.version}，每次生成 / 改写 / 手动保存都会产生新版本</p>
          </div>
          <button type="button" className="icon-btn" onClick={onClose} aria-label="关闭版本历史">
            ✕
          </button>
        </header>

        <div className="drawer__body">
          {versions.loading ? (
            <LoadingBlock label="加载版本历史…" rows={4} />
          ) : versions.error ? (
            <ErrorBlock message={versions.error} onRetry={versions.reload} />
          ) : (versions.data ?? []).length === 0 ? (
            <EmptyState icon="🗂️" title="暂无版本记录" description="生成本页后会自动记录版本；每次改写或手动保存都会新增一版。" />
          ) : (
            <ol className="version-list">
              {(versions.data ?? []).map((item) => (
                <li key={item.id} className="version-item">
                  <div className="version-item__head">
                    <Badge tone={item.version === page.version ? 'green' : 'gray'}>v{item.version}</Badge>
                    <Badge tone="blue">{SOURCE_LABELS[item.source] ?? item.source}</Badge>
                    <span className="version-item__time">{fmtDate(item.created_at)}</span>
                    {item.version === page.version ? <span className="version-item__current">当前版本</span> : null}
                  </div>
                  <strong className="version-item__title">{item.title}</strong>
                  <p className="version-item__text">{item.text}</p>
                  {item.illustration_prompt ? (
                    <p className="version-item__prompt">插画：{item.illustration_prompt}</p>
                  ) : null}
                  {item.note ? <p className="version-item__note">备注：{item.note}</p> : null}
                  {rollbackTarget === item.version ? (
                    <div className="version-item__confirm">
                      <span>确认回滚到 v{item.version}？旧内容会保留在历史中。</span>
                      <button
                        type="button"
                        className="btn btn--sm"
                        onClick={() => setRollbackTarget(null)}
                        disabled={rolling}
                      >
                        取消
                      </button>
                      <button
                        type="button"
                        className="btn btn--sm btn--danger"
                        onClick={() => rollback(item.version)}
                        disabled={rolling}
                      >
                        {rolling ? <Spinner label="回滚中…" /> : '确认回滚'}
                      </button>
                    </div>
                  ) : (
                    <button
                      type="button"
                      className="btn btn--sm btn--ghost"
                      onClick={() => setRollbackTarget(item.version)}
                      disabled={item.version === page.version}
                    >
                      ↺ 回滚到此版本
                    </button>
                  )}
                </li>
              ))}
            </ol>
          )}
        </div>
      </aside>
    </div>,
    document.body,
  );
}
