import type { BookOption } from '../hooks/useBookOptions';
import { cn } from '../utils';
import { ErrorBlock, Spinner } from './ui';

export interface BookPickerProps {
  options: BookOption[];
  value: string;
  onChange: (option: BookOption) => void;
  loading: boolean;
  error: string | null;
  onRetry: () => void;
  className?: string;
}

/** 跨工作区的「当前绘本」选择器（按课程分组）。 */
export function BookPicker({
  options,
  value,
  onChange,
  loading,
  error,
  onRetry,
  className,
}: BookPickerProps) {
  const groups = new Map<string, { label: string; options: BookOption[] }>();
  for (const option of options) {
    const key = option.course.id;
    const existing = groups.get(key);
    if (existing) existing.options.push(option);
    else groups.set(key, { label: option.course.title, options: [option] });
  }

  return (
    <div className={cn('book-picker', className)}>
      <div className="book-picker__label">
        <span>当前绘本</span>
        {loading ? <Spinner label="加载绘本…" /> : null}
      </div>
      {error ? (
        <ErrorBlock message={error} onRetry={onRetry} compact />
      ) : (
        <select
          className="select"
          value={value}
          onChange={(event) => {
            const picked = options.find((option) => option.book.id === event.target.value);
            if (picked) onChange(picked);
          }}
          disabled={loading || options.length === 0}
        >
          <option value="">{options.length === 0 ? '暂无绘本，请先在课程库创建' : '选择一本绘本…'}</option>
          {Array.from(groups.entries()).map(([courseId, group]) => (
            <optgroup key={courseId} label={group.label}>
              {group.options.map((option) => (
                <option key={option.book.id} value={option.book.id}>
                  {option.book.title}（{option.book.status} · {option.book.page_ready_count}/{option.book.page_count} 页）
                </option>
              ))}
            </optgroup>
          ))}
        </select>
      )}
    </div>
  );
}
