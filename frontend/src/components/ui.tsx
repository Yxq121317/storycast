import type { ReactNode } from 'react';
import type {
  BookStatus,
  PageStatus,
  PromptStatus,
  Verdict,
} from '../types';
import {
  BOOK_STATUS_LABELS,
  PAGE_STATUS_LABELS,
  PROMPT_STATUS_LABELS,
  VERDICT_LABELS,
} from '../types';
import { cn, scorePercent } from '../utils';

// ---------------------------------------------------------------------------
// 加载 / 空态 / 错误
// ---------------------------------------------------------------------------

export function Spinner({ label }: { label?: string }) {
  return (
    <span className="spinner-wrap" role="status">
      <span className="spinner" aria-hidden="true" />
      {label ? <span className="spinner-label">{label}</span> : null}
    </span>
  );
}

export function Skeleton({
  width = '100%',
  height = '14px',
  radius = '8px',
  className,
}: {
  width?: string;
  height?: string;
  radius?: string;
  className?: string;
}) {
  return (
    <span
      className={cn('skeleton', className)}
      style={{ width, height, borderRadius: radius }}
      aria-hidden="true"
    />
  );
}

export function LoadingBlock({ label = '正在加载…', rows = 3 }: { label?: string; rows?: number }) {
  return (
    <div className="state-block" role="status">
      <Spinner label={label} />
      <div className="state-block__skeletons">
        {Array.from({ length: rows }, (_, index) => (
          <Skeleton key={index} height={index === 0 ? '16px' : '12px'} width={index === 0 ? '48%' : '100%'} />
        ))}
      </div>
    </div>
  );
}

export function ErrorBlock({
  message,
  onRetry,
  compact = false,
}: {
  message: string;
  onRetry?: () => void;
  compact?: boolean;
}) {
  return (
    <div className={cn('state-block state-block--error', compact && 'state-block--compact')} role="alert">
      <div className="state-block__title">加载失败</div>
      <p className="state-block__desc">{message}</p>
      {onRetry ? (
        <button type="button" className="btn btn--sm" onClick={onRetry}>
          重试
        </button>
      ) : null}
    </div>
  );
}

export function EmptyState({
  icon = '🌱',
  title,
  description,
  children,
}: {
  icon?: string;
  title: string;
  description?: string;
  children?: ReactNode;
}) {
  return (
    <div className="empty-state">
      <div className="empty-state__icon" aria-hidden="true">
        {icon}
      </div>
      <h3>{title}</h3>
      {description ? <p>{description}</p> : null}
      {children ? <div className="empty-state__actions">{children}</div> : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// 徽章
// ---------------------------------------------------------------------------

export type BadgeTone = 'green' | 'amber' | 'rose' | 'gray' | 'blue' | 'ink';

export function Badge({
  tone = 'gray',
  children,
  title,
}: {
  tone?: BadgeTone;
  children: ReactNode;
  title?: string;
}) {
  return (
    <span className={`badge badge--${tone}`} title={title}>
      {children}
    </span>
  );
}

export function BookStatusBadge({ status }: { status: BookStatus }) {
  const tone: BadgeTone =
    status === 'ready'
      ? 'green'
      : status === 'generating'
        ? 'amber'
        : status === 'reviewing'
          ? 'blue'
          : 'gray';
  return (
    <Badge tone={tone}>
      {status === 'generating' ? <span className="badge__pulse" aria-hidden="true" /> : null}
      {BOOK_STATUS_LABELS[status] ?? status}
    </Badge>
  );
}

export function PageStatusBadge({ status }: { status: PageStatus }) {
  const tone: BadgeTone =
    status === 'approved' ? 'green' : status === 'reviewing' ? 'amber' : 'gray';
  return <Badge tone={tone}>{PAGE_STATUS_LABELS[status] ?? status}</Badge>;
}

export function PromptStatusBadge({ status }: { status: PromptStatus }) {
  return (
    <Badge tone={status === 'confirmed' ? 'green' : 'amber'}>
      {PROMPT_STATUS_LABELS[status] ?? status}
    </Badge>
  );
}

export function DegradedBadge({
  degraded,
  provider,
  reason,
}: {
  degraded?: boolean;
  provider?: string;
  reason?: string;
}) {
  if (!degraded) {
    return (
      <Badge tone="green" title={reason || provider}>
        {provider ? `真实 · ${provider}` : '真实模型'}
      </Badge>
    );
  }
  return (
    <Badge tone="amber" title={reason || provider}>
      已降级离线示例{provider ? ` · ${provider}` : ''}
    </Badge>
  );
}

// ---------------------------------------------------------------------------
// 进度 / 分数
// ---------------------------------------------------------------------------

export function ProgressBar({
  value,
  tone = 'green',
  label,
}: {
  value: number;
  tone?: 'green' | 'amber' | 'rose';
  label?: string;
}) {
  const percent = scorePercent(value);
  return (
    <div className="progress" title={label || `${percent}%`}>
      <div className={`progress__fill progress__fill--${tone}`} style={{ width: `${percent}%` }} />
    </div>
  );
}

const VERDICT_TONE: Record<Verdict, 'green' | 'amber' | 'rose'> = {
  faithful: 'green',
  minor_drift: 'amber',
  off_character: 'rose',
};

/** 忠实度仪表：圆环 + 分数 + 判定。 */
export function ScoreGauge({
  score,
  verdict,
  size = 108,
}: {
  score?: number;
  verdict?: Verdict;
  size?: number;
}) {
  const percent = scorePercent(score);
  const tone = verdict ? VERDICT_TONE[verdict] : percent >= 75 ? 'green' : 'amber';
  const color =
    tone === 'green' ? 'var(--green)' : tone === 'amber' ? 'var(--amber)' : 'var(--rose)';
  return (
    <div className="gauge" style={{ width: size, height: size }}>
      <div
        className="gauge__ring"
        style={{ background: `conic-gradient(${color} ${percent * 3.6}deg, var(--line) 0deg)` }}
      >
        <div className="gauge__inner">
          <strong>{percent}</strong>
          <span>忠实度</span>
        </div>
      </div>
      {verdict ? <em className={`gauge__verdict gauge__verdict--${tone}`}>{VERDICT_LABELS[verdict]}</em> : null}
    </div>
  );
}

export function MeterRow({
  label,
  value,
  percent,
  detail,
}: {
  label: string;
  value: string;
  percent?: number;
  detail?: string;
}) {
  return (
    <div className="meter-row">
      <div className="meter-row__head">
        <span>{label}</span>
        <strong>{value}</strong>
      </div>
      {percent !== undefined ? <ProgressBar value={percent} label={detail} /> : null}
      {detail && percent === undefined ? <span className="meter-row__detail">{detail}</span> : null}
    </div>
  );
}

// ---------------------------------------------------------------------------
// 分段选择器
// ---------------------------------------------------------------------------

export function Segmented<T extends string>({
  options,
  value,
  onChange,
  ariaLabel,
}: {
  options: Array<{ value: T; label: string }>;
  value: T;
  onChange: (value: T) => void;
  ariaLabel?: string;
}) {
  return (
    <div className="segmented" role="tablist" aria-label={ariaLabel}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          role="tab"
          aria-selected={option.value === value}
          className={cn('segmented__item', option.value === value && 'is-active')}
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

/** 带 title 的键值对（记忆快照 / 大纲元信息）。 */
export function KeyValue({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="kv">
      <dt>{label}</dt>
      <dd>{children}</dd>
    </div>
  );
}
