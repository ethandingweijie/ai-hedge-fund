/**
 * ETF look-through page (owner, 2026-12-09). Opened from the landing search for a fund (never a run).
 *
 * Top to bottom: what the fund is (issuer, fee, AUM, top-10 holdings, sector and country weights); the look-through
 * headline (only for a launch-list fund with >= the coverage threshold of its weight valued by Equitable); the holdings
 * table, every row a component of the headline (weight x (IV / price - 1); uncovered rows at market, 1.0); the latest
 * stored Fund Flow / Momentum readings. Out-of-scope funds show their holdings and a plain sentence, no number, and
 * cost nothing. The server decides scope, value and charge; this page only renders.
 *
 * Monochrome (Uber Base): green / red only on the upside figures, as the Coverage page shows report upside.
 */
import { RESEARCH_NOTICE } from '@/lib/legal';
import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router-dom';
import { ChevronRight } from 'lucide-react';
import { getEtfPage, type EtfPage as EtfPageData, type EtfHoldingRow } from '@/lib/api';
import { actionTone } from '@/lib/semanticColors';
import { ratingWords } from '@/lib/ratingVocab';
import { currencyCodeSymbol, parseBackendIso } from '@/lib/utils';
import { Delta } from '@/components/v2/shared';
import { TabHero } from '@/components/layout/TabHero';
import { useLayoutMode } from '@/contexts/layout-mode-context';
import { useI18n } from '@/i18n';

const pct = (v: number | null | undefined, digits = 1) =>
  v == null ? '—' : `${(v * 100).toFixed(digits)}%`;

function money(v: number | null | undefined, ccy?: string | null): string {
  if (v == null) return '—';
  const sym = currencyCodeSymbol(ccy || 'USD');
  const a = Math.abs(v);
  if (a >= 1e12) return `${sym}${(v / 1e12).toFixed(2)}T`;
  if (a >= 1e9) return `${sym}${(v / 1e9).toFixed(1)}B`;
  if (a >= 1e6) return `${sym}${(v / 1e6).toFixed(0)}M`;
  return `${sym}${v.toLocaleString(undefined, { maximumFractionDigits: 2 })}`;
}

function price(v: number | null, ccy: string | null): string {
  if (v == null) return '—';
  const digits = v < 100 ? 2 : 0;
  return `${currencyCodeSymbol(ccy || 'USD')}${v.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

function Section({ title, children }: { title: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <h2 className="px-1 text-[15px] font-semibold text-muted-foreground">{title}</h2>
      {children}
    </section>
  );
}

function Fact({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <div className="text-[13px] text-muted-foreground">{label}</div>
      <div className="text-[17px] font-semibold text-foreground tabular-nums truncate">{value}</div>
    </div>
  );
}

/** A labelled weight bar: monochrome, the share of the fund. */
function WeightBars({ rows }: { rows: { label: string; weight: number }[] }) {
  if (!rows.length) return <p className="px-1 text-[15px] text-muted-foreground">—</p>;
  const max = Math.max(...rows.map(r => r.weight), 0.0001);
  return (
    <div className="flex flex-col gap-1.5 px-1">
      {rows.map(r => (
        <div key={r.label} className="flex items-center gap-3 text-[14px]">
          <span className="w-40 shrink-0 truncate text-foreground">{r.label}</span>
          <span className="flex-1 h-2 rounded-full bg-surface-2 overflow-hidden">
            <span className="block h-full bg-foreground/70 rounded-full" style={{ width: `${(r.weight / max) * 100}%` }} />
          </span>
          <span className="w-14 shrink-0 text-right tabular-nums text-muted-foreground">{pct(r.weight)}</span>
        </div>
      ))}
    </div>
  );
}

function RatingPill({ row }: { row: EtfHoldingRow }) {
  const { t } = useI18n();
  const w = ratingWords({ research_rating: row.rating_code, rating_label: row.rating, under_review: row.under_review });
  if (!w) return null;
  return (
    <span className={`inline-flex items-center rounded-md font-semibold tracking-wide text-xs px-1.5 py-0.5 ${actionTone(w.toneKey)}`}>
      {t(w.primary)}
    </span>
  );
}

function basisText(row: EtfHoldingRow, t: (s: string, v?: Record<string, string | number>) => string): string {
  if (row.basis === 'valued') return '';
  if (row.basis === 'under_review') return t('Report under review; held at market price');
  if (row.basis === 'no_value') return t('Report publishes no value; held at market price');
  if (row.basis === 'no_ratio') return t('{r} report covers this company, but the share ratio between the listings is not on file; held at market price', { r: row.report_ticker ?? '' });
  return t('No Equitable report; held at market price');
}

/** How a row valued through another listing's report was converted: the report, the share ratio and the FX. */
function viaText(row: EtfHoldingRow, t: (s: string, v?: Record<string, string | number>) => string): string {
  const v = row.via;
  if (!v) return '';
  const parts = [t('Valued with the {r} report', { r: v.report_ticker ?? '' })];
  if (v.kind === 'dual_listing' && v.shares != null) {
    parts.push(v.shares >= 1 ? t('{n} {r} shares per share', { n: +v.shares.toFixed(4), r: v.report_ticker ?? '' })
                             : t('1 {r} share per {n} shares', { n: +(1 / v.shares).toFixed(4), r: v.report_ticker ?? '' }));
  }
  if (v.fx != null && v.fx !== 1) parts.push(`${v.fx_pair} ${v.fx.toFixed(4)}${v.fx_source === 'fallback' ? ` (${t('fallback rate')})` : ''}`);
  if (v.reason === 'no_fx_display') parts.push(t('no exchange rate available, figures shown in the report’s currency'));
  parts.push(t('IV and price from the report date'));
  return parts.join(' · ');
}

function HoldingRow({ row, showValues, isDesktop }: { row: EtfHoldingRow; showValues: boolean; isDesktop: boolean }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const link = row.run_id ? `/report/${row.run_id}` : null;
  const ivUp = row.ratio != null && row.basis === 'valued' ? (row.ratio - 1) * 100 : null;
  return (
    <button type="button" disabled={!link} onClick={() => link && navigate(link)}
            className={`w-full text-left flex items-center gap-3 px-1 py-3 border-t border-border/50 bg-background
              ${link ? 'hover:bg-muted/40 active:bg-muted/60' : 'cursor-default'}`}>
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="font-mono text-[15px] font-bold text-foreground">{row.ticker}</span>
          {row.run_id && <RatingPill row={row} />}
        </div>
        <div className="text-muted-foreground truncate text-[14px] leading-5">{row.name}</div>
        {row.basis !== 'valued' && <div className="text-[12px] text-muted-foreground/80">{basisText(row, t)}</div>}
        {row.basis === 'valued' && row.via && (
          <div className="text-[12px] text-muted-foreground/80">{viaText(row, t)}</div>
        )}
      </div>
      <div className="w-16 shrink-0 text-right tabular-nums text-[15px] text-foreground">{pct(row.weight, 2)}</div>
      {showValues && (
        <>
          {isDesktop && (
            <div className="w-40 shrink-0 text-right tabular-nums text-[14px] text-muted-foreground">
              {row.basis === 'valued' ? `${price(row.iv, row.currency)} / ${price(row.price, row.currency)}` : t('at market')}
            </div>
          )}
          <div className="w-16 shrink-0 text-right text-[14px]">{ivUp != null ? <Delta v={ivUp} /> : <span className="text-muted-foreground/70">0.0%</span>}</div>
          <div className="w-16 shrink-0 text-right text-[14px] tabular-nums">
            {row.contribution != null ? <Delta v={row.contribution * 100} unit="pp" /> : '—'}
          </div>
        </>
      )}
      <ChevronRight width={16} height={16} className={link ? 'text-muted-foreground/60 shrink-0' : 'invisible shrink-0'} />
    </button>
  );
}

const MARKET_NAMES: Record<string, string> = {
  US: 'United States', HK: 'Hong Kong', SG: 'Singapore', CN: 'China A-shares', JP: 'Japan', KR: 'Korea',
  other: 'Other markets',
};

export function EtfPage() {
  const { t } = useI18n();
  const { ticker = '' } = useParams<{ ticker: string }>();
  const { mode } = useLayoutMode();
  const isDesktop = mode === 'desktop';
  const [page, setPage] = useState<EtfPageData | null>(null);
  const [error, setError] = useState<{ msg: string; planLimit?: boolean } | null>(null);

  useEffect(() => {
    let live = true;
    setPage(null);
    setError(null);
    getEtfPage(ticker)
      .then(p => { if (live) setPage(p); })
      .catch((e: Error & { planLimit?: boolean }) => { if (live) setError({ msg: e.message, planLimit: e.planLimit }); });
    return () => { live = false; };
  }, [ticker]);

  const lt = page?.look_through ?? null;
  const showValues = !!lt?.publishable;
  const outOfScope = page && !page.scope.in_scope;

  return (
    <div className="min-h-full flex flex-col bg-background ui-flat">
      <TabHero title={page?.ticker ?? ticker.toUpperCase()} menuStyle />
      <div className={`w-full mx-auto flex flex-1 flex-col pb-10 gap-9 ${isDesktop ? 'max-w-5xl px-4 pt-3' : 'max-w-5xl px-4 pt-1'}`}>
        {error && (
          <div className="px-1 flex flex-col gap-3">
            <p className="text-[15px] text-foreground">{error.msg}</p>
            {error.planLimit && (
              <Link to="/pricing" className="self-start h-10 px-4 inline-flex items-center rounded-full border border-border text-[15px] font-medium text-foreground hover:bg-muted">
                {t('See plans')}
              </Link>
            )}
          </div>
        )}
        {!page && !error && <p className="px-1 text-[15px] text-muted-foreground">{t('Loading…')}</p>}

        {page && (
          <>
            {/* ── What it is ─────────────────────────────────────────────── */}
            <section className="flex flex-col gap-4">
              <div className="px-1">
                <p className="text-[20px] font-semibold text-foreground leading-7">{page.name}</p>
                <p className="text-[15px] text-muted-foreground mt-0.5">
                  {[page.issuer, page.asset_class].filter(Boolean).join(' · ') || t('Exchange-traded fund')}
                </p>
              </div>
              <div className={`grid gap-4 px-1 ${isDesktop ? 'grid-cols-4' : 'grid-cols-2'}`}>
                <Fact label={t('Expense ratio')} value={pct(page.expense_ratio, 2)} />
                <Fact label={t('Assets (AUM)')} value={money(page.aum, page.aum_currency)} />
                <Fact label={t('Holdings')} value={page.holdings_count ? String(page.holdings_count) : '—'} />
                <Fact label={t('Price')} value={page.price != null ? price(page.price, page.aum_currency) : '—'} />
              </div>
            </section>

              <Section title={t('Top 10 holdings')}>
                <WeightBars rows={page.top_holdings.map(h => ({ label: `${h.ticker}${h.name ? ` · ${h.name}` : ''}`, weight: h.weight }))} />
              </Section>

            <div className={`grid gap-9 ${isDesktop ? 'grid-cols-2' : 'grid-cols-1'}`}>
              <Section title={t('Sectors')}>
                <WeightBars rows={page.sector_weights.slice(0, 11).map(s => ({ label: t(s.sector), weight: s.weight }))} />
              </Section>
              <Section title={t('Countries')}>
                <WeightBars rows={(page.country_weights.length ? page.country_weights.map(c => ({ label: t(c.country), weight: c.weight }))
                  : Object.entries(page.market_weights).map(([k, v]) => ({ label: t(MARKET_NAMES[k] ?? k), weight: v }))).slice(0, 10)} />
              </Section>
            </div>

            {/* ── Look-through value ─────────────────────────────────────── */}
            <Section title={t('Look-through value')}>
              <div className="px-1 flex flex-col gap-2">
                {outOfScope ? (
                  <p className="text-[17px] text-foreground leading-6">
                    {t('Equitable values companies; this fund has no look-through value because {why}.',
                       { why: t(page.scope.sentence || 'it is not on our ETF list yet') })}
                  </p>
                ) : lt?.publishable && lt.upside != null ? (
                  <>
                    <p className="text-[28px] font-semibold text-foreground leading-9 flex items-center gap-3">
                      {t('Look-through upside')} <Delta v={lt.upside * 100} unit="%" />
                    </p>
                    <p className="text-[15px] text-muted-foreground">
                      {t('{c} of the fund by weight valued by Equitable; the rest held at market price.', { c: pct(lt.covered_weight, 0) })}
                    </p>
                    <p className="text-[13px] text-muted-foreground/80">
                      {t('Before fees {g}; less one year of the expense ratio ({f}).', {
                        g: `${((lt.gross_upside ?? 0) * 100).toFixed(1)}%`,
                        f: lt.fee != null ? pct(lt.fee, 2) : t('not available'),
                      })}
                    </p>
                  </>
                ) : (
                  <>
                    <p className="text-[17px] text-foreground leading-6">
                      {t('No look-through value: Equitable covers {c} of this fund by weight, below the {th} we need to value it.',
                         { c: pct(lt?.covered_weight ?? 0, 0), th: pct(page.coverage_threshold, 0) })}
                    </p>
                    <p className="text-[13px] text-muted-foreground/80">{t('No credit was used for this page.')}</p>
                  </>
                )}
                {page.billing.charged && (
                  <p className="text-[13px] text-muted-foreground/80">
                    {t('This page used {n} credit. Opening it again within {h} hours is free.', { n: page.billing.credits, h: page.billing.window_hours })}
                  </p>
                )}
                {page.billing.reason === 'reopen' && (
                  <p className="text-[13px] text-muted-foreground/80">{t('Opened again within {h} hours: no credit used.', { h: page.billing.window_hours })}</p>
                )}
                {outOfScope && <p className="text-[13px] text-muted-foreground/80">{t('No credit was used for this page.')}</p>}
              </div>
            </Section>

            {/* ── Holdings ───────────────────────────────────────────────── */}
            {lt ? (
              <Section title={t('Holdings')}>
                <div className="flex items-center gap-3 px-1 pb-1 text-[13px] font-semibold text-muted-foreground">
                  <div className="flex-1" />
                  <div className="w-16 text-right">{t('Weight')}</div>
                  {showValues && (
                    <>
                      {isDesktop && <div className="w-40 text-right">{t('IV / price')}</div>}
                      <div className="w-16 text-right">{t('Upside')}</div>
                      <div className="w-16 text-right">{t('Adds')}</div>
                    </>
                  )}
                  <div className="w-4" />
                </div>
                <div className="flex flex-col">
                  {lt.rows.map(r => <HoldingRow key={r.ticker} row={r} showValues={showValues} isDesktop={isDesktop} />)}
                  {lt.other && (
                    <div className="flex items-center gap-3 px-1 py-3 border-t border-border/50">
                      <div className="flex-1 text-[14px] text-muted-foreground">
                        {t('{n} other holdings ({v} valued by Equitable)', { n: lt.other.count, v: lt.other.valued_count })}
                      </div>
                      <div className="w-16 text-right tabular-nums text-[15px]">{pct(lt.other.weight, 2)}</div>
                      {showValues && (
                        <>
                          {isDesktop && <div className="w-40" />}
                          <div className="w-16" />
                          <div className="w-16 text-right text-[14px]">{lt.other.contribution != null ? <Delta v={lt.other.contribution * 100} unit="pp" /> : '—'}</div>
                        </>
                      )}
                      <div className="w-4" />
                    </div>
                  )}
                  {showValues && lt.fee != null && (
                    <div className="flex items-center gap-3 px-1 py-3 border-t border-border/50">
                      <div className="flex-1 text-[14px] text-muted-foreground">{t('Expense ratio, one year')}</div>
                      <div className="w-16" />
                      {isDesktop && <div className="w-40" />}
                      <div className="w-16" />
                      <div className="w-16 text-right text-[14px]"><Delta v={-lt.fee * 100} unit="pp" /></div>
                      <div className="w-4" />
                    </div>
                  )}
                </div>
                <p className="px-1 text-[13px] text-muted-foreground/80 leading-5">
                  {showValues
                    ? t('Each covered holding counts at its report’s intrinsic value over the price that report priced against, both in its listing currency; every other holding counts at market price. Weights are normalised over the fund’s holdings list. “Adds” is each row’s share of the headline.')
                    : t('Ratings link to the current Equitable report. Values are shown only when the look-through is published.')}
                </p>
              </Section>
            ) : null}



            {/* ── Signals we already compute (stored readings only) ─────────── */}
            {(page.signals.fundflow || page.signals.momentum) && (
              <Section title={t('Signals')}>
                <div className="flex flex-col px-1">
                  {page.signals.fundflow && (
                    <Link to="/research-ideas/fundflow" className="flex items-center gap-3 py-3 border-t border-border/50 hover:bg-muted/40">
                      <div className="min-w-0 flex-1">
                        <div className="text-[15px] font-semibold text-foreground">
                          {t('Fund Flow')} · {page.signals.fundflow.label}{!page.signals.fundflow.primary && page.signals.fundflow.etf ? ` (${t('basket led by {e}', { e: page.signals.fundflow.etf })})` : ''}
                        </div>
                        <div className="text-[14px] text-muted-foreground">
                          {t(page.signals.fundflow.verdict ?? '—')}
                          {page.signals.fundflow.composite != null ? ` · ${page.signals.fundflow.composite.toFixed(1)}` : ''}
                          {page.signals.fundflow.created_at ? ` · ${parseBackendIso(page.signals.fundflow.created_at).toLocaleDateString()}` : ''}
                        </div>
                      </div>
                      <ChevronRight width={16} height={16} className="text-muted-foreground/60 shrink-0" />
                    </Link>
                  )}
                  {page.signals.momentum && (
                    <Link to="/research-ideas/momentum" className="flex items-center gap-3 py-3 border-t border-border/50 hover:bg-muted/40">
                      <div className="min-w-0 flex-1">
                        <div className="text-[15px] font-semibold text-foreground">{t('Momentum')}{page.signals.momentum.label ? ` · ${page.signals.momentum.label}` : ''}</div>
                        <div className="text-[14px] text-muted-foreground">
                          {t(page.signals.momentum.verdict ?? '—')}
                          {page.signals.momentum.composite != null ? ` · ${page.signals.momentum.composite.toFixed(1)}` : ''}
                          {page.signals.momentum.created_at ? ` · ${parseBackendIso(page.signals.momentum.created_at).toLocaleDateString()}` : ''}
                        </div>
                      </div>
                      <ChevronRight width={16} height={16} className="text-muted-foreground/60 shrink-0" />
                    </Link>
                  )}
                </div>
                <p className="px-1 text-[13px] text-muted-foreground/80">{t('The latest stored readings from these screens; opening this page does not run them.')}</p>
              </Section>
            )}

            {/* Compliance (launch review 2026-12-10): the look-through upside is research, not advice. */}
            <p className="px-1 text-[12px] leading-5 text-muted-foreground/70">{RESEARCH_NOTICE}</p>

            {page.holdings_source && (
              <p className="px-1 text-[13px] text-muted-foreground/80">
                {page.holdings_source.ticker
                  ? t('Holdings from {src}, which tracks the same index ({index}).',
                      { src: page.holdings_source.ticker, index: page.holdings_source.index })
                  : t('Holdings are the {index} index weights from {provider}, as of {d}; the fund fully replicates the index.',
                      { index: page.holdings_source.index, provider: page.holdings_source.provider || 'the index provider',
                        d: page.holdings_source.as_of || '—' })}
              </p>
            )}

            {page.fetched_at && (
              <p className="px-1 text-[13px] text-muted-foreground/80">
                {t('Fund data via FMP, updated {d}.', { d: new Date(page.fetched_at).toLocaleString() })}
              </p>
            )}
          </>
        )}
      </div>
    </div>
  );
}
