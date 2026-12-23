/**
 * SinceLastReport — what moved since this ticker's previous report, and why (trust item 2, owner 2026-12-16).
 *
 * Reads dcf_range.since_last_report and dcf_range.model_stamp (src/memory/report_change.py, built at save time).
 * Rendered inside PriceTargetPanel, so desktop, live and mobile all show it from one mount.
 *
 *   - the base 12-month target's move split exactly into value / price / capture parts
 *   - what changed between the two reports, tagged Model, Company or Market, so a reader can tell whether the
 *     company changed or the model did; model changes link to the public changelog
 *   - the versions that produced this report, with a link to the Methodology page
 *
 * Also the "Disagree? Adjust the assumptions" link to the estimate workbench (trust item 5), shown only when the
 * workbench is on the page.
 *
 * Monochrome by design-system rule: green / red are reserved for price change.
 */
import { useEffect, useState } from 'react';
import type { DcfRange, ModelStamp, SinceLastReport as Since } from '@/lib/reportTypes';

const LABEL_CLS = 'text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground/70';
export const WORKBENCH_ANCHOR = 'estimate-workbench';
export const OPEN_WORKBENCH_EVENT = 'open-estimate-workbench';

const HEADLINE: Record<Since['headline'], string> = {
  unchanged: 'Unchanged since the last report.',
  model: 'Moved because our model changed; the company inputs did not move materially.',
  company: 'Moved because the company inputs changed; the model did not.',
  model_and_company: 'Both the model and the company inputs changed.',
  market: 'Moved with the share price and market inputs; the model and company inputs did not change.',
  unexplained: 'Moved with no recorded model, company or market change. We review these.',
};
const KIND_LABEL = { model: 'Model', company: 'Company', market: 'Market' } as const;

function fmtDate(s?: string | null): string {
  if (!s) return '';
  const d = new Date(s.length <= 10 ? `${s}T00:00:00` : s);
  return isNaN(d.getTime()) ? s.slice(0, 10) : d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}
function signed(v: number, sym: string): string {
  const a = Math.abs(v);
  return `${v < 0 ? '−' : '+'}${sym}${a.toFixed(2)}`;
}
function pct(v?: number | null): string {
  if (v == null || !isFinite(v)) return '';
  return `${v < 0 ? '−' : '+'}${Math.abs(v * 100).toFixed(1)}%`;
}

export function stampLine(s?: ModelStamp | null): string | null {
  if (!s) return null;
  const parts = [
    s.build ? `build ${s.build}` : null,
    s.engine != null ? `engine ${s.engine}` : null,
    s.constants ? `constants ${s.constants}` : null,
    s.calibration ? `calibration ${s.calibration}` : null,
  ].filter(Boolean);
  return parts.length ? parts.join(' · ') : null;
}

function WorkbenchLink() {
  const [present, setPresent] = useState(false);
  useEffect(() => {
    const check = () => setPresent(!!document.querySelector(`#${WORKBENCH_ANCHOR}, [data-workbench-available]`));
    check();
    const obs = new MutationObserver(check);
    obs.observe(document.body, { childList: true, subtree: true });
    return () => obs.disconnect();
  }, []);
  if (!present) return null;
  return (
    <button
      type="button"
      onClick={() => {
        window.dispatchEvent(new Event(OPEN_WORKBENCH_EVENT));
        let tries = 0;
        const go = () => {
          const el = document.getElementById(WORKBENCH_ANCHOR);
          if (!el) { if (++tries < 20) window.setTimeout(go, 50); return; }
          el.scrollIntoView({ behavior: 'smooth', block: 'start' });
          const input = el.querySelector<HTMLInputElement>('[data-workbench-ask]');
          window.setTimeout(() => input?.focus({ preventScroll: true }), 400);
        };
        go();
      }}
      className="w-full text-left rounded-md border border-border px-3 py-2 text-[13px] text-foreground hover:bg-muted/40"
    >
      <span className="font-semibold">Disagree with this target?</span>{' '}
      <span className="text-muted-foreground">Change our growth, margin or discount-rate assumptions and see the value
        recompute on the same model, or ask the agent why it chose them.</span>
    </button>
  );
}

export function SinceLastReport({ dcfRange, sym }: { dcfRange?: DcfRange; sym: string }) {
  const since = dcfRange?.since_last_report;
  const stamp = stampLine(dcfRange?.model_stamp);
  return (
    <div className="mt-4 space-y-3">
      <WorkbenchLink />

      {since && (
        <div className="border-t border-border/60 pt-3 space-y-2">
          <div className="flex flex-wrap items-baseline justify-between gap-2">
            <span className={LABEL_CLS}>Since the last report</span>
            <span className="text-xs text-muted-foreground">{fmtDate(since.prev_run_at)}</span>
          </div>
          <p className="text-[13px] text-foreground">
            {HEADLINE[since.headline] ?? ''}
            {['model', 'company', 'model_and_company'].includes(since.headline) && since.drivers.some((d) => d.kind === 'market')
              ? ' The share price or market inputs also moved.' : ''}
          </p>

          {(since.iv_prev != null && since.iv_cur != null) || since.target_bridge ? (
            <dl className="grid grid-cols-[1fr_auto] gap-x-3 gap-y-1 text-[12.5px] tabular-nums">
              {since.iv_prev != null && since.iv_cur != null && (
                <>
                  <dt className="text-muted-foreground">Fair value (base)</dt>
                  <dd className="text-right text-foreground">
                    {sym}{since.iv_prev.toFixed(2)} → {sym}{since.iv_cur.toFixed(2)}
                    <span className="ml-1 text-muted-foreground">{pct(since.iv_move)}</span>
                  </dd>
                </>
              )}
              {since.target_bridge && (
                <>
                  <dt className="text-muted-foreground">12-month target (base)</dt>
                  <dd className="text-right text-foreground">
                    {sym}{since.target_bridge.target_prev.toFixed(2)} → {sym}{since.target_bridge.target_cur.toFixed(2)}
                  </dd>
                  <dt className="pl-3 text-muted-foreground">from the change in fair value</dt>
                  <dd className="text-right text-muted-foreground">{signed(since.target_bridge.from_value, sym)}</dd>
                  <dt className="pl-3 text-muted-foreground">from the change in share price</dt>
                  <dd className="text-right text-muted-foreground">{signed(since.target_bridge.from_price, sym)}</dd>
                  {Math.abs(since.target_bridge.from_capture) >= 0.005 && (
                    <>
                      <dt className="pl-3 text-muted-foreground">from how much of the gap we expect to close in 12 months</dt>
                      <dd className="text-right text-muted-foreground">{signed(since.target_bridge.from_capture, sym)}</dd>
                    </>
                  )}
                </>
              )}
            </dl>
          ) : null}

          {since.drivers.length > 0 && (
            <ul className="space-y-1 text-[12.5px]">
              {since.drivers.map((d, i) => (
                <li key={i} className="flex gap-2">
                  <span className="shrink-0 w-[68px] text-[11px] font-semibold uppercase tracking-wide text-muted-foreground">{KIND_LABEL[d.kind]}</span>
                  <span className="text-foreground">{d.label}</span>
                </li>
              ))}
            </ul>
          )}

          {since.changelog.length > 0 && (
            <div className="text-[12.5px]">
              <span className="text-muted-foreground">Changes to our method in between: </span>
              {since.changelog.map((c, i) => (
                <span key={c.id}>
                  {i > 0 ? '; ' : ''}
                  <a href={`#/methodology?entry=${encodeURIComponent(c.id)}`} className="underline underline-offset-2 text-foreground">
                    {c.kind === 'correction' ? 'Correction: ' : ''}{c.title ?? c.id}
                  </a>
                </span>
              ))}
            </div>
          )}

          {since.drivers.length > 0 && since.note && (
            <p className="text-[11.5px] text-muted-foreground">{since.note}</p>
          )}
        </div>
      )}

      {(stamp || since) && (
        <p className="text-[11.5px] text-muted-foreground">
          {stamp ? <>Model: {stamp}. </> : null}
          <a href="#/methodology" className="underline underline-offset-2 hover:text-foreground">How we value, changelog and corrections</a>
        </p>
      )}
    </div>
  );
}
