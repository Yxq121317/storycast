import { useEffect, useMemo, useState } from 'react';
import { api, errorText } from '../api/client';
import type { BookOptionsState, BookOption } from '../hooks/useBookOptions';
import { useAsyncData } from '../hooks/useAsyncData';
import { useElapsedSeconds } from '../hooks/useElapsedSeconds';
import type { PushToast } from '../hooks/useToasts';
import type {
  Asset,
  BookDetail,
  Character,
  CharacterRelation,
  UploadOut,
} from '../types';
import { ASSET_KIND_LABELS, CHARACTER_ROLE_OPTIONS } from '../types';
import { assetSrc, clip, cn, fmtDate, initials, num } from '../utils';
import { BookPicker } from './BookPicker';
import { Modal } from './Modal';
import {
  Badge,
  EmptyState,
  ErrorBlock,
  LoadingBlock,
  PromptStatusBadge,
  Spinner,
} from './ui';

export interface CharacterStudioProps {
  bookId: string;
  bookOptions: BookOptionsState;
  onPickBook: (option: BookOption) => void;
  push: PushToast;
  onOpenWorkbench: () => void;
}

interface CharacterFormState {
  name: string;
  role: string;
  species: string;
  gender: string;
  age: string;
  appearance: string;
  personality: string;
  catchphrase: string;
  motivation: string;
  color_palette: string;
  prompt: string;
  negative_prompt: string;
}

interface ExtractInfo {
  provider: string;
  degraded: boolean;
  notes: string;
  count: number;
}

const EMPTY_FORM: CharacterFormState = {
  name: '',
  role: '主角',
  species: '',
  gender: '',
  age: '',
  appearance: '',
  personality: '',
  catchphrase: '',
  motivation: '',
  color_palette: '',
  prompt: '',
  negative_prompt: '',
};

function toForm(character: Character): CharacterFormState {
  return {
    name: character.name,
    role: character.role,
    species: character.species,
    gender: character.gender,
    age: character.age,
    appearance: character.appearance,
    personality: character.personality,
    catchphrase: character.catchphrase,
    motivation: character.motivation,
    color_palette: character.color_palette.join(', '),
    prompt: character.prompt,
    negative_prompt: character.negative_prompt,
  };
}

function parsePalette(raw: string): string[] {
  return raw
    .split(/[,，\s]+/)
    .map((value) => value.trim())
    .filter((value) => /^#([0-9a-fA-F]{3}|[0-9a-fA-F]{6})$/.test(value));
}

/** 角色工坊：抽取角色 → 编辑卡片 → 确认 Prompt → AIGC 生图 → 一键抠图 → 素材库 / 道具。 */
export function CharacterStudio({
  bookId,
  bookOptions,
  onPickBook,
  push,
  onOpenWorkbench,
}: CharacterStudioProps) {
  const detail = useAsyncData<BookDetail | null>(
    (signal) => (bookId ? api.getBook(bookId, signal) : Promise.resolve(null)),
    [bookId],
  );
  const book = detail.data;
  const characters = book?.characters ?? [];
  const props = book?.props ?? [];
  const assets = book?.assets ?? [];

  const [extraText, setExtraText] = useState('');
  const [maxCharacters, setMaxCharacters] = useState(4);
  const [uploaded, setUploaded] = useState<UploadOut[]>([]);
  const [uploading, setUploading] = useState(false);
  const [extracting, setExtracting] = useState(false);
  const [extractInfo, setExtractInfo] = useState<ExtractInfo | null>(null);
  const [slow, setSlow] = useState<{ key: string; label: string } | null>(null);
  const elapsed = useElapsedSeconds(Boolean(slow));
  const [editing, setEditing] = useState<Character | null>(null);
  const [form, setForm] = useState<CharacterFormState>(EMPTY_FORM);
  const [saving, setSaving] = useState(false);
  const [confirming, setConfirming] = useState<Character | null>(null);
  const [promptDraft, setPromptDraft] = useState({ prompt: '', negative_prompt: '' });
  const [confirmSaving, setConfirmSaving] = useState(false);
  const [cutoutPreview, setCutoutPreview] = useState<Asset | null>(null);
  const [assetPreview, setAssetPreview] = useState<Asset | null>(null);

  useEffect(() => {
    setUploaded([]);
    setExtractInfo(null);
    setEditing(null);
    setConfirming(null);
    setAssetPreview(null);
    setCutoutPreview(null);
  }, [bookId]);

  const latestShowcase = useMemo(() => {
    const map: Record<string, Asset> = {};
    for (const asset of assets) {
      if (asset.owner_type !== 'character') continue;
      if (asset.kind !== 'character_image') continue;
      const current = map[asset.owner_id];
      if (!current || asset.created_at >= current.created_at) map[asset.owner_id] = asset;
    }
    return map;
  }, [assets]);

  const upload = async (file: File) => {
    if (!bookId) return;
    setUploading(true);
    try {
      const stored = await api.uploadAsset(file, bookId);
      setUploaded((prev) => [...prev, stored]);
      push(`画面素材已上传（${stored.width}×${stored.height}，${num(Math.round(stored.bytes / 1024))}KB）`, 'success');
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setUploading(false);
    }
  };

  const extract = async () => {
    if (!bookId) return;
    setExtracting(true);
    try {
      const result = await api.extractCharacters(bookId, {
        text: extraText.trim(),
        asset_ids: uploaded.map((item) => item.id),
        max_characters: maxCharacters,
      });
      setExtractInfo({
        provider: result.provider,
        degraded: result.degraded,
        notes: result.notes,
        count: result.characters.length + result.props.length,
      });
      push(
        `已抽取 ${result.characters.length} 个角色、${result.props.length} 个道具（${result.degraded ? '降级离线示例' : result.provider || 'LLM'}）`,
        'success',
      );
      detail.reload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setExtracting(false);
    }
  };

  const openEdit = (character: Character) => {
    setEditing(character);
    setForm(toForm(character));
  };

  const saveEdit = async () => {
    if (!editing) return;
    if (!form.name.trim()) {
      push('角色名不能为空', 'error');
      return;
    }
    setSaving(true);
    try {
      const relations: CharacterRelation[] = editing.relations;
      await api.updateCharacter(editing.id, {
        name: form.name.trim(),
        role: form.role,
        species: form.species,
        gender: form.gender,
        age: form.age,
        appearance: form.appearance,
        personality: form.personality,
        catchphrase: form.catchphrase,
        motivation: form.motivation,
        color_palette: parsePalette(form.color_palette),
        prompt: form.prompt,
        negative_prompt: form.negative_prompt,
        relations,
      });
      push(`角色卡《${form.name}》已保存`, 'success');
      setEditing(null);
      detail.reload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setSaving(false);
    }
  };

  const openConfirm = (character: Character) => {
    setConfirming(character);
    setPromptDraft({ prompt: character.prompt, negative_prompt: character.negative_prompt });
  };

  const confirmPrompt = async () => {
    if (!confirming) return;
    setConfirmSaving(true);
    try {
      await api.confirmCharacterPrompt(confirming.id, {
        prompt: promptDraft.prompt,
        negative_prompt: promptDraft.negative_prompt,
      });
      push(`《${confirming.name}》的生图 Prompt 已确认，可开始 AIGC 生图`, 'success');
      setConfirming(null);
      detail.reload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setConfirmSaving(false);
    }
  };

  const generateImage = async (character: Character) => {
    const key = `gen:${character.id}`;
    setSlow({ key, label: 'AIGC 生图' });
    try {
      const result = await api.generateCharacterAssets(character.id, {
        size: '1024*1024',
        n: 1,
        background: '白底',
      });
      push(
        `《${character.name}》展示图已生成（${result.degraded ? '已降级离线示例' : '真实模型'} · ${result.provider || 'unknown'}），接着可一键抠图`,
        'success',
      );
      detail.reload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setSlow(null);
    }
  };

  const cutout = async (character: Character) => {
    const showcase = latestShowcase[character.id];
    if (!showcase) {
      push('请先生成角色展示图，再做一键抠图', 'error');
      return;
    }
    const key = `cut:${character.id}`;
    setSlow({ key, label: '一键抠图' });
    try {
      const result = await api.cutoutAsset(showcase.id, {
        asset_id: showcase.id,
        tolerance: 28,
        feather: 2,
      });
      push(`《${character.name}》透明底 PNG 已生成（${result.provider || '本地处理'}）`, 'success');
      setCutoutPreview(result.asset);
      detail.reload();
    } catch (caught) {
      push(errorText(caught), 'error');
    } finally {
      setSlow(null);
    }
  };

  if (!bookId) {
    return (
      <div className="workspace-page character-studio">
        <BookPicker
          options={bookOptions.options}
          value=""
          onChange={onPickBook}
          loading={bookOptions.loading}
          error={bookOptions.error}
          onRetry={bookOptions.reload}
          className="book-picker--hero"
        />
        <EmptyState
          icon="🐰"
          title="选一本绘本，开始角色工坊"
          description="角色从故事文本与画面素材中抽取，随后确认 Prompt、AIGC 生图、一键抠图，供对话与投屏使用。"
        >
          <button
            type="button"
            className="btn"
            onClick={onOpenWorkbench}
            disabled={!bookOptions.options.length}
          >
            去绘本工作台
          </button>
        </EmptyState>
      </div>
    );
  }

  if (detail.loading && !book) {
    return (
      <div className="workspace-page character-studio">
        <LoadingBlock label="加载角色与素材…" rows={5} />
      </div>
    );
  }

  if (detail.error && !book) {
    return (
      <div className="workspace-page character-studio">
        <ErrorBlock message={detail.error} onRetry={detail.reload} />
      </div>
    );
  }

  return (
    <div className="workspace-page character-studio">
      <header className="studio-head">
        <div>
          <span className="eyebrow">角色工坊</span>
          <h1>{book?.title ?? '角色工坊'}</h1>
          <p>从故事里抽取角色与道具，确认生图 Prompt，再用 AIGC + 一键抠图产出可投屏的角色素材。</p>
        </div>
        <div className="studio-head__right">
          <BookPicker
            options={bookOptions.options}
            value={bookId}
            onChange={onPickBook}
            loading={bookOptions.loading}
            error={bookOptions.error}
            onRetry={bookOptions.reload}
          />
          <button type="button" className="btn btn--sm" onClick={onOpenWorkbench}>
            ← 回工作台
          </button>
        </div>
      </header>

      <section className="panel extract-panel">
        <header className="side-panel__head">
          <h2>
            <span aria-hidden="true">✨</span> 从故事抽取角色
          </h2>
          {extractInfo ? (
            <div className="extract-panel__badges">
              <Badge tone={extractInfo.degraded ? 'amber' : 'green'}>
                {extractInfo.degraded ? '已降级离线示例' : extractInfo.provider || 'LLM'}
              </Badge>
              <Badge tone="gray">{extractInfo.count} 项产出</Badge>
            </div>
          ) : null}
        </header>
        <div className="extract-grid">
          <div className="extract-grid__main">
            <label className="field field--full">
              <span>补充文本素材（可选）</span>
              <textarea
                className="textarea"
                rows={3}
                maxLength={8000}
                placeholder="粘贴故事原文、角色设定或教学备注；留空则从当前绘本页面内容抽取"
                value={extraText}
                onChange={(event) => setExtraText(event.target.value)}
              />
            </label>
            <div className="extract-grid__row">
              <label className="field">
                <span>最多角色数（1–8）</span>
                <input
                  className="input"
                  type="number"
                  min={1}
                  max={8}
                  value={maxCharacters}
                  onChange={(event) =>
                    setMaxCharacters(Math.max(1, Math.min(8, Number(event.target.value) || 4)))
                  }
                />
              </label>
              <label className={cn('field', 'upload-field')}>
                <span>画面素材（多模态抽取，可选）</span>
                <input
                  className="input input--file"
                  type="file"
                  accept="image/png,image/jpeg,image/webp,image/gif"
                  onChange={(event) => {
                    const file = event.target.files?.[0];
                    if (file) void upload(file);
                    event.target.value = '';
                  }}
                  disabled={uploading}
                />
                {uploading ? <Spinner label="上传中…" /> : null}
              </label>
            </div>
            {uploaded.length > 0 ? (
              <div className="uploaded-strip">
                {uploaded.map((item) => (
                  <figure key={item.id} className="uploaded-strip__item" title={item.mime}>
                    <img src={assetSrc(item.url)} alt="已上传素材" />
                    <figcaption>{item.width}×{item.height}</figcaption>
                    <button
                      type="button"
                      onClick={() => setUploaded((prev) => prev.filter((entry) => entry.id !== item.id))}
                      aria-label="移除素材"
                    >
                      ×
                    </button>
                  </figure>
                ))}
              </div>
            ) : null}
          </div>
          <div className="extract-grid__side">
            <button
              type="button"
              className="btn btn--primary btn--block"
              onClick={extract}
              disabled={extracting || uploading}
            >
              {extracting ? <Spinner label="抽取中…" /> : '🐰 抽取角色'}
            </button>
            <p className="side-panel__hint">
              {uploaded.length > 0
                ? `已附 ${uploaded.length} 张画面素材，走多模态抽取；VLM 不可用时自动降级为纯文本抽取。`
                : '不上传图片则只从文本抽取；上传角色图可让外貌设定更准。'}
            </p>
            {extractInfo?.notes ? <p className="extract-panel__notes">说明：{extractInfo.notes}</p> : null}
          </div>
        </div>
      </section>

      <section className="panel">
        <header className="side-panel__head">
          <h2>
            <span aria-hidden="true">🎭</span> 角色卡
          </h2>
          <Badge tone="gray">{characters.length} 个角色</Badge>
        </header>

        {characters.length === 0 ? (
          <EmptyState
            icon="🐰"
            title="还没有角色"
            description="从上面的抽取面板开始，或先在工作台生成故事页（角色会随故事抽取）。"
          />
        ) : (
          <div className="character-grid">
            {characters.map((character) => {
              const showcase = latestShowcase[character.id];
              const generatingKey = `gen:${character.id}`;
              const cutoutKey = `cut:${character.id}`;
              return (
                <article key={character.id} className="character-card">
                  <div className="character-card__head">
                    {character.avatar_url ? (
                      <img
                        className={cn('character-avatar', character.prompt_status === 'confirmed' && 'is-confirmed')}
                        src={assetSrc(character.avatar_url)}
                        alt={character.name}
                      />
                    ) : (
                      <div
                        className="character-avatar character-avatar--placeholder"
                        style={{ background: character.color_palette[0] || 'var(--cream-2)' }}
                        aria-hidden="true"
                      >
                        {initials(character.name)}
                      </div>
                    )}
                    <div className="character-card__titles">
                      <h3>{character.name}</h3>
                      <div className="character-card__tags">
                        <Badge tone="amber">{character.role || '角色'}</Badge>
                        {character.species ? <Badge tone="gray">{character.species}</Badge> : null}
                        {character.gender ? <Badge tone="gray">{character.gender}</Badge> : null}
                        {character.age ? <Badge tone="gray">{character.age}</Badge> : null}
                        <PromptStatusBadge status={character.prompt_status} />
                      </div>
                    </div>
                  </div>

                  {character.catchphrase ? (
                    <blockquote className="character-card__quote">“{character.catchphrase}”</blockquote>
                  ) : null}
                  {character.personality ? (
                    <p className="character-card__line">
                      <span>性格</span>
                      {clip(character.personality, 56)}
                    </p>
                  ) : null}
                  {character.appearance ? (
                    <p className="character-card__line">
                      <span>外貌</span>
                      {clip(character.appearance, 56)}
                    </p>
                  ) : null}
                  {character.color_palette.length > 0 ? (
                    <div className="palette-row" title="角色主色板">
                      {character.color_palette.map((color) => (
                        <span key={color} className="palette-row__swatch" style={{ background: color }} title={color} />
                      ))}
                    </div>
                  ) : null}
                  {character.relations.length > 0 ? (
                    <div className="chip-row">
                      <span className="chip-row__label">关系</span>
                      {character.relations.map((relation) => (
                        <span key={`${relation.name}-${relation.relation}`} className="chip">
                          {relation.name} · {relation.relation}
                        </span>
                      ))}
                    </div>
                  ) : null}

                  <div className="character-card__prompt" title={character.prompt}>
                    <span>生图 Prompt</span>
                    <p>{clip(character.prompt, 90) || '（尚未生成，可编辑或确认 Prompt）'}</p>
                  </div>

                  <div className="character-card__actions">
                    <button type="button" className="btn btn--sm" onClick={() => openEdit(character)}>
                      ✎ 编辑卡
                    </button>
                    <button type="button" className="btn btn--sm" onClick={() => openConfirm(character)}>
                      ✓ 确认 Prompt
                    </button>
                    <button
                      type="button"
                      className="btn btn--sm btn--primary"
                      onClick={() => generateImage(character)}
                      disabled={slow !== null}
                    >
                      {slow?.key === generatingKey ? (
                        <Spinner label={`生图中 ${elapsed}s`} />
                      ) : (
                        '🎨 AIGC 生图'
                      )}
                    </button>
                    <button
                      type="button"
                      className="btn btn--sm"
                      onClick={() => cutout(character)}
                      disabled={slow !== null || !showcase}
                      title={showcase ? '生成透明底 PNG（棋盘格预览）' : '先生成角色展示图'}
                    >
                      {slow?.key === cutoutKey ? <Spinner label={`抠图中 ${elapsed}s`} /> : '✂ 一键抠图'}
                    </button>
                  </div>
                </article>
              );
            })}
          </div>
        )}
      </section>

      <div className="studio-columns">
        <section className="panel">
          <header className="side-panel__head">
            <h2>
              <span aria-hidden="true">🖼️</span> 素材库
            </h2>
            <Badge tone="gray">{assets.length} 个素材</Badge>
          </header>
          {assets.length === 0 ? (
            <EmptyState
              icon="🖼️"
              title="暂无素材"
              description="AIGC 生图与一键抠图的结果会自动进入素材库。"
            />
          ) : (
            <div className="asset-grid">
              {assets.map((asset) => (
                <button
                  key={asset.id}
                  type="button"
                  className="asset-card"
                  onClick={() => setAssetPreview(asset)}
                  title={asset.prompt || asset.url}
                >
                  <span className={cn('asset-card__thumb', (asset.transparent || asset.kind === 'cutout') && 'is-checker')}>
                    <img src={assetSrc(asset.url)} alt={ASSET_KIND_LABELS[asset.kind]} loading="lazy" />
                  </span>
                  <span className="asset-card__meta">
                    <Badge tone={asset.kind === 'cutout' ? 'green' : 'amber'}>
                      {ASSET_KIND_LABELS[asset.kind] ?? asset.kind}
                    </Badge>
                    <small>
                      {asset.width}×{asset.height}
                      {asset.transparent ? ' · 透明底' : ''}
                    </small>
                    <small>{asset.provider || '—'}</small>
                  </span>
                </button>
              ))}
            </div>
          )}
        </section>

        <section className="panel">
          <header className="side-panel__head">
            <h2>
              <span aria-hidden="true">🎒</span> 道具列表
            </h2>
            <Badge tone="gray">{props.length} 个道具</Badge>
          </header>
          {props.length === 0 ? (
            <EmptyState icon="🎒" title="暂无道具" description="抽取角色时会一并识别故事里的关键道具。" />
          ) : (
            <ul className="prop-list">
              {props.map((prop) => (
                <li key={prop.id} className="prop-item">
                  <div className="prop-item__head">
                    <strong>{prop.name}</strong>
                    <PromptStatusBadge status={prop.prompt_status} />
                  </div>
                  {prop.description ? <p>{prop.description}</p> : null}
                  {prop.prompt ? <small title={prop.prompt}>Prompt：{clip(prop.prompt, 80)}</small> : null}
                  <span className="prop-item__time">{fmtDate(prop.created_at)}</span>
                </li>
              ))}
            </ul>
          )}
        </section>
      </div>

      {editing ? (
        <Modal
          title={`编辑角色卡 · ${editing.name}`}
          subtitle="角色设定会同时影响生图 Prompt 与角色对话的人设"
          size="lg"
          onClose={() => setEditing(null)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setEditing(null)} disabled={saving}>
                取消
              </button>
              <button type="button" className="btn btn--primary" onClick={saveEdit} disabled={saving}>
                {saving ? <Spinner label="保存中…" /> : '保存角色卡'}
              </button>
            </>
          }
        >
          <div className="form-grid">
            <label className="field">
              <span>名字 *</span>
              <input
                className="input"
                value={form.name}
                maxLength={40}
                onChange={(event) => setForm({ ...form, name: event.target.value })}
              />
            </label>
            <label className="field">
              <span>定位</span>
              <select
                className="select"
                value={form.role}
                onChange={(event) => setForm({ ...form, role: event.target.value })}
              >
                {CHARACTER_ROLE_OPTIONS.map((role) => (
                  <option key={role} value={role}>
                    {role}
                  </option>
                ))}
              </select>
            </label>
            <label className="field">
              <span>物种 / 身份</span>
              <input
                className="input"
                value={form.species}
                onChange={(event) => setForm({ ...form, species: event.target.value })}
              />
            </label>
            <label className="field">
              <span>性别</span>
              <input
                className="input"
                value={form.gender}
                onChange={(event) => setForm({ ...form, gender: event.target.value })}
              />
            </label>
            <label className="field">
              <span>年龄设定</span>
              <input
                className="input"
                value={form.age}
                onChange={(event) => setForm({ ...form, age: event.target.value })}
              />
            </label>
            <label className="field">
              <span>主色板（hex，逗号分隔）</span>
              <input
                className="input"
                value={form.color_palette}
                placeholder="#F5E6D3, #E8A87C"
                onChange={(event) => setForm({ ...form, color_palette: event.target.value })}
              />
            </label>
            <label className="field field--full">
              <span>外貌 / 服装</span>
              <textarea
                className="textarea"
                rows={2}
                maxLength={1200}
                value={form.appearance}
                onChange={(event) => setForm({ ...form, appearance: event.target.value })}
              />
            </label>
            <label className="field field--full">
              <span>性格画像</span>
              <textarea
                className="textarea"
                rows={2}
                maxLength={1200}
                value={form.personality}
                onChange={(event) => setForm({ ...form, personality: event.target.value })}
              />
            </label>
            <label className="field">
              <span>口头禅</span>
              <input
                className="input"
                maxLength={200}
                value={form.catchphrase}
                onChange={(event) => setForm({ ...form, catchphrase: event.target.value })}
              />
            </label>
            <label className="field">
              <span>角色目标</span>
              <input
                className="input"
                maxLength={600}
                value={form.motivation}
                onChange={(event) => setForm({ ...form, motivation: event.target.value })}
              />
            </label>
            <label className="field field--full">
              <span>生图 Prompt</span>
              <textarea
                className="textarea"
                rows={3}
                maxLength={2000}
                value={form.prompt}
                onChange={(event) => setForm({ ...form, prompt: event.target.value })}
              />
            </label>
            <label className="field field--full">
              <span>Negative Prompt</span>
              <textarea
                className="textarea"
                rows={2}
                maxLength={600}
                value={form.negative_prompt}
                onChange={(event) => setForm({ ...form, negative_prompt: event.target.value })}
              />
            </label>
          </div>
        </Modal>
      ) : null}

      {confirming ? (
        <Modal
          title={`确认生图 Prompt · ${confirming.name}`}
          subtitle="确认后角色卡标记为 confirmed，生图与对话都以该 Prompt 为准"
          size="md"
          onClose={() => setConfirming(null)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setConfirming(null)} disabled={confirmSaving}>
                取消
              </button>
              <button type="button" className="btn btn--primary" onClick={confirmPrompt} disabled={confirmSaving}>
                {confirmSaving ? <Spinner label="确认中…" /> : '确认 Prompt'}
              </button>
            </>
          }
        >
          <div className="form-grid">
            <label className="field field--full">
              <span>生图 Prompt</span>
              <textarea
                className="textarea"
                rows={4}
                maxLength={2000}
                value={promptDraft.prompt}
                onChange={(event) => setPromptDraft({ ...promptDraft, prompt: event.target.value })}
              />
            </label>
            <label className="field field--full">
              <span>Negative Prompt</span>
              <textarea
                className="textarea"
                rows={2}
                maxLength={600}
                value={promptDraft.negative_prompt}
                onChange={(event) => setPromptDraft({ ...promptDraft, negative_prompt: event.target.value })}
              />
            </label>
          </div>
        </Modal>
      ) : null}

      {cutoutPreview ? (
        <Modal
          title="一键抠图结果"
          subtitle={`透明底 PNG · ${cutoutPreview.width}×${cutoutPreview.height} · provider=${cutoutPreview.provider || 'local'}`}
          size="md"
          onClose={() => setCutoutPreview(null)}
          footer={
            <button type="button" className="btn" onClick={() => setCutoutPreview(null)}>
              关闭
            </button>
          }
        >
          <div className="cutout-preview is-checker">
            <img src={assetSrc(cutoutPreview.url)} alt="透明底抠图预览" />
          </div>
          <p className="muted cutout-preview__hint">棋盘格代表透明区域，可直接用于投屏与互动页。</p>
        </Modal>
      ) : null}

      {assetPreview ? (
        <Modal
          title={`素材 · ${ASSET_KIND_LABELS[assetPreview.kind] ?? assetPreview.kind}`}
          subtitle={`${assetPreview.width}×${assetPreview.height} · provider=${assetPreview.provider || '—'} · ${fmtDate(assetPreview.created_at)}`}
          size="lg"
          onClose={() => setAssetPreview(null)}
          footer={
            <button type="button" className="btn" onClick={() => setAssetPreview(null)}>
              关闭
            </button>
          }
        >
          <div className={cn('asset-preview', (assetPreview.transparent || assetPreview.kind === 'cutout') && 'is-checker')}>
            <img src={assetSrc(assetPreview.url)} alt="素材预览" />
          </div>
          {assetPreview.prompt ? <p className="asset-preview__prompt">{assetPreview.prompt}</p> : null}
          <p className="muted asset-preview__path">{assetPreview.url}</p>
        </Modal>
      ) : null}
    </div>
  );
}
