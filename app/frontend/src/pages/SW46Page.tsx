/**
 * SW46Page.tsx
 * =============
 * SW50 — replication of Michael Burry's Cassandra Unchained / Scion screen,
 * updated to the method he published on 3 Dec 2026 and his ranking of 12 Dec 2026 (67 covered names, including
 * "the Generals"; the 12 Dec set adds JDL, Meituan, Tencent, Xiaomi, BYD, SLM and Nike, with his IV at 8% and
 * implied return; owner Excel ranking sheet, 2026-12-15).
 *
 * Layout:
 *   - Summary bar (pooled ΔE, names, published as-of date) with refresh
 *   - Search box + AICT filter chips + Generals toggle
 *   - Rank-by chips
 *   - Ranked table: ours beside his published row; row click → detail drawer
 *   - Footnotes from the published material
 *
 * Design rules: monochrome. Green and red belong to price change only, so the
 * published P/IV15 and score colour bands are carried by prominence
 * (rankTone / emphasisTone from lib/semanticColors), never by hue.
 */

import { useCallback, useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  getSW46Cohort, refreshSW46, normaliseTATier,
  type SW46Cohort, type SW46TickerResult, type AICTTier,
} from '@/lib/api';
import { ArrowLeft, RefreshCw, Loader2, AlertTriangle, X, Search } from 'lucide-react';
import { toast } from 'sonner';
import { PageContainer } from '@/components/layout/PageContainer';
import { badgeTone, emphasisTone, rankTone } from '@/lib/semanticColors';


// ─── Formatters ────────────────────────────────────────────────────────────

const fmtPct = (v: number | null | undefined, digits = 1): string =>
  v == null || Number.isNaN(v) ? '—' : `${(v * 100).toFixed(digits)}%`;

const fmtNum = (v: number | null | undefined, digits = 2): string =>
  v == null || Number.isNaN(v) ? '—' : v.toFixed(digits);

const CCY_PREFIX: Record<string, string> = { USD: '$', AUD: 'A$', EUR: '€', HKD: 'HK$', GBP: '£' };
const ccyPrefix = (ccy?: string | null): string => CCY_PREFIX[(ccy ?? 'USD').toUpperCase()] ?? `${ccy} `;

const fmtMoney = (v: number | null | undefined, ccy?: string | null): string => {
  if (v == null) return '—';
  const p = ccyPrefix(ccy);
  const sign = v < 0 ? '−' : '';
  const a = Math.abs(v);
  if (a >= 1e12) return `${sign}${p}${(a / 1e12).toFixed(2)}T`;
  if (a >= 1e9)  return `${sign}${p}${(a / 1e9).toFixed(2)}B`;
  if (a >= 1e6)  return `${sign}${p}${(a / 1e6).toFixed(1)}M`;
  return `${sign}${p}${a.toFixed(0)}`;
};

/** Per-share price in its listing currency; negatives keep their sign. */
const fmtPrice = (v: number | null | undefined, ccy?: string | null): string => {
  if (v == null) return '—';
  const sign = v < 0 ? '−' : '';
  return `${sign}${ccyPrefix(ccy)}${Math.abs(v).toFixed(2)}`;
};

/** His implied long-run return: a percentage, or the published note ("n.m.", "<3.5%"). */
function fmtPubIvb(pub: { implied_return?: number | null; implied_return_note?: string | null } | null | undefined): string {
  if (!pub) return '—';
  if (pub.implied_return != null) return `${(pub.implied_return * 100).toFixed(1)}%`;
  return pub.implied_return_note ?? '—';
}

/** P/IV15 with the published "neg." convention for a negative IV15. */
const fmtPIV = (p: number | null | undefined, ivNegative: boolean): string => {
  if (ivNegative) return 'neg.';
  return p == null ? '—' : `${p.toFixed(2)}×`;
};

const formatRunTime = (iso: string | null): string => {
  if (!iso) return 'never run';
  try {
    const d = new Date(iso);
    return d.toLocaleString(undefined, {
      month: 'short', day: 'numeric', year: 'numeric',
      hour: 'numeric', minute: '2-digit',
    });
  } catch { return iso; }
};

const formatDate = (iso: string | null | undefined): string => {
  if (!iso) return '—';
  try {
    return new Date(`${iso}T00:00:00`).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
  } catch { return iso; }
};


// ─── Bands (published layout, monochrome) ──────────────────────────────────

/** P/IV15 bands from the published table: below 1× / 1–2× / 2–5× / 5×+ or
 * negative IV15. Prominence, not hue: cheapest reads loudest. */
function pivBand(p: number | null | undefined, ivNegative: boolean): string {
  if (ivNegative) return rankTone(3);
  if (p == null) return '';
  if (p < 1) return rankTone(0);
  if (p < 2) return '';
  if (p < 5) return rankTone(2);
  return rankTone(3);
}

/** Score bands from the published table: 55+ / 20–55 / below 20. */
function scoreBand(score: number | null | undefined): string {
  if (score == null) return '';
  if (score >= 55) return rankTone(0);
  if (score >= 20) return rankTone(2);
  return rankTone(3);
}

const AICT_TONE: Record<AICTTier, string> = {
  Fortress: badgeTone('solid'),
  Castle:   badgeTone('outline'),
  Chapel:   rankTone(2),
  Stone:    badgeTone('subtle'),
  Wood:     `${badgeTone('subtle')} line-through`,
};

const TA_TONE: Record<'NOT-TT' | 'NEAR-TT' | 'TT' | 'N/A', string> = {
  'NOT-TT':  badgeTone('outline'),
  'NEAR-TT': rankTone(2),
  'TT':      badgeTone('solid'),
  'N/A':     badgeTone('subtle'),
};

function verdictLabel(score: number): string {
  if (score >= 60) return 'Fat Pitch';
  if (score >= 45) return 'Watch';
  if (score >= 25) return 'Not Close';
  if (score >= 10) return 'Avoid';
  return 'Stay Away';
}


// ─── Sort dimensions ───────────────────────────────────────────────────────

type RankKey =
  | 'composite' | 'published' | 'shareholder' | 'quality' | 'valuation'
  | 'delta_e' | 'roic' | 'p_iv15' | 'ivb';

const RANK_DEFS: { id: RankKey; label: string; tooltip: string; asc: boolean }[] = [
  { id: 'composite',   label: 'Ours',        tooltip: 'Our 100-pt composite score',                         asc: false },
  { id: 'published',   label: 'Published',   tooltip: 'His published rank (as-of date in the summary bar)', asc: true  },
  { id: 'ivb',         label: 'IVB',         tooltip: 'Implied LT return at current price (higher = better)', asc: false },
  { id: 'shareholder', label: 'Shareholder', tooltip: 'Shareholder bucket (30) — TA tier · ΔE · SBC trend', asc: false },
  { id: 'quality',     label: 'Quality',     tooltip: 'Quality bucket (35) — AICT · ROIC · growth',        asc: false },
  { id: 'valuation',   label: 'Valuation',   tooltip: 'Valuation bucket (35) — P/IV15 brackets',           asc: false },
  { id: 'delta_e',     label: 'ΔE',          tooltip: 'Pooled ΔE = ΣOE / ΣN',                               asc: false },
  { id: 'roic',        label: 'ROIC',        tooltip: 'Fully adjusted ROIC',                               asc: false },
  { id: 'p_iv15',      label: 'P/IV15',      tooltip: 'Price / IV15 (cheapest first; negative IV15 last)', asc: true  },
];

const AICT_FILTERS: Array<AICTTier | 'All'> = ['All', 'Fortress', 'Castle', 'Chapel', 'Stone', 'Wood'];

function rankValue(row: SW46TickerResult, key: RankKey): number {
  switch (key) {
    case 'composite':   return row.composite.total          ?? -999;
    case 'published':   return row.published?.rank          ?? 999;
    case 'shareholder': return row.composite.shareholder_bucket ?? -999;
    case 'quality':     return row.composite.quality_bucket  ?? -999;
    case 'valuation':   return row.composite.valuation_bucket ?? -999;
    case 'delta_e':     return row.tragic_algebra.pooled_delta_e ?? -999;
    case 'roic':        return row.roic.roic                 ?? -999;
    case 'p_iv15':      return row.composite.p_iv15          ?? 9999;
    case 'ivb':         return row.ivb_pct                   ?? -999;
  }
}

const isIvNegative = (r: SW46TickerResult): boolean =>
  r.composite.iv15_negative ?? (r.iv15.iv15_per_share != null && r.iv15.iv15_per_share <= 0);

/** IV15 N/A: pooled ΔE undefined (fewer than 4 profitable years). Labelled,
 * scores no valuation points, never ranked as bottom on P/IV15. */
const isIvNA = (r: SW46TickerResult): boolean =>
  r.composite.iv15_na ?? (r.iv15.iv15_per_share == null && r.iv15.na_reason != null);

const fmtIV = (r: SW46TickerResult, ccy: string): string =>
  isIvNA(r) ? 'N/A' : fmtPrice(r.iv15.iv15_per_share, ccy);


// ─── Generals marker ───────────────────────────────────────────────────────

/** Hollow ring beside a General (a large cap), as in the published table;
 * the name itself is italic. Monochrome. */
function GeneralMark({ onMap }: { onMap?: boolean }) {
  return (
    <span
      className="inline-block w-2 h-2 rounded-full border border-content-high align-middle ml-1"
      title={onMap ? 'General (large cap), also on the main map' : 'General (large cap)'}
      aria-label={onMap ? 'General, also on the main map' : 'General'}
    />
  );
}


// ─── Main page ─────────────────────────────────────────────────────────────

export function SW46Page() {
  const navigate = useNavigate();

  const [cohort, setCohort]   = useState<SW46Cohort | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  // Default to our composite (owner, 2026-12-05); his published rank stays
  // as a column and a sort option.
  const [rankBy, setRankBy]   = useState<RankKey>('composite');
  const [aictFilter, setAictFilter] = useState<AICTTier | 'All'>('All');
  const [generalsOnly, setGeneralsOnly] = useState(false);
  const [search, setSearch]   = useState('');
  const [selected, setSelected] = useState<SW46TickerResult | null>(null);

  const load = useCallback(async () => {
    setLoading(true);
    try {
      const c = await getSW46Cohort();
      setCohort(c);
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const handleRefresh = async () => {
    setRefreshing(true);
    toast.info('Refreshing SW50 — 60 names, this takes several minutes.');
    try {
      await refreshSW46({ historyYears: 10 });
      await load();
      toast.success('SW50 refreshed.');
    } catch (e) {
      toast.error((e as Error).message);
    } finally {
      setRefreshing(false);
    }
  };

  const rows = useMemo(() => {
    if (!cohort?.results) return [];
    const asc = RANK_DEFS.find((r) => r.id === rankBy)?.asc ?? false;
    const q = search.trim().toUpperCase();
    return cohort.results
      .filter((r) => aictFilter === 'All' ? true : r.aict.tier === aictFilter)
      .filter((r) => !generalsOnly || r.general)
      .filter((r) => !q || r.ticker.includes(q) || r.name.toUpperCase().includes(q))
      .slice()
      .sort((a, b) => {
        const av = rankValue(a, rankBy);
        const bv = rankValue(b, rankBy);
        return asc ? av - bv : bv - av;
      });
  }, [cohort, rankBy, aictFilter, generalsOnly, search]);

  const activeRank = RANK_DEFS.find((r) => r.id === rankBy)!;
  const legacy = cohort?.method_version === 'legacy';

  return (
    <PageContainer size="wide">
        <div className="flex items-center gap-3 mb-2">
          <button
            onClick={() => navigate('/research-ideas')}
            className="p-1 rounded hover:bg-muted text-muted-foreground"
            aria-label="Back to ideas"
          >
            <ArrowLeft size={18} />
          </button>
          <h1 className="text-xl font-bold text-foreground">SW50 — Burry Screener</h1>
        </div>
        <p className="text-xs text-muted-foreground mb-4 ml-7">
          Our replication of the Cassandra Unchained / Scion method · Tragic Algebra · fully adjusted ROIC · AICT · IV15 ·
          his published figures shown alongside for comparison
        </p>

        <div className="flex flex-wrap items-center gap-4 mb-3 p-3 rounded-md border border-border bg-card">
          <Stat label="Pooled ΔE (USD names)" value={cohort?.cohort_pooled_delta_e != null ? `${(cohort.cohort_pooled_delta_e * 100).toFixed(1)}%` : '—'} />
          <Stat label="Names" value={String(cohort?.ticker_count ?? 0)} />
          {cohort?.failed_tickers && cohort.failed_tickers.length > 0 && (
            <Stat
              label="Failed"
              value={String(cohort.failed_tickers.length)}
              tone="warn"
              title={cohort.failed_tickers.map((f) => `${f.ticker}: ${f.reason}`).join('\n')}
            />
          )}
          <Stat label="Our run" value={formatRunTime(cohort?.created_at ?? null)} mono={false} />
          <Stat label="Published as of" value={formatDate(cohort?.anchor_as_of)} mono={false} />
          <div className="ml-auto">
            <button
              onClick={handleRefresh}
              disabled={refreshing}
              className="inline-flex items-center gap-2 px-3 py-2 rounded-md bg-primary text-primary-foreground text-sm font-medium hover:opacity-90 disabled:opacity-50"
            >
              {refreshing ? <Loader2 size={14} className="animate-spin" /> : <RefreshCw size={14} />}
              {refreshing ? 'Running…' : 'Refresh'}
            </button>
          </div>
        </div>

        {legacy && (
          <div className={`mb-3 p-2 rounded-md text-xs flex items-center gap-2 ${alertBox}`}>
            <AlertTriangle size={14} className="text-warning flex-shrink-0" />
            The stored run predates the December 2026 method (old universe, Method E SBC cost). Refresh to rebuild it.
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2 mb-2">
          <div className="relative flex-1 min-w-[180px] max-w-xs">
            <Search size={14} className="absolute left-2 top-1/2 -translate-y-1/2 text-muted-foreground" />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="Filter by ticker or name"
              className="w-full pl-7 pr-2 py-1.5 text-xs rounded-md border border-border bg-card focus:outline-none focus:ring-1 focus:ring-primary"
            />
          </div>
          <button
            onClick={() => setGeneralsOnly((v) => !v)}
            className={`px-2 py-1 text-xs font-semibold rounded-md border transition-colors ${
              generalsOnly ? 'bg-primary text-primary-foreground border-primary' : 'bg-card text-muted-foreground border-border hover:bg-muted'
            }`}
            title="Show only the Generals (large caps)"
          >
            Generals <GeneralMark />
          </button>
          <div className="flex flex-wrap items-center gap-1 ml-auto">
            <span className="text-xs uppercase tracking-wider text-muted-foreground mr-1">AICT</span>
            {AICT_FILTERS.map((t) => (
              <button
                key={t}
                onClick={() => setAictFilter(t)}
                className={`px-2 py-1 text-xs font-semibold rounded-md border transition-colors ${
                  aictFilter === t
                    ? 'bg-primary text-primary-foreground border-primary'
                    : 'bg-card text-muted-foreground border-border hover:bg-muted'
                }`}
              >
                {t}
              </button>
            ))}
          </div>
        </div>

        <div className="flex items-center gap-2 mb-3 overflow-x-auto pb-1">
          <span className="text-xs uppercase tracking-wider text-muted-foreground flex-shrink-0">Rank by</span>
          {RANK_DEFS.map((r) => (
            <button
              key={r.id}
              onClick={() => setRankBy(r.id)}
              title={r.tooltip}
              className={`px-3 py-1 text-xs font-semibold rounded-full border whitespace-nowrap transition-colors ${
                rankBy === r.id
                  ? 'bg-primary text-primary-foreground border-primary'
                  : 'bg-card text-foreground border-border hover:bg-muted'
              }`}
            >
              {r.label}
            </button>
          ))}
        </div>

        {loading && (
          <div className="flex items-center justify-center py-12 text-muted-foreground">
            <Loader2 size={20} className="animate-spin mr-2" />
            Loading SW50…
          </div>
        )}

        {!loading && (!cohort || cohort.results.length === 0) && !refreshing && (
          <div className="p-6 border border-dashed border-border rounded-md text-center">
            <AlertTriangle className="mx-auto mb-2 text-warning" size={20} />
            <p className="text-sm text-muted-foreground">No SW50 run yet. Click <strong>Refresh</strong> to run the first one.</p>
          </div>
        )}

        {!loading && cohort && rows.length === 0 && cohort.results.length > 0 && (
          <div className="p-4 text-center text-xs text-muted-foreground border border-dashed border-border rounded-md">
            No names match your filters.
          </div>
        )}

        {!loading && cohort && rows.length > 0 && (
          <div className="overflow-x-auto border border-border rounded-md bg-card">
            <table className="w-full text-xs font-mono">
              <thead className="bg-muted/40 text-left text-muted-foreground">
                <tr>
                  <th className="px-2 py-2 w-10 text-right">#</th>
                  <th className="px-2 py-2">Ticker</th>
                  <th className="px-2 py-2">AICT</th>
                  <th className="px-2 py-2">TA</th>
                  <th className="px-2 py-2 text-right text-foreground">Score</th>
                  <th className="px-2 py-2">Verdict</th>
                  <th className="px-2 py-2 text-right">Price</th>
                  <th className="px-2 py-2 text-right">IV15</th>
                  <th className="px-2 py-2 text-right">P/IV15</th>
                  <th className="px-2 py-2 text-right" title="Implied LT return at current price">IVB</th>
                  <th className="px-2 py-2 text-right">ΔE</th>
                  <th className="px-2 py-2 text-right">ROIC</th>
                  <th className="px-2 py-2 text-right border-l border-border" title="His published rank">Pub #</th>
                  <th className="px-2 py-2" title="His chart tier; ◆ = differs from our tier (ours follows the written AICT definitions)">Pub tier</th>
                  <th className="px-2 py-2 text-right" title="His published IV15">Pub IV15</th>
                  <th className="px-2 py-2 text-right" title="His published P/IV15">Pub P/IV15</th>
                  <th className="px-2 py-2 text-right" title="His implied long-run return at the price (compare our IVB)">Pub IVB</th>
                  <th className="px-2 py-2 text-right" title="His published score">Pub score</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => {
                  const ivNeg = isIvNegative(r);
                  const ccy = r.currency ?? 'USD';
                  const pub = r.published;
                  const pubNeg = pub?.iv15 != null && pub.iv15 <= 0;
                  const ta = normaliseTATier(r.tragic_algebra.ta_tier);
                  return (
                    <tr
                      key={r.ticker}
                      onClick={() => setSelected(r)}
                      className="border-t border-border hover:bg-muted/30 cursor-pointer"
                    >
                      <td className="px-2 py-1.5 text-right text-muted-foreground">{r.rank ?? '—'}</td>
                      <td className="px-2 py-1.5">
                        <div className={`font-bold text-foreground ${r.general ? 'italic' : ''}`}>
                          {r.ticker}{r.general && <GeneralMark onMap={r.on_map} />}
                        </div>
                        <div className={`text-xs text-muted-foreground truncate max-w-[140px] ${r.general ? 'italic' : ''}`}>{r.name}</div>
                      </td>
                      <td className="px-2 py-1.5">
                        <span className={`px-1.5 py-0.5 rounded text-xs ${AICT_TONE[r.aict.tier]}`}>{r.aict.tier}</span>
                      </td>
                      <td className="px-2 py-1.5">
                        <span className={`px-1.5 py-0.5 rounded text-xs ${TA_TONE[ta]}`}>{ta}</span>
                      </td>
                      <td className="px-2 py-1.5 text-right" title={r.justification ?? ''}>
                        <span className={`px-1.5 py-0.5 rounded ${scoreBand(r.composite.total)}`}>{r.composite.total.toFixed(1)}</span>
                      </td>
                      <td className="px-2 py-1.5 text-muted-foreground" title={r.justification ?? ''}>{verdictLabel(r.composite.total)}</td>
                      <td className="px-2 py-1.5 text-right">{fmtPrice(r.price, ccy)}</td>
                      <td className="px-2 py-1.5 text-right" title={r.iv15.na_reason ?? ''}>{fmtIV(r, ccy)}</td>
                      <td className="px-2 py-1.5 text-right">
                        {isIvNA(r)
                          ? <span className={`px-1.5 py-0.5 rounded ${badgeTone('subtle')}`} title={r.iv15.na_reason ?? ''}>N/A</span>
                          : <span className={`px-1.5 py-0.5 rounded ${pivBand(r.composite.p_iv15, ivNeg)}`}>{fmtPIV(r.composite.p_iv15, ivNeg)}</span>}
                      </td>
                      <td className="px-2 py-1.5 text-right">{r.ivb_pct == null ? '—' : `${(r.ivb_pct * 100).toFixed(1)}%`}</td>
                      <td className="px-2 py-1.5 text-right">{fmtPct(r.tragic_algebra.pooled_delta_e)}</td>
                      <td className="px-2 py-1.5 text-right">{fmtPct(r.roic.roic)}</td>
                      <td className="px-2 py-1.5 text-right border-l border-border text-muted-foreground">{pub?.rank ?? '—'}</td>
                      <td className="px-2 py-1.5 text-muted-foreground whitespace-nowrap"
                          title={r.aict.differs_from_published ? `Differs from published: his chart ${r.aict.published_tier}, ours ${r.aict.tier} by the written definition` : ''}>
                        {r.aict.published_tier ?? pub?.tier ?? '—'}
                        {r.aict.differs_from_published && <span className="ml-1 text-foreground" aria-label="differs from published">◆</span>}
                      </td>
                      <td className="px-2 py-1.5 text-right text-muted-foreground">{fmtPrice(pub?.iv15, pub?.currency)}</td>
                      <td className="px-2 py-1.5 text-right">
                        {pub ? <span className={`px-1.5 py-0.5 rounded ${pivBand(pub.p_iv15, pubNeg)}`}>{fmtPIV(pub.p_iv15, pubNeg)}</span> : '—'}
                      </td>
                      <td className="px-2 py-1.5 text-right text-muted-foreground">{fmtPubIvb(pub)}</td>
                      <td className="px-2 py-1.5 text-right">
                        {pub?.score != null ? <span className={`px-1.5 py-0.5 rounded ${scoreBand(pub.score)}`}>{pub.score.toFixed(1)}</span> : '—'}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
            <div className="px-3 py-2 text-xs text-muted-foreground border-t border-border">
              Showing <strong className="text-foreground">{rows.length}</strong> of {cohort.ticker_count} ·
              ranked by <strong className="text-foreground">{activeRank.label}</strong> ({activeRank.asc ? 'asc' : 'desc'}) ·
              click any row for the Tragic Algebra / ROIC / IV15 breakdown
            </div>
            <Legend footnotes={cohort.anchor_footnotes ?? []} asOf={cohort.anchor_as_of ?? null} />
          </div>
        )}

      {selected && (
        <DetailDrawer ticker={selected} onClose={() => setSelected(null)} />
      )}
    </PageContainer>
  );
}

const alertBox = 'bg-surface-2 border border-[var(--hairline)] text-content-high';


// ─── Legend + footnotes ────────────────────────────────────────────────────

function Legend({ footnotes, asOf }: { footnotes: string[]; asOf: string | null }) {
  return (
    <div className="px-3 py-2 text-xs text-muted-foreground border-t border-border leading-relaxed space-y-2">
      <div className="flex flex-wrap gap-x-4 gap-y-1.5 items-center">
        <span className="font-semibold text-foreground">P/IV15</span>
        <span className={`px-1.5 py-0.5 rounded ${pivBand(0.9, false)}`}>below 1×</span>
        <span className="px-1.5 py-0.5 rounded">1–2×</span>
        <span className={`px-1.5 py-0.5 rounded ${pivBand(3, false)}`}>2–5×</span>
        <span className={`px-1.5 py-0.5 rounded ${pivBand(6, false)}`}>5×+ or neg.</span>
        <span className="font-semibold text-foreground ml-4">Score</span>
        <span className={`px-1.5 py-0.5 rounded ${scoreBand(60)}`}>55+</span>
        <span className={`px-1.5 py-0.5 rounded ${scoreBand(30)}`}>20–55</span>
        <span className={`px-1.5 py-0.5 rounded ${scoreBand(5)}`}>below 20</span>
        <span className="ml-4 italic text-foreground">Italic <GeneralMark /></span>
        <span>= one of the Generals (large caps)</span>
      </div>
      <div>
        <span className="font-semibold text-foreground">AICT</span> — AI Competitive Threat, best to worst:
        <span className={`ml-2 px-1.5 py-0.5 rounded ${AICT_TONE.Fortress}`}>Fortress</span>
        <span className={`ml-1 px-1.5 py-0.5 rounded ${AICT_TONE.Castle}`}>Castle</span>
        <span className={`ml-1 px-1.5 py-0.5 rounded ${AICT_TONE.Chapel}`}>Chapel</span>
        <span className={`ml-1 px-1.5 py-0.5 rounded ${AICT_TONE.Stone}`}>Stone</span>
        <span className={`ml-1 px-1.5 py-0.5 rounded ${AICT_TONE.Wood}`}>Wood</span>
        <span className="ml-2">Borrowed AI cannot reach Chapel. AICT sets the valuation factors; Tragic Algebra sets owners' earnings; the two do not influence each other.</span>
      </div>
      <div>
        <span className="font-semibold text-foreground">Tragic Algebra</span> — Ω = C + V. C is Cash Wage Cost: “wages paid in cash, net of cash received
        from options and ESPP proceeds” (C = Cw − Ce; Cw = cash paid on equity awards through net-settlement tax withholding, Ce = option and ESPP proceeds);
        V = shares issued to employees × fair value at issuance. OE = N + G − Ω, ΔE = OE / N, pooled over 4–11 profitable years (loss years are left out;
        fewer than 4 profitable years makes ΔE and IV15 N/A, which scores no valuation points rather than a penalty).
        <span className={`ml-2 px-1.5 py-0.5 rounded ${TA_TONE['NOT-TT']}`}>NOT-TT</span> ΔE ≥ 85%
        <span className={`ml-2 px-1.5 py-0.5 rounded ${TA_TONE['NEAR-TT']}`}>NEAR-TT</span> 60–85%
        <span className={`ml-2 px-1.5 py-0.5 rounded ${TA_TONE.TT}`}>TT</span> below 60%
        <span className={`ml-2 px-1.5 py-0.5 rounded ${TA_TONE['N/A']}`}>N/A</span> losses or short history
        <span className="ml-1">(cut-offs are ours; the published material names the classes only)</span>
      </div>
      <div>
        Prices and IV15 are in the listing currency (Temple &amp; Webster in A$, LVMH in €). Negative IV15 is shown as negative and its P/IV15 as “neg.”.
        Published columns are his figures as of {formatDate(asOf)}; our score uses our own 100-point composite.
        Our AICT tier follows the written definitions; ◆ marks a name where his chart tier differs.
      </div>
      <div>
        <span className="font-semibold text-foreground">Forensic capital</span> — server and network equipment depreciated over at most 4 years;
        construction in progress charged over the life of the asset class it goes into; purchase commitments, finance leases and leases signed but not yet
        commenced count as capital. Operating leases already in service are left out of capital (unchanged treatment). Customer float is shown but kept out of
        the ROIC base. A heavy capital-cycle phase (capex well above D&amp;A, above its own history, and at least 8% of revenue) fades growth and
        ROIC toward the cost of capital in IV15. Where ROIC cannot cap growth (zero or below, not computable, or above 200%) stage-1 growth is
        held at the terminal rate.
      </div>
      {footnotes.length > 0 && (
        <ul className="list-disc ml-4">
          {footnotes.map((f) => <li key={f}>{f}</li>)}
        </ul>
      )}
    </div>
  );
}


// ─── Small summary chip ────────────────────────────────────────────────────

function Stat({ label, value, tone, mono = true, title }: { label: string; value: string; tone?: 'warn'; mono?: boolean; title?: string }) {
  const valueColor = tone === 'warn' ? 'text-warning' : 'text-foreground';
  const labelColor = tone === 'warn' ? 'text-warning' : 'text-muted-foreground';
  return (
    <div className="flex flex-col" title={title}>
      <span className={`text-xs uppercase tracking-wider ${labelColor}`}>{label}</span>
      <span className={`${mono ? 'font-mono' : ''} text-sm font-bold ${valueColor}`}>{value}</span>
    </div>
  );
}


// ─── Detail drawer ─────────────────────────────────────────────────────────

const OTHER_CAPITAL_LABEL: Record<string, string> = {
  purchase_obligations: '+ Purchase obligations',
  restricted_cash: '+ Restricted cash',
  crypto_assets: '+ Crypto investments',
  customer_float: '+ Customer float',
  loans_held_for_settlement: '+ Loans held for settlement',
  leases_not_commenced: '+ Leases signed, not yet commenced',
  restricted_cash_customer_funds: '+ Restricted cash (customer funds)',
};

const PHASE_LABEL: Record<string, string> = {
  heavy: 'Heavy investment (faded)',
  elevated: 'Elevated',
  normal: 'Normal',
  harvest: 'Harvest',
  'n/a': 'n/a',
};

/** Forensic capital layer + capital-cycle signal (owner decision 3). */
function ForensicSection({ ticker, ccy }: { ticker: SW46TickerResult; ccy: string }) {
  const f = ticker.roic.forensic ?? {};
  const cy = ticker.capital_cycle;
  if (!cy && Object.keys(f).length === 0) return null;
  const ratio = (v: number | null | undefined) => (v == null ? '—' : `${v.toFixed(2)}×`);
  return (
    <section>
      <h2 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground mb-2">Forensic capital · capital cycle</h2>
      <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
        <KV label="Disclosed server life" value={f.server_life == null ? '—' : `${f.server_life} yrs (cap 4)`} />
        <KV label="Server / network gross" value={fmtMoney(f.server_gross ?? null, ccy)} />
        <KV label="Server-life cap charge (pre-tax)" value={fmtMoney(f.server_cap_charge ?? null, ccy)} />
        <KV label="Construction in progress" value={fmtMoney(f.cip ?? null, ccy)} />
        <KV label="CIP charge (pre-tax)" value={fmtMoney(f.cip_charge ?? null, ccy)} />
        {f.cip_charge_published_basis != null && (
          <KV label="CIP charge, his basis" value={fmtMoney(f.cip_charge_published_basis, ccy)} />
        )}
        <KV label="Leases not yet commenced" value={fmtMoney(f.leases_not_commenced ?? null, ccy)} />
        <KV label="Purchase commitments type" value={String(f.purchase_obligation_type ?? ticker.roic.purchase_obligation_type ?? '—')} />
        {cy && (
          <>
            <KV label="Capital-cycle phase" value={PHASE_LABEL[cy.phase] ?? cy.phase} highlight />
            <KV label="Capex / D&A" value={ratio(cy.intensity)} />
            <KV label="Own prior 5-yr median" value={ratio(cy.own_median_intensity)} />
            <KV label="Net PP&E growth" value={fmtPct(cy.ppe_growth)} />
            <KV label={`Sector median${cy.sector ? ` (${cy.sector})` : ''}`} value={`${ratio(cy.sector_median_intensity)}${cy.sector_peers ? ` · ${cy.sector_peers} names` : ''}`} />
            <KV label="Fade target (cost of capital)" value={fmtPct(cy.cost_of_capital)} />
          </>
        )}
      </div>
      {f.available === false && (
        <p className="text-xs text-muted-foreground mt-2">No US 10-K XBRL detail for this listing; forensic items not applied.</p>
      )}
      {(f.notes ?? []).length > 0 && (
        <ul className="text-xs text-muted-foreground mt-2 list-disc ml-4">
          {(f.notes ?? []).map((n) => <li key={n}>{n}</li>)}
        </ul>
      )}
    </section>
  );
}

const OTHER_EXPENSE_LABEL: Record<string, string> = {
  normalised_tax: '− Normalised tax',
  forensic_depreciation: '− Forensic depreciation',
  forensic_amortisation: '− Forensic amortisation',
  cyclical_adjustment: '− Cyclical adjustment',
};

function DetailDrawer({ ticker, onClose }: { ticker: SW46TickerResult; onClose: () => void }) {
  const ccy = ticker.currency ?? 'USD';
  const ta = ticker.tragic_algebra;
  const taTier = normaliseTATier(ta.ta_tier);
  const ivNeg = isIvNegative(ticker);
  const pub = ticker.published;
  const isNewMethod = ta.window_years != null;
  return (
    <div className="fixed inset-0 z-[80] flex" onClick={onClose}>
      <div className="absolute inset-0 bg-black/60 animate-in fade-in duration-150" />
      <div
        className="ml-auto relative h-full w-full max-w-2xl bg-background border-l border-border shadow-2xl overflow-y-auto animate-in slide-in-from-right duration-200"
        onClick={(e) => e.stopPropagation()}
      >
        <div
          className="sticky top-0 bg-background border-b border-border px-4 pb-3 z-10"
          style={{ paddingTop: 'calc(env(safe-area-inset-top, 0px) + 12px)' }}
        >
          <div className="flex items-start justify-between">
            <div className="flex-1">
              <div className="flex items-baseline gap-2">
                <span className={`text-lg font-bold text-foreground ${ticker.general ? 'italic' : ''}`}>
                  {ticker.ticker}{ticker.general && <GeneralMark onMap={ticker.on_map} />}
                </span>
                <span className="text-sm text-muted-foreground">{ticker.name}</span>
                {ticker.rank && (
                  <span className="text-xs text-muted-foreground ml-auto">SW50 #{ticker.rank}{pub?.rank ? ` · published #${pub.rank}` : ''}</span>
                )}
              </div>
              <div className="flex items-center gap-2 mt-1 flex-wrap">
                <span className={`px-1.5 py-0.5 rounded text-xs ${AICT_TONE[ticker.aict.tier]}`}>AICT · {ticker.aict.tier}</span>
                <span className={`px-1.5 py-0.5 rounded text-xs ${TA_TONE[taTier]}`}>TA · {taTier}</span>
                <span className="text-xs text-muted-foreground">Score <strong className="text-foreground">{ticker.composite.total.toFixed(1)}</strong> / 100</span>
                {ticker.ivb_pct != null && (
                  <span className="text-xs text-muted-foreground">IVB <strong className="text-foreground">{(ticker.ivb_pct * 100).toFixed(1)}%</strong></span>
                )}
              </div>
            </div>
            <button
              onClick={onClose}
              className="p-2 rounded-full hover:bg-muted ml-2 flex-shrink-0 -mt-1 -mr-1 bg-muted/30"
              aria-label="Close detail"
            >
              <X size={20} className="text-foreground" />
            </button>
          </div>
          {ticker.justification && (
            <p className="mt-2 text-xs text-foreground/90 leading-relaxed italic">{ticker.justification}</p>
          )}
        </div>

        <div className="p-4 space-y-6">

          {pub && (
            <section>
              <h2 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground mb-2">Ours vs published ({formatDate(pub.as_of)})</h2>
              <div className="grid grid-cols-3 gap-x-4 gap-y-1 text-xs font-mono">
                <div className="text-muted-foreground" />
                <div className="text-right text-muted-foreground">Ours</div>
                <div className="text-right text-muted-foreground">Published</div>
                <div className="text-muted-foreground">Tier</div>
                <div className="text-right">{ticker.aict.tier}{ticker.aict.differs_from_published ? ' ◆' : ''}</div>
                <div className="text-right">{ticker.aict.published_tier ?? pub.tier ?? '—'}{pub.tier_read_confidence === 'low' ? ' (read uncertain)' : ''}</div>
                <div className="text-muted-foreground">Price</div>
                <div className="text-right">{fmtPrice(ticker.price, ccy)}</div>
                <div className="text-right">{fmtPrice(pub.price, pub.currency)}</div>
                <div className="text-muted-foreground">IV15</div>
                <div className="text-right font-bold">{fmtIV(ticker, ccy)}</div>
                <div className="text-right font-bold">{fmtPrice(pub.iv15, pub.currency)}</div>
                <div className="text-muted-foreground">P/IV15</div>
                <div className="text-right">{isIvNA(ticker) ? 'N/A' : fmtPIV(ticker.composite.p_iv15, ivNeg)}</div>
                <div className="text-right">{fmtPIV(pub.p_iv15, pub.iv15 != null && pub.iv15 <= 0)}</div>
                <div className="text-muted-foreground">Score</div>
                <div className="text-right">{ticker.composite.total.toFixed(1)}</div>
                <div className="text-right">{pub.score?.toFixed(1) ?? '—'}</div>
                <div className="text-muted-foreground">Implied return</div>
                <div className="text-right">{ticker.ivb_pct == null ? '—' : `${(ticker.ivb_pct * 100).toFixed(1)}%`}</div>
                <div className="text-right">{fmtPubIvb(pub)}</div>
                {pub.iv8 != null && (
                  <>
                    <div className="text-muted-foreground">IV at 8%</div>
                    <div className="text-right text-muted-foreground">—</div>
                    <div className="text-right">{fmtPrice(pub.iv8, pub.currency)}</div>
                  </>
                )}
                {pub.rank_prev != null && (
                  <>
                    <div className="text-muted-foreground">Rank (previous)</div>
                    <div className="text-right text-muted-foreground">—</div>
                    <div className="text-right">#{pub.rank ?? '—'} (was #{pub.rank_prev})</div>
                  </>
                )}
              </div>
            </section>
          )}

          {(ticker.aict.rationale || ticker.aict.rule_note || ticker.aict.rule_check) && (
            <section>
              <h2 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground mb-2">AICT rationale</h2>
              {ticker.aict.rationale && <p className="text-xs text-foreground leading-relaxed">{ticker.aict.rationale}</p>}
              <p className="text-xs text-muted-foreground mt-1">
                AI: {ticker.aict.ai_ownership ?? '—'} · threat: {ticker.aict.ai_threat ?? '—'} ·
                growth haircut {fmtPct(ticker.aict.growth_haircut, 0)} · terminal {ticker.aict.terminal_multiple.toFixed(0)}× ·
                Buffett weight {fmtPct(ticker.aict.blend_buffett_weight, 0)}
              </p>
              {ticker.aict.rule_note && <p className="text-xs text-warning mt-1">{ticker.aict.rule_note}</p>}
              {ticker.aict.rule_check && <p className={`text-xs mt-1 ${emphasisTone('strong')}`}>Rule applied: {ticker.aict.rule_check}</p>}
            </section>
          )}

          <section>
            <h2 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground mb-2">Composite breakdown (ours)</h2>
            <div className="grid grid-cols-3 gap-2 text-xs">
              <Bucket label="Shareholder" value={ticker.composite.shareholder_bucket} cap={30} subs={[
                { label: 'TA tier', value: ticker.composite.pts_ta_tier },
                { label: 'ΔE', value: ticker.composite.pts_delta_e },
                { label: 'SBC trend', value: ticker.composite.pts_sbc_trend },
              ]} />
              <Bucket label="Quality" value={ticker.composite.quality_bucket} cap={35} subs={[
                { label: 'AICT tier', value: ticker.composite.pts_aict_tier },
                { label: 'ROIC', value: ticker.composite.pts_roic },
                { label: 'Growth', value: ticker.composite.pts_growth },
              ]} />
              <Bucket label="Valuation" value={ticker.composite.valuation_bucket} cap={35} subs={[
                { label: 'P/IV15', value: ticker.composite.pts_p_iv15 },
              ]} />
            </div>
          </section>

          <section>
            <h2 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground mb-2">IV15 (15 years, 15% a year)</h2>
            <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
              <KV label="IV15 / share" value={fmtIV(ticker, ccy)} highlight />
              <KV label="Current price" value={fmtPrice(ticker.price, ccy)} />
              <KV label="Forward GAAP NI" value={fmtMoney(ticker.iv15.forward_net_income, ccy)} />
              <KV label="× retention (ΔE)" value={fmtPct(ticker.iv15.retention_used)} />
              <KV label="− Recurring other expense" value={fmtMoney(ticker.iv15.other_expense_after_tax ?? 0, ccy)} />
              <KV label="= Base owners' earnings" value={fmtMoney(ticker.iv15.base_oe, ccy)} />
              <KV label="DCF total" value={fmtMoney(ticker.iv15.iv15_ddm_total, ccy)} />
              <KV label="Buffett-multiple total" value={fmtMoney(ticker.iv15.iv15_buffett_total, ccy)} />
              <KV label="Terminal multiple" value={ticker.iv15.terminal_multiple_used == null ? '—' : `${ticker.iv15.terminal_multiple_used.toFixed(1)}×`} />
              <KV label="Growth Y1-5" value={fmtPct(ticker.iv15.growth_year1_5)} />
              <KV label="Growth Y6-10" value={fmtPct(ticker.iv15.growth_year6_10)} />
              <KV label="Shares out" value={ticker.iv15.shares_outstanding == null ? '—' : `${(ticker.iv15.shares_outstanding / 1e6).toFixed(1)}M`} />
            </div>
            {ticker.iv15.na_reason && (
              <p className="text-xs text-muted-foreground mt-2">IV15 N/A: {ticker.iv15.na_reason}. No valuation points; not ranked as bottom.</p>
            )}
            {ticker.iv15.capital_cycle_fade && (
              <p className="text-xs text-muted-foreground mt-2">
                Heavy capital-cycle phase: growth fades from year 1 to the terminal rate by year 10, each year capped by ROIC fading to the cost of capital.
              </p>
            )}
            {ticker.fx_rate_applied != null && ticker.fx_rate_applied !== 1 && (
              <p className="text-xs text-muted-foreground mt-2">
                Filings in {ticker.reported_currency}, converted to {ccy} at {ticker.fx_rate_applied.toFixed(4)} (current rate).
              </p>
            )}
          </section>

          <section>
            <h2 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground mb-2">Fully adjusted ROIC</h2>
            <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
              <KV label="ROIC" value={fmtPct(ticker.roic.roic)} highlight />
              <KV label="" value="" />
              <KV label="Owner earnings" value={fmtMoney(ticker.roic.owner_earnings, ccy)} />
              <KV label="− Interest income" value={fmtMoney(ticker.roic.interest_income, ccy)} />
              <KV label="− Capital lease payments" value={fmtMoney(ticker.roic.capital_lease_payments, ccy)} />
              {Object.entries(ticker.roic.other_expense_items ?? {}).map(([k, v]) => (
                <KV key={k} label={OTHER_EXPENSE_LABEL[k] ?? k} value={fmtMoney(v, ccy)} />
              ))}
              <KV label="= Numerator" value={fmtMoney(ticker.roic.numerator, ccy)} />
              <KV label="Total capital" value={fmtMoney(ticker.roic.total_capital, ccy)} />
              <KV label="− LT operating leases" value={fmtMoney(ticker.roic.lt_operating_leases, ccy)} />
              <KV label="− Net cash (freely deployable)" value={fmtMoney(ticker.roic.net_cash, ccy)} />
              {Object.entries(ticker.roic.other_capital_items ?? { purchase_obligations: ticker.roic.purchase_obligations }).map(([k, v]) => (
                <KV key={k} label={OTHER_CAPITAL_LABEL[k] ?? k} value={fmtMoney(v, ccy)} />
              ))}
              <KV label="= Denominator" value={fmtMoney(ticker.roic.denominator, ccy)} />
            </div>
            {ticker.roic.cash_rule && <p className="text-xs text-muted-foreground mt-2">Cash rule: {ticker.roic.cash_rule}.</p>}
            <p className="text-xs text-muted-foreground mt-1">
              Finance leases in capital (inside debt): {fmtMoney(ticker.roic.finance_lease_liabilities ?? null, ccy)} ·
              operating leases in service left out of capital{ticker.roic.lt_operating_leases_source ? ` (${ticker.roic.lt_operating_leases_source})` : ''} ·
              purchase commitments: {ticker.roic.purchase_obligation_type ?? 'unspecified'}
            </p>
            {Object.keys(ticker.roic.excluded_capital_items ?? {}).length > 0 && (
              <div className="mt-2">
                <div className="text-xs text-muted-foreground mb-1">Shown, not in the capital base (customer float):</div>
                <div className="grid grid-cols-2 gap-x-4 gap-y-1 text-xs">
                  {Object.entries(ticker.roic.excluded_capital_items ?? {}).map(([k, v]) => (
                    <KV key={k} label={(OTHER_CAPITAL_LABEL[k] ?? k).replace(/^\+ /, '')} value={fmtMoney(v, ccy)} />
                  ))}
                </div>
              </div>
            )}
          </section>

          <ForensicSection ticker={ticker} ccy={ccy} />

          <section>
            <h2 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground mb-2">Tragic Algebra · year by year</h2>
            {isNewMethod && (ta.proxy_omega_years ?? 0) > 0 && (
              <p className="text-xs text-warning mb-2">
                <AlertTriangle size={10} className="inline mb-0.5" /> Ω uses the price-drift proxy for {ta.proxy_omega_years} year(s)
                (GAAP SBC × average price this year ÷ two years earlier) where the 10-K vest-value disclosure was not available.
              </p>
            )}
            <div className="overflow-x-auto">
              <table className="w-full text-xs font-mono">
                <thead className="text-muted-foreground">
                  <tr>
                    <th className="px-1 py-1 text-left">FY</th>
                    <th className="px-1 py-1 text-right">N</th>
                    <th className="px-1 py-1 text-right">G</th>
                    <th className="px-1 py-1 text-right" title="Cash paid on equity awards (net-settlement tax withholding)">Cw</th>
                    <th className="px-1 py-1 text-right" title="Cash received from employee options and ESPP">Ce</th>
                    <th className="px-1 py-1 text-right" title="Cash Wage Cost: wages paid in cash, net of cash received from options and ESPP proceeds (C = Cw − Ce)">C</th>
                    <th className="px-1 py-1 text-right" title="V = I × P">V</th>
                    <th className="px-1 py-1 text-right">Ω</th>
                    <th className="px-1 py-1 text-left" title="filed = 10-K vest value; proxy = price drift">basis</th>
                    <th className="px-1 py-1 text-right">OE</th>
                    <th className="px-1 py-1 text-right">ΔE</th>
                  </tr>
                </thead>
                <tbody>
                  {ta.years.map((y) => (
                    <tr key={y.fiscal_year} className="border-t border-border">
                      <td className={`px-1 py-1 text-left ${y.in_pool === false ? 'text-muted-foreground line-through' : 'text-foreground'}`}
                          title={y.in_pool === false ? 'Loss year: left out of the pooled ΔE' : ''}>{y.fiscal_year}</td>
                      <td className="px-1 py-1 text-right">{fmtMoney(y.net_income, ccy)}</td>
                      <td className="px-1 py-1 text-right">{fmtMoney(y.sbc_expense, ccy)}</td>
                      <td className="px-1 py-1 text-right">
                        {fmtMoney(y.cash_tax_withholding, ccy)}
                        {y.cash_tax_withholding_estimated && <span className="text-warning ml-0.5">*</span>}
                      </td>
                      <td className="px-1 py-1 text-right">{fmtMoney(y.employee_cash_proceeds ?? null, ccy)}</td>
                      <td className="px-1 py-1 text-right">{fmtMoney(y.cash_cost ?? null, ccy)}</td>
                      <td className="px-1 py-1 text-right">{fmtMoney(y.issuance_value ?? null, ccy)}</td>
                      <td className="px-1 py-1 text-right">{fmtMoney(y.omega, ccy)}</td>
                      <td className="px-1 py-1 text-left text-muted-foreground">{y.omega_basis ?? '—'}</td>
                      <td className="px-1 py-1 text-right">{fmtMoney(y.owner_earnings, ccy)}</td>
                      <td className="px-1 py-1 text-right">{fmtPct(y.delta_e)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
              <p className="text-xs text-muted-foreground mt-2 leading-relaxed">
                Ω = C + V; OE = N + G − Ω. Pooled ΔE = <strong className="text-foreground">{fmtPct(ta.pooled_delta_e)}</strong>
                {ta.window_years ? ` over ${ta.window_years} profitable years` : ''}
                {ta.loss_years_excluded ? `, ${ta.loss_years_excluded} loss year(s) left out (struck through)` : ''}
                {ta.ta_tier_reason ? ` (${ta.ta_tier_reason})` : ''};
                SBC trend slope = {fmtNum(ta.sbc_trend ? ta.sbc_trend * 100 : null, 3)}% per year.
                {ta.estimated_c_years > 0 && ' * Cw estimated at 37% of SBC where no withholding line is filed (affects the C/V split only, not Ω).'}
              </p>
            </div>
          </section>
        </div>
      </div>
    </div>
  );
}


// ─── Small leaf components ─────────────────────────────────────────────────

function KV({ label, value, highlight = false }: { label: string; value: string; highlight?: boolean }) {
  return (
    <>
      <div className="text-muted-foreground">{label}</div>
      <div className={`text-right font-mono ${highlight ? 'text-foreground font-bold' : 'text-foreground'}`}>{value}</div>
    </>
  );
}

function Bucket(
  { label, value, cap, subs }: { label: string; value: number; cap: number; subs: { label: string; value: number }[] },
) {
  return (
    <div className="p-2 rounded border border-border bg-muted/30">
      <div className="flex items-baseline justify-between">
        <span className="text-xs uppercase tracking-wider text-muted-foreground">{label}</span>
        <span className="text-xs font-mono font-bold text-foreground">{value.toFixed(1)}/{cap}</span>
      </div>
      <div className="mt-1 space-y-0.5">
        {subs.map((s) => (
          <div key={s.label} className="flex items-center justify-between text-xs">
            <span className="text-muted-foreground">{s.label}</span>
            <span className="font-mono text-foreground">{s.value.toFixed(1)}</span>
          </div>
        ))}
      </div>
    </div>
  );
}
