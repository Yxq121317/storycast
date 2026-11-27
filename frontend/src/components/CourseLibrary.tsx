import { useMemo, useState } from 'react';
import { api, errorText } from '../api/client';
import { useAsyncData } from '../hooks/useAsyncData';
import type { PushToast } from '../hooks/useToasts';
import type { Book, Course } from '../types';
import {
  GRADE_OPTIONS,
  STYLE_OPTIONS,
  SUBJECT_ICONS,
  SUBJECT_OPTIONS,
} from '../types';
import { clip, cn, fmtDate, pct } from '../utils';
import { Modal } from './Modal';
import {
  BookStatusBadge,
  EmptyState,
  ErrorBlock,
  LoadingBlock,
  Spinner,
  Skeleton,
} from './ui';

export interface CourseLibraryProps {
  courses: Course[];
  loading: boolean;
  error: string | null;
  onReload: () => void;
  onOpenBook: (book: Book) => void;
  push: PushToast;
}

interface CourseFormState {
  title: string;
  subject: string;
  grade: string;
  theme: string;
  summary: string;
  story_idea: string;
}

interface BookFormState {
  title: string;
  style: string;
  page_count: number;
  synopsis_hint: string;
}

const EMPTY_COURSE: CourseFormState = {
  title: '',
  subject: '语言',
  grade: '中班',
  theme: '',
  summary: '',
  story_idea: '',
};

const EMPTY_BOOK: BookFormState = {
  title: '',
  style: '温暖水彩',
  page_count: 8,
  synopsis_hint: '',
};

const TONES = 5;

export function CourseLibrary({ courses, loading, error, onReload, onOpenBook, push }: CourseLibraryProps) {
  const [courseForm, setCourseForm] = useState<CourseFormState>(EMPTY_COURSE);
  const [courseModal, setCourseModal] = useState(false);
  const [bookFor, setBookFor] = useState<Course | null>(null);
  const [bookForm, setBookForm] = useState<BookFormState>(EMPTY_BOOK);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [submitting, setSubmitting] = useState<'course' | 'book' | null>(null);

  const booksData = useAsyncData<Book[]>(async (signal) => {
    if (!expanded) return [];
    return api.listBooks(expanded, signal);
  }, [expanded]);

  const totals = useMemo(() => {
    const bookCount = courses.reduce((sum, course) => sum + (course.book_count || 0), 0);
    const subjects = new Set(courses.map((course) => course.subject).filter(Boolean));
    const ready = courses.filter((course) => course.book_count > 0).length;
    return { bookCount, subjects: subjects.size, ready };
  }, [courses]);

  const submitCourse = async () => {
    if (!courseForm.title.trim()) {
      push('请填写课程名', 'error');
      return;
    }
    setSubmitting('course');
    try {
      const created = await api.createCourse({
        title: courseForm.title.trim(),
        subject: courseForm.subject,
        grade: courseForm.grade,
        theme: courseForm.theme.trim(),
        summary: courseForm.summary.trim(),
        story_idea: courseForm.story_idea.trim(),
      });
      push(`已创建课程《${created.title}》，接着为它建一本绘本吧`, 'success');
      setCourseModal(false);
      setCourseForm(EMPTY_COURSE);
      onReload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setSubmitting(null);
    }
  };

  const submitBook = async () => {
    if (!bookFor) return;
    setSubmitting('book');
    try {
      const created = await api.createBook(bookFor.id, {
        title: bookForm.title.trim(),
        style: bookForm.style,
        page_count: bookForm.page_count,
        synopsis_hint: bookForm.synopsis_hint.trim(),
      });
      push(`绘本《${created.title}》已创建，可进入工作台生成故事`, 'success');
      setBookFor(null);
      setBookForm(EMPTY_BOOK);
      setExpanded(bookFor.id);
      booksData.setData((prev) => (prev ? [created, ...prev] : prev));
      booksData.reload();
      onReload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setSubmitting(null);
    }
  };

  const renderBooks = (course: Course) => {
    if (expanded !== course.id) return null;
    if (booksData.loading) return <LoadingBlock label="加载绘本列表…" rows={2} />;
    if (booksData.error) return <ErrorBlock message={booksData.error} onRetry={booksData.reload} compact />;
    const books = booksData.data ?? [];
    if (books.length === 0) {
      return (
        <div className="course-books__empty">
          <span>这门课程还没有绘本。</span>
          <button type="button" className="btn btn--sm btn--primary" onClick={() => setBookFor(course)}>
            ＋ 建第一本绘本
          </button>
        </div>
      );
    }
    return (
      <ul className="book-row-list">
        {books.map((book) => {
          const readyPercent = book.page_count > 0 ? book.page_ready_count / book.page_count : 0;
          return (
            <li key={book.id} className="book-row">
              <div className="book-row__main">
                <div className="book-row__title">
                  <strong>{book.title}</strong>
                  <BookStatusBadge status={book.status} />
                </div>
                <div className="book-row__meta">
                  <span>{book.style}</span>
                  <span>
                    {book.page_ready_count}/{book.page_count} 页 · {pct(readyPercent)} 就绪
                  </span>
                  <span>{book.character_count} 个角色</span>
                  <span>{fmtDate(book.updated_at)}</span>
                </div>
              </div>
              <button type="button" className="btn btn--sm" onClick={() => onOpenBook(book)}>
                进入工作台 →
              </button>
            </li>
          );
        })}
      </ul>
    );
  };

  return (
    <div className="workspace-page course-library">
      <section className="page-hero">
        <div className="page-hero__text">
          <span className="eyebrow">StoryCast · 课程库</span>
          <h1>从一个主题，长出一本属于班级的绘本</h1>
          <p>
            课程是全班共享的数据底座：选定领域与年龄段，创建课程和绘本，故事页、角色、互动页与对话都从同一份课程数据出发。
          </p>
          <div className="page-hero__stats">
            <span>
              <strong>{courses.length}</strong> 门课程
            </span>
            <span>
              <strong>{totals.bookCount}</strong> 本绘本
            </span>
            <span>
              <strong>{totals.subjects}</strong> 个领域
            </span>
            <span>
              <strong>{totals.ready}</strong> 门已有绘本
            </span>
          </div>
        </div>
        <div className="page-hero__actions">
          <button type="button" className="btn btn--primary btn--lg" onClick={() => setCourseModal(true)}>
            ＋ 新建课程
          </button>
          <p className="muted">种子课程已预置（秋天、水循环、挑食、影子、排队）</p>
        </div>
      </section>

      {loading ? (
        <div className="course-grid">
          {Array.from({ length: 3 }, (_, index) => (
            <div key={index} className="course-card course-card--skeleton">
              <Skeleton height="112px" radius="12px" />
              <Skeleton width="60%" height="18px" />
              <Skeleton width="90%" height="12px" />
              <Skeleton width="76%" height="12px" />
              <Skeleton width="42%" height="28px" radius="8px" />
            </div>
          ))}
        </div>
      ) : error ? (
        <ErrorBlock message={error} onRetry={onReload} />
      ) : courses.length === 0 ? (
        <EmptyState
          icon="📚"
          title="课程库还是空的"
          description="先新建一门课程（例如「秋天的颜色 · 语言 · 中班」），再为它创建一本绘本。"
        >
          <button type="button" className="btn btn--primary" onClick={() => setCourseModal(true)}>
            ＋ 新建课程
          </button>
        </EmptyState>
      ) : (
        <div className="course-grid">
          {courses.map((course, index) => {
            const isExpanded = expanded === course.id;
            return (
              <article key={course.id} className={cn('course-card', isExpanded && 'is-expanded')}>
                <div className={`course-card__cover tone-${index % TONES}`}>
                  <span className="course-card__emoji" aria-hidden="true">
                    {SUBJECT_ICONS[course.subject] ?? '📚'}
                  </span>
                  <span className="course-card__badge">
                    {course.subject} · {course.grade}
                  </span>
                </div>
                <div className="course-card__body">
                  <h2>{course.title}</h2>
                  <p className="course-card__theme">主题：{course.theme || '未填写主题'}</p>
                  <p className="course-card__summary">{clip(course.summary, 76) || '暂无课程简介'}</p>
                  <div className="course-card__meta">
                    <span>📕 {course.book_count} 本绘本</span>
                    <span>🕒 {fmtDate(course.updated_at)}</span>
                  </div>
                  <div className="course-card__actions">
                    <button
                      type="button"
                      className="btn btn--sm"
                      onClick={() => setExpanded(isExpanded ? null : course.id)}
                      aria-expanded={isExpanded}
                    >
                      {isExpanded ? '收起绘本' : `绘本（${course.book_count}）`}
                    </button>
                    <button type="button" className="btn btn--sm btn--primary" onClick={() => setBookFor(course)}>
                      ＋ 建绘本
                    </button>
                  </div>
                </div>
                {isExpanded ? <div className="course-card__books">{renderBooks(course)}</div> : null}
              </article>
            );
          })}
        </div>
      )}

      {courseModal ? (
        <Modal
          title="新建课程"
          subtitle="课程数据全班共享：主题、年龄段、素材都从这里出发"
          size="md"
          onClose={() => setCourseModal(false)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setCourseModal(false)}>
                取消
              </button>
              <button
                type="button"
                className="btn btn--primary"
                onClick={submitCourse}
                disabled={submitting === 'course'}
              >
                {submitting === 'course' ? <Spinner label="创建中…" /> : '创建课程'}
              </button>
            </>
          }
        >
          <div className="form-grid">
            <label className="field field--full">
              <span>课程名 *</span>
              <input
                className="input"
                value={courseForm.title}
                maxLength={80}
                placeholder="例如：秋天的颜色"
                onChange={(event) => setCourseForm({ ...courseForm, title: event.target.value })}
              />
            </label>
            <label className="field">
              <span>领域</span>
              <select
                className="select"
                value={courseForm.subject}
                onChange={(event) => setCourseForm({ ...courseForm, subject: event.target.value })}
              >
                {SUBJECT_OPTIONS.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>年龄段</span>
              <select
                className="select"
                value={courseForm.grade}
                onChange={(event) => setCourseForm({ ...courseForm, grade: event.target.value })}
              >
                {GRADE_OPTIONS.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>
            <label className="field field--full">
              <span>主题词</span>
              <input
                className="input"
                value={courseForm.theme}
                maxLength={120}
                placeholder="例如：秋天的颜色、落叶、丰收"
                onChange={(event) => setCourseForm({ ...courseForm, theme: event.target.value })}
              />
            </label>
            <label className="field field--full">
              <span>课程简介</span>
              <textarea
                className="textarea"
                rows={3}
                maxLength={600}
                value={courseForm.summary}
                placeholder="这节课想让孩子理解什么、感受什么？"
                onChange={(event) => setCourseForm({ ...courseForm, summary: event.target.value })}
              />
            </label>
            <label className="field field--full">
              <span>原始故事素材（可选）</span>
              <textarea
                className="textarea"
                rows={3}
                maxLength={600}
                value={courseForm.story_idea}
                placeholder="已有的故事梗概 / 教案素材，生成时会作为补充要求"
                onChange={(event) => setCourseForm({ ...courseForm, story_idea: event.target.value })}
              />
            </label>
          </div>
        </Modal>
      ) : null}

      {bookFor ? (
        <Modal
          title={`为《${bookFor.title}》建一本绘本`}
          subtitle="书名留空会自动命名；生成故事前可随时修改画风与页数"
          size="md"
          onClose={() => setBookFor(null)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setBookFor(null)}>
                取消
              </button>
              <button
                type="button"
                className="btn btn--primary"
                onClick={submitBook}
                disabled={submitting === 'book'}
              >
                {submitting === 'book' ? <Spinner label="创建中…" /> : '创建绘本'}
              </button>
            </>
          }
        >
          <div className="form-grid">
            <label className="field field--full">
              <span>书名</span>
              <input
                className="input"
                value={bookForm.title}
                maxLength={80}
                placeholder={`留空自动命名：${bookFor.title}·绘本`}
                onChange={(event) => setBookForm({ ...bookForm, title: event.target.value })}
              />
            </label>
            <label className="field">
              <span>画风</span>
              <select
                className="select"
                value={bookForm.style}
                onChange={(event) => setBookForm({ ...bookForm, style: event.target.value })}
              >
                {STYLE_OPTIONS.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>页数（3–16）</span>
              <input
                className="input"
                type="number"
                min={3}
                max={16}
                value={bookForm.page_count}
                onChange={(event) =>
                  setBookForm({ ...bookForm, page_count: Number(event.target.value) || 8 })
                }
              />
            </label>
            <label className="field field--full">
              <span>给故事的补充要求（可选）</span>
              <textarea
                className="textarea"
                rows={3}
                maxLength={600}
                value={bookForm.synopsis_hint}
                placeholder="例如：结尾要有分享的环节；主角是小兔子"
                onChange={(event) => setBookForm({ ...bookForm, synopsis_hint: event.target.value })}
              />
            </label>
          </div>
        </Modal>
      ) : null}

      <section className="flow-hint">
        <h2>推荐动线</h2>
        <ol>
          <li>
            <strong>课程库</strong> 选课程 → 建绘本 →「进入工作台」
          </li>
          <li>
            <strong>绘本工作台</strong> 生成故事（SSE 时间线）→ 逐页预审 / 改写 / 续写
          </li>
          <li>
            <strong>角色工坊</strong> 抽角色 → 确认 Prompt → AIGC 生图 → 一键抠图
          </li>
          <li>
            <strong>对话舞台</strong> 选角色开聊 → 看引用与忠实度 → 投屏
          </li>
          <li>
            <strong>质量看板</strong> 看指标与追踪 → 跑评测 → 构建微调数据集
          </li>
        </ol>
      </section>
    </div>
  );
}
