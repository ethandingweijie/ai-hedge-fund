/**
 * Why it moved (P1-5, owner 2026-12-03): "why did it move?" at a glance.
 *
 *   - MoveMarkers: small dots on the price line at each significant move. Tap / click -> a short card (date,
 *     move, one-line cause, source link): a popover on desktop, a bottom sheet on mobile.
 *   - RecentMoves: the same moves as a compact list under the chart, folded behind the shared CardDetails toggle.
 *
 * Colour: only the move % is green / red (it is a price change); dots, text and links are monochrome
 * (lib/semanticColors.ts). The cause line is the source's own words; a move with no item near it says
 * "No clear news found" and draws a hollow dot.
 */
import { useEffect, useRef, useState } from 'react';
import { ArrowUpRight } from 'lucide-react';
import { CardDetails } from '@/components/report/shared/CardDetails';
import { Sheet, SheetContent, SheetDescription, SheetHeader, SheetTitle } from '@/components/ui/sheet';
import { priceTone } from '@/lib/semanticColors';
import {
  fmtMovePct, fmtMoveDate, moveSourceLabel, type PlacedMoveEvent, type MoveEvent,
} from '@/lib/priceMoves';
import { useI18n } from '@/i18n';

function whenLabel(ev: MoveEvent): string {
  if (ev.days > 1 && ev.start_date !== ev.date) {
    return `${fmtMoveDate(ev.start_date, false)} – ${fmtMoveDate(ev.date)}`;
  }
  return fmtMoveDate(ev.date);
}

function SourceLink({ ev, className = '' }: { ev: MoveEvent; className?: string }) {
  const { t } = useI18n();
  if (!ev.source_url) return null;
  return (
    <a
      href={ev.source_url}
      target="_blank"
      rel="noopener noreferrer"
      className={`inline-flex items-center gap-1 text-[13px] font-medium text-foreground underline-offset-4 hover:underline ${className}`}
      title={ev.source_title ?? undefined}
    >
      {t('Open source')}
      <ArrowUpRight className="h-3.5 w-3.5" aria-hidden />
    </a>
  );
}

/** The card body shared by the popover, the sheet and nothing else. */
export function MoveCard({ ev, indexName }: { ev: MoveEvent; indexName?: string | null }) {
  const { t } = useI18n();
  const noCause = !ev.cause_kind;
  const kind = moveSourceLabel(ev.source_type);
  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-baseline justify-between gap-3">
        <span className="text-[13px] text-muted-foreground">{whenLabel(ev)}</span>
        <span className={`text-[15px] font-semibold tabular-nums ${priceTone(ev.move_pct)}`}>{fmtMovePct(ev.move_pct)}</span>
      </div>
      {ev.rel_move_pct != null && indexName && (
        <p className="text-[12px] text-muted-foreground tabular-nums">
          {t('{v} vs {idx}', { v: fmtMovePct(ev.rel_move_pct), idx: indexName })}
        </p>
      )}
      <p className={`text-[14px] leading-snug ${noCause ? 'text-muted-foreground' : 'text-foreground'}`}>
        {noCause ? t('No clear news found') : ev.cause}
      </p>
      {(ev.source_url || kind) && !noCause && (
        <div className="flex items-center justify-between gap-3">
          <span className="text-[12px] text-muted-foreground truncate">
            {[kind ? t(kind) : null, ev.source_name].filter(Boolean).join(' · ')}
          </span>
          <SourceLink ev={ev} />
        </div>
      )}
      {!!ev.also?.length && (
        <div className="mt-1 border-t border-border/60 pt-2">
          <p className="text-[12px] text-muted-foreground">{noCause ? t('Headlines nearby') : t('Also around this date')}</p>
          <ul className="mt-1 flex flex-col gap-1">
            {ev.also.map((a) => (
              <li key={a.url}>
                <a href={a.url} target="_blank" rel="noopener noreferrer"
                   className="text-[13px] leading-snug text-foreground underline-offset-4 hover:underline line-clamp-2">
                  {a.title}
                </a>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

/**
 * Dots over a price chart. The parent owns the geometry: `n` points spread edge to edge, and `yFrac(close)` gives
 * a point's height as a fraction of the overlay (0 = top). The overlay itself lets pointer events through, so the
 * chart's own scrubbing keeps working between dots.
 */
export function MoveMarkers({ events, n, yFrac, variant, indexName, ticker }: {
  events: PlacedMoveEvent[];
  n: number;
  yFrac: (close: number) => number;
  variant: 'popover' | 'sheet';
  indexName?: string | null;
  ticker: string;
}) {
  const { t } = useI18n();
  const [sel, setSel] = useState<number | null>(null);
  const layerRef = useRef<HTMLDivElement>(null);
  const selected = sel != null ? events.find((e) => e.idx === sel) ?? null : null;

  useEffect(() => { setSel(null); }, [events]);
  useEffect(() => {
    if (variant !== 'popover' || sel == null) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === 'Escape') setSel(null); };
    const onDown = (e: MouseEvent) => {
      if (layerRef.current && !layerRef.current.contains(e.target as Node)) setSel(null);
    };
    document.addEventListener('keydown', onKey);
    document.addEventListener('mousedown', onDown);
    return () => {
      document.removeEventListener('keydown', onKey);
      document.removeEventListener('mousedown', onDown);
    };
  }, [variant, sel]);

  if (!events.length || n < 2) return null;
  const xPct = (i: number) => (i / (n - 1)) * 100;
  const yPct = (c: number) => Math.max(0, Math.min(1, yFrac(c))) * 100;

  return (
    <div ref={layerRef} className="pointer-events-none absolute inset-0" aria-label={t('Price moves explained')}>
      {events.map((ev) => {
        const hollow = !ev.cause_kind;
        const active = sel === ev.idx;
        return (
          <button
            key={`${ev.date}-${ev.idx}`}
            type="button"
            onClick={() => setSel(active ? null : ev.idx)}
            aria-label={`${whenLabel(ev)}, ${fmtMovePct(ev.move_pct)}: ${hollow ? t('No clear news found') : ev.cause}`}
            aria-expanded={variant === 'popover' ? active : undefined}
            className="pointer-events-auto absolute -translate-x-1/2 -translate-y-1/2 grid h-7 w-7 place-items-center rounded-full focus:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            style={{ left: `${xPct(ev.idx)}%`, top: `${yPct(ev.close)}%` }}
          >
            <span
              className={`block rounded-full border-2 transition-transform ${
                hollow ? 'border-foreground bg-background' : 'border-background bg-foreground'
              } ${active ? 'h-3.5 w-3.5' : 'h-2.5 w-2.5'}`}
            />
          </button>
        );
      })}

      {variant === 'popover' && selected && (() => {
        const x = xPct(selected.idx);
        const y = yPct(selected.close);
        const above = y > 45;
        const left = Math.max(0, Math.min(100, x));
        const shift = left < 20 ? '0%' : left > 80 ? '-100%' : '-50%';
        return (
          <div
            role="dialog"
            aria-label={t('Why {ticker} moved', { ticker })}
            className="pointer-events-auto absolute z-20 w-[300px] max-w-[90vw] rounded-xl border border-border bg-background p-4 shadow-lg"
            style={{
              left: `${left}%`,
              transform: `translateX(${shift})`,
              ...(above ? { bottom: `calc(${100 - y}% + 14px)` } : { top: `calc(${y}% + 14px)` }),
            }}
          >
            <MoveCard ev={selected} indexName={indexName} />
          </div>
        );
      })()}

      {variant === 'sheet' && (
        <Sheet open={!!selected} onOpenChange={(o) => { if (!o) setSel(null); }}>
          <SheetContent side="bottom" className="rounded-t-2xl px-5 pb-8 pt-5">
            <SheetHeader className="text-left">
              <SheetTitle className="text-[15px]">{t('Why {ticker} moved', { ticker })}</SheetTitle>
              <SheetDescription className="sr-only">{t('The news or filing behind this price move')}</SheetDescription>
            </SheetHeader>
            {selected && <div className="mt-3"><MoveCard ev={selected} indexName={indexName} /></div>}
          </SheetContent>
        </Sheet>
      )}
    </div>
  );
}

/** The moves as a list under the chart, newest first, folded behind "Show recent moves". */
export function RecentMoves({ events, className = '' }: { events: MoveEvent[]; className?: string }) {
  const { t } = useI18n();
  if (!events.length) return null;
  const rows = [...events].sort((a, b) => (a.date < b.date ? 1 : -1));
  return (
    <div className={className}>
      <CardDetails label={t('recent moves')}>
        <ul className="mt-2 divide-y divide-border/60">
          {rows.map((ev) => {
            const noCause = !ev.cause_kind;
            return (
              <li key={`${ev.start_date}-${ev.date}`} className="flex items-start gap-3 py-2.5">
                <span className="w-[92px] shrink-0 text-[12px] text-muted-foreground tabular-nums pt-0.5">
                  {fmtMoveDate(ev.date)}
                </span>
                <span className={`w-[56px] shrink-0 text-right text-[13px] font-semibold tabular-nums ${priceTone(ev.move_pct)}`}>
                  {fmtMovePct(ev.move_pct)}
                </span>
                <span className={`min-w-0 flex-1 text-[13px] leading-snug line-clamp-2 ${noCause ? 'text-muted-foreground' : 'text-foreground'}`}>
                  {noCause ? t('No clear news found') : ev.cause}
                </span>
                {ev.source_url && (
                  <a href={ev.source_url} target="_blank" rel="noopener noreferrer"
                     className="shrink-0 pt-0.5 text-muted-foreground hover:text-foreground"
                     aria-label={t('Open source')} title={ev.source_title ?? undefined}>
                    <ArrowUpRight className="h-4 w-4" aria-hidden />
                  </a>
                )}
              </li>
            );
          })}
        </ul>
      </CardDetails>
    </div>
  );
}
