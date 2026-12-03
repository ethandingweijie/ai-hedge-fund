/**
 * GuidanceTrackCard — the guidance track record (P1-4, owner 2026-12-03).
 *
 * Per fiscal year: what management guided, what the company then reported, and the
 * gap against the guided midpoint, with a one-line track record. Renders
 * data.guidance_track[ticker], built on read by src/memory/guidance_track.py from
 * guidance recorded in earlier runs and the company's filed forecasts, matched to
 * filed or statement figures. Nothing here is computed for display: every figure is
 * the builder's. Periods without both a guide and a reported figure are not shown.
 *
 * Laid out like GuidanceEstimatesPanel (label over a definition list per year), folding earlier
 * years under the shared CardDetails drop-down. Monochrome (lib/semanticColors): outcomes are text.
 */
import { Card } from '@/components/ui/card';
import { CardDetails } from '@/components/report/shared/CardDetails';

export interface GuidanceTrackRow {
  metric: string;
  label: string;
  kind: 'amount' | 'rate' | 'per_share';
  guided: { low: number; mid: number; high: number };
  actual: number;
  vs_guide: number;
  vs_unit: 'pct' | 'pts';
  met: boolean;
  currency?: string | null;
  guide_source_kind: 'filed' | 'research';
  guide_source?: string | null;
  given: string;
  actual_source?: string | null;
  guides_recorded?: number;
  revised?: boolean;
  eps_basis?: string | null;
}

export interface GuidanceTrackPeriod {
  period: string;
  period_end: string;
  results_date?: string;
  results_date_estimated?: boolean;
  rows: GuidanceTrackRow[];
  primary_metric: string;
  met: boolean;
  primary_vs_guide_pct?: number | null;
}

export interface GuidanceTrack {
  ticker: string;
  as_of?: string;
  family?: string | null;
  periods: GuidanceTrackPeriod[];
  tracked_periods: number;
  met_periods: number;
  avg_vs_guide_pct?: number | null;
  summary: string;
  awaiting_results?: number[];
  guides_recorded?: number;
  omitted?: Record<string, number>;
  show_latest?: number;
  basis_note?: string;
}

const LABEL_CLS = 'text-xs font-semibold uppercase tracking-[0.12em] text-muted-foreground/70';

function fig(v: number | null | undefined, row: GuidanceTrackRow): string {
  if (v == null || !isFinite(v)) return '—';
  if (row.kind === 'rate') return `${(v * 100).toFixed(1)}%`;
  if (row.kind === 'per_share') {
    return v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  }
  const a = Math.abs(v);
  const body = a >= 1e12 ? `${(v / 1e12).toFixed(2)}tn`
    : a >= 1e9 ? `${(v / 1e9).toFixed(1)}bn`
      : a >= 1e6 ? `${(v / 1e6).toFixed(0)}m`
        : v.toLocaleString(undefined, { maximumFractionDigits: 0 });
  return body;
}

function guided(row: GuidanceTrackRow): string {
  const g = row.guided;
  if (g.low != null && g.high != null && g.low !== g.high) return `${fig(g.low, row)} – ${fig(g.high, row)}`;
  return fig(g.mid, row);
}

/** The gap on the guided midpoint, in our report language: "+1.8% on the midpoint", "−0.6 pts on the midpoint". */
function onMidpoint(row: GuidanceTrackRow): string {
  const v = row.vs_guide;
  if (v == null || !isFinite(v)) return '—';
  const sign = v >= 0 ? '+' : '−';
  return row.vs_unit === 'pts'
    ? `${sign}${Math.abs(v * 100).toFixed(1)} pts on the midpoint`
    : `${sign}${Math.abs(v * 100).toFixed(1)}% on the midpoint`;
}

/** Where the result landed against the guided range (the builder's own low / high, in reported units). */
function rangePosition(row: GuidanceTrackRow): string {
  const g = row.guided;
  if (row.actual > g.high && g.high !== g.low) return 'above the range';
  if (row.met) return g.low === g.high ? 'at or above the guide' : 'within the range';
  return g.low === g.high ? 'short of the guide' : 'below the range';
}

function unitNote(row: GuidanceTrackRow): string | null {
  if (row.kind === 'rate') return null;
  const parts = [row.currency, row.kind === 'per_share' && row.eps_basis ? row.eps_basis : null].filter(Boolean);
  return parts.length ? parts.join(', ') : null;
}

/** One fiscal year: the same label-over-list shape as the guidance panel's "Guidance as stated" block. */
function YearBlock({ p }: { p: GuidanceTrackPeriod }) {
  return (
    <div className="border-t border-border/50 pt-3">
      <div className="flex flex-wrap items-baseline justify-between gap-2">
        <span className={LABEL_CLS}>{p.period}</span>
        <span className="text-xs text-muted-foreground">
          {p.met ? 'Delivered' : 'Fell short'} · results {p.results_date_estimated ? 'c. ' : ''}{p.results_date ?? p.period_end}
        </span>
      </div>
      <dl className="mt-1.5 space-y-2 text-[13px] tabular-nums">
        {p.rows.map((r) => (
          <div key={r.metric}>
            <div className="flex justify-between gap-3">
              <dt className="text-muted-foreground">
                {r.label}{unitNote(r) ? <span className="text-xs"> ({unitNote(r)})</span> : null}
              </dt>
              <dd className="text-right font-medium text-foreground">{fig(r.actual, r)}</dd>
            </div>
            <div className="flex justify-between gap-3 text-[12px] text-muted-foreground">
              <span title={r.guide_source ?? undefined}>
                Guided {guided(r)} · {r.guide_source_kind === 'filed' ? 'company filing' : 'research'}, {r.given}
                {r.revised ? ' (revised)' : ''}
              </span>
              <span className="whitespace-nowrap text-foreground/85">{onMidpoint(r)}, {rangePosition(r)}</span>
            </div>
          </div>
        ))}
      </dl>
    </div>
  );
}

function YearList({ periods }: { periods: GuidanceTrackPeriod[] }) {
  return <div className="mt-3 space-y-3">{periods.map((p) => <YearBlock key={p.period_end} p={p} />)}</div>;
}

export function GuidanceTrackCard({ track }: { track: GuidanceTrack | null | undefined }) {
  if (!track) return null;
  const periods = track.periods ?? [];
  const n = track.show_latest ?? 4;
  const latest = periods.slice(0, n);
  const earlier = periods.slice(n);
  const awaiting = track.awaiting_results ?? [];
  const sources = Array.from(new Set(periods.flatMap((p) => p.rows.map((r) => r.actual_source).filter(Boolean)))) as string[];
  return (
    <Card className="p-4">
      <div className={LABEL_CLS}>Guidance track record</div>
      <div className="mt-1 text-[15px] font-medium text-foreground">{track.summary}</div>
      <div className="mt-1 text-[13px] text-muted-foreground">
        {periods.length
          ? `What management guided, against what the company then reported`
          : (track.guides_recorded ?? 0) > 0
            ? `${track.guides_recorded} guided figure${track.guides_recorded === 1 ? '' : 's'} on record, none reported against yet`
            : 'Guidance is recorded with each report; the track record builds from here'}
        {awaiting.length ? ` · FY${awaiting.join(', FY')} results pending` : ''}
      </div>
      {latest.length ? <YearList periods={latest} /> : null}
      {earlier.length || latest.length ? (
        <CardDetails label={earlier.length ? `${earlier.length} earlier year${earlier.length === 1 ? '' : 's'} and sources` : 'sources and method'}>
          {earlier.length ? <YearList periods={earlier} /> : null}
          <div className="mt-3 space-y-1 text-[12px] text-muted-foreground">
            <p>
              Guided by: <span className="text-foreground/85">company filing</span> = the forecast the company filed;{' '}
              <span className="text-foreground/85">research</span> = management guidance as our research recorded it on that date.
              Each year uses the last guidance given before its results.
            </p>
            {sources.length ? <p>Reported figures: {sources.join('; ')}.</p> : null}
            {track.basis_note ? <p>{track.basis_note}</p> : null}
          </div>
        </CardDetails>
      ) : null}
    </Card>
  );
}

export default GuidanceTrackCard;
