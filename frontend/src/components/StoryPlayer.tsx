import { useCallback, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { AnimatePresence, motion, useReducedMotion } from 'motion/react';
import { api } from '../api/client';
import type {
  BookDetail,
  BookVoiceSettings,
  Character,
  Page,
  StageBook,
  StageCharacter,
  VoiceOption,
} from '../types';
import { assetSrc, cn, messageOf } from '../utils';

/**
 * 动态绘本放映厅 —— 把整本绘本按「节」切成一块块可播放的动画片段。
 *
 * 设计要点（Motion）：
 * - 每一页 = 一节 = 一块：底部胶片条可单独播放任意一节（课堂上一节一块放）；
 * - 插画用 Motion 做 Ken Burns 缓慢推拉，文字按句 stagger 逐句浮现；
 * - 节与节之间用 AnimatePresence 做方向感知的进出场；
 * - 播放进度条由 CSS 动画驱动（暂停/继续不丢进度），与旁白（Web Speech）同步；
 * - 支持连播全片 / 单节循环、字幕开关、旁白开关、键盘操作与降级（无插画时用角色头像/色块）。
 */
export interface StoryPlayerProps {
  book: BookDetail;
  onClose: () => void;
  /** 初始从第几节开始（0-based，默认 0） */
  initialIndex?: number;
}

const SCENE_VARIANTS = {
  enter: (direction: number) => ({ opacity: 0, x: direction * 64, scale: 1.03, filter: 'blur(6px)' }),
  center: { opacity: 1, x: 0, scale: 1, filter: 'blur(0px)' },
  exit: (direction: number) => ({ opacity: 0, x: -direction * 64, scale: 0.99, filter: 'blur(6px)' }),
};

const TEXT_CONTAINER = {
  hidden: {},
  visible: { transition: { staggerChildren: 0.42, delayChildren: 0.35 } },
};

const TEXT_LINE = {
  hidden: { opacity: 0, y: 18 },
  visible: { opacity: 1, y: 0, transition: { duration: 0.55, ease: 'easeOut' as const } },
};

function splitSentences(text: string): string[] {
  const normalized = (text || '').replace(/\s+/g, ' ').trim();
  if (!normalized) return [];
  const pieces = normalized.match(/[^。！？；!?;]+[。！？；!?;]?/g) ?? [normalized];
  const lines: string[] = [];
  for (const piece of pieces) {
    const sentence = piece.trim();
    if (!sentence) continue;
    if (sentence.length <= 42) {
      lines.push(sentence);
      continue;
    }
    // 长句按逗号再切一次，保证字幕块不会撑满整屏。
    let buffer = '';
    for (const part of sentence.split(/(?<=[，,、])/)) {
      if ((buffer + part).length > 42 && buffer) {
        lines.push(buffer.trim());
        buffer = part;
      } else {
        buffer += part;
      }
    }
    if (buffer.trim()) lines.push(buffer.trim());
  }
  // 中文引号/括号常被切到单独一段，合并回上一句，避免字幕出现孤零零的 “”。
  const merged: string[] = [];
  for (const line of lines) {
    if (/^[”’」』）】》”’]+$/.test(line) && merged.length > 0) {
      merged[merged.length - 1] += line;
    } else {
      merged.push(line);
    }
  }
  return merged;
}

function segmentDuration(page: Page): number {
  const textLength = (page.text || '').length;
  return Math.min(13, 7.5 + Math.min(4, textLength / 55));
}

export function StoryPlayer({ book, onClose, initialIndex = 0 }: StoryPlayerProps) {
  const pages = useMemo(() => [...(book.pages ?? [])].sort((a, b) => a.index - b.index), [book.pages]);
  const reduceMotion = useReducedMotion();

  const [index, setIndex] = useState(() => Math.min(Math.max(initialIndex, 0), Math.max(pages.length - 1, 0)));
  const [direction, setDirection] = useState(1);
  const [playing, setPlaying] = useState(true);
  const [continuous, setContinuous] = useState(true);
  const [narration, setNarration] = useState(true);
  const [showText, setShowText] = useState(true);
  const [voiceCatalog, setVoiceCatalog] = useState<{ narrator: VoiceOption[]; default: string } | null>(null);
  const [narratorVoice, setNarratorVoice] = useState(() =>
    typeof window === 'undefined' ? '' : localStorage.getItem('storycast.narrator_voice') ?? '',
  );
  const [voiceBusy, setVoiceBusy] = useState(false);
  const [voiceError, setVoiceError] = useState<string | null>(null);
  const [voiceMapInfo, setVoiceMapInfo] = useState<Record<string, string>>({});
  const userVoiceTouched = useRef(false);
  const [localNarration, setLocalNarration] = useState<Record<string, { url: string; duration: number }>>({});
  const [voiceSettings, setVoiceSettings] = useState<BookVoiceSettings | null>(null);
  const [voicePanelOpen, setVoicePanelOpen] = useState(false);
  const [voiceSaving, setVoiceSaving] = useState(false);
  const [stage, setStage] = useState<StageBook | null>(null);
  const [charactersOn, setCharactersOn] = useState(true);
  const [speech, setSpeech] = useState<{ name: string; text: string } | null>(null);
  const [speakingName, setSpeakingName] = useState('');
  const [stageError, setStageError] = useState<string | null>(null);
  const speechAudioRef = useRef<HTMLAudioElement | null>(null);
  const [localVideos, setLocalVideos] = useState<Record<string, string>>({});
  const [animateBusy, setAnimateBusy] = useState(false);
  const [animateError, setAnimateError] = useState<string | null>(null);
  const [audioDurations, setAudioDurations] = useState<Record<string, number>>({});
  const audioRef = useRef<HTMLAudioElement | null>(null);
  const rootRef = useRef<HTMLDivElement>(null);

  const illustrationByPage = useMemo(() => {
    const map = new Map<string, string>();
    for (const asset of book.assets ?? []) {
      if (asset.kind === 'illustration' && asset.owner_type === 'page') {
        map.set(asset.owner_id, asset.url);
      }
    }
    return map;
  }, [book.assets]);

  const characterByName = useMemo(() => {
    const map = new Map<string, Character>();
    for (const character of book.characters ?? []) map.set(character.name, character);
    return map;
  }, [book.characters]);

  // 按页/按角色合成的配音（由 scripts/book_video.py 或 POST /narration 发布）。
  const narrationByPage = useMemo(() => {
    const map = new Map<string, string>();
    for (const asset of book.assets ?? []) {
      if (asset.kind === 'narration' && asset.owner_type === 'page') {
        map.set(asset.owner_id, asset.url);
      }
    }
    for (const [pageId, item] of Object.entries(localNarration)) {
      map.set(pageId, item.url);
    }
    return map;
  }, [book.assets, localNarration]);

  // 页动效：assets.kind="page_video"（图生视频或本地 Ken Burns 循环），优先于静态图播放。
  const pageVideoByPage = useMemo(() => {
    const map = new Map<string, string>();
    for (const asset of book.assets ?? []) {
      if (asset.kind === 'page_video' && asset.owner_type === 'page') {
        map.set(asset.owner_id, asset.url);
      }
    }
    for (const [pageId, url] of Object.entries(localVideos)) {
      map.set(pageId, url);
    }
    return map;
  }, [book.assets, localVideos]);

  // 音色目录 + 当前已有的配音配置（旁白音色 / 角色映射）。
  useEffect(() => {
    let alive = true;
    api
      .narrationVoices()
      .then((catalog) => {
        if (!alive) return;
        setVoiceCatalog({ narrator: catalog.narrator_voices, default: catalog.default_narrator });
        if (!userVoiceTouched.current) setNarratorVoice((previous) => previous || catalog.default_narrator);
      })
      .catch(() => undefined);
    api
      .getNarration(book.id)
      .then((existing) => {
        if (!alive || !existing) return;
        if (existing.voice_map && Object.keys(existing.voice_map).length > 0) setVoiceMapInfo(existing.voice_map);
        if (existing.narrator_voice && !userVoiceTouched.current) {
          setNarratorVoice(existing.narrator_voice);
        }
        if (existing.pages?.length) {
          setAudioDurations((previous) => {
            const next = { ...previous };
            for (const page of existing.pages) {
              if (page.duration > 0) next[page.page_id] = page.duration;
            }
            return next;
          });
        }
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [book.id]);

  // 角色舞台：每页的抠图角色 + 角色台词 + 音色（失败时静默，不影响放映）。
  useEffect(() => {
    let alive = true;
    api
      .getStage(book.id)
      .then((payload) => {
        if (alive) setStage(payload);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [book.id]);

  // 角色音色设置（持久化在 book_voices，stage / narration / speak 都会读取）。
  useEffect(() => {
    let alive = true;
    api
      .getBookVoices(book.id)
      .then((settings) => {
        if (alive) setVoiceSettings(settings);
      })
      .catch(() => undefined);
    return () => {
      alive = false;
    };
  }, [book.id]);

  const applyNarratorVoice = useCallback(
    async (voiceId: string) => {
      userVoiceTouched.current = true;
      setNarratorVoice(voiceId);
      localStorage.setItem('storycast.narrator_voice', voiceId);
      if (!voiceId) return;
      setVoiceBusy(true);
      setVoiceError(null);
      try {
        const result = await api.generateNarration(book.id, { narrator_voice: voiceId });
        if (result.voice_map && Object.keys(result.voice_map).length > 0) setVoiceMapInfo(result.voice_map);
        if (result.degraded && result.reason) setVoiceError(result.reason);
        const next: Record<string, { url: string; duration: number }> = {};
        for (const page of result.pages ?? []) {
          next[page.page_id] = { url: page.url, duration: page.duration };
        }
        setLocalNarration(next);
      } catch (error) {
        setVoiceError(messageOf(error));
      } finally {
        setVoiceBusy(false);
      }
    },
    [book.id],
  );

  // 改角色音色：持久化 → 按新音色重配整本 → 刷新舞台（点角色即用新声音）。
  const changeCharacterVoice = useCallback(
    async (characterId: string, voice: string) => {
      setVoiceSaving(true);
      setVoiceError(null);
      try {
        const updated = await api.setCharacterVoices(book.id, { voices: { [characterId]: voice } });
        setVoiceSettings(updated);
        const result = await api.generateNarration(book.id, {
          narrator_voice: narratorVoice || updated.narrator_voice,
        });
        if (result.voice_map && Object.keys(result.voice_map).length > 0) setVoiceMapInfo(result.voice_map);
        const next: Record<string, { url: string; duration: number }> = {};
        for (const pageItem of result.pages ?? []) {
          next[pageItem.page_id] = { url: pageItem.url, duration: pageItem.duration };
        }
        setLocalNarration(next);
        const freshStage = await api.getStage(book.id);
        setStage(freshStage);
      } catch (error) {
        setVoiceError(messageOf(error));
      } finally {
        setVoiceSaving(false);
      }
    },
    [book.id, narratorVoice],
  );

  const page = pages[index];
  const narrationUrl = page ? narrationByPage.get(page.id) : undefined;
  const audioDuration = page ? audioDurations[page.id] : undefined;
  const duration = audioDuration && audioDuration > 0
    ? Math.max(6.5, Math.min(24, audioDuration + 1.0))
    : page
      ? segmentDuration(page)
      : 8;
  const illustration = page ? illustrationByPage.get(page.id) : undefined;
  const videoUrl = page ? pageVideoByPage.get(page.id) : undefined;
  const sentences = useMemo(() => (page ? splitSentences(page.text) : []), [page]);
  const pageCharacters = useMemo(() => {
    if (!page) return [];
    return (page.character_names ?? [])
      .map((name) => characterByName.get(name))
      .filter((item): item is Character => Boolean(item));
  }, [page, characterByName]);

  const animateCurrentPage = useCallback(async () => {
    if (!page) return;
    setAnimateBusy(true);
    setAnimateError(null);
    try {
      const result = await api.animatePage(page.id, {
        prompt: (page.interaction_hint || page.title || '').slice(0, 120),
        duration: 4,
      });
      const suffix = result.asset.url.includes('?') ? '&' : '?';
      setLocalVideos((previous) => ({ ...previous, [page.id]: `${result.asset.url}${suffix}v=${Date.now()}` }));
      if (result.degraded && result.reason) setAnimateError(result.reason);
    } catch (error) {
      setAnimateError(messageOf(error));
    } finally {
      setAnimateBusy(false);
    }
  }, [page]);

  const stagePage = useMemo(() => {
    if (!stage || !page) return undefined;
    return stage.pages.find((item) => item.page_id === page.id);
  }, [stage, page]);

  // 点角色 → 用角色自己的音色说本页台词；说话期间暂停旁白，说完恢复。
  const speakCharacter = useCallback(
    async (character: StageCharacter) => {
      const line = character.lines[0] || character.catchphrase || `${character.name}朝你挥挥手，笑了起来。`;
      setSpeech({ name: character.name, text: line });
      setSpeakingName(character.name);
      setStageError(null);
      const wasPlaying = playing;
      if (wasPlaying) setPlaying(false);
      audioRef.current?.pause();
      try {
        const result = await api.speakCharacter(character.character_id, line);
        speechAudioRef.current?.pause();
        const audio = new Audio(assetSrc(result.url));
        speechAudioRef.current = audio;
        void audio.play().catch(() => undefined);
        const waitMs = Math.max(1200, (result.duration > 0 && result.duration < 60 ? result.duration : 2.5) * 1000);
        window.setTimeout(() => {
          setSpeakingName('');
          if (wasPlaying) setPlaying(true);
        }, waitMs + 250);
      } catch (error) {
        setStageError(messageOf(error));
        setSpeakingName('');
      }
    },
    [audioRef, playing],
  );

  useEffect(() => {
    return () => {
      speechAudioRef.current?.pause();
      speechAudioRef.current = null;
    };
  }, []);

  const canSpeak = typeof window !== 'undefined' && 'speechSynthesis' in window;

  const goTo = useCallback(
    (next: number, options?: { play?: boolean }) => {
      if (next < 0 || next >= pages.length) return;
      setDirection(next >= index ? 1 : -1);
      setIndex(next);
      setPlaying(options?.play ?? true);
    },
    [index, pages.length],
  );

  const next = useCallback(() => {
    if (index < pages.length - 1) goTo(index + 1);
    else {
      setPlaying(false);
      if (canSpeak) window.speechSynthesis.cancel();
    }
  }, [canSpeak, goTo, index, pages.length]);

  const previous = useCallback(() => {
    goTo(Math.max(0, index - 1));
  }, [goTo, index]);

  const togglePlay = useCallback(() => {
    setPlaying((value) => !value);
  }, []);

  // 单节播完：连播则自动下一节，否则停在当前节。
  useEffect(() => {
    if (!playing) return;
    const timer = window.setTimeout(() => {
      if (index < pages.length - 1) {
        if (continuous) {
          setDirection(1);
          setIndex(index + 1);
        } else {
          setPlaying(false);
        }
      } else {
        setPlaying(false);
      }
    }, duration * 1000);
    return () => window.clearTimeout(timer);
  }, [continuous, duration, index, pages.length, playing]);

  // 旁白：优先播放按页/按角色合成的配音；没有配音素材时退回浏览器语音合成。
  useEffect(() => {
    const audio = audioRef.current;
    if (narrationUrl) {
      if (!audio) return;
      if (!narration || !playing) {
        audio.pause();
        return;
      }
      try {
        audio.currentTime = 0;
        void audio.play().catch(() => undefined);
      } catch {
        /* autoplay policy: the user already clicked into the player */
      }
      return () => {
        audio.pause();
      };
    }
    if (!canSpeak) return;
    const synth = window.speechSynthesis;
    synth.cancel();
    if (!narration || !playing || !page) return;
    const utterance = new SpeechSynthesisUtterance(`${page.title}。${page.text}`);
    utterance.lang = 'zh-CN';
    utterance.rate = 0.92;
    utterance.pitch = 1.04;
    synth.speak(utterance);
    return () => synth.cancel();
  }, [canSpeak, narration, narrationUrl, page, playing]);

  // 键盘操作：空格播放/暂停、←→ 切节、Esc 退出。
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        onClose();
        return;
      }
      if (event.key === ' ') {
        event.preventDefault();
        togglePlay();
        return;
      }
      if (event.key === 'ArrowRight') {
        event.preventDefault();
        next();
        return;
      }
      if (event.key === 'ArrowLeft') {
        event.preventDefault();
        previous();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [next, onClose, previous, togglePlay]);

  useEffect(() => {
    rootRef.current?.focus();
    return () => {
      if (canSpeak) window.speechSynthesis.cancel();
    };
  }, [canSpeak]);

  const progressStyle = {
    ['--story-duration' as string]: `${duration}s`,
    animationPlayState: playing ? 'running' : 'paused',
  } as CSSProperties;

  const kenBurns = reduceMotion
    ? { scale: 1.0, x: 0, y: 0 }
    : { scale: [1.0, 1.08], x: [0, -10], y: [0, 6] };

  return (
    <motion.div
      ref={rootRef}
      className="story-player"
      data-testid="story-player"
      role="dialog"
      aria-modal="true"
      aria-label={`动态绘本放映：${book.title}`}
      tabIndex={-1}
      initial={{ opacity: 0 }}
      animate={{ opacity: 1 }}
      exit={{ opacity: 0 }}
      transition={{ duration: 0.35 }}
    >
      <div className="story-player__backdrop" aria-hidden="true" />

      {narrationUrl && page ? (
        <audio
          key={narrationUrl}
          ref={audioRef}
          src={assetSrc(narrationUrl)}
          preload="metadata"
          onLoadedMetadata={(event) => {
            const value = event.currentTarget.duration;
            if (Number.isFinite(value) && value > 0) {
              setAudioDurations((previous) => ({ ...previous, [page.id]: value }));
            }
          }}
        />
      ) : null}

      <header className="story-player__head">
        <div className="story-player__head-main">
          <span className="eyebrow">动态绘本 · 分节放映</span>
          <h2>{book.title}</h2>
          <p>
            {pages.length} 节 · 一节一块 · 每节约 {Math.round(duration)} 秒
            <span className="story-player__head-hint">空格播放/暂停 · ←→ 切节 · Esc 退出</span>
          </p>
        </div>
        <button type="button" className="btn btn--ghost btn--sm" onClick={onClose} data-testid="player-close">
          ✕ 退出放映
        </button>
      </header>

      {pages.length === 0 || !page ? (
        <div className="story-player__empty">这本绘本还没有页面，请先生成故事。</div>
      ) : (
        <div className="story-player__body">
          <div className="story-player__stage">
            <AnimatePresence mode="wait" custom={direction} initial={false}>
              <motion.div
                key={page.id}
                className="story-player__scene"
                custom={direction}
                variants={SCENE_VARIANTS}
                initial="enter"
                animate="center"
                exit="exit"
                transition={{ duration: 0.72, ease: [0.22, 1, 0.36, 1] as [number, number, number, number] }}
                data-testid="player-scene"
                data-page-index={index}
              >
                <div className="story-player__illustration">
                  {videoUrl ? (
                    <>
                      <div
                        className="story-player__image-blur"
                        style={{ backgroundImage: `url(${assetSrc(illustration ?? '')})` }}
                        aria-hidden="true"
                      />
                      <video
                        key={`${page.id}-video`}
                        className="story-player__image story-player__image--video"
                        src={assetSrc(videoUrl)}
                        poster={illustration ? assetSrc(illustration) : undefined}
                        autoPlay
                        muted
                        loop
                        playsInline
                        data-testid="page-video"
                      />
                    </>
                  ) : illustration ? (
                    <>
                      <div
                        className="story-player__image-blur"
                        style={{ backgroundImage: `url(${assetSrc(illustration)})` }}
                        aria-hidden="true"
                      />
                      <motion.img
                        key={`${page.id}-image`}
                        className="story-player__image story-player__image--contain"
                        src={assetSrc(illustration)}
                        alt={`第 ${page.index} 页插画`}
                        initial={reduceMotion ? { scale: 1.0 } : { scale: 1.0, x: 0, y: 0 }}
                        animate={kenBurns}
                        transition={{ duration: duration + 1.6, ease: 'linear' }}
                      />
                    </>
                  ) : (
                    <div className="story-player__image story-player__image--fallback">
                      <span className="story-player__fallback-index">第 {page.index} 页</span>
                      <span className="story-player__fallback-title">{page.title}</span>
                      <span className="story-player__fallback-hint">该页还没有插画（在绘本工作台导出插画后即可放映画面）</span>
                    </div>
                  )}
                  {charactersOn && stagePage && stagePage.characters.length > 0 ? (
                    <div className="story-player__character-stage" data-testid="character-stage">
                      {stagePage.characters.map((character, position) => {
                        const total = stagePage.characters.length;
                        const left = total === 1 ? 50 : 20 + (60 * position) / Math.max(1, total - 1);
                        const width = total === 1 ? 32 : total === 2 ? 28 : 22;
                        const speaking = speakingName === character.name;
                        return (
                          <motion.button
                            key={character.character_id}
                            type="button"
                            className={cn('story-player__sprite', speaking && 'is-speaking')}
                            style={{ left: `${left}%`, width: `${width}%` }}
                            data-testid={`stage-character-${position}`}
                            title={`点一下，${character.name}用自己的声音说句话（音色 ${character.voice}）`}
                            initial={{ opacity: 0, y: 70, scale: 0.92 }}
                            animate={{ opacity: 1, y: 0, scale: 1 }}
                            transition={{ delay: 0.45 + position * 0.22, type: 'spring', stiffness: 170, damping: 18 }}
                            onClick={() => void speakCharacter(character)}
                          >
                            <motion.img
                              src={assetSrc(character.cutout_url)}
                              alt={character.name}
                              draggable={false}
                              animate={
                                speaking
                                  ? { y: [0, -9, 0], rotate: [0, 3.5, -3.5, 0] }
                                  : { y: [0, -5, 0], rotate: [-1.4, 1.4, -1.4] }
                              }
                              transition={
                                reduceMotion
                                  ? { duration: 0.01 }
                                  : speaking
                                    ? { duration: 0.7, repeat: Infinity, ease: 'easeInOut' }
                                    : { duration: 2.8 + position * 0.4, repeat: Infinity, ease: 'easeInOut' }
                              }
                            />
                            <span className="story-player__sprite-name">{character.name}</span>
                          </motion.button>
                        );
                      })}
                    </div>
                  ) : null}

                  <AnimatePresence>
                    {speech ? (
                      <motion.div
                        key={`${speech.name}-${speech.text}`}
                        className="story-player__bubble"
                        data-testid="speech-bubble"
                        initial={{ opacity: 0, y: 18, scale: 0.94 }}
                        animate={{ opacity: 1, y: 0, scale: 1 }}
                        exit={{ opacity: 0, y: 10, scale: 0.98 }}
                        transition={{ duration: 0.28 }}
                      >
                        <strong>{speech.name}</strong>
                        <span>{speech.text}</span>
                      </motion.div>
                    ) : null}
                  </AnimatePresence>

                  <div className="story-player__vignette" aria-hidden="true" />
                  <div className="story-player__page-tag">第 {page.index} 页 · 共 {pages.length} 页</div>
                </div>

                <AnimatePresence initial={false}>
                  {showText ? (
                    <motion.div
                      className="story-player__script"
                      initial={{ opacity: 0, x: 24 }}
                      animate={{ opacity: 1, x: 0 }}
                      exit={{ opacity: 0, x: 24 }}
                      transition={{ duration: 0.4 }}
                    >
                      <motion.h3
                        initial={{ opacity: 0, y: 12 }}
                        animate={{ opacity: 1, y: 0 }}
                        transition={{ duration: 0.5, delay: 0.1 }}
                      >
                        {page.title}
                      </motion.h3>
                      <motion.div className="story-player__lines" variants={TEXT_CONTAINER} initial="hidden" animate="visible">
                        {sentences.map((sentence, lineIndex) => (
                          <motion.p key={`${page.id}-line-${lineIndex}`} variants={TEXT_LINE}>
                            {sentence}
                          </motion.p>
                        ))}
                      </motion.div>

                      {pageCharacters.length > 0 ? (
                        <motion.div
                          className="story-player__cast"
                          initial={{ opacity: 0 }}
                          animate={{ opacity: 1 }}
                          transition={{ delay: 0.6 }}
                        >
                          {pageCharacters.map((character) => (
                            <span key={character.id} className="story-player__cast-item">
                              {character.avatar_url ? (
                                <img src={assetSrc(character.avatar_url)} alt="" />
                              ) : (
                                <span className="story-player__cast-dot" aria-hidden="true" />
                              )}
                              {character.name}
                            </span>
                          ))}
                        </motion.div>
                      ) : null}

                      {page.interaction_hint ? (
                        <motion.p
                          className="story-player__interaction"
                          initial={{ opacity: 0, y: 10 }}
                          animate={{ opacity: 1, y: 0 }}
                          transition={{ delay: 0.9 }}
                        >
                          <span aria-hidden="true">✨</span> 互动点：{page.interaction_hint}
                        </motion.p>
                      ) : null}

                      {Object.keys(voiceMapInfo).length > 0 ? (
                        <motion.p
                          className="story-player__voicemap"
                          initial={{ opacity: 0 }}
                          animate={{ opacity: 1 }}
                          transition={{ delay: 1 }}
                        >
                          配音：
                          {Object.entries(voiceMapInfo)
                            .map(([name, voice]) => `${name} ${voice}`)
                            .join(' · ')}
                        </motion.p>
                      ) : null}
                    </motion.div>
                  ) : null}
                </AnimatePresence>
              </motion.div>
            </AnimatePresence>

            <div className={cn('story-player__progress', !playing && 'is-paused')}>
              <div key={`${page.id}-progress`} className="story-player__progress-fill" style={progressStyle} />
            </div>
          </div>

          <div className="story-player__controls">
            <div className="story-player__controls-left">
              <button type="button" className="btn btn--sm" onClick={previous} disabled={index === 0} data-testid="player-prev">
                ⏮ 上一节
              </button>
              <button
                type="button"
                className="btn btn--sm btn--primary story-player__play"
                onClick={togglePlay}
                data-testid="player-play"
              >
                {playing ? '⏸ 暂停' : '▶ 播放'}
              </button>
              <button
                type="button"
                className="btn btn--sm"
                onClick={next}
                disabled={index >= pages.length - 1 && !playing}
                data-testid="player-next"
              >
                ⏭ 下一节
              </button>
              <button type="button" className="btn btn--sm btn--ghost" onClick={() => goTo(index)}>
                ↺ 重播本节
              </button>
              <button
                type="button"
                className="btn btn--sm"
                onClick={() => void animateCurrentPage()}
                disabled={!illustration || animateBusy}
                title={
                  videoUrl
                    ? '已生成动效，可重新生成（3-5 秒无声循环视频，旁白照常播放）'
                    : '把本页插画变成 3-5 秒无声循环视频（图生视频 / 本地动效兜底）'
                }
                data-testid="animate-page"
              >
                {animateBusy ? '生成动效中…' : videoUrl ? '🎬 重新动起来' : '🎬 让本页动起来'}
              </button>
              <button
                type="button"
                className={cn('btn btn--sm', charactersOn && 'btn--soft-active')}
                onClick={() => setCharactersOn((value) => !value)}
                disabled={!stagePage || stagePage.characters.length === 0}
                title={stagePage?.characters.length ? '显示/收起抠图角色，点角色可以说话' : '本页没有可登场的抠图角色'}
                data-testid="toggle-characters"
              >
                {charactersOn ? '🎭 角色登场' : '🎭 收起角色'}
              </button>
            </div>

            <div className="story-player__controls-right">
              <div className="story-player__voice" data-testid="voice-picker">
                <span className="story-player__voice-label">旁白音色</span>
                <select
                  className="story-player__voice-select"
                  value={narratorVoice || voiceCatalog?.default || ''}
                  onChange={(event) => void applyNarratorVoice(event.target.value)}
                  disabled={voiceBusy || !voiceCatalog}
                  title="切换后按新旁白音色重新合成整本配音；角色音色自动匹配（同页不撞音）"
                >
                  {(voiceCatalog?.narrator ?? []).map((voice) => (
                    <option key={voice.id} value={voice.id}>
                      {voice.label} · {voice.style}
                    </option>
                  ))}
                </select>
                {voiceBusy ? <span className="story-player__voice-busy">重新配音中…</span> : null}
                {voiceError ? <span className="story-player__voice-error">{voiceError}</span> : null}
              {stageError ? <span className="story-player__voice-error">{stageError}</span> : null}
              </div>
              <button
                type="button"
                className={cn('btn btn--sm', voicePanelOpen && 'btn--soft-active')}
                onClick={() => setVoicePanelOpen((value) => !value)}
                disabled={!voiceSettings || voiceSettings.characters.length === 0}
                title="给每个角色单独选音色（保存后自动重配整本配音）"
                data-testid="open-voice-panel"
              >
                🎚 角色音色
              </button>
              <button
                type="button"
                className={cn('btn btn--sm', continuous && 'btn--soft-active')}
                onClick={() => setContinuous((value) => !value)}
                title="打开后播完一节自动进入下一节；关闭则一节一块单独播放"
              >
                {continuous ? '🔁 连播全片' : '⏹ 单节播放'}
              </button>
              <button
                type="button"
                className={cn('btn btn--sm', narration && 'btn--soft-active')}
                onClick={() => setNarration((value) => !value)}
                disabled={!canSpeak && !narrationUrl}
                title={
                  narrationUrl
                    ? '播放按页/按角色合成的配音（旁白 + 角色音色）'
                    : canSpeak
                      ? '浏览器旁白（中文语音）'
                      : '当前浏览器不支持语音合成'
                }
              >
                {narration ? (narrationUrl ? '🔊 角色配音' : '🔊 旁白开') : '🔇 配音关'}
              </button>
              <button
                type="button"
                className={cn('btn btn--sm', showText && 'btn--soft-active')}
                onClick={() => setShowText((value) => !value)}
              >
                {showText ? '💬 字幕开' : '💬 字幕关'}
              </button>
              {voicePanelOpen && voiceSettings ? (
                <div className="story-player__voice-panel" data-testid="voice-panel">
                  <div className="story-player__voice-panel-head">
                    <strong>角色音色</strong>
                    {voiceSaving ? (
                      <span className="story-player__voice-busy">保存并重配中…</span>
                    ) : (
                      <span>改完自动重配整本</span>
                    )}
                  </div>
                  {voiceSettings.characters.map((item, position) => (
                    <label key={item.character_id} className="story-player__voice-row">
                      <span className="story-player__voice-row-name">
                        {item.name}
                        <em>{item.role || '角色'}</em>
                      </span>
                      <select
                        className="story-player__voice-select"
                        value={item.voice}
                        disabled={voiceSaving}
                        onChange={(event) => void changeCharacterVoice(item.character_id, event.target.value)}
                        data-testid={`character-voice-select-${position}`}
                      >
                        {voiceSettings.character_options.map((option) => (
                          <option key={option.id} value={option.id}>
                            {option.label} · {option.style}
                          </option>
                        ))}
                      </select>
                    </label>
                  ))}
                </div>
              ) : null}

              <span className="story-player__counter" data-testid="player-counter">
                第 {index + 1} / {pages.length} 节
              </span>
              {animateError ? <span className="story-player__voice-error">{animateError}</span> : null}
            </div>
          </div>

          <div className="story-player__strip-wrap">
            <div className="story-player__strip-head">
              <span>分节胶片 · 一节一块</span>
              <span className="story-player__strip-tip">点任意一块，只放映这一节</span>
            </div>
            <div className="story-player__strip">
              {pages.map((item, itemIndex) => {
                const thumb = illustrationByPage.get(item.id);
                const active = itemIndex === index;
                return (
                  <motion.button
                    key={item.id}
                    type="button"
                    className={cn('story-block', active && 'is-active')}
                    onClick={() => goTo(itemIndex)}
                    data-block-index={itemIndex}
                    whileHover={reduceMotion ? undefined : { y: -3 }}
                    whileTap={reduceMotion ? undefined : { scale: 0.97 }}
                    layout
                  >
                    {active ? (
                      <motion.span
                        layoutId="story-block-active"
                        className="story-block__active"
                        transition={{ type: 'spring', stiffness: 420, damping: 34 }}
                      />
                    ) : null}
                    <span
                      className="story-block__thumb"
                      style={thumb ? { backgroundImage: `url(${assetSrc(thumb)})` } : undefined}
                    >
                      {!thumb ? <span className="story-block__thumb-fallback">{item.index}</span> : null}
                    </span>
                    <span className="story-block__text">
                      <span className="story-block__index">第 {itemIndex + 1} 节</span>
                      <span className="story-block__title">{item.title}</span>
                    </span>
                  </motion.button>
                );
              })}
            </div>
          </div>
        </div>
      )}
    </motion.div>
  );
}
