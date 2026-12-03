/**
 * DcfMethodologyPanel — "how was this valuation calculated" explainer.
 *
 * Every field here is already computed and sent by the backend
 * (src/agents/analysis/dcf_agent.py, dcf_range[ticker]) — this panel adds
 * no new computation, it just surfaces profile/rationale/assumption fields
 * that previously reached the frontend untyped and unrendered.
 */
import { Card } from '@/components/ui/card';
import { Badge } from '@/components/ui/badge';
import type { DcfRange } from '@/lib/reportTypes';
import { DCF_FAMILY_LEGS, inBlend, legValue } from '@/lib/blendLegs';
import { currencySymbol } from '@/lib/utils';
import { dcfAssumptionsUsed } from '@/lib/dcfAssumptions';
import { CardDetails } from '@/components/report/shared/CardDetails';

import { Cite } from '@/components/report/sources/Cite';
interface DcfMethodologyPanelProps {
  dcfRange?: DcfRange | null;
  ticker: string;
  /** Why dcfRange came back {} for this ticker (dcf_agent.py early-exit —
   *  insufficient history, no growth rate, etc.), if known. */
  skipReason?: string | null;
}

const DATA_SOURCE_INFO: Record<string, { label: string; detail: string; variant: 'success' | 'outline' | 'warning' }> = {
  guided: {
    label: 'Management guidance',
    detail: 'Growth assumption sourced from company-issued guidance — highest confidence.',
    variant: 'success',
  },
  analyst: {
    label: 'Analyst consensus',
    detail: 'Growth assumption sourced from Wall Street analyst estimates.',
    variant: 'outline',
  },
  historical: {
    label: 'Historical CAGR',
    detail: 'No management guidance or analyst consensus available — growth assumption extrapolated from historical revenue trend. Lower confidence than guided or analyst-sourced growth.',
    variant: 'warning',
  },
  sector_default: {
    label: 'Sector average (fallback)',
    detail: 'No guidance, analyst estimates, or usable historical revenue trend were available — growth assumption falls back to a sector-average rate. Lowest-confidence tier; treat this valuation as a rough estimate.',
    variant: 'warning',
  },
};

function pct(v?: number | null, decimals = 1): string {
  if (v == null || !Number.isFinite(v)) return '—';
  return `${(v * 100).toFixed(decimals)}%`;
}

const SCENARIOS = [
  { key: 'bear', label: 'Bear' },
  { key: 'base', label: 'Base' },
  { key: 'bull', label: 'Bull' },
] as const;

const SKIP_REASON_LABELS: Record<string, string> = {
  line_items_fetch_failed: 'Financial data provider request failed',
  insufficient_history: 'Not enough annual financial history available',
  no_shares_data: 'Shares outstanding data unavailable',
  no_growth_rate: 'No management guidance, analyst estimates, or historical trend to derive a growth rate',
};

function friendlySkipReason(reason: string): string {
  const [code] = reason.split(':', 1);
  return SKIP_REASON_LABELS[code] ?? reason;
}

export function DcfMethodologyPanel({ dcfRange, ticker, skipReason }: DcfMethodologyPanelProps) {
  // dcf_agent.py's early-exit branches leave dcf_range[ticker] = {} rather
  // than omitting the key entirely — Object.keys check catches that exact
  // shape (a populated result always has at least `profile` + scenario keys).
  // Always render a card here rather than returning null — hiding the panel
  // entirely reads as "did this even run?" to a user browsing history;
  // an explicit "not available" is more honest than silence. skipReason is
  // only known for runs made after the diagnostic was added, hence the
  // generic fallback for older archived runs.
  if (!dcfRange || Object.keys(dcfRange).length === 0) {
    return (
      <Card className="p-4">
        <h3 className="text-[15px] font-semibold mb-1.5">Valuation methodology</h3>
        <p className="text-xs text-muted-foreground">
          {skipReason
            ? `Not available for this run — ${friendlySkipReason(skipReason)}.`
            : 'Not available for this run — insufficient data at run time.'}
        </p>
      </Card>
    );
  }

  const src = dcfRange.data_source ? DATA_SOURCE_INFO[dcfRange.data_source] : undefined;
  // Show the SHARE each leg carried, not the raw profile weight. Profile
  // weights are relative, not percentages: a promoted analyst SOTP carries
  // 3.0 against 1.0 for the other legs combined, which is a 75% share -- the
  // raw number printed as "SOTP (analyst) · 300%" on 09618.HK. The engine's
  // effective weights already sum to 1 (after proxies, dropped legs and the
  // asset floor); older runs without them fall back to normalised profile
  // weights.
  const methodBadges: Array<{ name: string; weight?: number }> = (() => {
    const eff = dcfRange.base?.effective_weights;
    if (eff && eff.length > 0) {
      // Keyed on the leg that was computed (value_key): a proxied row carries its weight on the
      // leg that stood in for it, and that leg's value is what the method table records.
      const by = new Map<string, number>();
      for (const e of eff) {
        if (!(e.weight > 0)) continue;
        const k = e.value_key || e.method;
        by.set(k, (by.get(k) ?? 0) + (e.weight ?? 0));
      }
      return Array.from(by, ([name, weight]) => ({ name, weight }));
    }
    const pw = dcfRange.base?.profile_weights;
    if (pw && pw.length > 0) {
      const total = pw.reduce((s, m) => s + (m.weight ?? 0), 0) || 1;
      return pw.map((m) => ({ name: m.name, weight: (m.weight ?? 0) / total }));
    }
    return (dcfRange.base?.methods_used ?? []).map((name) => ({ name }));
  })();

  // Owner, 2026-09-27 (MOH): the DCF assumptions table is shown only when a DCF leg carries weight;
  // for a profile that excludes DCF those growth and margin paths value nothing.
  const hasScenarioData = SCENARIOS.some(({ key }) => dcfRange[key]) && inBlend(dcfRange, DCF_FAMILY_LEGS);
  const anyLegacy = SCENARIOS.some(({ key }) => dcfRange[key] && dcfAssumptionsUsed(dcfRange[key]).source === 'legacy');
  const sym = currencySymbol(ticker);
  const legNotes: Record<string, string> = dcfRange.base?.leg_notes ?? {};
  const fmtIv = (v: number | null | undefined) =>
    v == null || !Number.isFinite(v) ? '—'
      : `${sym}${v.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;

  return (
    <Card className="p-4">
      <div className="flex items-center justify-between mb-1 gap-2">
        <h3 className="text-[15px] font-semibold">Valuation methodology<Cite field="input." prefix heading="Accepted model inputs" /></h3>
        {dcfRange.calibration_error && (
          <Badge variant="warning" className="h-5 px-2 text-xs shrink-0">
            BACKTEST WARNING
          </Badge>
        )}
      </div>

      <div className="mt-2 space-y-1">
        <p className="text-xs">
          {/* Empty profile is left out rather than shown as "Profile: —". */}
          {dcfRange.profile && (<>
            <span className="text-muted-foreground">Profile:</span>{' '}
            <span className="font-medium">{dcfRange.profile}</span>
          </>)}
          {dcfRange.anchor_method && (
            <>
              <span className="text-muted-foreground mx-1.5">·</span>
              <span className="text-muted-foreground">Primary anchor:</span>{' '}
              <span className="font-medium">{dcfRange.anchor_method}</span>
            </>
          )}
        </p>
      </div>

      {/* Owner, 2026-12-03: the summary — the value and the methods behind it at their shares;
          the rationale, assumptions and per-scenario tables fold under "Show details". */}
      <div className="mt-3 grid grid-cols-2 gap-3">
        <div className="min-w-0">
          <div className="text-xs text-muted-foreground">Intrinsic value (base)</div>
          <div className="text-[15px] font-semibold tabular-nums text-foreground">{fmtIv(dcfRange.base?.intrinsic_value)}</div>
          {(dcfRange.bear?.intrinsic_value != null || dcfRange.bull?.intrinsic_value != null) && (
            <div className="text-xs tabular-nums text-muted-foreground">
              Bear {fmtIv(dcfRange.bear?.intrinsic_value)} · Bull {fmtIv(dcfRange.bull?.intrinsic_value)}
            </div>
          )}
        </div>
        {dcfRange.wacc != null && (
          <div className="min-w-0">
            <div className="text-xs text-muted-foreground">WACC</div>
            <div className="text-[15px] font-semibold tabular-nums text-foreground">{pct(dcfRange.wacc)}</div>
          </div>
        )}
      </div>
      {methodBadges.length > 0 && (
        <p className="mt-2 text-xs text-muted-foreground">
          {methodBadges.map((m, i) => (
            <span key={m.name}>
              {i > 0 && ' · '}
              <span className="text-foreground">{m.name}</span>
              {m.weight != null ? ` ${(m.weight * 100).toFixed(0)}%` : ''}
            </span>
          ))}
        </p>
      )}

      <CardDetails label="methodology">
      <div className="mt-3 space-y-1">
        {dcfRange.profile_rationale && (
          <p className="text-xs text-muted-foreground italic">{dcfRange.profile_rationale}</p>
        )}
        {/* The T-1 backward gate: today's methodology re-run on the PREVIOUS
            fiscal year and compared with the price at that year end. Its IV is
            last year's model, not today's, so it is labelled as a backtest --
            unlabelled, LULU's "$458.14" read as the current blend. */}
        {dcfRange.calibration_note && (
          <p
            className="text-xs text-warning"
            title="Today's methodology re-run on the previous fiscal year's financials and compared with the share price at that year end. It tests how the method performed in the past; it is not today's valuation."
          >
            <span className="font-medium">Methodology Backtest:</span>{' '}
            {dcfRange.calibration_note}
          </p>
        )}
      </div>

      <div className="mt-3 flex flex-wrap items-center gap-x-4 gap-y-1.5 text-xs">
        {/* The macro confidence modifier cancels out of every weighted blend (it scales each
            bucket uniformly); it moves the value only on the no-profile DCF fallback, where it
            multiplies the DCF. Shown only there, as the multiplier it is (owner, 2026-09-27:
            it used to read "-20.00pp applied to the discount rate", which it never was). */}
        {dcfRange.profile_fallback_used === true && dcfRange.c_macro != null && dcfRange.c_macro !== 0 && (
          <span title="Macro-regime multiplier applied to the fallback DCF value">
            <span className="text-muted-foreground">Macro multiplier:</span>{' '}
            <span className="font-medium">×{(1 + dcfRange.c_macro).toFixed(2)}</span>
          </span>
        )}
        {src && (
          <span className="inline-flex items-center gap-1.5">
            <span className="text-muted-foreground">Growth source:</span>
            <Badge variant={src.variant} className="h-5 px-2 text-xs" title={src.detail}>
              {src.label}
            </Badge>
          </span>
        )}
      </div>

      {hasScenarioData && (
        <div className="mt-4 overflow-x-auto">
          <table className="w-full text-xs">
            <thead>
              <tr className="text-muted-foreground border-b border-border">
                <th className="text-left font-medium py-1 pr-3">Scenario</th>
                <th className="text-right font-medium py-1 px-3" title="Revenue growth the DCF applied in projection year 1">Growth (Yr 1)</th>
                <th className="text-right font-medium py-1 px-3" title="Compound revenue growth over projection years 1-5, as the DCF ran it">Growth (5-yr CAGR)</th>
                <th className="text-right font-medium py-1 px-3" title="FCF margin the DCF applied in projection year 1">FCF Margin (Yr 1)</th>
                <th className="text-right font-medium py-1 px-3" title="FCF margin of the final projection year, the one the terminal value capitalises">FCF Margin (terminal)</th>
                {anyLegacy && (
                  <th className="text-right font-medium py-1 px-3">Margin Δ (Y1–10)</th>
                )}
                <th className="text-right font-medium py-1 px-3">Terminal Growth</th>
                <th className="text-right font-medium py-1 pl-3">TV % of IV</th>
              </tr>
            </thead>
            <tbody>
              {SCENARIOS.map(({ key, label }) => {
                const c = dcfRange[key];
                if (!c) return null;
                // The figures the DCF leg discounted (its own projection rows), not
                // the legacy single-value growth_rate / fcf_margin_start, which the
                // guidance forecast supersedes. Legacy only when no schedule exists.
                const a = dcfAssumptionsUsed(c);
                // Legacy only: one-shot absolute margin shift applied from Yr 1 and
                // held to Yr 10 — not an annual drift.
                const md = a.marginDelta;
                return (
                  <tr key={key} className="border-b border-border/50 last:border-0">
                    <td className="py-1.5 pr-3 font-medium">{label}</td>
                    <td className="text-right py-1.5 px-3 tabular-nums">{pct(a.y1Growth)}</td>
                    <td className="text-right py-1.5 px-3 tabular-nums">{pct(a.cagr5)}</td>
                    <td className="text-right py-1.5 px-3 tabular-nums">{pct(a.y1Margin)}</td>
                    <td className="text-right py-1.5 px-3 tabular-nums">{pct(a.terminalMargin)}</td>
                    {anyLegacy && (
                      <td className="text-right py-1.5 px-3 tabular-nums">
                        {a.source === 'legacy' && md != null
                          ? `${md >= 0 ? '+' : ''}${(md * 100).toFixed(2)}pp`
                          : '—'}
                      </td>
                    )}
                    <td className="text-right py-1.5 px-3 tabular-nums">{pct(c.tgr)}</td>
                    <td className="text-right py-1.5 pl-3 tabular-nums">{pct(c.tv_pct, 0)}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
          {anyLegacy && (
            <p className="mt-1 text-xs text-muted-foreground">
              Archived run without a year-by-year projection: growth and Yr-1 margin are the single-value inputs.
            </p>
          )}
        </div>
      )}

      {/* The valuation as computed: each leg that carries weight, its share of the blend and its
          value in each scenario, then the blended value. Nothing here is computed for display. */}
      {methodBadges.length > 0 && (
        <div className="mt-4 overflow-x-auto">
          <div className="text-[12px] font-medium text-muted-foreground mb-1">
            Methods used
          </div>
          <table className="w-full text-xs">
            <thead>
              <tr className="text-muted-foreground border-b border-border">
                <th className="text-left font-medium py-1 pr-1.5 sm:pr-3">Method</th>
                <th className="text-right font-medium py-1 px-1.5 sm:px-3">Weight</th>
                <th className="text-right font-medium py-1 px-1.5 sm:px-3">Bear</th>
                <th className="text-right font-medium py-1 px-1.5 sm:px-3">Base</th>
                <th className="text-right font-medium py-1 pl-1.5 sm:pl-3">Bull</th>
              </tr>
            </thead>
            <tbody>
              {methodBadges.map((m) => (
                <tr key={m.name} className="border-b border-border/50">
                  <td className="py-1.5 pr-1.5 sm:pr-3 font-medium">
                    {m.name}
                    {/* The basis the leg priced on, as the engine recorded it (owner, 2026-12-01: the memory
                        P/E (norm) leg's through-cycle P/E). The number shown is the one used. */}
                    {legNotes[m.name] && (
                      <p className="mt-0.5 font-normal text-[12px] text-muted-foreground">
                        {legNotes[m.name]}
                      </p>
                    )}
                  </td>
                  <td className="text-right py-1.5 px-1.5 sm:px-3 tabular-nums">
                    {m.weight != null ? `${(m.weight * 100).toFixed(0)}%` : '—'}
                  </td>
                  <td className="text-right py-1.5 px-1.5 sm:px-3 tabular-nums">{fmtIv(legValue(dcfRange, 'bear', m.name))}</td>
                  <td className="text-right py-1.5 px-1.5 sm:px-3 tabular-nums">{fmtIv(legValue(dcfRange, 'base', m.name))}</td>
                  <td className="text-right py-1.5 pl-1.5 sm:pl-3 tabular-nums">{fmtIv(legValue(dcfRange, 'bull', m.name))}</td>
                </tr>
              ))}
              <tr className="font-semibold">
                <td className="py-1.5 pr-1.5 sm:pr-3">Intrinsic value</td>
                <td className="text-right py-1.5 px-1.5 sm:px-3 tabular-nums">100%</td>
                <td className="text-right py-1.5 px-1.5 sm:px-3 tabular-nums">{fmtIv(dcfRange.bear?.intrinsic_value)}</td>
                <td className="text-right py-1.5 px-1.5 sm:px-3 tabular-nums">{fmtIv(dcfRange.base?.intrinsic_value)}</td>
                <td className="text-right py-1.5 pl-1.5 sm:pl-3 tabular-nums">{fmtIv(dcfRange.bull?.intrinsic_value)}</td>
              </tr>
            </tbody>
          </table>
          <p className="mt-1 text-xs text-muted-foreground">
            Weights are the base case's; each value is that method's per-share result in the scenario.
          </p>
        </div>
      )}

      <p className="mt-3 text-xs text-muted-foreground">
        Model estimate, not investment advice. Assumptions reflect data available at run time.
      </p>
      </CardDetails>
    </Card>
  );
}
