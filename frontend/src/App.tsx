import { useCallback, useEffect, useState } from 'react';
import { api } from './api/client';
import { BrandBar } from './components/BrandBar';
import { BookWorkbench } from './components/BookWorkbench';
import { CharacterStudio } from './components/CharacterStudio';
import { CourseLibrary } from './components/CourseLibrary';
import { DialogueStage } from './components/DialogueStage';
import { QualityBoard } from './components/QualityBoard';
import { ToastStack } from './components/Toast';
import { EmptyState } from './components/ui';
import { useAsyncData } from './hooks/useAsyncData';
import { useBookOptions, type BookOption } from './hooks/useBookOptions';
import { useToasts } from './hooks/useToasts';
import type { Book, Course, HealthOut, Workspace } from './types';
import { WORKSPACES } from './types';

const STORAGE_BOOK = 'storycast.active_book_id';
const STORAGE_WORKSPACE = 'storycast.workspace';

function loadStoredWorkspace(): Workspace {
  const raw = localStorage.getItem(STORAGE_WORKSPACE);
  if (raw && WORKSPACES.some((item) => item.id === raw)) return raw as Workspace;
  return 'library';
}

export default function App() {
  const { toasts, push, dismiss } = useToasts();
  const health = useAsyncData<HealthOut>((signal) => api.health(signal), []);
  const courses = useAsyncData<Course[]>((signal) => api.listCourses(signal), []);
  const bookOptions = useBookOptions();

  const [workspace, setWorkspace] = useState<Workspace>(() => loadStoredWorkspace());
  const [activeBook, setActiveBook] = useState<Book | null>(null);
  const [restoring, setRestoring] = useState(true);

  // 恢复上次的绘本选择（刷新页面不丢工作区上下文）。
  useEffect(() => {
    const storedBookId = localStorage.getItem(STORAGE_BOOK);
    if (!storedBookId) {
      setRestoring(false);
      if (loadStoredWorkspace() === 'workbench') setWorkspace('library');
      return;
    }
    let alive = true;
    api
      .getBook(storedBookId)
      .then((detail) => {
        if (!alive) return;
        setActiveBook(detail);
      })
      .catch(() => {
        if (!alive) return;
        localStorage.removeItem(STORAGE_BOOK);
        setWorkspace('library');
      })
      .finally(() => {
        if (alive) setRestoring(false);
      });
    return () => {
      alive = false;
    };
  }, []);

  const navigate = useCallback(
    (next: Workspace) => {
      const meta = WORKSPACES.find((item) => item.id === next);
      if (meta?.needsBook && !activeBook && next === 'workbench') {
        push('请先在课程库选择一本绘本，再进入工作台', 'info');
        setWorkspace('library');
        localStorage.setItem(STORAGE_WORKSPACE, 'library');
        return;
      }
      setWorkspace(next);
      localStorage.setItem(STORAGE_WORKSPACE, next);
    },
    [activeBook, push],
  );

  const openBook = useCallback(
    (book: Book) => {
      setActiveBook(book);
      localStorage.setItem(STORAGE_BOOK, book.id);
      setWorkspace('workbench');
      localStorage.setItem(STORAGE_WORKSPACE, 'workbench');
      push(`已打开《${book.title}》工作台`, 'success');
    },
    [push],
  );

  const pickBook = useCallback((option: BookOption) => {
    setActiveBook(option.book);
    localStorage.setItem(STORAGE_BOOK, option.book.id);
  }, []);

  const clearActiveBook = useCallback(() => {
    setActiveBook(null);
    localStorage.removeItem(STORAGE_BOOK);
    setWorkspace('library');
    localStorage.setItem(STORAGE_WORKSPACE, 'library');
  }, []);

  const handleBookSummary = useCallback((book: Book) => {
    setActiveBook((prev) => {
      if (!prev || prev.id !== book.id) return book;
      if (
        prev.status === book.status &&
        prev.title === book.title &&
        prev.page_ready_count === book.page_ready_count &&
        prev.character_count === book.character_count &&
        prev.updated_at === book.updated_at
      ) {
        return prev;
      }
      return { ...prev, ...book };
    });
  }, []);

  const renderWorkspace = () => {
    switch (workspace) {
      case 'library':
        return (
          <CourseLibrary
            courses={courses.data ?? []}
            loading={(courses.loading && !courses.data) || restoring}
            error={courses.error}
            onReload={courses.reload}
            onOpenBook={openBook}
            push={push}
          />
        );
      case 'workbench':
        if (!activeBook) {
          return (
            <div className="workspace-page">
              <EmptyState
                icon="📖"
                title="请先选择一本绘本"
                description="绘本工作台需要先确定要编辑的绘本：从课程库选课 → 建绘本 → 进入工作台。"
              >
                <button type="button" className="btn btn--primary" onClick={() => navigate('library')}>
                  去课程库
                </button>
              </EmptyState>
            </div>
          );
        }
        return (
          <BookWorkbench
            key={activeBook.id}
            bookId={activeBook.id}
            push={push}
            onBackToLibrary={() => navigate('library')}
            onBookSummary={handleBookSummary}
            onOpenCharacters={() => navigate('characters')}
            onOpenDialogue={() => navigate('dialogue')}
          />
        );
      case 'characters':
        return (
          <CharacterStudio
            bookId={activeBook?.id ?? ''}
            bookOptions={bookOptions}
            onPickBook={pickBook}
            push={push}
            onOpenWorkbench={() => navigate('workbench')}
          />
        );
      case 'dialogue':
        return (
          <DialogueStage
            bookId={activeBook?.id ?? ''}
            bookOptions={bookOptions}
            onPickBook={pickBook}
            push={push}
            onOpenWorkbench={() => navigate('workbench')}
          />
        );
      case 'quality':
        return <QualityBoard push={push} />;
      default:
        return null;
    }
  };

  return (
    <div className="app-shell">
      <BrandBar
        health={health.data}
        healthLoading={health.loading}
        healthError={health.error}
        onRefreshHealth={health.reload}
        workspace={workspace}
        onWorkspaceChange={navigate}
        activeBook={activeBook}
        onClearActiveBook={clearActiveBook}
      />
      <main className="workspace">{renderWorkspace()}</main>
      <footer className="app-foot">
        <span>StoryCast · 幼师 AI 绘本工坊</span>
        <span>
          故事长文 · AIGC 角色素材 · RAG 角色扮演 · LLM 互动页 · 质量评测 — 离线可用的降级示例贯穿每个环节
        </span>
      </footer>
      <ToastStack toasts={toasts} onDismiss={dismiss} />
    </div>
  );
}
