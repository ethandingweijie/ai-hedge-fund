/**
 * NewsPage — the news terminal (owner, 2026-12-06).
 *
 * Stories, not headlines: the server groups each ticker's articles into stories (the same clustering the
 * material-event watcher judges) and adds the company's own non-routine filings, then scores each one 0-100 by a
 * disclosed rule (services/news_terminal.py). The reader picks a scope (their holdings + watchlist, either alone, or
 * the covered universe), an importance floor, and Latest or Top.
 *
 * Live: the existing news stream (useNewsStream) signals that something new was ingested for a ticker in scope;
 * the page then re-reads the feed (debounced), because a new article may extend a story rather than start one.
 *
 * Colour: monochrome. Green and red are reserved for price change (lib/semanticColors.ts); a story's direction is
 * written as a word, its weight carried by text emphasis and a neutral bar.
 */

import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { CalendarDays } from 'lucide-react';
import { Card } from '@/components/ui/card';
import { Button } from '@/components/ui/button';
import { PageContainer } from '@/components/layout/PageContainer';
import { getNewsTerminal, type NewsArticle, type TerminalFeed, type TerminalScope } from '@/lib/api';
import { StoryRow } from '@/components/news/StoryRow';
import { useNewsStream } from '@/hooks/useNewsStream';
import { useI18n } from '@/i18n';

const SCOPES: { id: TerminalScope; label: string; hint: string }[] = [
  { id: 'mine', label: 'Following', hint: 'Your holdings and watchlist' },
  { id: 'holdings', label: 'Holdings', hint: 'Your portfolio holdings' },
  { id: 'watchlist', label: 'Watchlist', hint: 'Your watchlist' },
  { id: 'covered', label: 'Covered', hint: 'Every company Equitable keeps a current report on' },
];

const WINDOWS: { hours: number; label: string }[] = [
  { hours: 24, label: '24h' },
  { hours: 48, label: '48h' },
  { hours: 168, label: '7d' },
];

function pill(active: boolean): string {
  return `h-8 px-3.5 rounded-full text-[13px] font-semibold border transition-colors whitespace-nowrap ${active
    ? 'bg-brand text-brand-foreground border-transparent'
    : 'text-foreground border-border hover:bg-muted'}`;
}

export function NewsPage() {
  const { t } = useI18n();
  const navigate = useNavigate();

  const [scope, setScope] = useState<TerminalScope | undefined>(undefined);
  const [minImportance, setMinImportance] = useState(10);
  const [sort, setSort] = useState<'latest' | 'top'>('latest');
  const [hours, setHours] = useState(48);
  const [tickerFilter, setTickerFilter] = useState<string | null>(null);

  const [feed, setFeed] = useState<TerminalFeed | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [lastLive, setLastLive] = useState<string | null>(null);

  const load = useCallback((isRefresh = false) => {
    if (isRefresh) setRefreshing(true); else setLoading(true);
    setError(null);
    // the importance floor and the ticker filter are applied here, so moving the slider never re-asks the server
    getNewsTerminal({ scope, sort, hours })
      .then(d => { setFeed(d); if (!scope) setScope(d.scope); })
      .catch(e => setError(e.message))
      .finally(() => { setLoading(false); setRefreshing(false); });
  }, [scope, sort, hours]);

  useEffect(() => { load(); }, [load]);

  // A pushed article may extend a story rather than start one, so re-read the feed (debounced) instead of
  // prepending the raw headline.
  const timer = useRef<number | null>(null);
  const onItem = useCallback((a: NewsArticle) => {
    setLastLive(a.symbol || null);
    if (timer.current) window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => load(true), 2500);
  }, [load]);
  useEffect(() => () => { if (timer.current) window.clearTimeout(timer.current); }, []);

  useNewsStream({
    tickers: feed?.tickers ?? [],
    onItem,
    onResync: useCallback(() => load(true), [load]),
  });

  const shown = useMemo(() => (feed?.stories ?? [])
    .filter(s => s.importance >= minImportance)
    .filter(s => !tickerFilter || s.ticker === tickerFilter), [feed, minImportance, tickerFilter]);

  const emptyScope = !loading && !error && feed && feed.tickers.length === 0;

  return (
    <PageContainer size="default">
      <div className="flex items-center justify-between gap-3 mb-5">
        <div>
          <h1 className="text-[32px] md:text-[36px] font-bold tracking-tight leading-none text-foreground">{t('News')}</h1>
          <p className="text-[13px] text-content-muted mt-2">
            Stories and company filings, grouped and ranked.
            {feed && <> {feed.tickers.length} companies · {feed.total} stories in {hours >= 168 ? '7 days' : `${hours}h`}.</>}
            {lastLive && <> Last update: {lastLive}.</>}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <Button variant="outline" size="sm" onClick={() => navigate('/calendar')} className="gap-1.5">
            <CalendarDays className="w-4 h-4" /> Earnings
          </Button>
          <Button variant="outline" size="sm" onClick={() => load(true)} disabled={loading || refreshing}>
            {refreshing ? t('Refreshing…') : t('Refresh')}
          </Button>
        </div>
      </div>

      <div className="flex items-center gap-2 overflow-x-auto scrollbar-hide pb-1 mb-3">
        {SCOPES.map(s => (
          <button key={s.id} type="button" title={s.hint} className={pill(scope === s.id)}
            onClick={() => { setTickerFilter(null); setScope(s.id); }}>{s.label}</button>
        ))}
      </div>

      <div className="flex flex-wrap items-center gap-x-5 gap-y-3 mb-4">
        <label className="flex items-center gap-3 text-[13px] text-content-medium">
          <span className="whitespace-nowrap">Importance ≥ <span className="tabular-nums font-semibold text-content-high">{minImportance}</span></span>
          <input type="range" min={0} max={90} step={5} value={minImportance}
            onChange={e => setMinImportance(Number(e.target.value))}
            className="w-36 accent-[var(--foreground)]" aria-label="Importance threshold" />
        </label>
        <div className="flex items-center gap-1.5">
          <button type="button" className={pill(sort === 'latest')} onClick={() => setSort('latest')}>Latest</button>
          <button type="button" className={pill(sort === 'top')} onClick={() => setSort('top')}
            title="Most important first within the window">Top</button>
        </div>
        <div className="flex items-center gap-1.5">
          {WINDOWS.map(w => (
            <button key={w.hours} type="button" className={pill(hours === w.hours)} onClick={() => setHours(w.hours)}>{w.label}</button>
          ))}
        </div>
        {tickerFilter && (
          <button type="button" className={pill(true)} onClick={() => setTickerFilter(null)}>{tickerFilter} ✕</button>
        )}
      </div>

      {loading && (
        <Card className="p-8"><p className="text-xs text-content-muted text-center">{t('Loading news…')}</p></Card>
      )}

      {!loading && error && (
        <Card className="p-6"><p className="text-xs text-content-high">{error}</p></Card>
      )}

      {emptyScope && (
        <Card className="p-8 flex flex-col items-center gap-3 text-center">
          <p className="text-[15px] text-content-high font-semibold">
            {scope === 'holdings' ? 'No holdings yet' : scope === 'watchlist' ? 'No watchlist yet' : 'Nothing followed yet'}
          </p>
          <div className="flex gap-2">
            <Button size="sm" variant="outline" className="rounded-full" onClick={() => setScope('covered')}>Show covered companies</Button>
            <Button size="sm" className="rounded-full" onClick={() => navigate(scope === 'holdings' ? '/portfolio' : '/watchlist')}>
              {scope === 'holdings' ? 'Add holdings' : t('Add tickers')}
            </Button>
          </div>
        </Card>
      )}

      {!loading && !error && feed && feed.tickers.length > 0 && shown.length === 0 && (
        <Card className="p-8">
          <p className="text-xs text-content-muted text-center">
            No stories {minImportance > 0 ? `at importance ${minImportance} or above ` : ''}in this window.
          </p>
        </Card>
      )}

      {!loading && !error && shown.length > 0 && (
        <div className="border-t border-border flex flex-col divide-y divide-border/40">
          {shown.map(s => <StoryRow key={s.id} s={s} onTicker={setTickerFilter} />)}
        </div>
      )}

      {!loading && feed && (
        <p className="text-[11px] text-content-muted mt-6 leading-relaxed">
          Importance is a fixed rule, not a forecast: a story or filing our materiality review judged material scores
          66-99 by severity; one judged not material scores at most 40; one not yet reviewed is scored on its coverage
          (reputable newsrooms, number of articles, words like "probe" or "profit warning") and capped at 55; law-firm
          notices seeking plaintiffs score 8, under the default floor of 10. Hover a
          bar for the reason. Headlines are the publishers' own; US news reaches us with the provider's delay of a few
          hours, filings within the hour.
        </p>
      )}
    </PageContainer>
  );
}
