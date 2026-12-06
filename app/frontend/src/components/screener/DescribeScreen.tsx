/**
 * Describe a screen (P1-7): an extra line under the screener's own search
 * and filter bar. The user writes what they are after in their own words;
 * the screener's filters are set from it and shown as editable chips next
 * to Sector / Market cap / Sort. Plus "My screens" (keep, re-run, delete).
 *
 * The page owns the filters; this file only renders them and reports edits.
 * Monochrome (Uber Base): no green/red here, those are reserved for prices.
 */
import { useEffect, useRef, useState } from 'react';
import { Filter, X, Bookmark, ChevronDn } from '@/components/v2/shared';
import { useI18n } from '@/i18n';
import {
  EXAMPLE_PROMPTS,
  FIELD_META,
  describeFilter,
  editSuffix,
  fromEditScale,
  toEditScale,
  type FilterOp,
  type SavedScreen,
  type ScreenFilter,
} from '@/lib/screenerAi';

// ── The describe line ──────────────────────────────────────────────────────

export function DescribeScreenInput({
  query, onQueryChange, onSubmit, busy, showExamples,
}: {
  query: string;
  onQueryChange: (q: string) => void;
  onSubmit: (q: string) => void;
  busy: boolean;
  showExamples: boolean;
}) {
  const { t } = useI18n();
  const submit = () => { const q = query.trim(); if (q && !busy) onSubmit(q); };
  return (
    <div>
      {/* Same shell as the search bar above it, so it reads as part of the filter bar. */}
      <form
        onSubmit={e => { e.preventDefault(); submit(); }}
        className="flex items-center gap-1.5 rounded-xl bg-muted/60 border border-border focus-within:bg-card focus-within:border-brand/40 px-2 py-1.5 transition-colors"
      >
        <Filter width={14} height={14} className="ml-1 shrink-0 text-muted-foreground/70" aria-hidden />
        <input
          value={query}
          onChange={e => onQueryChange(e.target.value)}
          maxLength={300}
          aria-label={t('Describe a screen')}
          placeholder={t('Describe a screen in your own words — we set the filters')}
          className="flex-1 min-w-0 h-11 md:h-10 px-1.5 text-[13px] md:text-[14px] bg-transparent focus:outline-none placeholder:text-muted-foreground/70 text-foreground"
        />
        <button
          type="submit"
          disabled={busy || !query.trim()}
          className="h-8 md:h-9 px-3 rounded-lg border border-border bg-card text-foreground text-xs md:text-[12.5px] font-medium hover:bg-muted disabled:opacity-40 transition-colors shrink-0"
        >
          {busy ? t('Setting filters…') : t('Set filters')}
        </button>
      </form>
      {showExamples && (
        // One line, never wrapping (owner, 2026-12-06: seven wrapped examples pushed the results off a phone
        // screen). The row scrolls sideways; each example is cut with an ellipsis and its full text is the tooltip.
        <div className="mt-1.5 px-1 flex items-center gap-1 overflow-x-auto scrollbar-hide whitespace-nowrap text-xs text-muted-foreground">
          <span className="shrink-0">{t('For example:')}</span>
          {EXAMPLE_PROMPTS.map((p, i) => (
            <span key={p} className="flex items-center gap-1 shrink-0">
              {i > 0 && <span className="text-muted-foreground/50">·</span>}
              <button
                type="button"
                disabled={busy}
                title={t(p)}
                onClick={() => { onQueryChange(p); onSubmit(p); }}
                className="max-w-[11rem] md:max-w-[15rem] truncate underline decoration-dotted underline-offset-2 hover:text-foreground disabled:opacity-50"
              >
                {t(p)}
              </button>
            </span>
          ))}
        </div>
      )}
    </div>
  );
}

// ── One editable chip ──────────────────────────────────────────────────────

const NUM_OPS: { id: FilterOp; label: string }[] = [
  { id: 'gte', label: '≥' }, { id: 'lte', label: '≤' }, { id: 'gt', label: '>' },
  { id: 'lt', label: '<' }, { id: 'between', label: 'between' },
];

function ChipEditor({ filter, onSave, onClose }: {
  filter: ScreenFilter; onSave: (f: ScreenFilter) => void; onClose: () => void;
}) {
  const { t } = useI18n();
  const meta = FIELD_META[filter.field];
  const isNum = meta?.kind === 'number';
  const pair = Array.isArray(filter.value) ? (filter.value as number[]) : null;
  const [op, setOp] = useState<FilterOp>(filter.op);
  const [a, setA] = useState(() => isNum
    ? String(toEditScale(filter.field, pair ? pair[0] : (filter.value as number)))
    : Array.isArray(filter.value) ? (filter.value as string[]).join(', ') : String(filter.value));
  const [b, setB] = useState(() => (isNum && pair ? String(toEditScale(filter.field, pair[1])) : ''));
  const suffix = editSuffix(filter.field);

  const save = () => {
    if (!isNum) {
      // An "any of" list edits as comma-separated text (industry: Biotechnology, Drug Manufacturers).
      const parts = a.split(',').map(s => s.trim()).filter(Boolean);
      if (parts.length > 1) onSave({ ...filter, op: 'in', value: parts });
      else if (parts.length === 1) onSave({ ...filter, op: filter.op === 'in' ? 'contains' : filter.op, value: parts[0] });
      return;
    }
    const x = Number(a);
    if (!Number.isFinite(x)) return;
    if (op === 'between') {
      const y = Number(b);
      if (!Number.isFinite(y)) return;
      const lo = fromEditScale(filter.field, Math.min(x, y));
      const hi = fromEditScale(filter.field, Math.max(x, y));
      onSave({ ...filter, op, value: [lo, hi] });
    } else {
      onSave({ ...filter, op, value: fromEditScale(filter.field, x) });
    }
  };

  const inputCls = 'w-20 h-8 px-2 text-[12.5px] rounded-md bg-muted/60 border border-border/60 focus:bg-card focus:border-foreground/40 focus:outline-none text-foreground tabular-nums';
  return (
    <div className="absolute left-0 top-full mt-1.5 z-50 w-64 max-w-[calc(100vw-1.5rem)] rounded-lg border border-border bg-card shadow-lg p-2.5">
      <div className="text-xs font-medium text-foreground mb-2">{t(meta?.label ?? filter.field)}</div>
      <form onSubmit={e => { e.preventDefault(); save(); }} className="flex flex-wrap items-center gap-1.5">
        {isNum && (
          <select
            value={op}
            onChange={e => setOp(e.target.value as FilterOp)}
            aria-label={t('Condition')}
            className="h-8 px-1.5 text-[12.5px] rounded-md bg-muted/60 border border-border/60 text-foreground"
          >
            {NUM_OPS.map(o => <option key={o.id} value={o.id}>{o.label}</option>)}
          </select>
        )}
        <input autoFocus value={a} onChange={e => setA(e.target.value)} inputMode={isNum ? 'decimal' : 'text'}
               aria-label={t('Value')} className={isNum ? inputCls : inputCls.replace('w-20', 'w-40')}/>
        {isNum && op === 'between' && (
          <>
            <span className="text-xs text-muted-foreground">{t('to')}</span>
            <input value={b} onChange={e => setB(e.target.value)} inputMode="decimal"
                   aria-label={t('Upper value')} className={inputCls}/>
          </>
        )}
        {suffix && <span className="text-xs text-muted-foreground">{suffix}</span>}
        <div className="w-full flex justify-end gap-1.5 mt-1">
          <button type="button" onClick={onClose}
                  className="h-7 px-2.5 rounded-md text-xs text-muted-foreground hover:bg-muted">{t('Cancel')}</button>
          <button type="submit"
                  className="h-7 px-2.5 rounded-md text-xs bg-primary text-primary-foreground">{t('Apply')}</button>
        </div>
      </form>
    </div>
  );
}

function FilterChip({ filter, onChange, onRemove }: {
  filter: ScreenFilter; onChange: (f: ScreenFilter) => void; onRemove: () => void;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const editable = FIELD_META[filter.field]?.kind === 'number' || filter.field === 'industry';

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  return (
    <div ref={rootRef} className="relative shrink-0">
      <div className="h-8 flex items-center rounded-lg border border-primary bg-primary text-primary-foreground text-xs md:text-[12px]">
        <button
          type="button"
          disabled={!editable}
          onClick={() => setOpen(v => !v)}
          aria-haspopup="dialog"
          aria-expanded={open}
          title={editable ? t('Edit filter') : undefined}
          className="h-full pl-2.5 pr-1.5 tabular-nums disabled:cursor-default"
        >
          {describeFilter(filter)}
        </button>
        <button
          type="button"
          onClick={onRemove}
          aria-label={t('Remove filter {name}', { name: describeFilter(filter) })}
          className="h-full pr-2 pl-0.5 opacity-70 hover:opacity-100"
        >
          <X width={12} height={12}/>
        </button>
      </div>
      {open && (
        <ChipEditor
          filter={filter}
          onClose={() => setOpen(false)}
          onSave={f => { onChange(f); setOpen(false); }}
        />
      )}
    </div>
  );
}

// ── The chip row + parse feedback ──────────────────────────────────────────

export function ScreenFilterChips({
  conditions, onChange, onClear, explanation, unparsed, noDataCount, metricsLoading,
}: {
  conditions: ScreenFilter[];
  onChange: (next: ScreenFilter[]) => void;
  onClear: () => void;
  explanation: string | null;
  unparsed: string[];
  noDataCount: number;
  metricsLoading: boolean;
}) {
  const { t } = useI18n();
  if (!conditions.length && !explanation && !unparsed.length) return null;
  return (
    <div className="mt-2">
      {conditions.length > 0 && (
        <div className="flex flex-wrap items-center gap-1.5">
          {conditions.map((c, i) => (
            <FilterChip
              key={`${c.field}:${c.op}:${i}`}
              filter={c}
              onChange={f => onChange(conditions.map((x, j) => (j === i ? f : x)))}
              onRemove={() => onChange(conditions.filter((_, j) => j !== i))}
            />
          ))}
          <button type="button" onClick={onClear}
                  className="h-8 px-2 text-xs text-muted-foreground hover:text-foreground underline-offset-2 hover:underline">
            {t('Clear')}
          </button>
        </div>
      )}
      <div className="mt-1.5 px-0.5 space-y-0.5 text-xs text-muted-foreground">
        {explanation && <div>{explanation}</div>}
        {unparsed.length > 0 && (
          <div>
            <span className="font-medium text-foreground">{t('Not applied:')}</span> {unparsed.join('; ')}
          </div>
        )}
        {metricsLoading && <div>{t('Loading the figures these filters need…')}</div>}
        {!metricsLoading && noDataCount > 0 && (
          <div>{t('{n} stocks have no data for these filters and are left out', { n: noDataCount })}</div>
        )}
      </div>
    </div>
  );
}

// ── My screens ─────────────────────────────────────────────────────────────

export function MyScreensControl({
  signedIn, saved, canSave, defaultName, onSave, onRun, onDelete,
}: {
  signedIn: boolean;
  saved: SavedScreen[];
  canSave: boolean;
  defaultName: string;
  onSave: (name: string) => Promise<void>;
  onRun: (s: SavedScreen) => void;
  onDelete: (s: SavedScreen) => void;
}) {
  const { t } = useI18n();
  const [naming, setNaming] = useState(false);
  const [name, setName] = useState('');
  const [saving, setSaving] = useState(false);
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const onDown = (e: MouseEvent) => {
      if (rootRef.current && !rootRef.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);

  const btn = 'h-8 px-2.5 rounded-lg border border-border bg-card text-xs md:text-[12px] text-muted-foreground hover:text-foreground hover:bg-muted transition-colors disabled:opacity-40';

  if (naming) {
    return (
      <form
        className="flex items-center gap-1.5"
        onSubmit={async e => {
          e.preventDefault();
          if (!name.trim() || saving) return;
          setSaving(true);
          try { await onSave(name.trim()); setNaming(false); } finally { setSaving(false); }
        }}
      >
        <input autoFocus value={name} onChange={e => setName(e.target.value)} maxLength={80}
               aria-label={t('Screen name')} placeholder={t('Screen name')}
               className="h-8 w-44 md:w-56 px-2 text-[12.5px] rounded-md bg-card border border-border focus:border-foreground/40 focus:outline-none text-foreground"/>
        <button type="submit" disabled={!name.trim() || saving}
                className="h-8 px-2.5 rounded-lg bg-primary text-primary-foreground text-xs disabled:opacity-40">
          {saving ? t('Saving…') : t('Save')}
        </button>
        <button type="button" onClick={() => setNaming(false)} className={btn}>{t('Cancel')}</button>
      </form>
    );
  }

  return (
    <div className="flex items-center gap-1.5">
      <button
        type="button"
        disabled={!signedIn || !canSave}
        title={signedIn ? undefined : t('Sign in to keep screens')}
        onClick={() => { setName(defaultName.slice(0, 80)); setNaming(true); }}
        className={btn}
      >
        <span className="inline-flex items-center gap-1"><Bookmark width={12} height={12}/>{t('Keep this screen')}</span>
      </button>
      {signedIn && (
        <div ref={rootRef} className="relative">
          <button type="button" onClick={() => setOpen(v => !v)} aria-haspopup="listbox" aria-expanded={open}
                  className={btn}>
            <span className="inline-flex items-center gap-1">
              {t('My screens')}{saved.length > 0 && <span className="tabular-nums">({saved.length})</span>}
              <ChevronDn width={12} height={12} className={`opacity-60 transition-transform ${open ? 'rotate-180' : ''}`}/>
            </span>
          </button>
          {open && (
            <div className="absolute right-0 top-full mt-1.5 z-50 w-72 max-w-[calc(100vw-1.5rem)] rounded-lg border border-border bg-card shadow-lg overflow-hidden">
              {saved.length === 0 ? (
                <div className="px-3 py-2.5 text-[12px] text-muted-foreground/80">
                  {t('Nothing kept yet. Set some filters, then Keep this screen.')}
                </div>
              ) : (
                <ul className="max-h-72 overflow-y-auto py-1">
                  {saved.map(s => (
                    <li key={s.id} className="flex items-center gap-1 px-1">
                      <button
                        type="button"
                        onClick={() => { onRun(s); setOpen(false); }}
                        className="flex-1 min-w-0 text-left px-2 py-1.5 rounded-md hover:bg-muted"
                      >
                        <div className="text-[12.5px] text-foreground truncate">{s.name}</div>
                        <div className="text-xs text-muted-foreground truncate">
                          {s.query || s.filters.map(describeFilter).join(' · ') || t('No filters')}
                        </div>
                      </button>
                      <button
                        type="button"
                        onClick={() => onDelete(s)}
                        aria-label={t('Delete screen {name}', { name: s.name })}
                        className="p-1.5 rounded-md text-muted-foreground/70 hover:text-foreground hover:bg-muted"
                      >
                        <X width={13} height={13}/>
                      </button>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
