/**
 * Methodology, changelog and corrections (trust item 6, owner 2026-12-16). Public: readable before sign-in.
 *
 * Three parts:
 *   1. How a value is built, in plain words: the rules the engine actually follows (checked against the code and the
 *      owner's recorded decisions on 2026-12-16).
 *   2. Changelog: every deliberate change to how values are computed, newest first, with its effect where measured.
 *   3. Corrections: every defect that produced a wrong figure, what was wrong and what was done.
 * Parts 2 and 3 read GET /analysis/changelog (src/data/public_changelog.json). Report cards link here with
 * ?entry=<id>, which scrolls to and outlines that entry.
 *
 * Monochrome by design-system rule.
 */
import { useEffect, useMemo, useState } from 'react';
import { useNavigate, useSearchParams } from 'react-router-dom';
import { getChangelog, type ChangelogEntry } from '@/lib/api';
import { RESEARCH_NOTICE } from '@/lib/legal';

const MARKET: Record<string, string> = {
  all: 'All markets', US: 'United States', HK: 'Hong Kong', 'US-China': 'China ADRs', CN: 'China A-shares',
  JP: 'Japan', KR: 'Korea', SG: 'Singapore', EU: 'Europe',
};

function H({ id, children }: { id?: string; children: React.ReactNode }) {
  return <h2 id={id} className="text-[17px] font-semibold text-foreground mt-8 mb-3 scroll-mt-20">{children}</h2>;
}
function P({ children }: { children: React.ReactNode }) {
  return <p className="text-[14px] leading-relaxed text-foreground/85 mb-2">{children}</p>;
}
function L({ items }: { items: React.ReactNode[] }) {
  return <ul className="list-disc pl-5 space-y-1.5 mb-2 text-[14px] leading-relaxed text-foreground/85">{items.map((x, i) => <li key={i}>{x}</li>)}</ul>;
}

function fmtDate(s: string): string {
  const d = new Date(`${s}T00:00:00`);
  return isNaN(d.getTime()) ? s : d.toLocaleDateString(undefined, { year: 'numeric', month: 'short', day: 'numeric' });
}

function Entry({ e, active }: { e: ChangelogEntry; active: boolean }) {
  return (
    <article id={`entry-${e.id}`}
      className={`scroll-mt-20 rounded-md border px-4 py-3 ${active ? 'border-foreground' : 'border-border'}`}>
      <div className="flex flex-wrap items-baseline gap-x-3 gap-y-1 text-xs text-muted-foreground">
        <span className="tabular-nums">{fmtDate(e.date)}</span>
        <span>{(e.markets ?? ['all']).map((m) => MARKET[m] ?? m).join(', ')}</span>
        {e.commit ? <span className="font-mono">build {e.commit.slice(0, 7)}</span> : null}
      </div>
      <h3 className="mt-1 text-[14.5px] font-semibold text-foreground">{e.title}</h3>
      <p className="mt-1 text-[13.5px] leading-relaxed text-foreground/85">{e.summary}</p>
      {e.kind === 'correction' && e.fix ? (
        <p className="mt-1 text-[13.5px] leading-relaxed text-foreground/85"><span className="font-semibold">What we did: </span>{e.fix}</p>
      ) : null}
      {e.effect ? (
        <p className="mt-1 text-[13px] leading-relaxed text-muted-foreground"><span className="font-semibold">Effect: </span>{e.effect}</p>
      ) : null}
    </article>
  );
}

export default function MethodologyPage() {
  const navigate = useNavigate();
  const [params] = useSearchParams();
  const focus = params.get('entry');
  const [entries, setEntries] = useState<ChangelogEntry[] | null>(null);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    getChangelog().then((r) => setEntries(r.entries ?? [])).catch((e) => setError(e instanceof Error ? e.message : String(e)));
  }, []);

  useEffect(() => {
    if (!entries || !focus) return;
    const el = document.getElementById(`entry-${focus}`);
    if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }, [entries, focus]);

  const methods = useMemo(() => (entries ?? []).filter((e) => e.kind === 'method'), [entries]);
  const corrections = useMemo(() => (entries ?? []).filter((e) => e.kind === 'correction'), [entries]);

  return (
    <div className="mx-auto max-w-[760px] px-4 pt-6 pb-16">
      <button type="button" onClick={() => navigate(-1)} className="text-sm text-muted-foreground hover:text-foreground">← Back</button>
      <h1 className="mt-3 text-[26px] font-semibold text-foreground">How we value companies</h1>
      <P>Every report is produced by the same valuation model, run the same way for every company. This page sets out
        the rules it follows, every change we make to them, and every error we have found and corrected. Each report shows
        the model version that produced it and what changed since its previous report.</P>
      <nav className="mt-3 flex flex-wrap gap-x-4 gap-y-1 text-sm">
        <a href="#/methodology" onClick={(ev) => { ev.preventDefault(); document.getElementById('how')?.scrollIntoView({ behavior: 'smooth' }); }} className="underline underline-offset-2">The method</a>
        <a href="#/methodology" onClick={(ev) => { ev.preventDefault(); document.getElementById('changelog')?.scrollIntoView({ behavior: 'smooth' }); }} className="underline underline-offset-2">Changelog</a>
        <a href="#/methodology" onClick={(ev) => { ev.preventDefault(); document.getElementById('corrections')?.scrollIntoView({ behavior: 'smooth' }); }} className="underline underline-offset-2">Corrections</a>
      </nav>

      <H id="how">The method</H>
      <P><span className="font-semibold text-foreground">Fair value.</span> A company's fair value (intrinsic value) is
        a weighted blend of a discounted cash flow model and valuation against comparable listed companies. The weights
        depend on the kind of business: banks are valued on the returns they earn on equity and the dividends they can
        pay, insurers on their own economics, holding companies on the sum of their parts, and so on. Every figure shown
        on a report is one of the parts of the blend, at its own weight, or it is not shown.</P>
      <P><span className="font-semibold text-foreground">12-month target.</span> The target assumes the share price
        closes part of the gap to fair value within a year: target = price + share of the gap × (fair value − price). The
        share is calibrated on how fast prices have closed such gaps in the past.</P>
      <P><span className="font-semibold text-foreground">Discount rates.</span> The cost of equity is the market's
        risk-free rate plus beta times the market's equity risk premium. Each market uses its own rates. We add no
        judgement or market-mood overlays on top, and we hold no country risk premium for China or Hong Kong.</P>
      <P><span className="font-semibold text-foreground">Forecasts.</span> Near-term years start from management
        guidance and street consensus where they exist, checked against the company's filed accounts, then fade towards
        long-run rates. Share-based pay is treated as a real cost.</P>
      <P><span className="font-semibold text-foreground">What we don't do.</span></P>
      <L items={[
        'No caps or floors to make results look reasonable. Where a figure looks wrong we fix its cause, and log it below.',
        'No invented numbers. Where the data cannot support a value, the report says so instead of filling the gap.',
        'No per-company tuning to match anyone else\'s answer. Where street consensus is available, the report shows it next to our own figure.',
      ]} />
      <P><span className="font-semibold text-foreground">Who sets the constants.</span> Constants that are judgement
        calls, such as equity risk premiums or the multiple ranges for an industry, are set by us, versioned, recorded with
        their reasoning, and reviewed every quarter. Proposed changes are measured on real reports, before and after,
        before they are accepted.</P>
      <P><span className="font-semibold text-foreground">Testing our assumptions.</span> On each report you can change
        our growth, margin or discount-rate assumptions and see the value recompute on the same model, or ask why we chose
        them.</P>

      <H id="changelog">Changelog</H>
      <P>Deliberate changes to how values are computed, newest first.</P>
      {error ? <P>The changelog could not be loaded: {error}</P> : null}
      {entries == null && !error ? <P>Loading…</P> : null}
      <div className="space-y-3">{methods.map((e) => <Entry key={e.id} e={e} active={e.id === focus} />)}</div>

      <H id="corrections">Corrections</H>
      <P>Errors that produced a wrong figure on a report: what was wrong, and what we did about it. We do not remove
        entries.</P>
      <div className="space-y-3">{corrections.map((e) => <Entry key={e.id} e={e} active={e.id === focus} />)}</div>
      {entries != null && corrections.length === 0 ? <P>None recorded.</P> : null}

      <p className="mt-10 text-xs leading-relaxed text-muted-foreground">
        {RESEARCH_NOTICE}{' '}
        <a href="#/legal/terms" className="underline underline-offset-2 hover:text-foreground">Terms</a>
      </p>
    </div>
  );
}
