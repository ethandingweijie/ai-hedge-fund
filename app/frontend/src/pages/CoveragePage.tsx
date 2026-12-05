/**
 * Coverage (owner, 2026-12-03, P0-1): the companies Equitable keeps a current report on.
 *
 * Built on the History page's design (owner instruction: Equitable's own report/history look and wording): the
 * TabHero title, the same row geometry (ticker + company, Buy / Hold / Sell pill + age badge on the left, the
 * 12-month target with its upside under a shared "Target" column header on the right), a single bordered list on
 * mobile and a two-column card grid on desktop. Monochrome apart from the upside, which is a price change
 * (lib/semanticColors.ts).
 *
 * Public (readable before sign-in); opening a report needs a sign-in (reading is free), and the sign-in returns the
 * user to that report.
 */
import { useEffect, useMemo, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import { ChevronRight } from 'lucide-react';
import type { CoveredName } from '@/lib/api';
import { loadCoverage, useCoverage } from '@/lib/coverage';
import { actionTone } from '@/lib/semanticColors';
import { ratingWords } from '@/lib/ratingVocab';
import { currencyCodeSymbol, parseBackendIso } from '@/lib/utils';
import { Delta } from '@/components/v2/shared';
import { TabHero } from '@/components/layout/TabHero';
import { useLayoutMode } from '@/contexts/layout-mode-context';
import { useAuth } from '@/contexts/auth-context';
import { useI18n } from '@/i18n';

const GROUPS: { market: string; label: string }[] = [
  { market: 'US', label: 'United States' },
  { market: 'HK', label: 'Hong Kong' },
  { market: 'US-China', label: 'China ADRs' },
];

function target(v: number | null, ccy: string): string | null {
  if (v == null) return null;
  // Two decimals below 100, as History and the report show them.
  const digits = v < 100 ? 2 : 0;
  return `${currencyCodeSymbol(ccy)}${v.toLocaleString(undefined, { minimumFractionDigits: digits, maximumFractionDigits: digits })}`;
}

/** History's report-age badge: days since the report, amber once it is a week old. */
function AgeBadge({ runAt }: { runAt: string }) {
  const { t } = useI18n();
  const d = parseBackendIso(runAt);
  const age = Math.floor((Date.now() - d.getTime()) / 86400000);
  if (Number.isNaN(age)) return null;
  const fresh = age < 7;
  return (
    <span
      title={`${t('Updated')} ${d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' })}`}
      className={`text-xs font-semibold tabular-nums px-1.5 py-0.5 rounded-full border whitespace-nowrap ${
        fresh ? 'bg-surface-2 text-content-high border-[var(--hairline)]' : 'bg-amber-500/10 text-warning border-amber-500/20'}`}
    >
      {age <= 0 ? t('today') : `${age}d`}
    </span>
  );
}

function RatingPill({ row }: { row: CoveredName }) {
  const { t } = useI18n();
  const w = ratingWords({ research_rating: row.rating_code, rating_label: row.rating, under_review: row.under_review });
  if (!w) return null;
  return (
    <span className={`inline-flex items-center rounded-md font-semibold tracking-wide text-xs px-1.5 py-0.5 ${actionTone(w.toneKey)}`}
          title={w.secondary ? t(w.secondary) : undefined}>
      {t(w.primary)}
    </span>
  );
}

function CoverageRow({ row, isDesktop, className, onOpen }: {
  row: CoveredName; isDesktop: boolean; className: string; onOpen: () => void;
}) {
  const { t } = useI18n();
  const clickable = row.status === 'ready' && !!row.run_id;
  const tgt = target(row.target, row.currency);
  return (
    <button type="button" disabled={!clickable} onClick={onOpen}
            className={`w-full text-left flex items-center transition-colors ${isDesktop ? 'px-4 py-3 gap-5' : 'px-3 py-4 gap-2'}
              ${clickable ? 'active:bg-muted/60 hover:bg-muted/40' : 'cursor-default'} ${className}`}>
      <div className="min-w-0 flex-1">
        <span className={`font-semibold text-foreground tabular-nums tracking-tight ${isDesktop ? 'text-[15px]' : 'text-[13px]'}`}>
          {row.ticker}
        </span>
        <div className={`text-muted-foreground truncate ${isDesktop ? 'text-[12.5px]' : 'text-xs'}`}>{row.name}</div>
        <div className="mt-1 flex items-center gap-1.5">
          {row.status === 'ready' ? (
            <>
              <RatingPill row={row} />
              {row.run_at && <AgeBadge runAt={row.run_at} />}
            </>
          ) : (
            <span className="text-xs text-muted-foreground">
              {row.status === 'queued' ? t('Report in preparation') : t('Report not yet published')}
            </span>
          )}
        </div>
      </div>
      <div className={isDesktop ? 'shrink-0 w-24 text-center' : 'w-[72px] shrink-0 text-center'}>
        {tgt ? (
          <>
            <div className={`font-semibold text-foreground tabular-nums ${isDesktop ? 'text-[17px]' : 'text-[13px]'}`}>{tgt}</div>
            <div className={isDesktop ? 'text-[12px]' : 'text-xs'}><Delta v={row.upside_pct} /></div>
          </>
        ) : (
          <div className="text-xs text-muted-foreground/70">—</div>
        )}
      </div>
      <ChevronRight width={14} height={14} className={clickable ? 'text-muted-foreground/60 shrink-0' : 'invisible shrink-0'} />
    </button>
  );
}

export function CoveragePage() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const { user } = useAuth();
  const { mode } = useLayoutMode();
  const isDesktop = mode === 'desktop';
  const rows = useCoverage();
  const [loaded, setLoaded] = useState(rows.length > 0);
  useEffect(() => { void loadCoverage().then(() => setLoaded(true)); }, []);

  const groups = useMemo(() => GROUPS.map(g => ({ ...g, rows: rows.filter(r => r.market === g.market) }))
    .filter(g => g.rows.length > 0), [rows]);
  const published = rows.filter(r => r.status === 'ready').length;

  const open = (r: CoveredName) => {
    if (r.status !== 'ready' || !r.run_id) return;
    const to = `/report/${r.run_id}`;
    if (user) navigate(to);
    else navigate('/login', { state: { from: to } });
  };

  const header = (
    <div className={`items-center px-3 mx-px pb-1 ${isDesktop ? 'gap-5 px-4' : 'gap-2'} flex`}>
      <div className="flex-1" />
      <div className={`${isDesktop ? 'w-24' : 'w-[72px]'} shrink-0 text-center text-xs font-medium text-muted-foreground`}>{t('Target')}</div>
      <div className="w-[14px] shrink-0" />
    </div>
  );

  return (
    <div className="min-h-full flex flex-col bg-background ui-flat">
      <TabHero title={t('Coverage')} />
      <div className={`w-full mx-auto flex flex-1 flex-col px-3 pt-3 pb-10 gap-6 ${isDesktop ? 'max-w-7xl' : 'max-w-5xl'}`}>
        <div className="flex items-center justify-between px-1">
          <span className="text-xs font-semibold text-muted-foreground">{t('Companies we cover')}</span>
          <span className="flex items-center gap-3">
            <span className="text-xs text-muted-foreground/70">
              {loaded ? t('{n} of {total} published', { n: published, total: rows.length }) : t('Loading…')}
            </span>
            {published >= 2 && (
              <button type="button" onClick={() => navigate('/compare')}
                      className="h-7 px-2.5 rounded-full border border-border text-xs font-medium text-foreground hover:bg-muted">
                {t('Compare reports')}
              </button>
            )}
          </span>
        </div>

        {groups.map(g => (
          <section key={g.market}>
            <div className="px-1 mb-1.5 text-xs font-semibold text-muted-foreground">{t(g.label)}</div>
            {isDesktop ? (
              <>
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 pb-1">
                  {header}
                  <div className="hidden lg:block">{header}</div>
                </div>
                <div className="grid grid-cols-1 lg:grid-cols-2 gap-3 items-start">
                  {g.rows.map(r => <CoverageRow key={r.ticker} row={r} isDesktop
                    className="rounded-lg border border-border shadow-sm bg-card" onOpen={() => open(r)} />)}
                </div>
              </>
            ) : (
              <>
                {header}
                <div className="rounded-lg border border-border bg-card overflow-hidden shadow-sm">
                  {g.rows.map((r, i) => <CoverageRow key={r.ticker} row={r} isDesktop={false}
                    className={i > 0 ? 'border-t border-border/60' : ''} onOpen={() => open(r)} />)}
                </div>
              </>
            )}
          </section>
        ))}

        {loaded && (
          <p className="px-1 text-xs text-muted-foreground/80">
            {t('Each report is kept current by Equitable: a material filing triggers a new analysis. Upside is the 12-month target against the price on the report date. Opening a report is free; running your own analysis uses credits.')}
          </p>
        )}
      </div>
    </div>
  );
}
