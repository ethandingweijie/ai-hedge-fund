/**
 * ResearchIdeasPage.tsx
 * ======================
 * The Research Ideas landing page (owner, 2026-12-05: anchor on one or two
 * ideas, fold the rest into a disclosure list below).
 *
 * Featured, in this order:
 *   1. Idea of the day — always. It is the only idea that changes every day
 *      (a daily scheduler writes it) and the only one with a one-sentence
 *      thesis, so it is the natural daily anchor.
 *   2. The most recently refreshed screen — chosen from the catalogue's
 *      `last_run_at`, so whichever screen has new results is the one on top
 *      (in production the scheduled ones, Fund Flow and the 100-Question
 *      screener, usually win; a manual refresh of any other screen promotes it).
 *      Only a screen refreshed within the last 30 days qualifies (owner,
 *      2026-12-05); otherwise the idea of the day is featured alone.
 *
 * Everything else sits in a collapsed "More ideas" list, newest first.
 *
 * Generating an idea is operator-only on the server (operator_gate → admins),
 * so the control shows only for `user.role === 'admin'`. Deleting asks first.
 *
 * Monochrome per lib/semanticColors.ts: no green/red here (errors are
 * full-contrast text with an alert glyph).
 */

import { useCallback, useEffect, useId, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  listResearchIdeas, deleteContrarianIdea, generateContrarianIdea,
  type SW46IdeaMeta,
} from '@/lib/api';
import { AlertCircle, ArrowRight, ChevronDown, ChevronRight, Loader2, Plus, RefreshCw, X } from 'lucide-react';
import { toast } from 'sonner';
import { PageContainer } from '@/components/layout/PageContainer';
import { TabHero } from '@/components/layout/TabHero';
import { useLayoutMode } from '@/contexts/layout-mode-context';
import { useAuth } from '@/contexts/auth-context';
import { badgeTone } from '@/lib/semanticColors';
import { parseBackendIso } from '@/lib/utils';
import { useI18n, type Lang } from '@/i18n';

type Idea = SW46IdeaMeta;
type T = (text: string, vars?: Record<string, string | number>) => string;

const IOTD = 'idea_of_the_day';
const MORE_OPEN_KEY = 'research-ideas-more-open';
const FEATURE_MAX_AGE_MS = 30 * 86_400_000;

const ROUTES: Record<string, string> = {
  sw46: '/research-ideas/sw46',
  hk50: '/research-ideas/hk50',
  complacency: '/research-ideas/complacency',
  momentum: '/research-ideas/momentum',
  fundflow: '/research-ideas/fundflow',
  hundred_q: '/research-ideas/hundred-q',
};

function ideaRoute(idea: Idea): string | null {
  if (idea.id === IOTD) {
    return idea.latest_idea_id ? `/research-ideas/idea-of-the-day/${idea.latest_idea_id}` : null;
  }
  return ROUTES[idea.id] ?? null;
}

/** One line on what each idea is. Unknown ids fall back to the backend blurb. */
const ONE_LINERS: Record<string, string> = {
  [IOTD]: 'One contrarian idea a day, researched with live web search.',
  sw46: 'About 50 software stocks, ranked on value and quality.',
  complacency: 'Stocks whose price has run ahead of the fundamentals.',
  hk50: 'China and Hong Kong stocks, ranked for growth and for dividends.',
  momentum: 'US sectors and stocks where momentum is turning, up or down.',
  fundflow: 'Where money is moving across regional equity markets.',
  hundred_q: 'Stocks scored on about 100 quality, moat and valuation questions.',
};

const SIDES: Record<string, string> = {
  sw46: 'Long ideas',
  hk50: 'Long ideas',
  complacency: 'Short ideas',
  momentum: 'Long and short ideas',
  fundflow: 'Inflows and outflows',
  hundred_q: 'Long ideas',
};

function ideaName(idea: Idea, t: T): string {
  return idea.id === IOTD ? t('Idea of the day') : t(idea.name);
}

function oneLiner(idea: Idea, t: T): string {
  const line = ONE_LINERS[idea.id];
  return line ? t(line) : idea.blurb;
}

function runTime(iso: string | null | undefined): number {
  if (!iso) return Number.NEGATIVE_INFINITY;
  const ms = parseBackendIso(iso).getTime();
  return Number.isNaN(ms) ? Number.NEGATIVE_INFINITY : ms;
}

/** "Today", "3d ago", else "Aug 9" (with the year when it is not this year). */
function updatedLabel(iso: string | null | undefined, t: T, lang: Lang): string {
  if (!iso) return t('Not run yet');
  const d = parseBackendIso(iso);
  if (Number.isNaN(d.getTime())) return t('Not run yet');
  const now = new Date();
  const startOf = (x: Date) => new Date(x.getFullYear(), x.getMonth(), x.getDate()).getTime();
  const days = Math.round((startOf(now) - startOf(d)) / 86_400_000);
  if (days <= 0) return t('Today');
  if (days === 1) return t('Yesterday');
  if (days < 7) return t('{n}d ago', { n: days });
  return d.toLocaleDateString(lang === 'zh' ? 'zh-CN' : 'en-US', {
    month: 'short', day: 'numeric',
    ...(d.getFullYear() !== now.getFullYear() ? { year: 'numeric' } : {}),
  });
}

/** Featured = idea of the day + the freshest screen if it ran within 30 days; the rest, newest first. */
function splitIdeas(ideas: Idea[], now = Date.now()): { featured: Idea[]; rest: Idea[] } {
  const iotd = ideas.find((i) => i.id === IOTD);
  const screens = ideas.filter((i) => i.id !== IOTD);
  const byRecency = [...screens].sort((a, b) => runTime(b.last_run_at) - runTime(a.last_run_at));
  const newest = byRecency[0];
  const freshest = newest && now - runTime(newest.last_run_at) <= FEATURE_MAX_AGE_MS ? newest : undefined;
  const featured = [iotd, freshest].filter((i): i is Idea => !!i);
  const rest = byRecency.filter((i) => i !== freshest);
  return { featured, rest };
}

interface Headline {
  stat?: string;
  sub?: string;
  groups?: Array<{ label: string; items: string[] }>;
}

/** The screen's result in one stat, one supporting line and a few names. */
function screenHeadline(idea: Idea, t: T): Headline {
  const n = idea.ticker_count;
  switch (idea.id) {
    case 'hundred_q':
      return {
        stat: t('{a} of {n} pass', { a: idea.active_pass_count ?? 0, n }),
        sub: t('{d} on deck, {c} cooling off', { d: idea.on_deck_count ?? 0, c: idea.cooloff_count ?? 0 }),
      };
    case 'complacency':
      return idea.last_gate_passers != null
        ? { stat: t('{a} of {n} flagged', { a: idea.last_gate_passers, n }), sub: t('Candidates to short.') }
        : { sub: t('{n} stocks screened.', { n }) };
    case 'fundflow':
      return {
        stat: t('{a} in, {b} out', { a: idea.long_count ?? 0, b: idea.short_count ?? 0 }),
        sub: idea.flow_headline ?? undefined,
        groups: [
          { label: t('Money in'), items: (idea.top_inflow_regions ?? []).slice(0, 3).map((r) => r.label ?? r.region) },
          { label: t('Money out'), items: (idea.top_outflow_regions ?? []).slice(0, 3).map((r) => r.label ?? r.region) },
        ].filter((g) => g.items.length > 0),
      };
    case 'momentum':
      return {
        stat: t('{a} long, {b} short', { a: idea.long_count ?? 0, b: idea.short_count ?? 0 }),
        sub: t('{n} stocks screened.', { n }),
        groups: [
          { label: t('Leading longs'), items: (idea.lead_long_tickers ?? []).slice(0, 3).map((x) => x.ticker) },
          { label: t('Leading shorts'), items: (idea.lead_short_tickers ?? []).slice(0, 3).map((x) => x.ticker) },
        ].filter((g) => g.items.length > 0),
      };
    case 'hk50': {
      const g = idea.top5_growth?.[0];
      const d = idea.top5_dividend?.[0];
      return {
        stat: g ? t('Top for growth: {name}', { name: g.name }) : undefined,
        sub: d ? t('Top for dividends: {name}', { name: d.name }) : t('{n} stocks screened.', { n }),
        groups: [
          { label: t('Growth'), items: (idea.top5_growth ?? []).slice(0, 3).map((x) => x.name) },
          { label: t('Dividends'), items: (idea.top5_dividend ?? []).slice(0, 3).map((x) => x.name) },
        ].filter((x) => x.items.length > 0),
      };
    }
    case 'sw46':
      return { stat: t('{n} stocks ranked', { n }) };
    default:
      return { sub: idea.blurb };
  }
}

const CARD = 'rounded-xl border border-border/70 p-4 md:p-5 flex flex-col gap-3 cursor-pointer transition-colors [@media(hover:hover)]:hover:bg-muted/30';
const LABEL = 'text-xs font-semibold text-muted-foreground';
const CTA = 'inline-flex items-center gap-1.5 h-9 px-4 rounded-full text-sm font-semibold bg-primary text-primary-foreground hover:opacity-90 disabled:opacity-40 transition-opacity';

function IdeaOfTheDayCard({
  idea, onOpen, onGenerate, onDelete, generating, canGenerate,
}: {
  idea: Idea;
  onOpen: () => void;
  onGenerate: () => void;
  onDelete: () => Promise<void>;
  generating: boolean;
  /** Generation is operator-only on the server; hide the controls otherwise. */
  canGenerate: boolean;
}) {
  const { t, lang } = useI18n();
  const navigate = useNavigate();
  const { mode } = useLayoutMode();
  const [confirming, setConfirming] = useState(false);
  const [deleting, setDeleting] = useState(false);
  const cancelRef = useRef<HTMLButtonElement | null>(null);
  const deleteBtnRef = useRef<HTMLButtonElement | null>(null);
  const confirmId = useId();
  const iconBtn = `${mode === 'desktop' ? 'w-9 h-9' : 'w-11 h-11'} flex items-center justify-center rounded-full transition-colors`;
  const has = !!idea.latest_idea_ticker && !!idea.latest_idea_id;
  const meta = [idea.latest_idea_region, idea.latest_idea_sector].filter(Boolean) as string[];

  // Move focus into the confirm row when it opens; hand it back when it closes.
  const wasConfirming = useRef(false);
  useEffect(() => {
    if (confirming) cancelRef.current?.focus();
    else if (wasConfirming.current) deleteBtnRef.current?.focus();
    wasConfirming.current = confirming;
  }, [confirming]);

  const confirmDelete = async () => {
    setDeleting(true);
    try { await onDelete(); } finally { setDeleting(false); setConfirming(false); }
  };

  return (
    <article className={CARD} onClick={has && !confirming ? onOpen : undefined} aria-labelledby="iotd-title">
      <div className="flex items-start justify-between gap-3">
        <div className="min-w-0">
          <h2 id="iotd-title" className={LABEL}>{t('Idea of the day')}</h2>
          <p className="text-xs text-muted-foreground tabular-nums">
            {updatedLabel(idea.last_run_at, t, lang)}
          </p>
        </div>
        <div className="flex items-center gap-1 shrink-0" onClick={(e) => e.stopPropagation()}>
          {canGenerate && (
            <button
              type="button"
              onClick={onGenerate}
              disabled={generating}
              className={`${iconBtn} border border-border hover:bg-muted disabled:opacity-40`}
              title={t('Generate a new contrarian idea (~30-90s, costs ~$0.01)')}
              aria-label={t('Generate new idea')}
            >
              {generating ? <Loader2 size={15} className="animate-spin" /> : <Plus size={15} />}
            </button>
          )}
          {has && canGenerate && (   // admin-only, like the server route (owner, 2026-12-05)
            <button
              ref={deleteBtnRef}
              type="button"
              onClick={() => setConfirming(true)}
              disabled={confirming}
              aria-expanded={confirming}
              aria-controls={confirmId}
              className={`${iconBtn} text-muted-foreground hover:text-foreground hover:bg-muted disabled:opacity-40`}
              title={t('Delete this idea')}
              aria-label={t('Delete idea')}
            >
              <X size={15} />
            </button>
          )}
        </div>
      </div>

      {confirming && (
        <div
          id={confirmId}
          role="group"
          aria-label={t('Delete this idea?')}
          onClick={(e) => e.stopPropagation()}
          onKeyDown={(e) => { if (e.key === 'Escape' && !deleting) setConfirming(false); }}
          className="rounded-lg border border-border/70 bg-surface-2 px-3 py-2.5 flex items-center justify-between gap-3 flex-wrap"
        >
          <p className="text-sm font-semibold text-foreground">{t('Delete this idea?')}</p>
          <div className="flex gap-1.5">
            <button
              ref={cancelRef}
              type="button"
              onClick={() => setConfirming(false)}
              disabled={deleting}
              className="h-8 px-3 rounded-full text-xs font-semibold border border-border hover:bg-muted disabled:opacity-40"
            >
              {t('Cancel')}
            </button>
            <button
              type="button"
              onClick={confirmDelete}
              disabled={deleting}
              className="h-8 px-3 rounded-full text-xs font-semibold bg-primary text-primary-foreground inline-flex items-center gap-1.5 disabled:opacity-40"
            >
              {deleting && <Loader2 size={13} className="animate-spin" />}
              {t('Delete')}
            </button>
          </div>
        </div>
      )}

      {has ? (
        <>
          <div className="min-w-0">
            <div className="flex items-baseline gap-2 min-w-0">
              <span className="text-2xl font-bold tracking-tight text-foreground">{idea.latest_idea_ticker}</span>
              {idea.latest_idea_company && (
                <span className="text-sm text-muted-foreground truncate">{idea.latest_idea_company}</span>
              )}
            </div>
            {(meta.length > 0 || idea.latest_idea_conviction != null) && (
              <p className="text-xs text-muted-foreground tabular-nums mt-0.5">
                {meta.join(' · ')}
                {meta.length > 0 && idea.latest_idea_conviction != null && ' · '}
                {idea.latest_idea_conviction != null && t('Conviction {n}/10', { n: idea.latest_idea_conviction })}
              </p>
            )}
          </div>
          {idea.latest_idea_hypothesis && (
            <p className="text-[15px] md:text-base leading-relaxed text-foreground line-clamp-4 max-w-[70ch]">
              {idea.latest_idea_hypothesis}
            </p>
          )}
          <div className="mt-auto pt-1 flex items-center gap-4 flex-wrap">
            <button type="button" className={CTA} onClick={(e) => { e.stopPropagation(); onOpen(); }}>
              {t('Read the idea')} <ArrowRight size={15} />
            </button>
            {(idea.ticker_count ?? 0) > 0 && (
              <button
                type="button"
                onClick={(e) => { e.stopPropagation(); navigate('/research-ideas/shortlist'); }}
                className="tap-compact text-sm font-semibold text-foreground underline underline-offset-2"
              >
                {t('{n} shortlisted', { n: idea.ticker_count })}
              </button>
            )}
          </div>
        </>
      ) : canGenerate ? (
        <div className="space-y-3">
          <p className="text-sm text-muted-foreground">{t('No idea yet. Generate one to start.')}</p>
          <button type="button" className={CTA} onClick={onGenerate} disabled={generating}>
            {generating ? <Loader2 size={15} className="animate-spin" /> : <Plus size={15} />}
            {t('Generate an idea')}
          </button>
        </div>
      ) : (
        <p className="text-sm text-muted-foreground">{t('No idea yet. A new one arrives daily.')}</p>
      )}
    </article>
  );
}

function ScreenCard({ idea, onOpen }: { idea: Idea; onOpen: () => void }) {
  const { t, lang } = useI18n();
  const h = screenHeadline(idea, t);
  const side = SIDES[idea.id];
  const titleId = `screen-${idea.id}-title`;
  return (
    <article className={CARD} onClick={onOpen} aria-labelledby={titleId}>
      <div className="min-w-0">
        <p className={LABEL}>
          {t('Latest screen')}{side ? ` · ${t(side)}` : ''}
        </p>
        <p className="text-xs text-muted-foreground tabular-nums">
          {t('Updated {when}', { when: updatedLabel(idea.last_run_at, t, lang) })}
        </p>
      </div>
      <div className="min-w-0">
        <h2 id={titleId} className="text-lg font-semibold tracking-tight text-foreground">{ideaName(idea, t)}</h2>
        <p className="text-sm text-muted-foreground leading-relaxed">{oneLiner(idea, t)}</p>
      </div>
      {(h.stat || h.sub) && (
        <div className="min-w-0">
          {h.stat && <p className="text-2xl font-bold tracking-tight text-foreground tabular-nums">{h.stat}</p>}
          {h.sub && <p className="text-sm text-foreground/80 leading-relaxed line-clamp-3">{h.sub}</p>}
        </div>
      )}
      {h.groups && h.groups.length > 0 && (
        <dl className="grid grid-cols-1 gap-2">
          {h.groups.map((g) => (
            <div key={g.label} className="flex items-baseline gap-2 min-w-0">
              <dt className="text-xs text-muted-foreground shrink-0 w-24">{g.label}</dt>
              <dd className="flex flex-wrap gap-1.5 min-w-0">
                {g.items.map((it) => (
                  <span key={it} className={`text-xs px-2 py-0.5 rounded-md ${badgeTone('outline')}`}>{it}</span>
                ))}
              </dd>
            </div>
          ))}
        </dl>
      )}
      <div className="mt-auto pt-1">
        <button type="button" className={CTA} onClick={(e) => { e.stopPropagation(); onOpen(); }}>
          {t('Open screen')} <ArrowRight size={15} />
        </button>
      </div>
    </article>
  );
}

function MoreIdeas({ ideas, onOpen }: { ideas: Idea[]; onOpen: (idea: Idea) => void }) {
  const { t, lang } = useI18n();
  const listId = useId();
  const [open, setOpen] = useState<boolean>(() => {
    try { return sessionStorage.getItem(MORE_OPEN_KEY) === '1'; } catch { return false; }
  });
  const toggle = () => {
    setOpen((o) => {
      try { sessionStorage.setItem(MORE_OPEN_KEY, o ? '0' : '1'); } catch { /* storage blocked */ }
      return !o;
    });
  };
  if (ideas.length === 0) return null;
  return (
    <section className="mt-6">
      <button
        type="button"
        onClick={toggle}
        aria-expanded={open}
        aria-controls={listId}
        className="w-full flex items-center justify-between gap-3 py-3 text-left border-b border-border"
      >
        <span className="text-sm font-semibold text-foreground">
          {t('More ideas')} <span className="text-muted-foreground font-normal tabular-nums">({ideas.length})</span>
        </span>
        <ChevronDown
          size={18}
          className={`text-muted-foreground transition-transform duration-200 ${open ? 'rotate-180' : ''}`}
          aria-hidden
        />
      </button>
      <ul id={listId} hidden={!open} className="divide-y divide-border/60">
        {ideas.map((idea) => {
          const route = ideaRoute(idea);
          return (
            <li key={idea.id}>
              <button
                type="button"
                onClick={() => onOpen(idea)}
                disabled={!route}
                className="w-full flex items-center gap-3 py-3 text-left group disabled:opacity-50 [@media(hover:hover)]:hover:bg-muted/30 -mx-2 px-2 rounded-lg transition-colors"
              >
                <span className="flex-1 min-w-0">
                  <span className="flex items-baseline justify-between gap-3">
                    <span className="text-sm font-semibold text-foreground truncate">{ideaName(idea, t)}</span>
                    <span className="text-xs text-muted-foreground tabular-nums shrink-0">
                      {updatedLabel(idea.last_run_at, t, lang)}
                    </span>
                  </span>
                  <span className="block text-xs text-muted-foreground leading-relaxed line-clamp-2">
                    {SIDES[idea.id] ? `${t(SIDES[idea.id])} · ` : ''}{oneLiner(idea, t)}
                  </span>
                </span>
                <ChevronRight size={16} className="text-muted-foreground group-hover:text-foreground shrink-0" aria-hidden />
              </button>
            </li>
          );
        })}
      </ul>
    </section>
  );
}

function LoadingState() {
  const { t } = useI18n();
  const { mode } = useLayoutMode();
  return (
    <div role="status" aria-live="polite">
      <span className="sr-only">{t('Loading ideas…')}</span>
      <div className={`grid gap-3 ${mode === 'desktop' ? 'grid-cols-2' : 'grid-cols-1'}`} aria-hidden>
        {[0, 1].map((i) => (
          <div key={i} className="rounded-xl border border-border/70 p-4 md:p-5 space-y-3 animate-pulse">
            <div className="h-3 w-24 rounded bg-muted" />
            <div className="h-6 w-32 rounded bg-muted" />
            <div className="h-4 w-full rounded bg-muted" />
            <div className="h-4 w-4/5 rounded bg-muted" />
            <div className="h-9 w-32 rounded-full bg-muted" />
          </div>
        ))}
      </div>
      <div className="mt-6 h-11 border-b border-border animate-pulse" aria-hidden>
        <div className="h-4 w-28 rounded bg-muted mt-3" />
      </div>
    </div>
  );
}

export function ResearchIdeasPage() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { mode } = useLayoutMode();
  const isDesktop = mode === 'desktop';
  const { user } = useAuth();
  // Same rule as the server's operator_gate (billing.check_operator → role admin).
  const isOperator = user?.role === 'admin';
  const [ideas, setIdeas] = useState<Idea[] | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [generating, setGenerating] = useState(false);
  const loadingRef = useRef(false);

  const load = useCallback((silent = false) => {
    if (loadingRef.current) return;
    loadingRef.current = true;
    if (!silent) { setLoading(true); setError(null); }
    listResearchIdeas()
      .then((res) => { setIdeas(res.ideas); setError(null); })
      .catch((e) => { if (!silent) setError((e as Error).message || t('Something went wrong.')); })
      .finally(() => { loadingRef.current = false; if (!silent) setLoading(false); });
  }, [t]);

  useEffect(() => { load(); }, [load]);

  // Coming back from a detail page (after a refresh or rescore there) should
  // show the new results, so re-fetch quietly whenever the tab regains focus.
  useEffect(() => {
    const onVisible = () => { if (document.visibilityState === 'visible') load(true); };
    document.addEventListener('visibilitychange', onVisible);
    window.addEventListener('focus', onVisible);
    return () => {
      document.removeEventListener('visibilitychange', onVisible);
      window.removeEventListener('focus', onVisible);
    };
  }, [load]);

  const { featured, rest } = useMemo(() => splitIdeas(ideas ?? []), [ideas]);

  const open = (idea: Idea) => {
    const route = ideaRoute(idea);
    if (route) navigate(route);
  };

  const handleDelete = async (ideaId: string) => {
    try {
      await deleteContrarianIdea(ideaId);
      toast.success(t('Idea deleted.'));
      load(true);
    } catch (err) {
      toast.error((err as Error).message);
    }
  };

  const handleGenerate = async () => {
    if (generating || !isOperator) return;
    setGenerating(true);
    const toastId = toast.loading(t('Generating an idea… (30-90s)'), { duration: Infinity });
    try {
      const idea = await generateContrarianIdea({
        onProgress: (s) => {
          if (s.progress_msg) toast.loading(s.progress_msg, { id: toastId, duration: Infinity });
        },
      });
      toast.dismiss(toastId);
      toast.success(t('New idea: {ticker}', { ticker: idea.ticker }));
      load(true);
      navigate(`/research-ideas/idea-of-the-day/${idea.idea_id}`);
    } catch (err) {
      toast.dismiss(toastId);
      toast.error(t('Generation failed: {msg}', { msg: (err as Error).message }));
    } finally {
      setGenerating(false);
    }
  };

  return (
    <>
      <TabHero
        title={t('Research Ideas')}
        actions={
          <button
            type="button"
            onClick={() => load()}
            disabled={loading}
            className="w-11 h-11 flex items-center justify-center rounded-full text-current opacity-80 hover:opacity-100 hover:bg-muted-foreground/15 disabled:opacity-50 transition-all"
            title={t('Re-fetch latest cohorts (auto-fires on tab focus too)')}
            aria-label={t('Refresh')}
          >
            {loading ? <Loader2 size={15} className="animate-spin" /> : <RefreshCw size={15} />}
          </button>
        }
      />
      <PageContainer flush className="py-5 md:py-6">
        {loading && !ideas && <LoadingState />}

        {error && !loading && (
          <div role="alert" className="mb-4 rounded-xl border border-border/70 bg-surface-2 p-4 flex items-start gap-3">
            <AlertCircle size={18} className="mt-0.5 shrink-0 text-foreground" aria-hidden />
            <div className="min-w-0 space-y-2">
              <p className="text-sm font-semibold text-foreground">{t('Could not load research ideas.')}</p>
              <p className="text-xs text-muted-foreground break-words">{error}</p>
              <button
                type="button"
                onClick={() => load()}
                className="h-8 px-3 rounded-full text-xs font-semibold border border-border hover:bg-muted"
              >
                {t('Try again')}
              </button>
            </div>
          </div>
        )}

        {ideas && ideas.length === 0 && (
          <p className="text-sm text-muted-foreground py-6">{t('No research ideas yet.')}</p>
        )}

        {ideas && featured.length > 0 && (
          <div className={`grid gap-3 items-stretch ${isDesktop && featured.length > 1 ? 'grid-cols-2' : 'grid-cols-1'}`}>
            {featured.map((idea) => idea.id === IOTD ? (
              <IdeaOfTheDayCard
                key={idea.id}
                idea={idea}
                onOpen={() => open(idea)}
                onGenerate={handleGenerate}
                onDelete={() => (idea.latest_idea_id ? handleDelete(idea.latest_idea_id) : Promise.resolve())}
                generating={generating}
                canGenerate={isOperator}
              />
            ) : (
              <ScreenCard key={idea.id} idea={idea} onOpen={() => open(idea)} />
            ))}
          </div>
        )}

        {ideas && <MoreIdeas ideas={rest} onOpen={open} />}
      </PageContainer>
    </>
  );
}
