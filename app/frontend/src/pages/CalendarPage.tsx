/**
 * CalendarPage — earnings calendar (owner, 2026-12-06).
 *
 * Per company in the scope: the next results date with the consensus EPS and revenue, the last quarter's actual vs
 * estimate, and -- the moment the filing watcher stores a results filing -- a "Results filed" line linking it, before
 * the provider has posted the figures. Consensus and actuals are Financial Modeling Prep's and labelled so
 * (services/earnings_board.py); nothing on this page feeds a valuation.
 *
 * Colour: a beat or miss is not a price change, so surprises are written as signed numbers in monochrome.
 */

import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ExternalLink, Newspaper } from 'lucide-react';
import { Card } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { PageContainer } from '@/components/layout/PageContainer';
import { getEarningsCalendar, type EarningsCalendar, type EarningsRow, type TerminalScope } from '@/lib/api';
import { badgeTone } from '@/lib/semanticColors';

const SCOPES: { id: TerminalScope; label: string }[] = [
  { id: 'mine', label: 'Following' },
  { id: 'holdings', label: 'Holdings' },
  { id: 'watchlist', label: 'Watchlist' },
  { id: 'covered', label: 'Covered' },
];

function pill(active: boolean): string {
  return `h-8 px-3.5 rounded-full text-[13px] font-semibold border transition-colors whitespace-nowrap ${active
    ? 'bg-brand text-brand-foreground border-transparent'
    : 'text-foreground border-border hover:bg-muted'}`;
}

function money(v: number | null | undefined): string {
  if (v == null) return '—';
  const a = Math.abs(v);
  if (a >= 1e12) return `${(v / 1e12).toFixed(2)}T`;
  if (a >= 1e9) return `${(v / 1e9).toFixed(2)}B`;
  if (a >= 1e6) return `${(v / 1e6).toFixed(1)}M`;
  return v.toLocaleString(undefined, { maximumFractionDigits: 0 });
}

function eps(v: number | null | undefined): string {
  return v == null ? '—' : v.toFixed(Math.abs(v) < 10 ? 2 : 1);
}

function signed(p: number | null | undefined): string {
  return p == null ? '' : `${p > 0 ? '+' : ''}${p.toFixed(1)}%`;
}

function dateLabel(d: string): string {
  const dt = new Date(`${d}T00:00:00Z`);
  return dt.toLocaleDateString(undefined, { weekday: 'short', month: 'short', day: 'numeric', timeZone: 'UTC' });
}

function whenLabel(days: number): string {
  if (days === 0) return 'Today';
  if (days === 1) return 'Tomorrow';
  if (days < 0) return `${-days}d ago`;
  return `in ${days}d`;
}

const STATUS: Record<EarningsRow['status'], string> = {
  results_filed: 'Results filed',
  reported: 'Reported',
  awaiting: 'Date passed, results not yet seen',
  scheduled: 'Scheduled',
  no_data: 'No calendar data',
};

function Row({ r }: { r: EarningsRow }) {
  const navigate = useNavigate();
  const showLast = r.last && (r.status === 'reported' || r.status === 'results_filed' || r.status === 'awaiting'
    || r.status === 'scheduled');
  return (
    <div className="py-3 grid grid-cols-1 md:grid-cols-[minmax(0,1.3fr)_minmax(0,1fr)_minmax(0,1.2fr)] gap-x-6 gap-y-1.5">
      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <span className="font-semibold text-content-high tabular-nums">{r.ticker}</span>
          {r.status !== 'scheduled' && (
            <span className={`px-1.5 py-px rounded text-[10px] tracking-wide ${badgeTone(r.status === 'results_filed' ? 'solid' : 'outline')}`}>
              {STATUS[r.status].toUpperCase()}
            </span>
          )}
        </div>
        <div className="text-[12px] text-content-muted truncate">{r.name || ''}</div>
        {r.report?.run_id && (
          <button type="button" onClick={() => navigate(`/report/${r.report!.run_id}`)}
            className="text-[12px] text-content-muted hover:text-content-high hover:underline">
            Our report{r.report.rating ? ` · ${r.report.rating}` : ''}
          </button>
        )}
      </div>

      <div className="text-[13px]">
        {r.next ? (
          <>
            <div className="text-content-high">
              {dateLabel(r.next.date)} <span className="text-content-muted">· {whenLabel(r.next.days)}</span>
            </div>
            <div className="text-content-muted tabular-nums">
              Consensus EPS {eps(r.next.eps_estimate)} · Rev {money(r.next.revenue_estimate)}
            </div>
          </>
        ) : <div className="text-content-muted">No date announced</div>}
        {r.results_filing && (
          <a href={r.results_filing.url || undefined} target="_blank" rel="noopener noreferrer"
            className="mt-1 inline-flex items-start gap-1 text-content-high hover:underline">
            <span>{r.results_filing.source || 'Filing'}: {r.results_filing.title}</span>
            <ExternalLink className="w-3 h-3 mt-1 shrink-0 opacity-60" />
          </a>
        )}
      </div>

      <div className="text-[13px] tabular-nums">
        {showLast && r.last ? (
          <>
            <div className="text-content-muted">Last quarter · {dateLabel(r.last.date)}</div>
            <div className="text-content-medium">
              EPS {eps(r.last.eps_actual)} vs {eps(r.last.eps_estimate)}
              {r.last.eps_surprise_pct != null && <span className="font-semibold text-content-high"> {signed(r.last.eps_surprise_pct)}</span>}
            </div>
            <div className="text-content-medium">
              Rev {money(r.last.revenue_actual)} vs {money(r.last.revenue_estimate)}
              {r.last.revenue_surprise_pct != null && <span className="font-semibold text-content-high"> {signed(r.last.revenue_surprise_pct)}</span>}
              {r.last.revenue_basis_mismatch && (
                <span className="text-content-muted" title="The provider's actual and estimate are on different bases (e.g. half-year vs quarter); no surprise is shown."> · basis differs</span>
              )}
            </div>
          </>
        ) : <div className="text-content-muted">{r.status === 'no_data' ? STATUS.no_data : 'No reported quarter on file'}</div>}
      </div>
    </div>
  );
}

function Section({ title, rows, note }: { title: string; rows: EarningsRow[]; note?: string }) {
  if (rows.length === 0) return null;
  return (
    <section className="mb-8">
      <h2 className="text-[13px] font-semibold text-content-muted uppercase tracking-wide mb-1">{title}</h2>
      {note && <p className="text-[12px] text-content-muted mb-1">{note}</p>}
      <div className="border-t border-border flex flex-col divide-y divide-border/40">
        {rows.map(r => <Row key={r.ticker} r={r} />)}
      </div>
    </section>
  );
}

export function CalendarPage() {
  const navigate = useNavigate();
  const [scope, setScope] = useState<TerminalScope | undefined>(undefined);
  const [data, setData] = useState<EarningsCalendar | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    setLoading(true);
    setError(null);
    getEarningsCalendar(scope, 60)
      .then(d => { setData(d); if (!scope) setScope(d.scope); })
      .catch(e => setError(e.message))
      .finally(() => setLoading(false));
  }, [scope]);

  useEffect(() => { load(); }, [load]);

  return (
    <PageContainer size="default">
      <div className="flex items-center justify-between gap-3 mb-5">
        <div>
          <h1 className="text-[32px] md:text-[36px] font-bold tracking-tight leading-none text-foreground">Earnings</h1>
          <p className="text-[13px] text-content-muted mt-2">Results dates, consensus, and what was reported.</p>
        </div>
        <Button variant="outline" size="sm" onClick={() => navigate('/news')} className="gap-1.5">
          <Newspaper className="w-4 h-4" /> News
        </Button>
      </div>

      <div className="flex items-center gap-2 overflow-x-auto scrollbar-hide pb-1 mb-5">
        {SCOPES.map(s => (
          <button key={s.id} type="button" className={pill(scope === s.id)} onClick={() => setScope(s.id)}>{s.label}</button>
        ))}
      </div>

      {loading && <Card className="p-8"><p className="text-xs text-content-muted text-center">Loading calendar…</p></Card>}
      {!loading && error && <Card className="p-6"><p className="text-xs text-content-high">{error}</p></Card>}

      {!loading && !error && data && data.tickers.length === 0 && (
        <Card className="p-8 flex flex-col items-center gap-3 text-center">
          <p className="text-[15px] text-content-high font-semibold">Nothing in this list yet</p>
          <Button size="sm" variant="outline" className="rounded-full" onClick={() => setScope('covered')}>Show covered companies</Button>
        </Card>
      )}

      {!loading && !error && data && data.tickers.length > 0 && (
        <>
          <Section title="Recent results" rows={data.recent}
            note="Results filed links the company's filing as soon as we see it; the provider's figures follow." />
          <Section title={`Next ${data.days} days`} rows={data.upcoming} />
          <Section title="Later" rows={data.later} />
          <p className="text-[11px] text-content-muted leading-relaxed">
            {data.source} Figures are as the provider reports them. Consensus is the provider's, not ours.
          </p>
        </>
      )}
    </PageContainer>
  );
}
