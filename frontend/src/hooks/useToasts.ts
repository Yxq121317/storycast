import { useCallback, useEffect, useRef, useState } from 'react';
import type { ToastItem, ToastKind } from '../types';

let toastSeq = 1;

/** 轻量全局 Toast 队列：success / error / info，自动消失，可手动关闭。 */
export function useToasts() {
  const [toasts, setToasts] = useState<ToastItem[]>([]);
  const timers = useRef(new Map<number, number>());

  const dismiss = useCallback((id: number) => {
    setToasts((prev) => prev.filter((toast) => toast.id !== id));
    const timer = timers.current.get(id);
    if (timer !== undefined) {
      window.clearTimeout(timer);
      timers.current.delete(id);
    }
  }, []);

  const push = useCallback(
    (message: string, kind: ToastKind = 'info') => {
      const id = toastSeq++;
      setToasts((prev) => [...prev.slice(-3), { id, kind, message }]);
      const duration = kind === 'error' ? 7000 : 4200;
      const timer = window.setTimeout(() => dismiss(id), duration);
      timers.current.set(id, timer);
      return id;
    },
    [dismiss],
  );

  useEffect(() => {
    const pending = timers.current;
    return () => {
      pending.forEach((timer) => window.clearTimeout(timer));
      pending.clear();
    };
  }, []);

  return { toasts, push, dismiss };
}

export type PushToast = ReturnType<typeof useToasts>['push'];
