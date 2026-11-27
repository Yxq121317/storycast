import type { Book, HealthOut, Workspace } from '../types';
import { WORKSPACES } from '../types';
import { cn } from '../utils';
import { BookStatusBadge, Spinner } from './ui';

export interface BrandBarProps {
  health: HealthOut | null;
  healthLoading: boolean;
  healthError: string | null;
  onRefreshHealth: () => void;
  workspace: Workspace;
  onWorkspaceChange: (workspace: Workspace) => void;
  activeBook: Book | null;
  onClearActiveBook: () => void;
}

function healthDetail(health: HealthOut): string {
  const lines = [
    `LLM：${health.llm.name} / ${health.llm.model || '未配置'}（mode=${health.llm.mode}${health.llm.degraded ? '，已降级' : ''}）`,
    `图像：${health.image.name} / ${health.image.model || '未配置'}（mode=${health.image.mode}${health.image.degraded ? '，已降级' : ''}）`,
    `向量：${health.embedding.name} / ${health.embedding.model || '未配置'}（mode=${health.embedding.mode}${health.embedding.degraded ? '，已降级' : ''}）`,
    `离线模式：${health.offline ? '是' : '否'}`,
    `数据路径：${health.db_path}`,
    `自检：${Object.entries(health.checks)
      .map(([key, value]) => `${key}=${value}`)
      .join('，')}`,
  ];
  if (health.llm.reason) lines.push(`LLM 降级原因：${health.llm.reason}`);
  if (health.image.reason) lines.push(`图像降级原因：${health.image.reason}`);
  if (health.embedding.reason) lines.push(`向量降级原因：${health.embedding.reason}`);
  return lines.join('\n');
}

function HealthPill({
  health,
  loading,
  error,
  onRefresh,
}: {
  health: HealthOut | null;
  loading: boolean;
  error: string | null;
  onRefresh: () => void;
}) {
  if (error) {
    return (
      <button
        type="button"
        className="health-pill health-pill--error"
        onClick={onRefresh}
        title={`${error}\n点击重试`}
      >
        <span className="health-pill__dot" aria-hidden="true" />
        <span className="health-pill__body">
          <strong>后端未连接</strong>
          <em>点击重试 · 需启动 127.0.0.1:8000</em>
        </span>
        <span className="health-pill__refresh" aria-hidden="true">
          ↻
        </span>
      </button>
    );
  }
  if (!health || loading) {
    return (
      <div className="health-pill health-pill--loading" role="status">
        <Spinner label="连接后端…" />
      </div>
    );
  }
  const degraded =
    health.status === 'degraded' ||
    health.llm.degraded ||
    health.image.degraded ||
    health.embedding.degraded ||
    health.offline;
  const provider = health.llm.model || health.llm.name || 'mock';
  return (
    <button
      type="button"
      className={cn('health-pill', degraded ? 'health-pill--degraded' : 'health-pill--ok')}
      onClick={onRefresh}
      title={`${healthDetail(health)}\n点击刷新健康状态`}
    >
      <span className="health-pill__dot" aria-hidden="true" />
      <span className="health-pill__body">
        <strong>{degraded ? '已降级离线示例' : `真实模型 · ${provider}`}</strong>
        <em>
          LLM {health.llm.mode} · 图像 {health.image.mode} · 向量 {health.embedding.mode}
        </em>
      </span>
      <span className="health-pill__refresh" aria-hidden="true">
        ↻
      </span>
    </button>
  );
}

/** 全局品牌栏：品牌名、健康状态胶囊、五个工作区导航、当前绘本。 */
export function BrandBar({
  health,
  healthLoading,
  healthError,
  onRefreshHealth,
  workspace,
  onWorkspaceChange,
  activeBook,
  onClearActiveBook,
}: BrandBarProps) {
  return (
    <header className="brand-bar">
      <div className="brand">
        <div className="brand__mark" aria-hidden="true">
          <span>📖</span>
        </div>
        <div className="brand__text">
          <h1>
            StoryCast <span className="brand__dot">·</span> <span className="brand__cn">幼师 AI 绘本工坊</span>
          </h1>
          <p>一份课程数据 · 故事 / 角色 / 对话 / 互动页 / 质量评测全链路</p>
        </div>
      </div>

      <HealthPill
        health={health}
        loading={healthLoading}
        error={healthError}
        onRefresh={onRefreshHealth}
      />

      <nav className="workspace-nav" aria-label="工作区导航">
        {WORKSPACES.map((item) => (
          <button
            key={item.id}
            type="button"
            className={cn('workspace-nav__item', workspace === item.id && 'is-active')}
            onClick={() => onWorkspaceChange(item.id)}
            title={item.hint}
            aria-current={workspace === item.id ? 'page' : undefined}
          >
            <span className="workspace-nav__icon" aria-hidden="true">
              {item.icon}
            </span>
            <span>{item.short}</span>
          </button>
        ))}
      </nav>

      <div className="brand-bar__book">
        {activeBook ? (
          <div className="active-book">
            <span className="active-book__label">当前绘本</span>
            <strong title={activeBook.title}>{activeBook.title}</strong>
            <BookStatusBadge status={activeBook.status} />
            <button
              type="button"
              className="active-book__clear"
              onClick={onClearActiveBook}
              title="回到课程库重新选择绘本"
            >
              更换
            </button>
          </div>
        ) : (
          <span className="active-book active-book--empty">未选择绘本 · 请先在课程库选择</span>
        )}
      </div>
    </header>
  );
}
