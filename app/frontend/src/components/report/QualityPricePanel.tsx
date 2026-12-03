/**
 * QualityPricePanel — "cheap or expensive for its quality" in one glance (P1-6, owner 2026-12-03).
 *
 * 1. Quality vs price: the company and the SAME peers the valuation priced on (the members frozen into the
 *    run under dcf_range.multiples_used), x = one quality measure, y = one multiple, a least-squares line
 *    through the peers. Built on read by src/data/quality_price.py; this card computes nothing, it draws.
 * 2. The multiple against its own five fiscal year-ends (average, ±1 sd, range), fetched per ticker/day.
 *
 * Monochrome (lib/semanticColors.ts): the company is solid foreground, peers muted; no green or red.
 * Mounted in ReportPage, ReportViewPage and V2ReportView (mobile bypasses the desktop JSX).
 */
import { useEffect, useMemo, useState } from 'react';
import {
  CartesianGrid, LabelList, ReferenceLine, ResponsiveContainer, Scatter, ScatterChart, Tooltip, XAxis, YAxis,
} from 'recharts';
import { Card } from '@/components/ui/card';
import { CardDetails } from '@/components/report/shared/CardDetails';
import { getMultipleHistory, type MultipleHistory } from '@/lib/api';

export interface QualityPricePoint {
  ticker: string;
  name: string | null;
  quality: number;
  multiple: number;
  is_subject: boolean;
}

export interface QualityPriceBlock {
  pair: string;
  pair_why: string;
  profile: string | null;
  x_axis: { field: string; label: string; format: 'pct' | 'x'; definition: string; source: string };
  y_axis: {
    field: string; label: string; format: 'pct' | 'x'; basis: string; definition: string; source: string;
    peer_basket: { basis: string | null; key: string | null; exchange: string | null; cohort: string | null;
      peer_count: number | null };
    engine_median: number | null;
  };
  as_of: string | null;
  members_basis: string;
  points: QualityPricePoint[];
  dropped: { ticker: string; name: string | null; reason: string }[];
  dropped_count: number;
  peer_count_plotted?: number;
  line: { intercept: number; slope: number; r2: number | null; n: number; subject_fitted?: number;
    subject_residual?: number; subject_residual_pct?: number | null } | null;
  subject: { ticker: string; name: string | null; quality: number | null; multiple: number | null;
    missing?: string[]; notes?: Record<string, string> | null } | null;
  peer_median: { multiple: number | null; quality: number | null };
  sentence: string | null;
  status: 'ok' | 'static' | 'no_members' | 'no_peer_basket';
}

const FG = 'hsl(var(--foreground))';
const MUTED = 'hsl(var(--muted-foreground))';
const BORDER = 'hsl(var(--border))';

function fmt(v: number | null | undefined, kind: 'pct' | 'x'): string {
  if (v == null || !Number.isFinite(v)) return 'n/a';
  return kind === 'pct' ? `${(v * 100).toFixed(0)}%` : `${v.toFixed(1)}x`;
}

function basketLabel(b: QualityPriceBlock['y_axis']['peer_basket']): string {
  const parts = [b.basis ? `${b.basis} basket` : 'basket', b.key ? `'${b.key}'` : null,
    b.exchange ? `(${b.exchange})` : null, b.cohort && b.cohort !== 'all' ? `cohort ${b.cohort}` : null];
  return parts.filter(Boolean).join(' ');
}

/* ───────── Scatter ───────── */

function QualityScatter({ block }: { block: QualityPriceBlock }) {
  const { x_axis: xa, y_axis: ya, line } = block;
  const peers = block.points.filter((p) => !p.is_subject);
  const subject = block.points.filter((p) => p.is_subject);
  const xs = block.points.map((p) => p.quality);
  const ys = block.points.map((p) => p.multiple);
  const [xMin, xMax] = [Math.min(...xs), Math.max(...xs)];
  const [yMin, yMax] = [Math.min(...ys), Math.max(...ys)];
  const xPad = (xMax - xMin || Math.abs(xMax) || 1) * 0.12;
  const yPad = (yMax - yMin || Math.abs(yMax) || 1) * 0.15;
  const xDomain: [number, number] = [xMin - xPad, xMax + xPad];
  const yDomain: [number, number] = ya.format === 'x'
    ? [Math.max(0, Math.floor(yMin - yPad)), Math.ceil(yMax + yPad)]
    : [yMin - yPad, yMax + yPad];
  const seg: [{ x: number; y: number }, { x: number; y: number }] | null = line ? [
    { x: xDomain[0], y: line.intercept + line.slope * xDomain[0] },
    { x: xDomain[1], y: line.intercept + line.slope * xDomain[1] },
  ] : null;
  return (
    <div className="h-[220px] sm:h-[250px] w-full" role="img"
      aria-label={`${ya.label} against ${xa.label} for the company and ${peers.length} valuation peers`}>
      <ResponsiveContainer width="100%" height="100%">
        <ScatterChart margin={{ top: 14, right: 14, bottom: 18, left: 0 }}>
          <CartesianGrid strokeDasharray="3 3" stroke={BORDER} strokeOpacity={0.5} />
          <XAxis type="number" dataKey="quality" domain={xDomain} tick={{ fontSize: 11, fill: MUTED }}
            tickFormatter={(v: number) => fmt(v, xa.format)} stroke={BORDER}
            label={{ value: xa.label, position: 'insideBottom', offset: -10, fontSize: 11, fill: MUTED }} />
          <YAxis type="number" dataKey="multiple" domain={yDomain} width={44} tick={{ fontSize: 11, fill: MUTED }}
            tickFormatter={(v: number) => fmt(v, ya.format)} stroke={BORDER} />
          {seg && (
            <ReferenceLine segment={seg} stroke={MUTED} strokeDasharray="4 4" strokeOpacity={0.8} ifOverflow="hidden" />
          )}
          <Tooltip cursor={false} content={({ payload }) => {
            const p = payload?.[0]?.payload as QualityPricePoint | undefined;
            if (!p) return null;
            return (
              <div className="rounded-md border border-border bg-background px-2 py-1 text-[12px] shadow-sm">
                <p className="font-medium text-foreground">{p.ticker}{p.name && p.name !== p.ticker ? ` · ${p.name}` : ''}</p>
                <p className="tabular-nums text-muted-foreground">
                  {ya.label} {fmt(p.multiple, ya.format)} · {xa.label} {fmt(p.quality, xa.format)}
                </p>
              </div>
            );
          }} />
          <Scatter data={peers} fill={MUTED} fillOpacity={0.55} isAnimationActive={false}>
            <LabelList dataKey="ticker" position="top" fontSize={10} fill={MUTED} />
          </Scatter>
          <Scatter data={subject} fill={FG} isAnimationActive={false}
            shape={(props: { cx?: number; cy?: number }) => (
              <circle cx={props.cx} cy={props.cy} r={6} fill={FG} stroke="hsl(var(--background))" strokeWidth={1.5} />
            )}>
            <LabelList dataKey="ticker" position="top" fontSize={11} fontWeight={600} fill={FG} />
          </Scatter>
        </ScatterChart>
      </ResponsiveContainer>
    </div>
  );
}

/* ───────── Own history band ───────── */

function HistoryBand({ h }: { h: MultipleHistory }) {
  if (h.avg_5y == null || h.min == null || h.max == null) return null;
  const vals = [h.min, h.max, h.current ?? h.avg_5y, h.avg_5y - (h.sd_5y ?? 0), h.avg_5y + (h.sd_5y ?? 0)];
  const lo = Math.min(...vals);
  const hi = Math.max(...vals);
  const pad = (hi - lo || 1) * 0.08;
  const W = 320;
  const X = (v: number) => 8 + ((v - (lo - pad)) / ((hi + pad) - (lo - pad))) * (W - 16);
  const sd = h.sd_5y ?? 0;
  return (
    <svg viewBox={`0 0 ${W} 46`} className="w-full max-w-[420px] h-[46px]" role="img"
      aria-label={`${h.label} now ${fmt(h.current, 'x')}, five-year average ${fmt(h.avg_5y, 'x')}, range ${fmt(h.min, 'x')} to ${fmt(h.max, 'x')}`}>
      {/* range */}
      <line x1={X(h.min)} x2={X(h.max)} y1={20} y2={20} stroke={BORDER} strokeWidth={2} />
      {/* ±1 sd */}
      <rect x={X(h.avg_5y - sd)} y={13} width={Math.max(1, X(h.avg_5y + sd) - X(h.avg_5y - sd))} height={14}
        fill={MUTED} fillOpacity={0.18} rx={2} />
      {/* year-end readings */}
      {h.series.map((p) => <circle key={p.date} cx={X(p.value)} cy={20} r={2.5} fill={MUTED} fillOpacity={0.7} />)}
      {/* average */}
      <line x1={X(h.avg_5y)} x2={X(h.avg_5y)} y1={9} y2={31} stroke={MUTED} strokeWidth={1.5} />
      <text x={X(h.avg_5y)} y={42} fontSize={10} textAnchor="middle" fill={MUTED}>avg {fmt(h.avg_5y, 'x')}</text>
      {(h.current == null || Math.abs(X(h.min) - X(h.current)) > 44) && (
        <text x={X(h.min)} y={8} fontSize={9} textAnchor="start" fill={MUTED}>{fmt(h.min, 'x')}</text>
      )}
      {(h.current == null || Math.abs(X(h.max) - X(h.current)) > 44) && (
        <text x={X(h.max)} y={8} fontSize={9} textAnchor="end" fill={MUTED}>{fmt(h.max, 'x')}</text>
      )}
      {h.current != null && (
        <>
          <circle cx={X(h.current)} cy={20} r={5.5} fill={FG} stroke="hsl(var(--background))" strokeWidth={1.5} />
          <text x={X(h.current)} y={8} fontSize={10} fontWeight={600} fill={FG}
            textAnchor={X(h.current) > W - 40 ? 'end' : X(h.current) < 40 ? 'start' : 'middle'}>
            now {fmt(h.current, 'x')}
          </text>
        </>
      )}
    </svg>
  );
}

/* ───────── Card ───────── */

export function QualityPricePanel({ block, ticker }: { block: QualityPriceBlock | undefined | null; ticker: string }) {
  const [hist, setHist] = useState<MultipleHistory | null>(null);
  const [histErr, setHistErr] = useState(false);
  const field = block?.y_axis.field;
  const current = block?.subject?.multiple ?? null;

  useEffect(() => {
    if (!field || !ticker) return;
    let alive = true;
    setHist(null);
    setHistErr(false);
    getMultipleHistory(ticker, field, current)
      .then((h) => { if (alive) setHist(h); })
      .catch(() => { if (alive) setHistErr(true); });
    return () => { alive = false; };
  }, [ticker, field, current]);

  const rows = useMemo(() => [...(block?.points ?? [])].sort((a, b) => b.multiple - a.multiple), [block]);
  const named = rows.some((p) => p.name && p.name !== p.ticker);
  if (!block) return null;
  const { x_axis: xa, y_axis: ya } = block;
  const plotted = block.points.length > 0 && block.status === 'ok';
  const peerN = block.peer_count_plotted ?? block.points.filter((p) => !p.is_subject).length;

  return (
    <Card className="p-4 sm:p-5">
      <h3 className="text-[15px] font-semibold text-foreground">Quality against price</h3>
      <p className="mt-0.5 text-[12px] text-muted-foreground">
        {ya.label} ({ya.basis}) against {xa.label}
        {plotted ? ` · ${peerN} valuation peer${peerN === 1 ? '' : 's'}` : ''}
        {block.as_of ? ` · as of ${block.as_of}` : ''}
      </p>

      {plotted ? <div className="mt-2"><QualityScatter block={block} /></div> : null}
      {block.sentence && <p className="mt-2 text-[13px] text-foreground">{block.sentence}</p>}

      {/* ── Own history ── */}
      <div className="mt-4 border-t border-border/60 pt-3">
        <p className="text-[13px] font-medium text-foreground">{ya.label} against its own five years</p>
        {hist && hist.available ? (
          <>
            <HistoryBand h={hist} />
            {hist.sentence && <p className="mt-1 text-[13px] text-foreground">{hist.sentence}</p>}
            <p className="mt-0.5 text-[12px] text-muted-foreground">
              Band: ±1 sd around the average; line: range. History on {hist.basis}; today on {hist.current_basis}.
            </p>
          </>
        ) : (
          <p className="mt-1 text-[12px] text-muted-foreground">
            {histErr ? 'Own history unavailable right now.'
              : hist ? (hist.sentence ?? 'No fiscal year-end readings on file.') : 'Loading own history…'}
          </p>
        )}
      </div>

      <CardDetails label="peer values and definitions">
        <div className="mt-2 space-y-3 text-[12px] text-muted-foreground">
          <div className="space-y-1">
            <p><span className="font-medium text-foreground">{ya.label}:</span> {ya.definition}. Peers: {basketLabel(ya.peer_basket)}
              {ya.peer_basket.peer_count != null ? `, n=${ya.peer_basket.peer_count}` : ''}
              {ya.engine_median != null ? `; the valuation's median ${fmt(ya.engine_median, 'x')}` : ''}; members {block.members_basis}.</p>
            <p><span className="font-medium text-foreground">{xa.label}:</span> {xa.definition}.</p>
            <p>Why this pair: {block.pair_why}.{block.line ? ` Line: least squares through the ${block.line.n} peers`
              + (block.line.r2 != null ? ` (R² ${block.line.r2.toFixed(2)})` : '') + '.' : ''}</p>
            {block.dropped_count > 0 && (
              <p>{block.dropped_count} peer{block.dropped_count === 1 ? '' : 's'} not plotted: {block.dropped
                .map((d) => `${d.ticker} (${d.reason})`).join('; ')}.</p>
            )}
            {block.subject?.notes && Object.values(block.subject.notes).map((n) => <p key={n}>{n}.</p>)}
          </div>
          {rows.length > 0 && (
            <div className="overflow-x-auto">
              <table className="w-full text-[12px] tabular-nums">
                <thead>
                  <tr className="text-left text-muted-foreground">
                    <th className="py-1 pr-2 font-medium">Ticker</th>
                    {named && <th className="py-1 pr-2 font-medium">Company</th>}
                    <th className="py-1 pr-2 text-right font-medium">{ya.label}</th>
                    <th className="py-1 text-right font-medium">{xa.label}</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.map((p) => (
                    <tr key={p.ticker} className={`border-t border-border/40 ${p.is_subject ? 'font-semibold text-foreground' : 'text-foreground/80'}`}>
                      <td className="py-1 pr-2">{p.ticker}</td>
                      {named && <td className="py-1 pr-2 truncate max-w-[160px]">{p.name && p.name !== p.ticker ? p.name : ''}</td>}
                      <td className="py-1 pr-2 text-right">{fmt(p.multiple, ya.format)}</td>
                      <td className="py-1 text-right">{fmt(p.quality, xa.format)}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {hist && hist.series.length > 0 && (
            <div>
              <p className="font-medium text-foreground">{ya.label} at fiscal year-ends</p>
              <p className="tabular-nums">
                {hist.series.map((p) => `${p.fiscal_year ?? p.date.slice(0, 4)} ${fmt(p.value, 'x')}`).join(' · ')}
              </p>
              {hist.excluded.length > 0 && (
                <p>Excluded: {hist.excluded.map((e) => `${e.fiscal_year ?? e.date.slice(0, 4)} ${e.value.toFixed(1)}x (${e.reason})`).join('; ')}.</p>
              )}
            </div>
          )}
        </div>
      </CardDetails>
    </Card>
  );
}

export default QualityPricePanel;
