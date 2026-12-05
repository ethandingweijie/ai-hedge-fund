/**
 * Compare (landing search, 2026-12-04): the latest stored report on several names, side by side.
 *
 * Reached from the landing search ("NVDA vs AMD vs AVGO", "compare MOH UNH CVS", "China internet", "peers of NVDA")
 * at #/compare?q=... Everything shown is read from finished reports the user can already open
 * (GET /reports/compare): no analysis is started and no credit is spent. Figures are the reports' own, in each
 * listing's currency; the USD line under a non-USD figure converts that same stored figure at today's rate, for
 * reading across listings, and is never a new valuation. A name without a report is listed with an explicit
 * "Run an analysis" button (the normal paid run); nothing runs by itself.
 *
 * One matrix for both layouts: metrics down the side (sticky), one column per report. On mobile it scrolls
 * sideways with narrower columns. Monochrome except upside figures, which are price changes (lib/semanticColors.ts).
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { useLocation, useNavigate } from 'react-router-dom';
import { ChevronRight, Sparkles } from 'lucide-react';
import {
  getCompare, getCompareUniverse, postCompareNarrative,
  type CompareInsight, type CompareName, type CompareNarrative, type CompareResult, type CompareRow, type FreshnessBand,
} from '@/lib/compareApi';
import { lastToken } from '@/lib/compareQuery';
import { actionTone } from '@/lib/semanticColors';
import { ratingWords } from '@/lib/ratingVocab';
import { currencyCodeSymbol, parseBackendIso } from '@/lib/utils';
import { Delta, Search as V2Search } from '@/components/v2/shared';
import { TabHero } from '@/components/layout/TabHero';
import { CompanyLogo } from '@/components/CompanyLogo';
import { useLayoutMode } from '@/contexts/layout-mode-context';
import { useAuth } from '@/contexts/auth-context';
import { useI18n } from '@/i18n';

type T = (s: string, v?: Record<string, string | number>) => string;

const EXAMPLES = ['NVDA vs AMD vs AVGO', 'China internet', 'Singapore banks', 'peers of NVDA'];

// Labels for the server's peer keys (report_compare.MARKET_WORDS / SECTOR_WORDS).
const MARKET_LABEL: Record<string, string> = {
  US: 'United States', HK: 'Hong Kong', SG: 'Singapore', CN: 'China', JP: 'Japan', KR: 'Korea',
};
const SECTOR_LABEL: Record<string, string> = {
  banks: 'Banks', insurers: 'Insurers', internet: 'Internet', semiconductors: 'Semiconductors', software: 'Software',
  healthcare: 'Healthcare', reits: 'REITs', telecom: 'Telecoms', energy: 'Energy', autos: 'Autos',
  consumer: 'Consumer', crypto: 'Crypto', industrials: 'Industrials', financials: 'Financials', tech: 'Technology',
};

// ── formatting ────────────────────────────────────────────────────────────

function money(v: number | null | undefined, ccy: string | null | undefined): string | null {
  if (v == null || !Number.isFinite(v)) return null;
  const digits = Math.abs(v) < 100 ? 2 : 0;
  return `${currencyCodeSymbol(ccy || 'USD')}${v.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

function pct(v: number | null | undefined, digits = 1, signed = false): string | null {
  if (v == null || !Number.isFinite(v)) return null;
  const s = v.toFixed(digits);
  return `${signed && v > 0 ? '+' : ''}${s}%`;
}

function mult(v: number | null | undefined): string | null {
  if (v == null || !Number.isFinite(v) || v <= 0) return null;
  return `${v.toFixed(1)}x`;
}

function shortDate(iso: string | null | undefined): string {
  if (!iso) return '';
  const d = iso.length <= 10 ? new Date(`${iso}T00:00:00Z`) : parseBackendIso(iso);
  if (Number.isNaN(d.getTime())) return String(iso).slice(0, 10);
  return d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

const Dash = () => <span className="text-muted-foreground/60">—</span>;

// ── cells ─────────────────────────────────────────────────────────────────

function MoneyCell({ row, v, usd }: { row: CompareRow; v: number | null; usd: number | null }) {
  const main = money(v, row.currency);
  if (!main) return <Dash />;
  return (
    <div>
      <div className="tabular-nums text-foreground">{main}</div>
      {row.currency !== 'USD' && usd != null && (
        <div className="text-[11px] text-muted-foreground tabular-nums">≈ {money(usd, 'USD')}</div>
      )}
    </div>
  );
}

function RatingPill({ row }: { row: CompareRow }) {
  const { t } = useI18n();
  const w = ratingWords({ research_rating: row.rating_code, rating_label: row.rating, under_review: row.under_review, action: row.action });
  if (!w) return <Dash />;
  return (
    <span className={`inline-flex items-center rounded-md font-semibold tracking-wide text-xs px-1.5 py-0.5 ${actionTone(w.toneKey)}`}
          title={w.secondary ? t(w.secondary) : undefined}>
      {t(w.primary)}
    </span>
  );
}

function FreshBadge({ band, age }: { band: FreshnessBand; age: number | null }) {
  const { t } = useI18n();
  if (age == null) return null;
  const days = Math.floor(age);
  const label = days <= 0 ? t('today') : `${days}d`;
  // Amber once a report is a week old, as the Coverage and History lists mark it; never green or red.
  const cls = band === 'fresh'
    ? 'bg-surface-2 text-content-high border-[var(--hairline)]'
    : 'bg-amber-500/10 text-warning border-amber-500/20';
  return (
    <span className={`text-xs font-semibold tabular-nums px-1.5 py-0.5 rounded-full border whitespace-nowrap ${cls}`}
          title={band === 'stale' ? t('Older than 30 days') : undefined}>
      {label}
    </span>
  );
}

// ── insights ──────────────────────────────────────────────────────────────

function num(v: unknown): number | null {
  return typeof v === 'number' && Number.isFinite(v) ? v : null;
}

export function insightText(i: CompareInsight, t: T): string | null {
  const v = i.values || {};
  const [a, b] = i.tickers;
  const p = (x: unknown, signed = true) => pct(num(x), 1, signed) ?? '—';
  switch (i.kind) {
    case 'cheapest_vs_value':
      return t('Cheapest against our intrinsic value: {a} ({x} vs price). Richest: {b} ({y}).', { a, b, x: p(v.top), y: p(v.bottom) });
    case 'top_target_upside':
      return t('Most upside to our 12-month target: {a} ({x}); least: {b} ({y}).', { a, b, x: p(v.top), y: p(v.bottom) });
    case 'widest_consensus_gap':
      return v.direction === 'above'
        ? t('Our view differs most from consensus on {a}: our target is {x} above the consensus target.', { a, x: p(Math.abs(num(v.gap_pct) ?? 0), false) })
        : t('Our view differs most from consensus on {a}: our target is {x} below the consensus target.', { a, x: p(Math.abs(num(v.gap_pct) ?? 0), false) });
    case 'growth_vs_implied':
      return t('Most demanding growth assumption: {a}, whose model grows {x} a year over ten years against {y} implied by the price. Least demanding: {b} ({z} against {w}).',
        { a, b, x: p(v.top_model, false), y: p(v.top_implied, false), z: p(v.bottom_model, false), w: p(v.bottom_implied, false) });
    case 'widest_scenario_range':
      return t('Widest bear-to-bull range: {a} ({x} of the price); narrowest: {b} ({y}).', { a, b, x: p(v.top, false), y: p(v.bottom, false) });
    case 'cost_of_capital_spread':
      return t('Cost of capital runs from {y} ({b}) to {x} ({a}).', { a, b, x: pct(num(v.top), 2) ?? '—', y: pct(num(v.bottom), 2) ?? '—' });
    case 'rating_split': {
      const groups = (v.groups ?? {}) as Record<string, string[]>;
      const txt = Object.entries(groups).map(([r, ts]) => `${t(r)}: ${ts.join(', ')}`).join('; ');
      return t('Ratings differ: {groups}.', { groups: txt });
    }
    case 'rating_same':
      return t('All {n} names carry the same rating: {r}.', { n: i.tickers.length, r: t(String(v.rating ?? '')) });
    case 'rating_changed':
      return v.prior_date
        ? t('{a} moved from {x} to {y} (previous report {d}).', { a, x: t(String(v.from)), y: t(String(v.to)), d: shortDate(String(v.prior_date)) })
        : t('{a} moved from {x} to {y} since the previous report.', { a, x: t(String(v.from)), y: t(String(v.to)) });
    case 'stale_reports':
      return t('Older than {d} days: {list}. Their figures may not reflect recent news or prices.', { d: num(v.days) ?? 30, list: i.tickers.join(', ') });
    case 'mixed_report_dates':
      return t('These reports were priced up to {d} days apart, so their prices and targets are not from the same day.', { d: num(v.span_days) ?? 0 });
    case 'under_review':
      return t('Under review, so no rating or target is shown: {list}.', { list: i.tickers.join(', ') });
    case 'mixed_currencies': {
      const ccys = ((v.currencies ?? []) as string[]).join(', ');
      const base = t('Listings quote in {c}. Figures stay in each listing\'s currency; the ≈ US$ lines convert them at today\'s rate.', { c: ccys });
      return v.fallback_fx ? `${base} ${t('Some rates are fallback rates.')}` : base;
    }
    default:
      return null;
  }
}

// ── matrix ────────────────────────────────────────────────────────────────

interface Metric { label: string; hint?: string; render: (r: CompareRow) => React.ReactNode }
interface Section { title: string; metrics: Metric[] }

function buildSections(rows: CompareRow[], t: T): Section[] {
  const legNames: string[] = [];
  for (const r of rows) for (const l of r.legs) if (!legNames.includes(l.method)) legNames.push(l.method);
  const text = (s: string | null) => (s ? <span className="tabular-nums text-foreground">{s}</span> : <Dash />);
  const sections: Section[] = [
    {
      title: t('Verdict'),
      metrics: [
        { label: t('Rating'), render: (r) => <RatingPill row={r} /> },
        { label: t('Report date'), render: (r) => (
          <div className="flex flex-wrap items-center gap-1.5">
            <span className="text-foreground">{shortDate(r.run_at)}</span>
            <FreshBadge band={r.freshness.band} age={r.freshness.age_days} />
          </div>
        ) },
        { label: t('Price on report date'), render: (r) => <MoneyCell row={r} v={r.price} usd={r.usd.price} /> },
        { label: t('12-month target'), render: (r) => <MoneyCell row={r} v={r.target_12m} usd={r.usd.target_12m} /> },
        { label: t('Upside to target'), render: (r) => <Delta v={r.upside_to_target_pct} /> },
        { label: t('Intrinsic value'), render: (r) => <MoneyCell row={r} v={r.intrinsic_value} usd={r.usd.intrinsic_value} /> },
        { label: t('Intrinsic value vs price'), render: (r) => <Delta v={r.upside_to_iv_pct} /> },
        { label: t('12-month total return'), render: (r) => (r.tsr_12m_pct == null ? <Dash /> : (
          <div>
            <span className="tabular-nums text-foreground">{pct(r.tsr_12m_pct, 1, true)}</span>
            {r.benchmark && r.benchmark_return_pct != null && (
              <div className="text-[11px] text-muted-foreground tabular-nums">{t('vs {b} {x}', { b: r.benchmark, x: pct(r.benchmark_return_pct) ?? '' })}</div>
            )}
          </div>
        )) },
      ],
    },
    {
      title: t('Against consensus'),
      metrics: [
        { label: t('Consensus target'), render: (r) => <MoneyCell row={r} v={r.consensus_target} usd={r.usd.consensus_target} /> },
        { label: t('Our target vs consensus'), render: (r) => text(pct(r.target_vs_consensus_pct, 1, true)) },
        { label: t('Analysts'), render: (r) => text(r.analyst_count != null ? String(Math.round(r.analyst_count)) : null) },
      ],
    },
    {
      title: t('Scenarios (12-month target)'),
      metrics: (['bear', 'base', 'bull'] as const).map((s) => ({
        label: t(s === 'bear' ? 'Bear' : s === 'base' ? 'Base' : 'Bull'),
        render: (r: CompareRow) => {
          const m = money(r.scenarios[s].target_12m, r.currency);
          const pr = r.scenarios[s].probability;
          return m ? (
            <div><span className="tabular-nums text-foreground">{m}</span>
              {pr != null && <span className="ml-1 text-[11px] text-muted-foreground tabular-nums">{Math.round(pr * 100)}%</span>}</div>
          ) : <Dash />;
        },
      })),
    },
    {
      title: t('Valuation legs (weight · value per share)'),
      metrics: legNames.map((leg) => ({
        label: leg,
        render: (r: CompareRow) => {
          const l = r.legs.find((x) => x.method === leg);
          if (!l) return <Dash />;
          return (
            <span className="tabular-nums text-foreground">
              {Math.round(l.weight * 100)}%<span className="text-muted-foreground"> · </span>{money(l.value, r.currency) ?? '—'}
            </span>
          );
        },
      })),
    },
    {
      title: t('Assumptions'),
      metrics: [
        { label: t('Cost of capital'), render: (r) => text(pct(r.cost_of_capital_pct, 2)) },
        { label: t('Base-case growth'), render: (r) => text(pct(r.growth_base_pct)) },
        { label: t('Free-cash-flow margin'), render: (r) => text(pct(r.fcf_margin_pct)) },
        { label: t('Terminal growth'), render: (r) => text(pct(r.terminal_growth_pct, 2)) },
        { label: t('Terminal value share'), render: (r) => text(pct(r.terminal_value_share_pct)) },
        { label: t('Our 10-year growth'), hint: t('Revenue growth a year over ten years in our model'),
          render: (r) => text(pct(r.model_cagr10_pct)) },
        { label: t('Growth implied by the price'), hint: t('The ten-year growth today\'s price pays for (reverse DCF)'),
          render: (r) => text(pct(r.implied_cagr10_pct)) },
      ],
    },
    {
      title: t('Multiples on report date'),
      metrics: [
        { label: t('P/E'), render: (r) => text(mult(r.multiples.pe)) },
        { label: t('EV/EBITDA'), render: (r) => text(mult(r.multiples.ev_ebitda)) },
        { label: t('EV/Sales'), render: (r) => text(mult(r.multiples.ev_revenue)) },
        { label: t('P/B'), render: (r) => text(mult(r.multiples.pb)) },
        { label: t('FCF yield'), render: (r) => text(pct(r.multiples.fcf_yield_pct)) },
        { label: t('Net margin'), render: (r) => text(pct(r.multiples.net_margin_pct)) },
      ],
    },
    {
      title: t('Rating history'),
      metrics: [{
        label: t('Earlier reports'),
        render: (r) => (r.history.length === 0 ? <span className="text-xs text-muted-foreground">{t('No earlier report')}</span> : (
          <ul className="space-y-0.5">
            {r.history.map((h) => (
              <li key={h.run_id} className="text-xs text-muted-foreground tabular-nums">
                {shortDate(h.run_at)} · <span className="text-foreground">{h.rating_plain ?? h.rating ? t((h.rating_plain ?? h.rating) as string) : '—'}</span>
                {h.target_12m != null && <> · {money(h.target_12m, r.currency)}</>}
              </li>
            ))}
          </ul>
        )),
      }],
    },
    {
      title: t('Key risks'),
      metrics: [{
        label: t('From the report'),
        render: (r) => (r.risks.length === 0 ? <Dash /> : (
          <ul className="space-y-1 list-none">
            {r.risks.slice(0, 2).map((x, k) => <li key={k} className="text-xs leading-snug text-content-medium">{x}</li>)}
          </ul>
        )),
      }],
    },
  ];
  return sections.filter((s) => s.metrics.length > 0);
}

function Matrix({ rows, isDesktop, onOpen }: { rows: CompareRow[]; isDesktop: boolean; onOpen: (r: CompareRow) => void }) {
  const { t } = useI18n();
  const sections = useMemo(() => buildSections(rows, t), [rows, t]);
  const labelW = isDesktop ? 'w-[200px] min-w-[200px]' : 'w-[112px] min-w-[112px]';
  const colW = isDesktop ? 'min-w-[170px]' : 'min-w-[140px]';
  const cell = isDesktop ? 'px-3 py-2 text-[13px]' : 'px-2.5 py-2 text-[12.5px]';
  const sticky = `sticky left-0 z-[1] bg-background ${labelW}`; // bg-card is transparent under ui-flat; a sticky cell needs an opaque fill
  return (
    <div className="rounded-lg border border-border bg-card shadow-sm overflow-x-auto">
      <table className="w-full border-collapse text-left align-top">
        <thead>
          <tr className="border-b border-border">
            <th className={`${sticky} ${cell}`} />
            {rows.map((r) => (
              <th key={r.ticker} className={`${cell} ${colW} align-top font-normal`}>
                <button type="button" onClick={() => onOpen(r)} className="group w-full text-left" title={t('Open the report')}>
                  <div className="flex items-center gap-2">
                    <CompanyLogo ticker={r.ticker} name={r.name} size={isDesktop ? 26 : 22} />
                    <div className="min-w-0">
                      <div className="font-semibold text-foreground tabular-nums tracking-tight flex items-center gap-1">
                        {r.ticker}
                        <ChevronRight width={12} height={12} className="text-muted-foreground/60 group-hover:text-foreground" />
                      </div>
                      <div className="text-[11px] text-muted-foreground truncate max-w-[140px]">{r.name}</div>
                    </div>
                  </div>
                  <div className="mt-1 text-[11px] text-muted-foreground">
                    {t('Listed in {c}', { c: r.currency })}{r.own_report ? ` · ${t('Your report')}` : ''}
                  </div>
                </button>
              </th>
            ))}
          </tr>
        </thead>
        <tbody>
          {sections.map((s) => (
            <SectionRows key={s.title} s={s} rows={rows} sticky={sticky} cell={cell} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function SectionRows({ s, rows, sticky, cell }: { s: Section; rows: CompareRow[]; sticky: string; cell: string }) {
  return (
    <>
      <tr className="border-t border-border bg-surface-2">
        {/* One cell across the table so a long title stays on one line; the text itself stays pinned left. */}
        <td className={`bg-surface-2 ${cell} text-xs font-semibold text-muted-foreground`} colSpan={rows.length + 1}>
          <span className="sticky left-2.5 whitespace-nowrap">{s.title}</span>
        </td>
      </tr>
      {s.metrics.map((m) => (
        <tr key={m.label} className="border-t border-border/60 align-top">
          <td className={`${sticky} ${cell} text-xs text-muted-foreground`} title={m.hint}>{m.label}</td>
          {rows.map((r) => <td key={r.ticker} className={cell}>{m.render(r)}</td>)}
        </tr>
      ))}
    </>
  );
}

// ── page ──────────────────────────────────────────────────────────────────

export function ComparePage() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const { user } = useAuth();
  const { mode } = useLayoutMode();
  const isDesktop = mode === 'desktop';
  const q = new URLSearchParams(location.search).get('q') ?? '';

  const [input, setInput] = useState(q);
  const [res, setRes] = useState<CompareResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [narr, setNarr] = useState<CompareNarrative | null>(null);
  const [narrLoading, setNarrLoading] = useState(false);
  const [names, setNames] = useState<CompareName[]>([]);
  const [showSugg, setShowSugg] = useState(false);
  const reqRef = useRef(0);

  useEffect(() => { void getCompareUniverse().then(setNames); }, []);

  useEffect(() => {
    setInput(q);
    setNarr(null);
    if (!q.trim()) { setRes(null); return; }
    const id = ++reqRef.current;
    setLoading(true);
    setError(null);
    getCompare(q)
      .then((r) => { if (id === reqRef.current) setRes(r); })
      .catch((e: unknown) => { if (id === reqRef.current) { setRes(null); setError(e instanceof Error ? e.message : String(e)); } })
      .finally(() => { if (id === reqRef.current) setLoading(false); });
  }, [q]);

  const go = (text: string) => {
    const s = text.trim();
    if (!s) return;
    setShowSugg(false);
    navigate(`/compare?q=${encodeURIComponent(s)}`);
  };

  const { head, token } = lastToken(input);
  const sugg = useMemo(() => {
    const tok = token.trim().toUpperCase();
    if (tok.length < 1) return [];
    const typed = new Set(input.toUpperCase().split(/[\s,，、&+]+/));
    return names.filter((n) => !typed.has(n.ticker) || n.ticker.startsWith(tok))
      .filter((n) => n.ticker.startsWith(tok) || (n.name ?? '').toUpperCase().startsWith(tok))
      .filter((n) => n.ticker !== tok)
      .slice(0, 6);
  }, [names, token, input]);

  const openReport = (r: CompareRow) => navigate(`/report/${r.run_id}`);
  const insights = (res?.insights ?? []).map((i) => ({ i, s: insightText(i, t) })).filter((x) => x.s);

  const askNarrative = () => {
    if (!res || res.rows.length < 2) return;
    setNarrLoading(true);
    postCompareNarrative(res.rows.map((r) => r.ticker))
      .then(setNarr)
      .catch(() => setNarr({ narrative: null, status: 'error' }))
      .finally(() => setNarrLoading(false));
  };

  const peerLabel = (() => {
    const p = res?.query.peer;
    if (!p) return null;
    if (p.of) return t('Peers of {x}', { x: p.of }) + (p.profile ? ` · ${p.profile}` : '');
    const parts = [...p.markets.map((m) => t(MARKET_LABEL[m] ?? m)), ...p.sectors.map((s) => t(SECTOR_LABEL[s] ?? s))];
    return parts.join(' · ');
  })();

  return (
    <div className="min-h-full flex flex-col bg-background ui-flat">
      <TabHero title={t('Compare reports')} />
      <div className={`w-full mx-auto flex flex-1 flex-col px-3 pt-3 pb-10 gap-4 ${isDesktop ? 'max-w-7xl' : 'max-w-5xl'}`}>
        <form onSubmit={(e) => { e.preventDefault(); go(input); }} className="flex items-center gap-2">
          <div className="flex-1 relative">
            <V2Search className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground/70" width={16} height={16} />
            <input
              value={input}
              onChange={(e) => { setInput(e.target.value); setShowSugg(true); }}
              onFocus={() => setShowSugg(true)}
              onBlur={() => setTimeout(() => setShowSugg(false), 150)}
              placeholder={t('Compare reports: NVDA vs AMD, China internet…')}
              className="w-full h-11 pl-9 pr-4 text-[13px] rounded-full bg-card border border-border focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/10 placeholder:text-muted-foreground/70 text-foreground shadow-sm"
              maxLength={200}
            />
            {showSugg && sugg.length > 0 && (
              <div className="absolute top-full left-0 right-0 mt-1 rounded-lg border border-border bg-card shadow-lg max-h-72 overflow-y-auto z-20">
                {sugg.map((n) => (
                  <button key={n.ticker} type="button"
                          onMouseDown={(e) => { e.preventDefault(); setInput(`${head}${n.ticker} `); }}
                          className="w-full text-left px-3 py-2 text-[13px] border-b border-border/60 last:border-b-0 flex items-center gap-3 hover:bg-muted/60">
                    <CompanyLogo ticker={n.ticker} name={n.name ?? n.ticker} size={22} />
                    <div className="min-w-0 flex-1">
                      <div className="font-semibold tabular-nums text-foreground">{n.ticker}</div>
                      {n.name && <div className="text-xs text-muted-foreground truncate">{n.name}</div>}
                    </div>
                    <span className="text-xs text-muted-foreground/70 shrink-0">{shortDate(n.run_at)}</span>
                  </button>
                ))}
              </div>
            )}
          </div>
          <button type="submit" disabled={!input.trim()}
                  className="h-11 px-4 rounded-full bg-primary text-primary-foreground text-[13px] font-semibold disabled:opacity-40 shadow-sm">
            {t('Compare')}
          </button>
        </form>

        <div className="flex flex-wrap gap-1.5">
          {EXAMPLES.map((ex) => (
            <button key={ex} type="button" onClick={() => go(t(ex))}
                    className="text-xs px-2.5 py-1 rounded-full border border-border bg-card text-content-medium hover:bg-muted/60">
              {t(ex)}
            </button>
          ))}
        </div>

        <p className="text-xs text-muted-foreground/80 px-1">
          {t('Compares the latest stored report on each name. No new analysis runs and no credits are used.')}
        </p>

        {loading && <div className="text-xs text-muted-foreground px-1">{t('Loading…')}</div>}
        {error && !loading && (
          <div className="rounded-lg border border-border bg-surface-2 px-3 py-2 text-[13px] text-content-high font-medium" role="alert">
            {t('The comparison could not be loaded.')} <span className="text-muted-foreground font-normal">{error}</span>
          </div>
        )}

        {res && !loading && (
          <>
            {(peerLabel || res.rows.length > 0) && (
              <div className="flex flex-wrap items-baseline justify-between gap-2 px-1">
                <span className="text-xs font-semibold text-muted-foreground">
                  {peerLabel ? `${t('Peer set')}: ${peerLabel}`
                    : res.rows.length === 1 ? t('One report found') : t('{n} reports side by side', { n: res.rows.length })}
                </span>
                {res.query.truncated > 0 && (
                  <span className="text-xs text-muted-foreground/70">
                    {t('Showing {n} of {total}; name the ones you want to narrow it.', { n: res.rows.length, total: res.rows.length + res.query.truncated })}
                  </span>
                )}
              </div>
            )}

            {res.missing.length > 0 && (
              <div className="rounded-lg border border-border bg-card shadow-sm px-3 py-2.5">
                <div className="text-[13px] font-medium text-foreground">{t('No report yet on {list}', { list: res.missing.map((m) => m.ticker).join(', ') })}</div>
                <div className="text-xs text-muted-foreground mt-0.5">{t('We only compare finished reports. You can run an analysis; it uses credits like any analysis.')}</div>
                <div className="mt-2 flex flex-wrap gap-1.5">
                  {res.missing.map((m) => (
                    <button key={m.ticker} type="button"
                            onClick={() => (user
                              ? navigate('/report', { state: { runTicker: m.ticker } })
                              // Signed out (owner, 2026-12-04): sign in first, then back to this comparison.
                              : navigate('/login', { state: { from: location.pathname + location.search } }))}
                            className="h-8 px-3 rounded-full border border-border text-xs font-medium text-foreground hover:bg-muted">
                      {t('Run an analysis of {x}', { x: m.ticker })}
                    </button>
                  ))}
                </div>
              </div>
            )}

            {res.rows.length === 0 && res.missing.length === 0 && (
              <div className="rounded-lg border border-border bg-card px-3 py-3 text-[13px] text-content-medium">
                {res.query.kind === 'peers' || res.query.kind === 'peers_of'
                  ? t('We hold no reports in that peer set yet.')
                  : t('Name two or more companies, or a market and sector, e.g. "NVDA vs AMD" or "Singapore banks".')}
                {res.query.unresolved.length > 0 && (
                  <div className="mt-1 text-xs text-muted-foreground">{t('Not recognised: {list}', { list: res.query.unresolved.join(', ') })}</div>
                )}
              </div>
            )}

            {res.rows.length === 1 && (
              <div className="text-xs text-muted-foreground px-1">{t('Add another name to compare against.')}</div>
            )}

            {insights.length > 0 && (
              <section className="rounded-lg border border-border bg-card shadow-sm px-3 py-3">
                <div className="text-xs font-semibold text-muted-foreground mb-1.5">{t('What stands out')}</div>
                <ul className="space-y-1.5">
                  {insights.map(({ i, s }, k) => (
                    <li key={`${i.kind}-${k}`} className="text-[13px] leading-snug text-foreground flex gap-2">
                      <span aria-hidden="true" className="text-muted-foreground">·</span><span>{s}</span>
                    </li>
                  ))}
                </ul>
                {res.rows.length >= 2 && res.narrative_enabled && user && (
                  <div className="mt-3 border-t border-border/60 pt-2.5">
                    {narr?.status === 'ok' && narr.narrative ? (
                      <div>
                        <p className="text-[13px] leading-relaxed text-content-high">{narr.narrative}</p>
                        <p className="mt-1 text-[11px] text-muted-foreground">{t('AI summary of the figures above; every number in it was checked against the reports.')}</p>
                      </div>
                    ) : narr ? (
                      <p className="text-xs text-muted-foreground">
                        {narr.status === 'withheld'
                          ? t('The AI summary was withheld because it quoted a figure that is not in the reports.')
                          : narr.status === 'disabled'
                            ? t('AI summaries are switched off.')
                            : t('The AI summary is not available right now.')}
                      </p>
                    ) : (
                      <button type="button" onClick={askNarrative} disabled={narrLoading}
                              className="inline-flex items-center gap-1.5 h-8 px-3 rounded-full border border-border text-xs font-medium text-foreground hover:bg-muted disabled:opacity-50">
                        <Sparkles size={13} />
                        {narrLoading ? t('Writing…') : t('Summarise with AI')}
                      </button>
                    )}
                  </div>
                )}
              </section>
            )}

            {res.rows.length > 0 && <Matrix rows={res.rows} isDesktop={isDesktop} onOpen={openReport} />}

            {res.rows.length > 0 && (
              <p className="px-1 text-xs text-muted-foreground/80 leading-relaxed">
                {t('Figures are each report\'s own, in its listing currency, as of its report date. ≈ US$ lines convert those figures at today\'s exchange rate for reading across listings; they are not new valuations.')}
                {' '}
                {t('Research and valuations are for information only and are not investment advice.')}
              </p>
            )}
          </>
        )}
      </div>
    </div>
  );
}
