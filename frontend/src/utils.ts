/** 小工具集合：类名、时间/数字格式化、素材地址、合并列表。 */

export function cn(...values: Array<string | false | null | undefined>): string {
  return values.filter(Boolean).join(' ');
}

const pad = (value: number): string => String(value).padStart(2, '0');

function parseDate(iso?: string): Date | null {
  if (!iso) return null;
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? null : date;
}

/** `2026-11-25T06:00:00Z` → `11-25 14:00`（本地时区）。 */
export function fmtDate(iso?: string): string {
  const date = parseDate(iso);
  if (!date) return '—';
  return `${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`;
}

/** HH:mm:ss，用于 SSE 时间线。 */
export function fmtClock(iso?: string): string {
  const date = parseDate(iso) ?? new Date();
  return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

/** `18000` → `18.0s`，`840` → `840ms`。 */
export function fmtMs(ms?: number): string {
  const value = ms ?? 0;
  if (value <= 0) return '—';
  if (value < 1000) return `${Math.round(value)}ms`;
  if (value < 60_000) return `${(value / 1000).toFixed(1)}s`;
  const minutes = Math.floor(value / 60_000);
  const seconds = Math.round((value % 60_000) / 1000);
  return `${minutes}m${pad(seconds)}s`;
}

/** 0.92 → 92%。 */
export function pct(value?: number, digits = 0): string {
  const safe = Number.isFinite(value ?? NaN) ? (value as number) : 0;
  return `${(safe * 100).toFixed(digits)}%`;
}

export function num(value?: number): string {
  const safe = Number.isFinite(value ?? NaN) ? Math.round(value as number) : 0;
  return safe.toLocaleString('zh-CN');
}

/** 0~1 分数 → 0~100（用于圆环/进度条）。 */
export function scorePercent(value?: number): number {
  const safe = Number.isFinite(value ?? NaN) ? (value as number) : 0;
  return Math.max(0, Math.min(100, Math.round(safe * 100)));
}

/** 头像占位：取名字前两个字符。 */
export function initials(name: string): string {
  const trimmed = (name || '').trim();
  return trimmed ? Array.from(trimmed).slice(0, 2).join('') : '?';
}

/** 素材地址：后端返回相对 `/assets/...`，开发期由 Vite 代理，生产同源。 */
export function assetSrc(url?: string): string {
  const value = (url ?? '').trim();
  if (!value) return '';
  return value;
}

/** 按 id 局部合并（保持顺序）：已存在则替换，不存在则追加。 */
export function mergeById<T extends { id: string }>(items: T[], next: T): T[] {
  const index = items.findIndex((item) => item.id === next.id);
  if (index === -1) return [...items, next];
  const copy = items.slice();
  copy[index] = next;
  return copy;
}

/** 按 index 升序排序绘本页。 */
export function sortPages<T extends { index: number }>(pages: T[]): T[] {
  return pages.slice().sort((a, b) => a.index - b.index);
}

/** 任意异常转成可展示文本。 */
export function messageOf(error: unknown): string {
  if (error instanceof Error) return error.message || '操作失败';
  return '操作失败';
}

/** 截断长文本（列表预览用）。 */
export function clip(text: string, max = 96): string {
  if (!text) return '';
  return text.length > max ? `${text.slice(0, max)}…` : text;
}
