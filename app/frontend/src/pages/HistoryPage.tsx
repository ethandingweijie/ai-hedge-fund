/**
 * HistoryPage.tsx — Reimagined UI (v2)
 *
 * Past analyses list wired to the real backend.
 * - Ongoing runs (green "Ongoing" cards with spinner) — clickable to resume viewing
 * - Search box
 * - Recent analyses with action pill + price target + upside + VGPM grades
 * - SwipeRow: swipe left → Delete
 * - Pagination (page_size=50)
 */

import { useEffect, useMemo, useRef, useState, useCallback } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate } from 'react-router-dom';
import { getHistory, getCompanyNames, deleteRun } from '@/lib/api';
import type { HistoryResponse, RunSummary } from '@/lib/reportTypes';
import { useActiveRun } from '@/contexts/active-run-context';
import { useLayoutMode } from '@/contexts/layout-mode-context';
import { currencySymbol, parseBackendIso } from '@/lib/utils';
import { wordsFromAction } from '@/lib/ratingVocab';
import {
  Search,
  X,
  Clock,
  ChevRight,
  ChevronDn,
  ActionPill,
  GradeChip,
  Delta,
  SwipeRow,
} from '@/components/v2/shared';
import { toast } from 'sonner';
import { TabHero } from '@/components/layout/TabHero';
import { useI18n } from '@/i18n';

/* ───────── Filter option sets ───────── */
// Union of sector labels across US, HK, SG markets (per ScreenerPage).
// Covers everything RunSummary.sector could hold.
const SECTOR_OPTIONS = [
  'All sectors',
  'Technology', 'Tech',
  'Communication Services',
  'Financial Services', 'Financials',
  'Consumer Cyclical', 'Consumer Defensive', 'Consumer',
  'Healthcare',
  'Industrials',
  'Energy',
  'Real Estate', 'Property', 'REIT',
  'Utilities',
  'Basic Materials',
  'Telco',
] as const;

type MarketOption = 'All markets' | 'US' | 'HK' | 'SG' | 'CN' | 'JP' | 'KR';
const MARKET_OPTIONS: readonly MarketOption[] = ['All markets', 'US', 'HK', 'SG', 'CN', 'JP', 'KR'];

type ActionOption = 'Any action' | 'Buy' | 'Hold' | 'Sell';
const ACTION_OPTIONS: readonly ActionOption[] = ['Any action', 'Buy', 'Hold', 'Sell'];

/** Infer listing market from a ticker symbol. */
function marketOf(ticker: string): MarketOption {
  const t = (ticker || '').toUpperCase();
  if (t.endsWith('.HK')) return 'HK';
  if (t.endsWith('.SI')) return 'SG';
  if (t.endsWith('.SS') || t.endsWith('.SZ')) return 'CN';
  if (t.endsWith('.T')) return 'JP';
  if (t.endsWith('.KS') || t.endsWith('.KQ')) return 'KR';
  return 'US';
}

function daysAgo(iso: string): string {
  const d = parseBackendIso(iso);
  const ms = Date.now() - d.getTime();
  const days = Math.floor(ms / (1000 * 60 * 60 * 24));
  if (days === 0) {
    const hrs = Math.floor(ms / (1000 * 60 * 60));
    if (hrs === 0) return `${Math.max(1, Math.floor(ms / 60000))}m ago`;
    return `${hrs}h ago`;
  }
  if (days < 7) return `${days}d ago`;
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric' });
}

/* ───────── Report age badge (M1 recency) ─────────
   Green while a report is fresh (<7d), amber once stale (7d+). Staleness
   is a visual hint only — re-running stays the user's call (no auto-run). */
function AgeBadge({ runAt, large = false }: { runAt: string; large?: boolean }) {
  const d = parseBackendIso(runAt);
  const age = Math.floor((Date.now() - d.getTime()) / 86400000);
  const fresh = age < 7;
  const label = age <= 0 ? 'today' : `${age}d`;
  return (
    <span
      title={fresh ? 'Report is fresh (under 7 days)' : 'Report is 7+ days old — consider re-running'}
      className={`${large ? 'text-sm px-2 py-1 leading-none' : 'text-xs px-1.5 py-0.5'} font-semibold tabular-nums rounded-full border whitespace-nowrap ${
        fresh
          ? 'bg-surface-2 text-content-high border-[var(--hairline)]'
          : 'bg-amber-500/10 text-warning border-amber-500/20'
      }`}
    >
      {label}
    </span>
  );
}

export function HistoryPage() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { activeRuns, recentlyCompleted, clearCompleted, byTicker } = useActiveRun();
  // Gate "wider + denser" desktop layout on the layout MODE (not raw viewport
  // width) so the 430px mobile phone-frame preview a desktop user can render
  // stays single-column. Combined with Tailwind `lg:` below, iPad-portrait in
  // desktop mode (768–1023px) also stays single-column.
  const { mode } = useLayoutMode();
  const isDesktop = mode === 'desktop';

  const [history, setHistory] = useState<HistoryResponse | null>(null);
  const [names, setNames] = useState<Record<string, string>>({});
  const [loading, setLoading] = useState(true);
  const [q, setQ] = useState('');
  // ── Filter state ──────────────────────────────────────────────────────────
  const [sectorFilter, setSectorFilter] = useState<string>('All sectors');
  const [marketFilter, setMarketFilter] = useState<MarketOption>('All markets');
  const [actionFilter, setActionFilter] = useState<ActionOption>('Any action');
  const [page, setPage] = useState(1);
  const deleteGuard = useRef<Set<string>>(new Set());

  // Fallback: read activeRuns from sessionStorage if context lost them (iOS Safari)
  const sessionStorageActiveRuns: Array<{ ticker: string; startedAt: string }> = (() => {
    try {
      const stored = sessionStorage.getItem('activeRuns') || sessionStorage.getItem('activeRun');
      if (!stored) return [];
      const parsed = JSON.parse(stored);
      const arr = Array.isArray(parsed) ? parsed : [parsed];
      return arr.filter((r: any) => Date.now() - new Date(r.startedAt).getTime() < 45 * 60 * 1000);
    } catch { return []; }
  })();
  // UI-side safety net (2026-04-25 fix): also derive ongoing tickers from
  // byTicker entries with streamState='running' or 'reconnecting'. Catches
  // the regression where the SSE stream populated the per-ticker slice but
  // markRunStarted was missed (e.g. switchTicker from History → poll() path
  // never wrote to activeRuns), or when sessionStorage was wiped mid-run.
  const byTickerOngoing: Array<{ ticker: string; startedAt: string }> = Object.entries(byTicker)
    .filter(([, slice]) => slice.streamState === 'running' || slice.streamState === 'reconnecting')
    .map(([t]) => ({
      // No real startedAt available from byTicker — use first event timestamp
      // if any, otherwise now. Display only.
      ticker: t,
      startedAt: byTicker[t]?.streamEvents?.[0]?.timestamp || new Date().toISOString(),
    }));
  // Merge (dedupe by ticker) with priority: context activeRuns > sessionStorage > byTicker
  const _seen = new Set<string>();
  const effectiveActiveRuns: Array<{ ticker: string; startedAt: string }> = [];
  for (const src of [activeRuns, sessionStorageActiveRuns, byTickerOngoing]) {
    for (const r of src) {
      const T = r.ticker.toUpperCase();
      if (_seen.has(T)) continue;
      _seen.add(T);
      effectiveActiveRuns.push({ ...r, ticker: T });
    }
  }

  // ── Fetch history ─────────────────────────────────────────────────────────
  const load = useCallback(async (p: number = page) => {
    setLoading(true);
    try {
      const data = await getHistory({ page: p, page_size: 50 });
      setHistory(data);
      // Fetch company names in one batch
      const tickers = Array.from(new Set(data.items.map(r => r.ticker)));
      if (tickers.length > 0) {
        try {
          const nameMap = await getCompanyNames(tickers);
          const simplified: Record<string, string> = {};
          for (const [t, profile] of Object.entries(nameMap)) {
            simplified[t] = (profile as any)?.name || t;
          }
          setNames(prev => ({ ...prev, ...simplified }));
        } catch { /* ignore */ }
      }
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, [page]);

  useEffect(() => { load(page); }, [load, page]);

  // Refresh on newly completed run
  useEffect(() => {
    if (recentlyCompleted) {
      load(1);
      setTimeout(() => clearCompleted(), 3000);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recentlyCompleted]);

  // ── Filter by search + filter chips ───────────────────────────────────────
  const rows = useMemo(() => {
    const items = history?.items ?? [];
    const query = q.trim().toLowerCase();

    return items.filter(r => {
      // Text search
      if (query) {
        const matches = r.ticker.toLowerCase().includes(query) ||
                        (names[r.ticker] || '').toLowerCase().includes(query);
        if (!matches) return false;
      }
      // Sector
      if (sectorFilter !== 'All sectors' && (r.sector || '').toLowerCase() !== sectorFilter.toLowerCase()) {
        return false;
      }
      // Market (inferred from ticker)
      if (marketFilter !== 'All markets' && marketOf(r.ticker) !== marketFilter) {
        return false;
      }
      // Action
      if (actionFilter !== 'Any action') {
        // Filter on the same Buy / Hold / Sell words the rows show (SHORT is a Sell).
        if (wordsFromAction(r.final_action)?.primary !== actionFilter) return false;
      }
      return true;
    });
  }, [history, q, names, sectorFilter, marketFilter, actionFilter]);

  const handleDelete = async (runId: string) => {
    if (deleteGuard.current.has(runId)) return;
    deleteGuard.current.add(runId);
    try {
      await deleteRun(runId);
      setHistory(prev => prev
        ? { ...prev, items: prev.items.filter(r => r.run_id !== runId), total: prev.total - 1 }
        : prev);
      toast.success('Run deleted');
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      deleteGuard.current.delete(runId);
    }
  };

  const handleOpenOngoing = (ticker: string) => {
    navigate('/report', { state: { resume: true, switchTicker: ticker } });
  };

  // ── Render ────────────────────────────────────────────────────────────────
  return (
    <div className="min-h-full flex flex-col bg-background ui-flat">
      <TabHero title={t("History")} menuStyle={!isDesktop} />
      {/* Desktop: constrain to a centered column. Wider on desktop (max-w-7xl)
          to host the 2-column run grid below; narrower (max-w-5xl) otherwise.
          On mobile the max-width exceeds the 430px frame, so it no-ops and the
          content fills the phone width as before. */}
      <div className={`w-full mx-auto flex flex-1 flex-col ${isDesktop ? 'max-w-7xl' : 'max-w-5xl'}`}>
      {/* Search bar with the filters inside, flush right: Sector | Market | Action */}
      <div className={isDesktop ? 'px-3 pt-3' : 'px-4 pt-1'}>
        <div className={isDesktop
          ? 'flex flex-wrap items-center gap-1.5 rounded-xl bg-muted/60 border border-border focus-within:bg-card focus-within:border-brand/40 px-2 py-1.5 transition-colors'
          : 'flex flex-col gap-2'}>
          <div className={isDesktop ? 'relative flex-1 min-w-[9rem]'
            : 'relative rounded-xl bg-muted/60 border border-border focus-within:bg-card focus-within:border-brand/40 px-2 transition-colors'}>
            <Search className={`absolute top-1/2 ${isDesktop ? 'left-1.5' : 'left-3'} -translate-y-1/2 text-muted-foreground/70`} width={isDesktop ? 15 : 17} height={isDesktop ? 15 : 17}/>
            <input
              value={q}
              onChange={e => setQ(e.target.value)}
              placeholder={t("Search ticker or company")}
              className={`w-full h-11 md:h-10 pr-2 text-[16px] md:text-[13px] bg-transparent ${isDesktop ? "pl-7" : "pl-8"} focus:outline-none placeholder:text-muted-foreground/70 text-foreground`}
            />
          </div>
          <div className={isDesktop ? 'flex flex-wrap items-center gap-1.5 ml-auto justify-end' : 'flex items-center gap-2'}>
            <FilterPill
              label="Sector"
              value={sectorFilter}
              options={SECTOR_OPTIONS as readonly string[]}
              onChange={v => setSectorFilter(v)}
              active={sectorFilter !== 'All sectors'}
            />
            <FilterPill
              label="Market"
              value={marketFilter}
              options={MARKET_OPTIONS as readonly string[]}
              onChange={v => setMarketFilter(v as MarketOption)}
              active={marketFilter !== 'All markets'}
            />
            <FilterPill
              label="Action"
              value={actionFilter}
              options={ACTION_OPTIONS as readonly string[]}
              onChange={v => setActionFilter(v as ActionOption)}
              active={actionFilter !== 'Any action'}
            />
          </div>
        </div>
      </div>

      <div className={`flex-1 pb-6 ${isDesktop ? 'px-3 pt-2' : 'px-4 pt-6'}`}>
        {/* Ongoing runs */}
        {effectiveActiveRuns.map(r => (
          <button
            key={r.ticker}
            onClick={() => handleOpenOngoing(r.ticker)}
            className="w-full mb-3 p-3 rounded-lg border border-brand/25 bg-brand/10 active:bg-brand/20 text-left flex items-center gap-2.5 transition-colors"
          >
            <div className="relative w-8 h-8 rounded-md bg-card border border-brand/25 flex items-center justify-center">
              <span className="absolute inset-0 rounded-md border-2 border-brand border-t-transparent animate-spin" />
              <Clock width={12} height={12} className="text-brand" />
            </div>
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-1.5">
                <span className={isDesktop ? 'text-[13px] font-semibold text-foreground tabular-nums' : 'font-mono text-[17px] font-bold text-foreground'}>{r.ticker}</span>
                <span className={isDesktop ? 'text-xs font-medium text-brand' : 'text-[15px] font-medium text-brand'}>{t("Ongoing")}</span>
              </div>
              <div className={`text-muted-foreground truncate ${isDesktop ? 'text-xs' : 'text-[15px]'}`}>
                started {daysAgo(r.startedAt)}
              </div>
            </div>
            <ChevRight width={14} height={14} className="text-brand" />
          </button>
        ))}

        {/* Recent analyses header */}
        <div className={`flex items-center justify-between px-1 ${isDesktop ? 'mb-1.5' : 'mb-1'}`}>
          <span className={isDesktop ? 'text-xs font-semibold text-muted-foreground' : 'text-[15px] font-semibold text-muted-foreground'}>
            {t("Recent analyses")}
          </span>
          <span className={isDesktop ? 'text-xs text-muted-foreground/70' : 'text-[15px] text-muted-foreground'}>
            {t('{n} total', { n: history?.total ?? 0 })}
          </span>
        </div>

        {/* Column headers (mobile list) — the price column's "Target" label
            and the V/G/P/M letters live here once, instead of repeating on
            every row. */}
        {/* Wraps the four letters in a container that mirrors the row's
            grade cluster (flex, no gap, four w-9 cells) so each letter sits
            exactly above its column. The outer gap-2 matches the row wrapper's
            mobile gap. */}
        <div className={`items-center gap-2 px-1 pt-1 pb-1 ${isDesktop ? 'hidden' : 'flex'}`}>
          <div className="flex-1" />
          <div className="w-[80px] shrink-0 text-center text-[13px] font-semibold text-muted-foreground">
            {t("Target")}
          </div>
          <div className="flex items-center shrink-0">
            {['V', 'G', 'P', 'M'].map(l => (
              <div key={l} className="w-9 text-center text-[13px] font-semibold text-muted-foreground">
                {l}
              </div>
            ))}
          </div>
        </div>

        {/* Desktop column headers — mirrors the 2-col card grid so each
            card's price and grade columns sit under a shared label row.
            Geometry matches the row exactly (px-4, gap-5, w-24 price column,
            four w-8 grade cells with gap-2.5). Below lg the grid is
            single-column, so the second header cluster hides until lg. */}
        {isDesktop && (
          <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 pb-1">
            {[0, 1].map(i => (
              // mx-px compensates for the card's 1px border so the header's
              // px-4 lines up exactly with the row content inside the card.
              <div key={i} className={`items-center gap-5 px-4 mx-px ${i === 1 ? 'hidden lg:flex' : 'flex'}`}>
                <div className="flex-1" />
                <div className="w-24 shrink-0 text-center text-xs font-medium text-muted-foreground">
                  {t("Target")}
                </div>
                <div className="flex items-center gap-2.5 shrink-0">
                  {['V', 'G', 'P', 'M'].map(l => (
                    <div key={l} className="w-10 text-center text-xs font-medium text-muted-foreground">
                      {l}
                    </div>
                  ))}
                </div>
              </div>
            ))}
          </div>
        )}

        {/* History list. Desktop: 2-column grid of self-contained run cards
            (denser, uses the wider column). Mobile: single bordered card with
            hairline row separators, as before. */}
        <div className={isDesktop
          ? 'grid grid-cols-1 lg:grid-cols-2 gap-3 items-start'
          : 'flex flex-col'}>
          {loading && !history ? (
            <div className={`px-3 py-10 text-center text-[12px] text-muted-foreground/70 ${isDesktop ? 'lg:col-span-2' : ''}`}>{t("Loading…")}</div>
          ) : rows.length === 0 ? (
            <div className={`px-3 py-10 text-center text-[12px] text-muted-foreground/70 ${isDesktop ? 'lg:col-span-2' : ''}`}>
              {(history?.total ?? 0) === 0
                ? t('No analysis runs yet. Run your first one from Home.')
                : q
                  ? t('No matches. Clear search to see all runs.')
                  : t('No runs match the current filters. Try a wider time range or clearing filters.')}
            </div>
          ) : (
            rows.map((r, i) => <HistoryRow
              key={r.run_id}
              row={r}
              name={names[r.ticker]}
              isNew={recentlyCompleted?.runId === r.run_id}
              isDesktop={isDesktop}
              className={isDesktop
                ? 'rounded-lg border border-border shadow-sm'
                : (i > 0 ? 'border-t border-border/50' : '')}
              onOpen={() => navigate(`/report/${r.run_id}`)}
              onDelete={() => handleDelete(r.run_id)}
            />)
          )}
        </div>

        {/* Pagination */}
        {history && history.total > 50 && (
          <div className="flex items-center justify-between mt-4 px-1">
            <span className="text-xs text-muted-foreground/70">
              {t('Page {p} · {n} of {total}', { p: history.page, n: history.items.length, total: history.total })}
            </span>
            <div className="flex gap-1">
              <button
                onClick={() => setPage(p => Math.max(1, p - 1))}
                disabled={page <= 1}
                className="h-8 px-3 text-xs rounded-md border border-border text-muted-foreground active:bg-muted/60 disabled:opacity-40 disabled:cursor-not-allowed"
              >
                {t("Previous")}
              </button>
              <button
                onClick={() => setPage(p => p + 1)}
                disabled={page * 50 >= history.total}
                className="h-8 px-3 text-xs rounded-md border border-border text-foreground/80 active:bg-muted/60 disabled:opacity-40 disabled:cursor-not-allowed"
              >
                {t("Next")}
              </button>
            </div>
          </div>
        )}
      </div>
      </div>
    </div>
  );
}

/* ───────── Row ───────── */
function HistoryRow({
  row,
  name,
  isNew,
  isDesktop = false,
  className = '',
  onOpen,
  onDelete,
}: {
  row: RunSummary;
  name?: string;
  isNew?: boolean;
  isDesktop?: boolean;
  className?: string;
  onOpen: () => void;
  onDelete: () => void;
}) {
  const { t } = useI18n();
  const upside = typeof row.ev_upside_pct === 'number' ? row.ev_upside_pct : null;

  return (
    <SwipeRow
      onClick={onOpen}
      className={className}
      actions={[
        {
          icon: <X width={20} height={20} strokeWidth={2}/>,
          label: 'Delete',
          color: '#b91c1c', // white label clears 4.5:1
          onClick: onDelete,
        },
      ]}
    >
      <div
        className={`w-full text-left flex items-center transition-colors bg-background ${isDesktop ? 'px-4 py-3 gap-5' : 'px-1 py-4 gap-2 min-h-[88px]'} ${isNew ? 'bg-brand/10' : ''}`}
      >
        {/* Only the ticker column triggers the open action — price + VGPM
            cells sit outside the data-tap="open" subtree. Swipe-to-delete
            still works anywhere on the row.
            Desktop: identity grows (flex-1) and the price+grades cluster on
            the right (right-aligned price) — this kills the dead middle gap
            the mobile fixed-% columns leave on the wider 2-col cards, and
            bumps fonts up so the cards don't read as sparse.
            Mobile: generous py-4 row rhythm (broker-portfolio style).
            Both shells: price ("Target") and grade letters are labeled once
            in the list's column header row, not repeated per row. */}
        <div data-tap="open" className="min-w-0 flex-1 active:bg-muted/60 rounded-md -m-1 p-1 cursor-pointer">
          <div className="flex items-center gap-1.5">
            <span className={isDesktop ? 'font-semibold text-foreground tabular-nums tracking-tight text-[15px]' : 'font-mono text-[17px] font-bold text-foreground'}>
              {row.ticker}
            </span>
            {isNew && (
              <span className="text-xs font-bold text-brand">
                {t("new")}
              </span>
            )}
          </div>
          <div className={`text-muted-foreground truncate ${isDesktop ? 'text-[12.5px]' : 'text-[15px] leading-5 mt-0.5'}`}>
            {name || row.sector || '—'}
          </div>
          <div className={`flex items-center gap-1.5 ${isDesktop ? 'mt-1' : 'mt-2'}`}>
            <ActionPill action={row.final_action || null} size={isDesktop ? 'sm' : 'md'} />
            <AgeBadge runAt={row.run_at} large={!isDesktop} />
          </div>
        </div>
        {/* Price column — centred under the header's "Target" label; the
            per-row label is gone (it lives in the column header now). */}
        <div className={isDesktop ? 'shrink-0 w-24 text-center' : 'w-[80px] shrink-0 text-center'}>
          {row.price_target != null ? (
            <>
              <div className={`font-semibold text-foreground tabular-nums ${isDesktop ? 'text-[17px]' : 'text-[17px] leading-6'}`}>
                {/* Owner, 2026-11-27: the listing's currency (S$ / HK$), not a bare "$". */}
                {currencySymbol(row.ticker)}{row.price_target.toLocaleString(undefined, {
                  // Two decimals below 100 so the row matches the report (S$18.80, not S$19).
                  minimumFractionDigits: row.price_target < 100 ? 2 : 0,
                  maximumFractionDigits: row.price_target < 100 ? 2 : 0,
                })}
              </div>
              <div className={isDesktop ? 'text-[12px]' : 'text-[13px]'}><Delta v={upside}/></div>
            </>
          ) : (
            <div className={isDesktop ? 'text-xs text-muted-foreground/70' : 'text-[15px] text-muted-foreground/70'}>—</div>
          )}
        </div>
        {/* Grade cluster — chips are unlabeled (letters are in the column
            header) and sit in fixed-width w-10 cells so every row lines up
            under the header with breathing room between pills: gap-2.5
            between cells on desktop, none on mobile (w-10 alone spaces them). */}
        <div className={`flex items-center ${isDesktop ? 'gap-2.5 shrink-0' : 'shrink-0'}`}>
          {isDesktop ? (
            <>
              <div className={`${isDesktop ? 'w-10' : 'w-9'} flex justify-center`}><GradeChip grade={row.vgpm_grades?.valuation}     size="md"/></div>
              <div className={`${isDesktop ? 'w-10' : 'w-9'} flex justify-center`}><GradeChip grade={row.vgpm_grades?.growth}        size="md"/></div>
              <div className={`${isDesktop ? 'w-10' : 'w-9'} flex justify-center`}><GradeChip grade={row.vgpm_grades?.profitability} size="md"/></div>
              <div className={`${isDesktop ? 'w-10' : 'w-9'} flex justify-center`}><GradeChip grade={row.vgpm_grades?.momentum}      size="md"/></div>
            </>
          ) : (
            <>
              <div className={`${isDesktop ? 'w-10' : 'w-9'} flex justify-center`}><GradeChip grade={row.vgpm_grades?.valuation}     size="md"/></div>
              <div className={`${isDesktop ? 'w-10' : 'w-9'} flex justify-center`}><GradeChip grade={row.vgpm_grades?.growth}        size="md"/></div>
              <div className={`${isDesktop ? 'w-10' : 'w-9'} flex justify-center`}><GradeChip grade={row.vgpm_grades?.profitability} size="md"/></div>
              <div className={`${isDesktop ? 'w-10' : 'w-9'} flex justify-center`}><GradeChip grade={row.vgpm_grades?.momentum}      size="md"/></div>
            </>
          )}
        </div>
      </div>
    </SwipeRow>
  );
}

/* ───────── FilterPill ───────────────────────────────────────────────────────
   Chip with a small chevron that opens a lightweight dropdown of options.
   - `label` overrides the displayed text when provided (e.g. "Market" instead
     of the raw selected value "US"). When omitted, the current value is shown.
   - `active` colours the pill when a non-default option is selected.
   - Closes on outside-click and on Escape. */
function FilterPill({
  label,
  value,
  options,
  onChange,
  active,
}: {
  label?: string;
  value: string;
  options: readonly string[];
  onChange: (v: string) => void;
  active?: boolean;
}) {
  const { t } = useI18n();
  const [open, setOpen] = useState(false);
  const btnRef    = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);
  // Viewport-fixed position so we escape the parent's overflow-x-auto clip.
  const [pos, setPos] = useState<{ top: number; left: number; minWidth: number } | null>(null);

  const recomputePos = useCallback(() => {
    const btn = btnRef.current;
    if (!btn) return;
    const r = btn.getBoundingClientRect();
    const minWidth = Math.max(r.width, 160);
    const viewportW = window.innerWidth;
    // Clamp left so the dropdown never overflows the right edge (common on
    // the last pill "Any action" which sits far right).
    const desiredLeft = r.left;
    const left = Math.min(desiredLeft, viewportW - minWidth - 8);
    setPos({ top: r.bottom + 4, left: Math.max(8, left), minWidth });
  }, []);

  // Open/close side-effects: position, outside-click, Escape, scroll/resize.
  useEffect(() => {
    if (!open) return;
    recomputePos();
    const onDown = (e: MouseEvent) => {
      const target = e.target as Node;
      if (btnRef.current?.contains(target)) return;
      if (popoverRef.current?.contains(target)) return;
      setOpen(false);
    };
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setOpen(false); };
    // Any scroll in the document (inc. the chip row itself) should reposition.
    const onScroll = () => recomputePos();
    const onResize = () => recomputePos();
    document.addEventListener('mousedown', onDown);
    document.addEventListener('keydown', onKey);
    window.addEventListener('scroll', onScroll, true); // capture to catch nested scrollers
    window.addEventListener('resize', onResize);
    return () => {
      document.removeEventListener('mousedown', onDown);
      document.removeEventListener('keydown', onKey);
      window.removeEventListener('scroll', onScroll, true);
      window.removeEventListener('resize', onResize);
    };
  }, [open, recomputePos]);

  // At rest show just the category name (Sector | Market | Action) — the
  // redundant "All sectors" / "All markets" / "Any action" defaults only
  // appear as options. The selected value shows once a filter is active.
  const display = active ? (label ? `${t(label)}: ${t(value)}` : t(value)) : t(label ?? value);

  return (
    <>
      <button
        ref={btnRef}
        type="button"
        onClick={() => setOpen(o => !o)}
        className={`h-9 md:h-8 pl-3 md:pl-2.5 pr-2 md:pr-1.5 text-[13px] md:text-xs rounded-lg border flex items-center gap-1 shrink-0 transition-colors ${
          active
            ? 'bg-brand/10 border-brand/25 text-brand'
            : 'bg-card border-border text-muted-foreground active:bg-muted/60'
        }`}
        aria-haspopup="listbox"
        aria-expanded={open}
      >
        {display}
        <ChevronDn width={11} height={11} className={`transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>

      {open && pos && createPortal(
        <div
          ref={popoverRef}
          role="listbox"
          style={{ position: 'fixed', top: pos.top, left: pos.left, minWidth: pos.minWidth, maxHeight: '60vh' }}
          className="overflow-y-auto bg-card border border-border rounded-lg shadow-xl z-[200] py-1"
        >
          {options.map(opt => {
            const selected = opt === value;
            return (
              <button
                key={opt}
                type="button"
                role="option"
                aria-selected={selected}
                onClick={() => { onChange(opt); setOpen(false); }}
                className={`w-full text-left px-3 py-1.5 text-[12px] flex items-center justify-between gap-2 transition-colors ${
                  selected
                    ? 'bg-brand/10 text-brand font-medium'
                    : 'text-foreground/80 hover:bg-muted/60'
                }`}
              >
                <span>{t(opt)}</span>
                {selected && (
                  <svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2.5" strokeLinecap="round" strokeLinejoin="round">
                    <polyline points="20 6 9 17 4 12" />
                  </svg>
                )}
              </button>
            );
          })}
        </div>,
        document.body
      )}
    </>
  );
}
