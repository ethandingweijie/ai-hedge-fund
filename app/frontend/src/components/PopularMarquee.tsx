/**
 * PopularMarquee -- the "Popular" rolling ticker bar of the new-analysis screen, with each company's logo.
 *
 * Lifted out of ReportPage (P0-3, owner 2026-12-03) so the signed-out landing shows the very same bar. The caller
 * owns the data (GET /analysis/popular-tickers) and what a tap does. Green/red: day price change only.
 */
import type { PopularTicker } from '@/lib/api';
import { currencySymbol } from '@/lib/utils';
import { CompanyLogo } from '@/components/CompanyLogo';
import { useI18n } from '@/i18n';

export function PopularMarquee({ items, onPick, className = 'mt-8 mb-6' }: {
  items: PopularTicker[];
  onPick: (ticker: string) => void;
  className?: string;
}) {
  const { t: tr } = useI18n();
  if (items.length === 0) return null;
  return (
    <div className={className}>
      <div className="px-4 mb-2 flex items-center justify-between">
        <span className="text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground/70">
          {tr('Popular')}
        </span>
        <span className="inline-flex items-center gap-1 text-xs text-muted-foreground/70">
          <span className="w-1 h-1 rounded-full bg-brand animate-pulse" />
          {tr('live')}
        </span>
      </div>
      <div
        className="relative overflow-hidden"
        style={{
          WebkitMaskImage: 'linear-gradient(to right, transparent 0, black 6%, black 94%, transparent 100%)',
          maskImage:       'linear-gradient(to right, transparent 0, black 6%, black 94%, transparent 100%)',
          scrollbarWidth:  'none',
        }}
      >
        <div className="flex items-center gap-2 w-max px-4" style={{ animation: 'v2-marquee 42s linear infinite' }}>
          {[...items, ...items].map((t, i) => {
            const delta = t.change_pct ?? 0;
            return (
              <button
                key={`${t.ticker}-${i}`}
                type="button"
                onClick={() => onPick(t.ticker)}
                className="shrink-0 pl-1.5 pr-3 py-1.5 rounded-lg bg-card border border-border flex items-center gap-2 active:bg-muted/60 transition-colors"
              >
                <CompanyLogo ticker={t.ticker} size={22} />
                <span className="text-[12px] font-semibold text-foreground tabular-nums tracking-tight">{t.ticker}</span>
                {t.price != null && (
                  <span className="text-xs text-muted-foreground tabular-nums">{currencySymbol(t.ticker)}{t.price.toFixed(2)}</span>
                )}
                <span className={`text-xs font-medium tabular-nums ${delta >= 0 ? 'text-gain' : 'text-loss'}`}>
                  {delta >= 0 ? '^' : 'v'} {Math.abs(delta).toFixed(2)}%
                </span>
              </button>
            );
          })}
        </div>
        <style>{`@keyframes v2-marquee { from { transform: translateX(0); } to { transform: translateX(-50%); } }`}</style>
      </div>
    </div>
  );
}
