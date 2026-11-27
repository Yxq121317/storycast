import type { ToastItem } from '../types';

const ICONS: Record<ToastItem['kind'], string> = {
  success: '✓',
  error: '!',
  info: 'i',
};

export interface ToastStackProps {
  toasts: ToastItem[];
  onDismiss: (id: number) => void;
}

/** 右下角全局提示浮层。 */
export function ToastStack({ toasts, onDismiss }: ToastStackProps) {
  if (toasts.length === 0) return null;
  return (
    <div className="toast-stack" role="status" aria-live="polite">
      {toasts.map((toast) => (
        <div key={toast.id} className={`toast toast--${toast.kind}`}>
          <span className="toast__icon" aria-hidden="true">
            {ICONS[toast.kind]}
          </span>
          <span className="toast__message">{toast.message}</span>
          <button
            type="button"
            className="toast__close"
            onClick={() => onDismiss(toast.id)}
            aria-label="关闭提示"
          >
            ×
          </button>
        </div>
      ))}
    </div>
  );
}
