/**
 * HundredQPage.tsx
 * =================
 * FengHe Asset Management-style 100-Question screener: quant-first
 * deterministic scoring (FMP/EDGAR) with an event-triggered LLM
 * qualitative overlay (DeepSeek), rolled into a flat composite
 * (yes / answered, quant + qual combined) and three lifecycle tiers:
 *
 *   Active Pass (>=65%) / On-Deck (55-64%) / Cool-off (<55%)
 *
 * - Tier tabs, each with its own ranked table (composite / quant / qual).
 * - Row click -> detail drawer: per-pillar rollup bars + the full
 *   question ledger (quant/qual badge, answer, evidence citation on hover).
 * - Refresh kicks off a background full quant-batch job and polls it.
 * - P2-8 (owner 2026-12-04): the scoring scale is published ("How it's
 *   scored"), qualitative answers below the confidence gate show as "Not
 *   enough evidence" and are not scored, and Moat / Management are
 *   sortable, filterable columns.
 */

import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  getHundredQCohort, getHundredQTier, getHundredQScale, getHundredQTicker, getHundredQTickerHistory,
  refreshHundredQ, pollHundredQJob, rescoreHundredQTicker,
  type HundredQCohortSummary, type HundredQWatchlistRow, type HundredQTickerResult,
  type HundredQTier, type HundredQTierHistoryRow, type HundredQQuestionAnswer,
  type HundredQScale, type HundredQPillarRollup,
} from '@/lib/api';
import { ArrowLeft, RefreshCw, Loader2, X, Sparkles, ChevronDown } from 'lucide-react';
import { toast } from 'sonner';
import { PageContainer } from '@/components/layout/PageContainer';
import { rankTone } from '@/lib/semanticColors';

const TIERS: HundredQTier[] = ['active_pass', 'on_deck', 'cooloff'];

const TIER_LABEL: Record<HundredQTier, string> = {
  active_pass: 'Active Pass',
  on_deck: 'On-Deck',
  cooloff: 'Cool-off',
  not_evaluated: 'Not Evaluated',
};

const TIER_TAB_CLS: Record<HundredQTier, string> = {
  active_pass: 'bg-surface-2 border-[var(--hairline)] text-content-high',
  on_deck: 'bg-amber-500/20 border-amber-600/60 text-amber-800 dark:text-amber-300',
  cooloff: 'bg-surface-2 border-[var(--hairline)] text-content-high',
  not_evaluated: 'bg-muted border-border text-muted-foreground',
};

/** Markets in the screen (owner, 2026-12-07); 'ALL' shows every market ranked together. */
const MARKET_FILTERS: { value: string; label: string }[] = [
  { value: 'ALL', label: 'All' },
  { value: 'US', label: 'US' },
  { value: 'CN', label: 'China' },
  { value: 'SG', label: 'Singapore' },
  { value: 'JP', label: 'Japan' },
  { value: 'KR', label: 'Korea' },
];

const MARKET_SHORT: Record<string, string> = { US: 'US', CN: 'CN', SG: 'SG', JP: 'JP', KR: 'KR', HK: 'HK' };

function fmtPct(v: number | null | undefined): string {
  return v == null || Number.isNaN(v) ? '—' : `${(v * 100).toFixed(0)}%`;
}

type SortKey = 'composite' | 'quant' | 'qual' | 'moat' | 'mgmt';

const SORT_LABEL: Record<SortKey, string> = {
  composite: 'Composite', quant: 'Quant', qual: 'Qual', moat: 'Moat', mgmt: 'Management',
};

/** The judgement-heavy pillars the page shows as columns. */
const PILLAR_COLUMNS: { key: 'moat' | 'mgmt'; pillar: string; label: string; title: string }[] = [
  { key: 'moat', pillar: 'P3', label: 'Moat', title: 'Moat & Competitive Position: yes answers ÷ answered questions' },
  { key: 'mgmt', pillar: 'P4', label: 'Management', title: 'Management & Governance: yes answers ÷ answered questions' },
];

const MIN_OPTIONS: { value: number | null; label: string }[] = [
  { value: null, label: 'Any' },
  { value: 0.5, label: '50%+' },
  { value: 0.75, label: '75%+' },
  { value: 1, label: '100%' },
];

function rollupOf(r: HundredQWatchlistRow, pillar: string): HundredQPillarRollup | undefined {
  return r.pillars?.[pillar];
}

function sortValue(r: HundredQWatchlistRow, key: SortKey): number | null {
  switch (key) {
    case 'composite': return r.composite_pct;
    case 'quant': return r.quant_composite_pct;
    case 'qual': return r.qual_composite_pct;
    case 'moat': return rollupOf(r, 'P3')?.pct ?? null;
    case 'mgmt': return rollupOf(r, 'P4')?.pct ?? null;
  }
}

function formatRunTime(iso: string | null | undefined): string {
  if (!iso) return 'never run';
  try {
    const d = new Date(iso);
    return d.toLocaleString(undefined, {
      month: 'short', day: 'numeric', year: 'numeric', hour: 'numeric', minute: '2-digit',
    });
  } catch {
    return iso;
  }
}

function compositeColor(pct: number | null | undefined): string {
  if (pct == null) return 'bg-muted text-muted-foreground';
  if (pct >= 0.65) return rankTone(0);
  if (pct >= 0.55) return rankTone(2);
  return rankTone(3);
}

export function HundredQPage() {
  const navigate = useNavigate();

  const [cohort, setCohort] = useState<HundredQCohortSummary | null>(null);
  const [rowsByTier, setRowsByTier] = useState<Partial<Record<HundredQTier, HundredQWatchlistRow[]>>>({});
  const [activeTier, setActiveTier] = useState<HundredQTier>('active_pass');
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [selectedTicker, setSelectedTicker] = useState<string | null>(null);
  const [sortKey, setSortKey] = useState<SortKey>('composite');
  const [minMoat, setMinMoat] = useState<number | null>(null);
  const [minMgmt, setMinMgmt] = useState<number | null>(null);
  const [market, setMarket] = useState<string>('ALL');
  const [scaleOpen, setScaleOpen] = useState(false);

  const load = () => {
    setLoading(true);
    Promise.all([getHundredQCohort(), ...TIERS.map((t) => getHundredQTier(t))])
      .then(([summary, ...tierResults]) => {
        setCohort(summary);
        const map: Partial<Record<HundredQTier, HundredQWatchlistRow[]>> = {};
        TIERS.forEach((t, i) => { map[t] = tierResults[i].tickers; });
        setRowsByTier(map);
      })
      .catch((e) => toast.error((e as Error).message))
      .finally(() => setLoading(false));
  };

  useEffect(() => { load(); }, []);

  const handleRefresh = async () => {
    if (refreshing) return;
    setRefreshing(true);
    const toastId = toast.loading('Scoring pilot universe…', { duration: Infinity });
    try {
      const { job_id } = await refreshHundredQ();
      const final = await pollHundredQJob(job_id, {
        onProgress: (s) => {
          if (s.progress_msg) toast.loading(`Refreshing · ${s.progress_msg}`, { id: toastId, duration: Infinity });
        },
      });
      toast.dismiss(toastId);
      if (final.status === 'completed') {
        toast.success(`Refreshed ${final.result?.ticker_count ?? 0} tickers.`);
        load();
      } else {
        toast.error(`Refresh failed: ${final.error ?? 'unknown error'}`);
      }
    } catch (e) {
      toast.dismiss(toastId);
      toast.error(`Refresh failed: ${(e as Error).message}`);
    } finally {
      setRefreshing(false);
    }
  };

  const tierRows = rowsByTier[activeTier] ?? [];
  const rows = useMemo(() => {
    const passes = (r: HundredQWatchlistRow, pillar: string, min: number | null) => {
      if (min == null) return true;
      const pct = rollupOf(r, pillar)?.pct;
      return pct != null && pct >= min - 1e-9;
    };
    return tierRows
      .filter((r) => market === 'ALL' || (r.market ?? 'US') === market)
      .filter((r) => passes(r, 'P3', minMoat) && passes(r, 'P4', minMgmt))
      .sort((a, b) => (sortValue(b, sortKey) ?? -1) - (sortValue(a, sortKey) ?? -1)
        || (b.composite_pct ?? -1) - (a.composite_pct ?? -1));
  }, [tierRows, sortKey, minMoat, minMgmt, market]);
  const filtering = minMoat != null || minMgmt != null || market !== 'ALL';

  const tierCount = (t: HundredQTier) => cohort?.tier_counts?.[t] ?? 0;

  return (
    <PageContainer size="wide">
      {/* Header */}
      <div className="flex items-center justify-between gap-3 mb-4">
        <div className="flex items-center gap-3 min-w-0">
          <button
            onClick={() => navigate('/research-ideas')}
            className="p-1.5 rounded-full hover:bg-muted flex-shrink-0"
            aria-label="Back"
          >
            <ArrowLeft size={18} />
          </button>
          <div className="min-w-0">
            <h1 className="text-2xl font-bold tracking-tight text-foreground truncate">100-Question Screener</h1>
            <p className="text-[13px] text-muted-foreground mt-0.5">
              Last run {formatRunTime(cohort?.latest_run?.created_at)} · {cohort?.ticker_count ?? 0} tickers tracked
            </p>
          </div>
        </div>
        <div className="flex items-center gap-2 flex-shrink-0">
          <button
            onClick={handleRefresh}
            disabled={refreshing}
            className="inline-flex items-center gap-2 px-5 py-2.5 text-sm font-semibold rounded-full border-2 border-foreground/70 text-foreground bg-card hover:bg-muted disabled:opacity-50 transition-colors"
          >
            {refreshing ? <Loader2 size={15} className="animate-spin" /> : <RefreshCw size={15} />}
            Refresh
          </button>
        </div>
      </div>

      {loading && (
        <div className="flex items-center justify-center py-12 text-muted-foreground">
          <Loader2 size={20} className="animate-spin mr-2" /> Loading cohort…
        </div>
      )}

      {!loading && !cohort && (
        <div className="text-sm text-muted-foreground p-6 border border-border rounded-md">
          No hundred-q run yet — click Refresh to score the pilot universe.
        </div>
      )}

      {!loading && cohort && (
        <>
          {/* Tier tabs */}
          <div className="flex items-center gap-2 mb-4 flex-wrap">
            {TIERS.map((t) => (
              <button
                key={t}
                onClick={() => setActiveTier(t)}
                className={
                  'px-5 py-2.5 min-h-[44px] text-sm font-semibold rounded-full border-2 select-none touch-manipulation transition-colors ' +
                  (activeTier === t ? TIER_TAB_CLS[t] : 'bg-card border-foreground/70 text-foreground hover:bg-muted')
                }
              >
                {TIER_LABEL[t]} ({tierCount(t)})
              </button>
            ))}
          </div>

          {/* Market filter: scrolls sideways on a phone */}
          <div className="flex items-center gap-1.5 mb-3 text-[13px] min-w-0">
            <span className="font-semibold text-foreground shrink-0">Market</span>
            <div className="flex items-center rounded-full border border-border overflow-x-auto scrollbar-hide" role="group" aria-label="Market">
              {MARKET_FILTERS.map((o) => (
                <button
                  key={o.value}
                  onClick={() => setMarket(o.value)}
                  aria-pressed={market === o.value}
                  className={`shrink-0 px-3 py-1 text-xs font-semibold whitespace-nowrap ${market === o.value ? 'bg-foreground text-background' : 'text-foreground/80 hover:bg-muted'}`}
                >
                  {o.label}
                </button>
              ))}
            </div>
          </div>

          {/* Pillar filters */}
          <div className="flex items-center gap-x-5 gap-y-2 mb-3 flex-wrap text-[13px]">
            <MinFilter label="Moat" value={minMoat} onChange={setMinMoat} />
            <MinFilter label="Management" value={minMgmt} onChange={setMinMgmt} />
            {filtering && (
              <span className="text-muted-foreground">
                {rows.length} of {tierRows.length} shown{(minMoat != null || minMgmt != null) && ' · names with no answered questions in a filtered pillar are hidden'}
              </span>
            )}
          </div>

          {/* Ranked table */}
          <div className="overflow-x-auto rounded-lg border border-border bg-card shadow-sm">
            <table className="w-full text-[14px]">
              <thead>
                <tr className="border-b border-border bg-muted/50 text-xs uppercase tracking-wider text-foreground/70">
                  <th className="text-left px-4 py-3 font-bold">Ticker</th>
                  <th className="text-left px-4 py-3 font-bold">Market</th>
                  <SortTh k="composite" sortKey={sortKey} onSort={setSortKey} title="Flat composite: yes ÷ answered, quant and qualitative together" />
                  <SortTh k="quant" sortKey={sortKey} onSort={setSortKey} title="Quant-only composite" />
                  <SortTh k="qual" sortKey={sortKey} onSort={setSortKey} title="Qualitative-only composite; answers with not enough evidence are left out" />
                  {PILLAR_COLUMNS.map((c) => (
                    <SortTh key={c.key} k={c.key} sortKey={sortKey} onSort={setSortKey} title={c.title} />
                  ))}
                  <th className="text-left px-4 py-3 font-bold">Sector</th>
                  <th className="text-left px-4 py-3 font-bold">Entered tier</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr
                    key={r.ticker}
                    onClick={() => setSelectedTicker(r.ticker)}
                    className="border-b border-border/60 hover:bg-muted/40 cursor-pointer"
                  >
                    <td className="px-4 py-3.5">
                      <span className="font-mono font-bold text-foreground">{r.ticker}</span>
                      <span className="ml-2.5 text-[13px] font-semibold text-foreground hidden md:inline">{r.company_name}</span>
                    </td>
                    <td className="px-4 py-3.5">
                      <span className="text-[11px] font-semibold text-muted-foreground border border-border/70 rounded px-1.5 py-0.5">
                        {MARKET_SHORT[r.market ?? 'US'] ?? r.market}
                      </span>
                    </td>
                    <td className="px-4 py-3.5 text-right">
                      <span className={`px-2.5 py-1 rounded-full text-xs font-bold font-mono ${compositeColor(r.composite_pct)}`}>
                        {fmtPct(r.composite_pct)}
                      </span>
                    </td>
                    <td className="px-4 py-3.5 text-right font-mono text-[13px] text-foreground/80">{fmtPct(r.quant_composite_pct)}</td>
                    <td className="px-4 py-3.5 text-right font-mono text-[13px] text-foreground/80">{fmtPct(r.qual_composite_pct)}</td>
                    {PILLAR_COLUMNS.map((c) => <PillarCell key={c.key} rollup={rollupOf(r, c.pillar)} />)}
                    <td className="px-4 py-3.5 text-[13px] text-muted-foreground">{r.sector ?? '—'}</td>
                    <td className="px-4 py-3.5 text-[12px] text-muted-foreground">{formatRunTime(r.entered_tier_at)}</td>
                  </tr>
                ))}
                {rows.length === 0 && (
                  <tr><td colSpan={9} className="px-4 py-8 text-center text-muted-foreground">
                    {filtering ? 'No names in this tier pass the filters.' : `No names in ${TIER_LABEL[activeTier]} this run.`}
                  </td></tr>
                )}
              </tbody>
            </table>
          </div>

          <p className="text-[12px] text-muted-foreground mt-3 leading-relaxed">
            Composite = yes answers ÷ answered questions, quant (FMP/EDGAR checks) and qualitative (model-judged from
            filings and news) together, no pillar weighting. Qualitative answers with not enough evidence are left out.
            Outside the US, insider-filing and short-interest checks have no source and stay unanswered; peer checks
            use the stock's own market when it has three names in the sector, else the sector across all markets;
            the FCF-yield bar uses the local 10-year rate; liquidity is in USD.
          </p>

          <ScalePanel open={scaleOpen} onToggle={() => setScaleOpen((v) => !v)} />
        </>
      )}

      {selectedTicker && (
        <TickerDrawer ticker={selectedTicker} onClose={() => setSelectedTicker(null)} onRescored={load} />
      )}
    </PageContainer>
  );
}


// ─── Table pieces ───────────────────────────────────────────────────────────

function SortTh({ k, sortKey, onSort, title }: { k: SortKey; sortKey: SortKey; onSort: (k: SortKey) => void; title: string }) {
  const active = sortKey === k;
  return (
    <th className="text-right px-4 py-3 font-bold" title={title} aria-sort={active ? 'descending' : 'none'}>
      <button
        onClick={() => onSort(k)}
        className={`inline-flex items-center gap-1 uppercase tracking-wider ${active ? 'text-foreground' : 'hover:text-foreground'}`}
      >
        {SORT_LABEL[k]}
        <ChevronDown size={12} className={active ? 'opacity-100' : 'opacity-0'} />
      </button>
    </th>
  );
}

function PillarCell({ rollup }: { rollup: HundredQPillarRollup | undefined }) {
  if (!rollup || rollup.answered === 0) {
    const set = rollup?.insufficient ?? 0;
    return (
      <td className="px-4 py-3.5 text-right font-mono text-[13px] text-muted-foreground"
          title={set ? `${set} answer${set === 1 ? '' : 's'} with not enough evidence` : 'No answered questions'}>
        —
      </td>
    );
  }
  const notes = [`${rollup.yes} yes of ${rollup.answered} answered`];
  if (rollup.insufficient) notes.push(`${rollup.insufficient} not enough evidence`);
  return (
    <td className="px-4 py-3.5 text-right font-mono text-[13px] text-foreground/80" title={notes.join(' · ')}>
      {fmtPct(rollup.pct)}
      <span className="ml-1.5 text-[11px] text-muted-foreground">{rollup.yes}/{rollup.answered}</span>
    </td>
  );
}

function MinFilter({ label, value, onChange }: { label: string; value: number | null; onChange: (v: number | null) => void }) {
  return (
    <div className="flex items-center gap-1.5">
      <span className="font-semibold text-foreground">{label}</span>
      <div className="flex items-center rounded-full border border-border overflow-hidden" role="group" aria-label={`${label} at least`}>
        {MIN_OPTIONS.map((o) => (
          <button
            key={o.label}
            onClick={() => onChange(o.value)}
            aria-pressed={value === o.value}
            className={`px-2.5 py-1 text-xs font-semibold ${value === o.value ? 'bg-foreground text-background' : 'text-foreground/80 hover:bg-muted'}`}
          >
            {o.label}
          </button>
        ))}
      </div>
    </div>
  );
}

// ─── Scoring scale ──────────────────────────────────────────────────────────

function ScalePanel({ open, onToggle }: { open: boolean; onToggle: () => void }) {
  const [scale, setScale] = useState<HundredQScale | null>(null);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!open || scale) return;
    getHundredQScale().then(setScale).catch(() => setFailed(true));
  }, [open, scale]);

  return (
    <div className="mt-5 rounded-lg border border-border bg-card">
      <button onClick={onToggle} aria-expanded={open} className="w-full flex items-center justify-between px-4 py-3 text-left">
        <span className="text-[14px] font-semibold text-foreground">How it's scored</span>
        <ChevronDown size={16} className={`transition-transform ${open ? 'rotate-180' : ''}`} />
      </button>
      {open && (
        <div className="border-t border-border px-4 py-4 text-[13px]">
          {!scale && !failed && <div className="text-muted-foreground"><Loader2 size={14} className="inline animate-spin mr-1.5" />Loading…</div>}
          {failed && <div className="text-muted-foreground">Couldn't load the scale.</div>}
          {scale && (
            <>
              <div className="grid gap-x-8 gap-y-1.5 sm:grid-cols-2 mb-4 text-foreground/90 leading-relaxed">
                <div>
                  <div className="font-semibold text-foreground mb-1">Each question</div>
                  <ul className="space-y-0.5">
                    {scale.method.answers.map((a) => (
                      <li key={a.state}>
                        <span className="font-semibold">{a.label}</span>
                        {' — '}
                        {a.scores == null ? 'left out of the score' : `counts ${a.scores}`}
                        {a.state === 'insufficient' && ` (a qualitative answer with confidence below ${scale.method.qual_min_confidence.toFixed(1)})`}
                      </li>
                    ))}
                  </ul>
                </div>
                <div>
                  <div className="font-semibold text-foreground mb-1">Scores and tiers</div>
                  <ul className="space-y-0.5">
                    <li>Composite and each pillar: {scale.method.composite}.</li>
                    <li>Active Pass at {fmtPct(scale.method.tiers.active_pass)} or more, On-Deck from {fmtPct(scale.method.tiers.on_deck)}, Cool-off below.</li>
                    <li>Qualitative questions are judged from filings, proxy statements and news, quoting the evidence.</li>
                  </ul>
                </div>
              </div>
              <div className="space-y-3">
                {scale.pillars.map((p) => (
                  <details key={p.pillar} className="group rounded-md border border-border">
                    <summary className="cursor-pointer list-none flex items-center justify-between px-3 py-2">
                      <span className="font-semibold text-foreground">
                        {p.label}
                        {p.qualitative && <span className="ml-2 text-xs font-normal text-muted-foreground">mostly judgement</span>}
                      </span>
                      <span className="text-xs text-muted-foreground">{p.questions.length} questions</span>
                    </summary>
                    <ul className="border-t border-border divide-y divide-border/60">
                      {p.questions.map((q) => (
                        <li key={q.question_id} className="px-3 py-2">
                          <div className="flex items-start justify-between gap-3">
                            <span className="text-foreground">{q.label}</span>
                            <span className="flex-shrink-0 text-[11px] uppercase tracking-wider text-muted-foreground">
                              {q.q_type === 'qual' ? 'judged' : 'computed'}
                            </span>
                          </div>
                          {q.scored ? (
                            q.scale && q.scale !== q.label && (
                              <div className="text-xs text-muted-foreground mt-0.5">
                                {q.q_type === 'qual' ? 'Yes when: ' : 'Test: '}{q.scale.replace(/^Answer true only if /, '')}
                              </div>
                            )
                          ) : (
                            <div className="text-xs text-muted-foreground mt-0.5 italic">Not scored yet{q.not_scored_reason ? `: ${q.not_scored_reason}` : ''}</div>
                          )}
                        </li>
                      ))}
                    </ul>
                  </details>
                ))}
              </div>
            </>
          )}
        </div>
      )}
    </div>
  );
}


// ─── Detail drawer ──────────────────────────────────────────────────────────

const PILLAR_ORDER = ['P1', 'P2', 'P3', 'P4', 'P5', 'P6'];

function TickerDrawer({ ticker, onClose, onRescored }: { ticker: string; onClose: () => void; onRescored: () => void }) {
  const [detail, setDetail] = useState<HundredQTickerResult | null>(null);
  const [history, setHistory] = useState<HundredQTierHistoryRow[]>([]);
  const [loading, setLoading] = useState(true);
  const [rescoring, setRescoring] = useState(false);
  const [expandedPillar, setExpandedPillar] = useState<string | null>(null);

  useEffect(() => {
    setLoading(true);
    Promise.all([getHundredQTicker(ticker), getHundredQTickerHistory(ticker)])
      .then(([d, h]) => { setDetail(d); setHistory(h.history); })
      .catch((e) => toast.error((e as Error).message))
      .finally(() => setLoading(false));
  }, [ticker]);

  const handleRescore = async (forceQual: boolean) => {
    if (rescoring) return;
    setRescoring(true);
    const toastId = toast.loading(forceQual ? 'Rescoring quant + all qualitative questions…' : 'Rescoring quant…', { duration: Infinity });
    try {
      const result = await rescoreHundredQTicker(ticker, { forceQual });
      toast.dismiss(toastId);
      toast.success(`${ticker} rescored — composite ${fmtPct(result.composite_pct)}, tier ${TIER_LABEL[result.tier]}.`);
      setDetail(result);
      onRescored();
    } catch (e) {
      toast.dismiss(toastId);
      toast.error(`Rescore failed: ${(e as Error).message}`);
    } finally {
      setRescoring(false);
    }
  };

  const ledgerByPillar = useMemo(() => {
    const map = new Map<string, HundredQQuestionAnswer[]>();
    for (const qa of detail?.question_ledger ?? []) {
      const list = map.get(qa.pillar) ?? [];
      list.push(qa);
      map.set(qa.pillar, list);
    }
    for (const list of map.values()) list.sort((a, b) => a.question_id.localeCompare(b.question_id, undefined, { numeric: true }));
    return map;
  }, [detail]);

  return (
    <div className="fixed inset-0 z-50 flex justify-end" onClick={onClose}>
      <div className="absolute inset-0 bg-black/40" />
      <div
        className="relative w-full max-w-lg h-full overflow-y-auto bg-background border-l border-border p-5"
        onClick={(e) => e.stopPropagation()}
      >
        {loading && (
          <div className="flex items-center justify-center py-12 text-muted-foreground">
            <Loader2 size={20} className="animate-spin mr-2" /> Loading…
          </div>
        )}

        {!loading && detail && (
          <>
            <div className="flex items-start justify-between mb-3">
              <div>
                <div className="flex items-baseline gap-2">
                  <span className="font-mono text-lg font-bold text-foreground">{detail.ticker}</span>
                  <span className={`px-2 py-0.5 rounded-full text-xs font-semibold ${TIER_TAB_CLS[detail.tier]}`}>
                    {TIER_LABEL[detail.tier]}
                  </span>
                </div>
                <div className="text-xs text-muted-foreground">{detail.name} · {detail.sector ?? '—'}</div>
              </div>
              <button onClick={onClose} className="p-1.5 rounded-full hover:bg-muted" aria-label="Close"><X size={16} /></button>
            </div>

            <div className="flex items-center gap-2 mb-4 flex-wrap">
              <span className={`px-2 py-1 rounded text-xs font-bold font-mono ${compositeColor(detail.composite_pct)}`}>
                composite {fmtPct(detail.composite_pct)}
              </span>
              <span className="px-2 py-1 rounded text-xs font-mono bg-muted text-muted-foreground">quant {fmtPct(detail.quant_composite_pct)}</span>
              <span className="px-2 py-1 rounded text-xs font-mono bg-muted text-muted-foreground">qual {fmtPct(detail.qual_composite_pct)}</span>
            </div>

            {/* Force-rescore actions */}
            <div className="flex items-center gap-2 mb-5">
              <button
                onClick={() => handleRescore(false)}
                disabled={rescoring}
                className="inline-flex items-center gap-1.5 px-3 py-2 text-xs font-semibold rounded-full border border-foreground/40 text-foreground hover:bg-muted disabled:opacity-50"
              >
                {rescoring ? <Loader2 size={13} className="animate-spin" /> : <RefreshCw size={13} />}
                Rescore quant
              </button>
              <button
                onClick={() => handleRescore(true)}
                disabled={rescoring}
                className="inline-flex items-center gap-1.5 px-3 py-2 text-xs font-semibold rounded-full border border-primary/50 text-primary hover:bg-primary/10 disabled:opacity-50"
                title="Re-scores quant AND every registered qualitative question — costs real LLM calls"
              >
                <Sparkles size={13} />
                Full rescore (quant + all qual)
              </button>
            </div>

            {/* Pillar rollups */}
            <div className="space-y-2 mb-5">
              {PILLAR_ORDER.map((pid) => {
                const ps = detail.pillar_scores.find((p) => p.pillar === pid);
                if (!ps) return null;
                const pct = ps.pillar_pct;
                const isOpen = expandedPillar === pid;
                return (
                  <div key={pid} className="border border-border rounded-md overflow-hidden">
                    <button
                      onClick={() => setExpandedPillar(isOpen ? null : pid)}
                      className="w-full flex items-center justify-between px-3 py-2.5 hover:bg-muted/40 text-left"
                    >
                      <span className="text-[13px] font-semibold text-foreground">{ps.label}</span>
                      <span className="flex items-center gap-2">
                        <span className="text-xs text-muted-foreground font-mono" title={ps.questions_insufficient ? `${ps.questions_insufficient} not enough evidence` : undefined}>
                          {ps.questions_yes}/{ps.questions_answered}
                          {ps.questions_insufficient ? <span className="ml-1">· {ps.questions_insufficient} unclear</span> : null}
                        </span>
                        <span className={`px-2 py-0.5 rounded-full text-xs font-bold font-mono ${compositeColor(pct)}`}>{fmtPct(pct)}</span>
                      </span>
                    </button>
                    {isOpen && (
                      <div className="border-t border-border divide-y divide-border/60">
                        {(ledgerByPillar.get(pid) ?? []).map((qa) => (
                          <QuestionRow key={qa.question_id} qa={qa} />
                        ))}
                      </div>
                    )}
                  </div>
                );
              })}
            </div>

            {/* Tier history */}
            {history.length > 0 && (
              <div>
                <div className="text-xs uppercase tracking-wider text-muted-foreground mb-1.5">Tier history</div>
                <ul className="space-y-1.5 text-[12px] text-foreground/80">
                  {history.map((h) => (
                    <li key={h.id} className="flex items-start gap-2">
                      <span className="text-muted-foreground font-mono whitespace-nowrap">{formatRunTime(h.changed_at)}</span>
                      <span>
                        {h.from_tier ? `${TIER_LABEL[h.from_tier as HundredQTier] ?? h.from_tier} → ` : ''}
                        <span className="font-semibold">{TIER_LABEL[h.to_tier as HundredQTier] ?? h.to_tier}</span>
                        {h.reason ? ` (${h.reason})` : ''}
                      </span>
                    </li>
                  ))}
                </ul>
              </div>
            )}
          </>
        )}
      </div>
    </div>
  );
}

function QuestionRow({ qa }: { qa: HundredQQuestionAnswer }) {
  const badgeCls = qa.q_type === 'qual' ? 'bg-primary/15 text-primary' : 'bg-muted text-muted-foreground';
  const insufficient = qa.answer_state === 'insufficient';
  const answerGlyph = insufficient ? '?' : qa.answer == null ? '—' : qa.answer ? '✓' : '✗';
  const answerCls = qa.answer == null ? 'text-muted-foreground' : 'text-content-high';
  return (
    <div className="px-3 py-2.5 group relative">
      <div className="flex items-start justify-between gap-2">
        <div className="flex items-start gap-2 min-w-0">
          <span className={`flex-shrink-0 font-bold text-sm ${answerCls}`}>{answerGlyph}</span>
          <div className="min-w-0">
            <div className="text-[12.5px] text-foreground leading-snug">{qa.label}</div>
            {qa.raw_value && <div className="text-xs text-muted-foreground font-mono mt-0.5">{qa.raw_value}</div>}
            {insufficient && (
              <div className="text-xs text-muted-foreground mt-0.5">
                Not enough evidence, not scored
                {qa.model_answer != null && ` · leaned ${qa.model_answer ? 'yes' : 'no'}`}
                {qa.confidence != null && ` · confidence ${qa.confidence.toFixed(2)}`}
              </div>
            )}
            {!insufficient && qa.q_type === 'qual' && qa.confidence != null && (
              <div className="text-xs text-muted-foreground mt-0.5">Confidence {qa.confidence.toFixed(2)}</div>
            )}
            {qa.q_type === 'qual' && qa.threshold_desc && (
              <div className="text-xs text-foreground/75 mt-0.5">{qa.threshold_desc}</div>
            )}
            {qa.q_type === 'quant' && qa.threshold_desc && qa.answer == null && (
              <div className="text-xs text-muted-foreground/80 italic mt-0.5">{qa.threshold_desc}</div>
            )}
            {qa.rubric && (
              <div className="text-xs text-muted-foreground mt-0.5">Yes when: {qa.rubric.replace(/^Answer true only if /, '')}</div>
            )}
          </div>
        </div>
        <span className={`flex-shrink-0 px-1.5 py-0.5 rounded text-xs font-bold uppercase tracking-wider ${badgeCls}`}>
          {qa.q_type}
        </span>
      </div>
      {qa.evidence.length > 0 && (
        <div className="mt-1.5 ml-6 space-y-1">
          {qa.evidence.slice(0, 2).map((ev, i) => (
            <div key={i} className="text-xs text-muted-foreground/90 border-l-2 border-border pl-2">
              <span className="font-semibold">{ev.source}:</span> "{ev.quote}"
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
