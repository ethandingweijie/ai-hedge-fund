/**
 * OwnerConsolePage (owner, 2026-12-02): the valuation steward, for the owner.
 *
 *   Awaiting your approval  -- re-valuation proposals: why, today's numbers, Approve / Reject (with a reason); holdco
 *                              template_update proposals: the diff table and Accept template (optionally re-value);
 *                              captive_input_update proposals: old vs new captive finance figures, Accept figures;
 *                              routing_update proposals (2026-12-15): lessons fired, route now vs suggested, Accept route
 *   In progress             -- approved re-runs not yet landed
 *   Recently decided        -- before -> after, a target move beyond 20% marked REVIEW
 *   Open issues             -- the steward's ledger; Settle (with the decision) so it is never raised again
 *   Review holds            -- tickers Under Review; lift one, or put a ticker on hold
 *
 * Admin only (role=admin); the server enforces it. Monochrome by design: colour is reserved for price change.
 */
import { useCallback, useEffect, useState } from 'react';
import { useNavigate } from 'react-router-dom';
import {
  getStewardOverview, runStewardPass, runCoveredBuild, approveStewardProposal, rejectStewardProposal, settleStewardIssue,
  placeReviewHold, liftReviewHold,
  type StewardOverview, type StewardProposal, type StewardIssue, type TemplateDiff, type CaptiveDiff,
} from '@/lib/api';
import { useAuth } from '@/contexts/auth-context';

const fmt = (v?: number | null, ccy?: string | null) =>
  v == null ? '—' : `${v.toLocaleString('en-US', { maximumFractionDigits: v >= 1000 ? 0 : 2 })}${ccy ? ` ${ccy}` : ''}`;
const day = (iso?: string | null) => (iso ? iso.replace('T', ' ').slice(0, 16) : '');

function Section({ title, count, children, hint }: { title: string; count?: number; hint?: string; children: React.ReactNode }) {
  return (
    <section className="flex flex-col gap-2">
      <div className="flex items-baseline gap-2">
        <h2 className="text-base font-semibold text-foreground">{title}</h2>
        {count != null && <span className="text-sm text-muted-foreground tabular-nums">{count}</span>}
      </div>
      {hint && <p className="text-[13px] text-muted-foreground -mt-1">{hint}</p>}
      {children}
    </section>
  );
}

const pct = (v?: number | null, dp = 1) => (v == null ? '—' : `${(v * 100).toFixed(dp)}%`);
const big = (v?: number | null) =>
  v == null ? '—' : Math.abs(v) >= 1e12 ? `${(v / 1e12).toFixed(2)}tn` : Math.abs(v) >= 1e9 ? `${(v / 1e9).toFixed(2)}bn`
    : Math.abs(v) >= 1e6 ? `${(v / 1e6).toFixed(1)}m` : fmt(v);
const discountText = (d?: number[] | null) =>
  !d || d.length < 2 ? '—' : d[0] === d[1] ? pct(d[0]) : `${pct(d[0])}–${pct(d[1])}`;

/** The before -> after table of a holdco template_update proposal. */
function TemplateDiffTable({ d }: { d: TemplateDiff }) {
  const rows: { label: string; before: string; after: string }[] = [];
  for (const s of d.stakes_changed ?? []) {
    rows.push({ label: s.stake,
      before: `${pct(s.stake_pct_before, 2)}${s.shares_before != null ? ` · ${big(s.shares_before)} sh` : ''}`,
      after: `${pct(s.stake_pct_after, 2)}${s.shares_after != null ? ` · ${big(s.shares_after)} sh` : ''}` });
  }
  for (const s of d.added ?? []) rows.push({ label: `${s.stake} (added)`, before: '—', after: `${pct(s.stake_pct, 2)}${s.shares != null ? ` · ${big(s.shares)} sh` : ''}` });
  for (const s of d.removed ?? []) rows.push({ label: `${s.stake} (removed)`, before: `${pct(s.stake_pct, 2)}`, after: '—' });
  if (d.net_debt && (d.net_debt.before != null || d.net_debt.after != null)) {
    rows.push({ label: 'Parent net debt', before: `${big(d.net_debt.before)}${d.net_debt.as_of_before ? ` (${d.net_debt.as_of_before})` : ''}`,
      after: `${big(d.net_debt.after)}${d.net_debt.as_of_after ? ` (${d.net_debt.as_of_after})` : ''}` });
  }
  if (d.discount) rows.push({ label: 'Holdco discount', before: discountText(d.discount.before), after: discountText(d.discount.after) });
  if (d.value) {
    rows.push({ label: 'Look-through value', before: fmt(d.value.before, d.value.currency),
      after: `${fmt(d.value.after, d.value.currency)}${d.value.change_pct != null ? ` (${d.value.change_pct >= 0 ? '+' : ''}${(d.value.change_pct * 100).toFixed(1)}%)` : ''}` });
  }
  return (
    <div className="flex flex-col gap-1.5" data-testid="template-diff">
      <table className="w-full text-[13px] tabular-nums">
        <thead>
          <tr className="text-muted-foreground text-left">
            <th className="font-normal py-1 pr-2">What changes</th><th className="font-normal py-1 pr-2">Now</th><th className="font-normal py-1">Proposed</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {rows.map((r, i) => (
            <tr key={i}><td className="py-1 pr-2 text-foreground">{r.label}</td><td className="py-1 pr-2">{r.before}</td><td className="py-1 font-medium">{r.after}</td></tr>
          ))}
        </tbody>
      </table>
      {d.derivation && <p className="text-xs text-muted-foreground">{d.derivation}</p>}
    </div>
  );
}

/** The old -> new table of a captive_input_update proposal: equity, net debt (and coverage / FX for Honda). */
function CaptiveDiffTable({ d }: { d: CaptiveDiff }) {
  const cell = (v: number | null | undefined, unit: string) =>
    unit === 'ratio' ? pct(v) : unit === 'rate' ? (v == null ? '—' : v.toFixed(3)) : `${big(v)}${v != null && d.currency ? ` ${d.currency}` : ''}`;
  return (
    <div className="flex flex-col gap-1.5" data-testid="captive-diff">
      <table className="w-full text-[13px] tabular-nums">
        <thead>
          <tr className="text-muted-foreground text-left">
            <th className="font-normal py-1 pr-2">Figure</th>
            <th className="font-normal py-1 pr-2">Now{d.as_of_before ? ` (${d.as_of_before})` : ''}</th>
            <th className="font-normal py-1 pr-2">Proposed{d.as_of_after ? ` (${d.as_of_after})` : ''}</th>
            <th className="font-normal py-1">Change</th>
          </tr>
        </thead>
        <tbody className="divide-y divide-border">
          {d.rows.map((r, i) => (
            <tr key={i}>
              <td className="py-1 pr-2 text-foreground">{r.label}</td>
              <td className="py-1 pr-2">{cell(r.before, r.unit)}</td>
              <td className="py-1 pr-2 font-medium">{cell(r.after, r.unit)}</td>
              <td className="py-1">{r.change_pct == null ? '—' : `${r.change_pct >= 0 ? '+' : ''}${(r.change_pct * 100).toFixed(1)}%`}</td>
            </tr>
          ))}
        </tbody>
      </table>
      {(d.source || d.source_url) && (
        <p className="text-xs text-muted-foreground">
          Source: {d.source_url ? <a href={d.source_url} target="_blank" rel="noreferrer" className="underline underline-offset-2">{d.source ?? d.source_url}</a> : d.source}
          {d.where ? ` — ${d.where}` : ''}{d.fx_source ? `; FX: ${d.fx_source}` : ''}
        </p>
      )}
      {d.checks && d.checks.length > 0 && <p className="text-xs text-muted-foreground">Checks passed: {d.checks.join('; ')}</p>}
    </div>
  );
}

function ProposalCard({ p, onDone }: { p: StewardProposal; onDone: (msg: string) => void }) {
  const [mode, setMode] = useState<'idle' | 'reject'>('idle');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [revalue, setRevalue] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const b = p.before ?? {};
  const isCaptive = p.kind === 'captive_input_update';
  const isTemplate = p.kind === 'template_update';
  const isRouting = p.kind === 'routing_update';
  const isOverlay = isTemplate || isCaptive || isRouting;
  const routing = (p.causes ?? []).find((c) => c.suggested);
  const diff = (p.causes ?? []).find((c) => c.diff)?.diff;
  const captive = (p.causes ?? []).find((c) => c.captive)?.captive;
  const act = async (kind: 'approve' | 'reject') => {
    setBusy(true); setErr(null);
    try {
      if (kind === 'approve') {
        const r = await approveStewardProposal(p.id, note, isOverlay && revalue);
        onDone(isOverlay
          ? `${p.ticker}: ${isCaptive ? 'captive input' : isRouting ? 'route' : 'template'} v${r.accepted_version ?? '?'} accepted${r.run_id ? ', re-valuation started' : ''}${r.revalue_error ? ` (re-valuation not started: ${r.revalue_error})` : ''}`
          : `${p.ticker}: re-valuation started`);
      } else {
        if (note.trim().length < 3) { setErr('Say why in a line'); setBusy(false); return; }
        await rejectStewardProposal(p.id, note.trim());
        onDone(`${p.ticker}: rejected`);
      }
    } catch (e) {
      setErr(e instanceof Error ? e.message : 'Something went wrong');
    } finally { setBusy(false); }
  };
  return (
    <li className="rounded-xl border border-border p-4 flex flex-col gap-2" data-testid="steward-proposal">
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1">
        <span className="text-base font-semibold text-foreground tabular-nums">{p.ticker}</span>
        <span className="text-xs text-muted-foreground">{p.kind} · proposed {day(p.created_at)}</span>
      </div>
      {!isRouting && (
        <ul className="text-[13px] text-foreground/90 list-disc pl-5 space-y-0.5">
          {(p.causes ?? []).map((c, i) => <li key={i}>{c.why}</li>)}
        </ul>
      )}
      {isRouting ? (
        <>
          <ul className="text-[13px] text-foreground/90 list-disc pl-5 space-y-0.5" data-testid="routing-signals">
            {(routing?.signals ?? []).map((s, i) => <li key={i}><span className="font-medium">{s.lesson}</span> {s.detail}</li>)}
          </ul>
          <table className="w-full text-[13px]" data-testid="routing-diff">
            <thead>
              <tr className="text-muted-foreground text-left">
                <th className="font-normal py-1 pr-2"></th>
                <th className="font-normal py-1 pr-2">Now</th>
                <th className="font-normal py-1">Suggested</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-border">
              <tr><td className="py-1 pr-2 text-muted-foreground">Profile</td>
                <td className="py-1 pr-2">{routing?.current?.profile ?? '—'}</td>
                <td className="py-1 font-medium">{routing?.suggested?.profile ?? '—'}</td></tr>
              <tr><td className="py-1 pr-2 text-muted-foreground">Peer basket</td>
                <td className="py-1 pr-2">{routing?.current?.label ? `FMP "${routing.current.label}"` : '—'}</td>
                <td className="py-1 font-medium">{routing?.suggested?.subcohort ?? 'unchanged'}</td></tr>
            </tbody>
          </table>
          {routing?.suggested?.basis && <p className="text-xs text-muted-foreground">Why: {routing.suggested.basis}</p>}
          <p className="text-xs text-muted-foreground">
            Accepting routes {p.ticker} this way from its next valuation (a code pin still wins) and teaches the review:
            the next name with a description like this one is suggested the same route. It stays on record and can be rolled back.
          </p>
          <label className="flex items-center gap-2 text-[13px]">
            <input type="checkbox" checked={revalue} onChange={(e) => setRevalue(e.target.checked)} />
            Re-value {p.ticker} on the accepted route
          </label>
        </>
      ) : isCaptive ? (
        <>
          {captive ? <CaptiveDiffTable d={captive} /> : <p className="text-[13px] text-muted-foreground">No figures recorded.</p>}
          <p className="text-xs text-muted-foreground">
            Accepting makes these the captive finance figures the segment SOTP cross-check reads for {p.ticker} (input now:{' '}
            {String(b.input_version ?? 'repo')}{b.as_of ? `, as of ${b.as_of}` : ''}). Earlier versions stay on record and can be rolled back.
          </p>
          <label className="flex items-center gap-2 text-[13px]">
            <input type="checkbox" checked={revalue} onChange={(e) => setRevalue(e.target.checked)} />
            Re-value {p.ticker} on the accepted figures
          </label>
        </>
      ) : isTemplate ? (
        <>
          {diff ? <TemplateDiffTable d={diff} /> : <p className="text-[13px] text-muted-foreground">No diff recorded.</p>}
          <p className="text-xs text-muted-foreground">
            Accepting makes this the live look-through template for {p.ticker} (template now: {String(b.template_version ?? 'repo')}
            {b.built_as_of ? `, built ${b.built_as_of}` : ''}). Earlier versions stay on record and can be rolled back.
          </p>
          <label className="flex items-center gap-2 text-[13px]">
            <input type="checkbox" checked={revalue} onChange={(e) => setRevalue(e.target.checked)} />
            Re-value {p.ticker} on the accepted template
          </label>
        </>
      ) : (
        <>
          <dl className="grid grid-cols-3 gap-2 text-[13px]">
            <div><dt className="text-muted-foreground">Value now</dt><dd className="font-medium tabular-nums">{fmt(b.iv, b.currency)}</dd></div>
            <div><dt className="text-muted-foreground">Target now</dt><dd className="font-medium tabular-nums">{fmt(b.target, b.currency)}</dd></div>
            <div><dt className="text-muted-foreground">Price</dt><dd className="font-medium tabular-nums">{fmt(b.spot, b.currency)}</dd></div>
          </dl>
          <p className="text-xs text-muted-foreground">Approving re-runs the standard analysis (every check still applies). The new
            numbers land within minutes and appear under Recently decided.</p>
        </>
      )}
      {mode === 'reject' && (
        <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Why reject? (kept on record)"
               className="h-9 rounded-md border border-border bg-background px-3 text-sm" maxLength={500} />
      )}
      <div className="flex flex-wrap gap-2">
        {mode === 'idle' ? (
          <>
            <button type="button" disabled={busy} onClick={() => act('approve')}
                    className="h-8 px-4 rounded-full bg-primary text-primary-foreground text-sm font-semibold disabled:opacity-60">{isCaptive ? 'Accept figures' : isTemplate ? 'Accept template' : isRouting ? 'Accept route' : 'Approve re-run'}</button>
            <button type="button" disabled={busy} onClick={() => setMode('reject')}
                    className="h-8 px-4 rounded-full border border-border text-sm">Reject</button>
          </>
        ) : (
          <>
            <button type="button" disabled={busy} onClick={() => act('reject')}
                    className="h-8 px-4 rounded-full bg-primary text-primary-foreground text-sm font-semibold disabled:opacity-60">Confirm reject</button>
            <button type="button" disabled={busy} onClick={() => { setMode('idle'); setNote(''); setErr(null); }}
                    className="h-8 px-4 rounded-full border border-border text-sm">Cancel</button>
          </>
        )}
      </div>
      {err && <p className="text-[13px] text-foreground" role="alert">{err}</p>}
    </li>
  );
}

function IssueRow({ i, onDone }: { i: StewardIssue; onDone: (msg: string) => void }) {
  const [open, setOpen] = useState(false);
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const settle = async () => {
    if (note.trim().length < 3) return;
    setBusy(true);
    try { await settleStewardIssue(i.fingerprint, note.trim()); onDone('Issue settled'); }
    finally { setBusy(false); }
  };
  return (
    <li className="px-4 py-3 flex flex-col gap-1.5">
      <div className="flex flex-wrap items-baseline gap-2">
        <span className="text-[11px] uppercase tracking-wider text-muted-foreground">{i.severity}</span>
        {i.regressions > 0 && <span className="text-[11px] font-semibold uppercase tracking-wider text-foreground">regression</span>}
        <span className="text-sm text-foreground">{i.title}</span>
      </div>
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted-foreground">
        <span>seen {i.seen_count}× since {day(i.first_seen).slice(0, 10)}</span>
        {!open && <button type="button" onClick={() => setOpen(true)} className="underline underline-offset-2 text-foreground">Settle</button>}
      </div>
      {open && (
        <div className="flex flex-wrap gap-2">
          <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="Your decision (it will not be raised again)"
                 className="h-8 flex-1 min-w-[220px] rounded-md border border-border bg-background px-3 text-sm" maxLength={500} />
          <button type="button" disabled={busy || note.trim().length < 3} onClick={settle}
                  className="h-8 px-3 rounded-full bg-primary text-primary-foreground text-xs font-semibold disabled:opacity-60">Settle</button>
          <button type="button" onClick={() => { setOpen(false); setNote(''); }} className="h-8 px-3 rounded-full border border-border text-xs">Cancel</button>
        </div>
      )}
    </li>
  );
}

export function OwnerConsolePage() {
  const { user } = useAuth();
  const navigate = useNavigate();
  const [data, setData] = useState<StewardOverview | null>(null);
  const [denied, setDenied] = useState(false);
  const [msg, setMsg] = useState<string | null>(null);
  const [running, setRunning] = useState(false);
  const [holdTicker, setHoldTicker] = useState('');
  const [holdReason, setHoldReason] = useState('');
  const [showIssues, setShowIssues] = useState(false);

  const load = useCallback(() => {
    getStewardOverview().then((d) => { setData(d); setDenied(false); })
      .catch((e) => { if (/40[13]/.test(String(e?.status ?? e?.message ?? ''))) setDenied(true); else setDenied(true); });
  }, []);
  useEffect(() => { load(); }, [load]);

  const done = (m: string) => { setMsg(m); load(); };

  if (user && user.role !== 'admin') {
    return <div className="mx-auto max-w-2xl px-4 py-10 text-sm text-muted-foreground">The owner console is for the account owner.</div>;
  }
  if (denied && !data) {
    return <div className="mx-auto max-w-2xl px-4 py-10 text-sm text-muted-foreground">The owner console could not be loaded. Sign in with the owner account.</div>;
  }

  const runPass = async () => {
    setRunning(true); setMsg(null);
    try { await runStewardPass(); done('Check complete'); } catch { setMsg('The check did not run. Try again.'); } finally { setRunning(false); }
  };
  // Covered universe (owner, 2026-12-03): build every covered name that has no report (or a material filing since
  // it) now, instead of waiting for the 20:00 UTC pass; `all` rebuilds every covered name (the initial build, or after
  // an engine change). max=35 lifts the per-pass cap to the whole universe.
  const buildCoverage = async (all = false) => {
    if (all && !window.confirm('Rebuild all 35 covered reports now? About $0.05-0.16 of model cost each; no credits.')) return;
    setRunning(true); setMsg(null);
    try {
      const r = await runCoveredBuild(35, all ? ['ALL'] : undefined);
      if (!r.enabled) setMsg('Covered builds are switched off (COVERED_UNIVERSE=off).');
      else if (r.error) setMsg(`Coverage build did not start: ${r.error}`);
      else setMsg(r.enqueued.length
        ? `Coverage: ${r.enqueued.length} report(s) queued (${r.enqueued.map(e => e.ticker).join(', ')}); they run one a minute.`
        : 'Coverage: every covered name already has a current report.');
    } catch { setMsg('The coverage build did not start. Try again.'); } finally { setRunning(false); }
  };
  const place = async () => {
    if (!holdTicker.trim() || holdReason.trim().length < 20) { setMsg('A hold needs a ticker and a customer-readable reason (20+ characters).'); return; }
    try { await placeReviewHold(holdTicker.trim(), holdReason.trim()); setHoldTicker(''); setHoldReason(''); done('Hold placed'); }
    catch { setMsg('The hold was not placed.'); }
  };

  const issues = data?.issues ?? [];
  const sevRank: Record<string, number> = { regression: 0, fail: 1, warn: 2, info: 3 };
  const sorted = [...issues].sort((a, b) => (b.regressions - a.regressions) || ((sevRank[a.severity] ?? 9) - (sevRank[b.severity] ?? 9)));
  const shown = showIssues ? sorted : sorted.slice(0, 12);

  return (
    <div className="mx-auto w-full max-w-3xl px-4 py-6 flex flex-col gap-6">
      <div className="flex flex-wrap items-center gap-3 pr-28">
        <h1 className="text-xl font-semibold text-foreground">Owner Console</h1>
        <button type="button" onClick={runPass} disabled={running}
                className="h-8 px-3 rounded-full border border-border text-sm disabled:opacity-60">{running ? 'Checking…' : 'Run a check now'}</button>
        <button type="button" onClick={() => buildCoverage(false)} disabled={running}
                title="Queue system reports for covered names with none yet, or a material filing since theirs (no credits)"
                className="h-8 px-3 rounded-full border border-border text-sm disabled:opacity-60">Build coverage</button>
        <button type="button" onClick={() => buildCoverage(true)} disabled={running}
                title="Rebuild every covered report now, current or not (no credits)"
                className="h-8 px-3 rounded-full border border-border text-sm text-muted-foreground disabled:opacity-60">Rebuild all</button>
      </div>
      <p className="text-[13px] text-muted-foreground -mt-4">
        The steward checks every published report nightly (23:45 UTC), keeps inputs fresh on its own, and brings anything that
        would change a published value here for your decision.
        {data?.digest && typeof data.digest.generated_at === 'string' && <> Last check {day(data.digest.generated_at as string)} UTC.</>}
      </p>
      {msg && <p className="text-sm text-foreground" role="status">{msg}</p>}
      {!data ? <p className="text-sm text-muted-foreground">Loading…</p> : (
        <>
          <Section title="Awaiting your approval" count={data.pending.length}
                   hint="Re-valuations of published reports whose inputs have changed since they ran.">
            {data.pending.length === 0 ? <p className="text-sm text-muted-foreground">Nothing waiting.</p> : (
              <ul className="flex flex-col gap-3">{data.pending.map((p) => <ProposalCard key={p.id} p={p} onDone={done} />)}</ul>
            )}
          </Section>

          {data.running.length > 0 && (
            <Section title="In progress" count={data.running.length}>
              <ul className="rounded-xl border border-border divide-y divide-border">
                {data.running.map((p) => (
                  <li key={p.id} className="px-4 py-2.5 text-sm flex justify-between gap-3">
                    <span className="font-medium tabular-nums">{p.ticker}</span>
                    <span className="text-muted-foreground">approved {day(p.decided_at)}</span>
                  </li>
                ))}
              </ul>
            </Section>
          )}

          <Section title="Recently decided" count={data.decided.length}>
            {data.decided.length === 0 ? <p className="text-sm text-muted-foreground">No decisions yet.</p> : (
              <ul className="rounded-xl border border-border divide-y divide-border">
                {data.decided.map((p) => {
                  const b = p.before ?? {}, a = p.after ?? {};
                  return (
                    <li key={p.id} className="px-4 py-2.5 text-sm flex flex-wrap items-baseline gap-x-3 gap-y-1">
                      <button type="button" disabled={!p.run_id} onClick={() => p.run_id && navigate(`/report/${p.run_id}`)}
                              className="font-medium tabular-nums underline-offset-2 hover:underline disabled:no-underline">{p.ticker}</button>
                      <span className="text-muted-foreground">{p.status}</span>
                      {p.status === 'done' && (
                        <span className="tabular-nums">target {fmt(b.target, b.currency)} → {fmt(a.target, a.currency ?? b.currency)}
                          {a.target_move != null && ` (${a.target_move >= 0 ? '+' : ''}${(a.target_move * 100).toFixed(0)}%)`}</span>
                      )}
                      {a.review && <span className="text-[11px] font-semibold uppercase tracking-wider">review</span>}
                      {p.note && <span className="text-xs text-muted-foreground">“{p.note}”</span>}
                    </li>
                  );
                })}
              </ul>
            )}
          </Section>

          <Section title="Open issues" count={issues.length}
                   hint="What the steward found. Settle an issue with your decision and it is never raised again; one that comes back after being fixed is marked as a regression.">
            {issues.length === 0 ? <p className="text-sm text-muted-foreground">No open issues.</p> : (
              <>
                <ul className="rounded-xl border border-border divide-y divide-border">
                  {shown.map((i) => <IssueRow key={i.fingerprint} i={i} onDone={done} />)}
                </ul>
                {sorted.length > 12 && (
                  <button type="button" onClick={() => setShowIssues((s) => !s)} className="w-fit text-sm underline underline-offset-2">
                    {showIssues ? 'Show fewer' : `Show all ${sorted.length}`}
                  </button>
                )}
              </>
            )}
          </Section>

          <Section title="Review holds" count={data.holds.length}
                   hint="A ticker on hold shows Under Review with no target on every report, until you lift it.">
            {data.holds.length > 0 && (
              <ul className="rounded-xl border border-border divide-y divide-border">
                {data.holds.map((h) => (
                  <li key={h.ticker} className="px-4 py-2.5 text-sm flex flex-col gap-1">
                    <div className="flex justify-between gap-3">
                      <span className="font-medium tabular-nums">{h.ticker}</span>
                      <button type="button" onClick={async () => { await liftReviewHold(h.ticker, 'lifted from the owner console'); done(`${h.ticker}: hold lifted`); }}
                              className="text-sm underline underline-offset-2">Lift</button>
                    </div>
                    <span className="text-[13px] text-muted-foreground">{h.reason}</span>
                  </li>
                ))}
              </ul>
            )}
            <div className="rounded-xl border border-dashed border-border p-3 flex flex-col gap-2">
              <span className="text-sm font-medium">Put a ticker Under Review</span>
              <input value={holdTicker} onChange={(e) => setHoldTicker(e.target.value)} placeholder="Ticker, e.g. Z74.SI"
                     className="h-9 rounded-md border border-border bg-background px-3 text-sm w-48" maxLength={20} />
              <textarea value={holdReason} onChange={(e) => setHoldReason(e.target.value)} rows={2}
                        placeholder="Reason customers will read, e.g. our valuation is being corrected for …"
                        className="rounded-md border border-border bg-background px-3 py-2 text-sm" maxLength={600} />
              <button type="button" onClick={place} className="w-fit h-8 px-4 rounded-full border border-border text-sm">Place hold</button>
            </div>
          </Section>

          {data.digest_text && (
            <details className="text-sm">
              <summary className="cursor-pointer select-none underline underline-offset-2 w-fit">Latest nightly digest</summary>
              <pre className="mt-2 whitespace-pre-wrap rounded-xl border border-border p-3 text-xs text-foreground/80">{data.digest_text}</pre>
            </details>
          )}
        </>
      )}
    </div>
  );
}
