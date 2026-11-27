import { api } from '../api/client';
import type { Book, Course } from '../types';
import { useAsyncData } from './useAsyncData';

export interface BookOption {
  book: Book;
  course: Course;
}

export interface BookOptionsState {
  options: BookOption[];
  loading: boolean;
  error: string | null;
  reload: () => void;
}

/**
 * 加载全部「课程 → 绘本」选项，供角色工坊 / 对话舞台的绘本选择器使用。
 * 某门课程的绘本列表失败时跳过该课程，不影响其它课程可用。
 */
export function useBookOptions(): BookOptionsState {
  const result = useAsyncData<BookOption[]>(async (signal) => {
    const courses = await api.listCourses(signal);
    const groups = await Promise.all(
      courses.map(async (course) => {
        try {
          const books = await api.listBooks(course.id, signal);
          return books.map((book) => ({ book, course }));
        } catch {
          return [] as BookOption[];
        }
      }),
    );
    return groups.flat();
  }, []);

  return {
    options: result.data ?? [],
    loading: result.loading,
    error: result.error,
    reload: result.reload,
  };
}
