/**
 * NewsPanel — the report's News tab: one company's stories, filings and next results (owner, 2026-12-06).
 *
 * The same feed as the news terminal (/news), scoped to this ticker: articles grouped into stories, the company's
 * non-routine filings beside them, each with the materiality desk's verdict when it has one and the disclosed
 * importance score (services/news_terminal.py). Above them, the next results date with the provider's consensus --
 * or, once the filing watcher has seen it, the results filing itself (services/earnings_board.py).
 *
 * Mounted on BOTH render paths (desktop ReportPage / ReportViewPage and mobile V2ReportView) through this one
 * component, so the tab cannot exist on one and not the other.
 */

import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ExternalLink } from 'lucide-react';
import { Card } from '@/components/ui/card';
import {
  getEarningsCalendar, getNewsTerminal, type EarningsRow, type TerminalStory,
} from '@/lib/api';
import { StoryRow } from '@/components/news/StoryRow';
import { useNewsStream } from '@/hooks/useNewsStream';
import type { FreshnessDeltaEvent } from '@/lib/reportTypes';
import { useI18n } from '@/i18n';

interface NewsPanelProps {
  ticker: string;
  /** News the report itself reviewed (freshness_delta events); shown when the live feed is empty. */
  reportEvents?: FreshnessDeltaEvent[] | null;
}

/** Law-firm plaintiff notices score 8; the tab, like the terminal, starts above them. */
const FLOOR = 10;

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
  return p == null ? '' : ` (${p > 0 ? '+' : ''}${p.toFixed(1)}%)`;
}

function day(d: string): string {
  return new Date(`${d}T00:00:00Z`).toLocaleDateString(undefined,
    { weekday: 'short', month: 'short', day: 'numeric', timeZone: 'UTC' });
}

function EarningsLine({ r }: { r: EarningsRow }) {
  const navigate = useNavigate();
  if (r.status === 'no_data') return null;
  return (
    <div className="rounded-md bg-surface-2 px-3 py-2 text-[12px] leading-relaxed">
      {r.results_filing ? (
        <a href={r.results_filing.url || undefined} target="_blank" rel="noopener noreferrer"
          className="inline-flex items-start gap-1 font-semibold text-content-high hover:underline">
          Results filed: {r.results_filing.source || 'Filing'} {r.results_filing.title}
          <ExternalLink className="w-3 h-3 mt-0.5 shrink-0 opacity-60" />
        </a>
      ) : r.next ? (
        <div className="text-content-high">
          <span className="font-semibold">Next results {day(r.next.date)}</span>
          <span className="text-content-muted tabular-nums">
            {' '}· consensus EPS {eps(r.next.eps_estimate)} · revenue {money(r.next.revenue_estimate)}
          </span>
        </div>
      ) : null}
      {r.last && (
        <div className="text-content-muted tabular-nums">
          Last quarter ({day(r.last.date)}): EPS {eps(r.last.eps_actual)} vs {eps(r.last.eps_estimate)}{signed(r.last.eps_surprise_pct)}
          {r.last.revenue_actual != null && <> · revenue {money(r.last.revenue_actual)} vs {money(r.last.revenue_estimate)}
            {r.last.revenue_basis_mismatch ? ' (basis differs)' : signed(r.last.revenue_surprise_pct)}</>}
        </div>
      )}
      <button type="button" onClick={() => navigate('/calendar')}
        className="text-content-muted hover:text-content-high hover:underline">Earnings calendar</button>
      <span className="text-content-muted"> · consensus and figures: Financial Modeling Prep</span>
    </div>
  );
}

export function NewsPanel({ ticker, reportEvents: reportEventsIn }: NewsPanelProps) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const reportEvents = (reportEventsIn ?? []).filter((e) => e.headline);
  const [stories, setStories] = useState<TerminalStory[]>([]);
  const [earnings, setEarnings] = useState<EarningsRow | null>(null);
  const [sort, setSort] = useState<'latest' | 'top'>('latest');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback((quiet = false) => {
    if (!ticker) return;
    if (!quiet) setLoading(true);
    setError(null);
    getNewsTerminal({ scope: 'ticker', ticker, hours: 168, sort, limit: 40 })
      .then(d => setStories(d.stories))
      .catch(e => { if (!quiet) setError(e.message); })
      .finally(() => { if (!quiet) setLoading(false); });
  }, [ticker, sort]);

  useEffect(() => { load(); }, [load]);

  useEffect(() => {
    if (!ticker) return;
    let live = true;
    getEarningsCalendar(undefined, 60, ticker)
      .then(d => { if (live) setEarnings([...d.recent, ...d.upcoming, ...d.later][0] ?? null); })
      .catch(() => { /* the calendar line is optional */ });
    return () => { live = false; };
  }, [ticker]);

  // A pushed article may extend a story rather than start one: re-read the feed (debounced, quietly).
  const timer = useRef<number | null>(null);
  const onItem = useCallback(() => {
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => load(true), 2500);
  }, [load]);
  useEffect(() => () => { if (timer.current) window.clearTimeout(timer.current); }, []);

  useNewsStream({
    tickers: ticker ? [ticker] : [],
    onItem,
    onResync: useCallback(() => load(true), [load]),
  });

  const shown = stories.filter(s => s.importance >= FLOOR);
  const hidden = stories.length - shown.length;

  return (
    <Card className="p-4 flex flex-col gap-3 h-full">
      <div className="flex items-center justify-between shrink-0 gap-2">
        <h3 className="text-xs font-semibold uppercase tracking-wider text-muted-foreground">Stories &amp; filings</h3>
        <div className="flex items-center gap-1 text-[11px]">
          {(['latest', 'top'] as const).map(k => (
            <button key={k} type="button" onClick={() => setSort(k)}
              className={`px-2 py-0.5 rounded-full font-semibold ${sort === k
                ? 'bg-surface-2 text-content-high' : 'text-content-muted hover:text-content-high'}`}>
              {k === 'latest' ? 'Latest' : 'Top'}
            </button>
          ))}
          <button type="button" onClick={() => navigate('/news')}
            className="ml-1 text-content-muted hover:text-content-high hover:underline">All news</button>
        </div>
      </div>

      {earnings && <EarningsLine r={earnings} />}

      {loading && (
        <p className="flex-1 text-xs text-muted-foreground flex items-center justify-center">Loading news…</p>
      )}

      {!loading && error && (
        <p className="text-xs text-content-high py-2">{error}</p>
      )}

      {/* Owner, 2026-11-27: the feed can be empty (no coverage for many SG/HK names) while the report itself
          reviewed news; say so and list what the report read instead of a flat "No recent news". */}
      {!loading && !error && shown.length === 0 && reportEvents.length > 0 && (
        <div className="py-1">
          <p className="text-xs text-muted-foreground">
            {t('Our live news feed has no items for {ticker} yet. This report reviewed these:', { ticker })}
          </p>
          <ul className="mt-2 flex flex-col divide-y divide-border/40">
            {reportEvents.map((e, i) => (
              <li key={i} className="py-2">
                <p className="text-[13px] font-medium text-foreground leading-snug">{e.headline}</p>
                {(e.date || e.relevance) && (
                  <p className="mt-0.5 text-xs text-muted-foreground leading-relaxed">
                    {e.date}{e.date && e.relevance ? ' · ' : ''}{e.relevance}
                  </p>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}

      {!loading && !error && shown.length === 0 && reportEvents.length === 0 && (
        <p className="text-xs text-muted-foreground py-2">
          {t('No recent news for {ticker}.', { ticker })}
        </p>
      )}

      {!loading && !error && shown.length > 0 && (
        <div className="flex-1 overflow-y-auto min-h-0 pr-1 flex flex-col divide-y divide-border/40">
          {shown.map(s => <StoryRow key={s.id} s={s} compact />)}
        </div>
      )}

      {!loading && !error && (shown.length > 0 || hidden > 0) && (
        <p className="text-[11px] text-content-muted shrink-0">
          Past 7 days.{hidden > 0 && ` ${hidden} law-firm notice${hidden === 1 ? '' : 's'} hidden.`} Scores are a fixed
          rule: material verdicts 66–99, unreviewed stories at most 55.
        </p>
      )}
    </Card>
  );
}
