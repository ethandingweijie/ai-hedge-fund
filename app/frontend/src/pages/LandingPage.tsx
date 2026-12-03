/**
 * LandingPage -- the signed-out front door (P0-3, owner 2026-12-03).
 *
 * Sells by showing the product working: a hero with a ticker search over the covered universe and popular names as
 * logo chips, then "what you get" sections each with a small widget (the live coverage list from /analysis/covered,
 * a worked valuation, cited research, a filing alert), the Asia markets, pricing from /billing/plans, and an FAQ.
 *
 * Rules: monochrome (green/red only for price change; nothing here is a price change); widgets that are not live
 * data say "Illustrative" and use no real company's numbers; no testimonials, ratings counts or review scores.
 * Signed-out visitors read covered reports free; sign-up is asked only to run an analysis or export
 * (billing.FREE_TIER). Signed-in visitors are sent to the app by the route (App.tsx).
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { ArrowRight, Bell, Check, FileText, Globe2, Search, Smartphone } from 'lucide-react';
import { EquitableMark } from '@/components/brand/EquitableMark';
import { CompanyLogo } from '@/components/CompanyLogo';
import { currencySymbol } from '@/lib/utils';
import { POPULAR_CHIPS, STATIC_COVERED, loadCovered, tickerKey, type CoveredName } from '@/lib/landingCoverage';
import { fetchPlans, isUnlimited, type PlanInfo, type PlansResponse } from '@/lib/tier';

// ── helpers ────────────────────────────────────────────────────────────────

const displayTicker = (t: string) => t.replace(/\.HK$/i, '').replace(/^0+(?=\d{4}$)/, '');

function scrollToId(id: string) {
  document.getElementById(id)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
}

function fmtTarget(n: CoveredName): string | null {
  if (n.target == null) return null;
  const sym = n.currency === 'HKD' ? 'HK$' : n.currency === 'USD' ? '$' : currencySymbol(n.ticker);
  return `${sym}${n.target >= 1000 ? n.target.toFixed(0) : n.target.toFixed(2)}`;
}

function upsidePct(n: CoveredName): number | null {
  if (n.target == null || n.price == null || n.price <= 0) return null;
  return (n.target / n.price - 1) * 100;
}

/** Where a covered name leads: its report when one is ready, else the sign-up / run flow. */
function useOpenName() {
  const navigate = useNavigate();
  return (n: { ticker: string; run_id?: string | null }) => {
    if (n.run_id) navigate(`/report/${encodeURIComponent(n.run_id)}`);
    else navigate('/login', { state: { from: '/report', reason: 'run', ticker: n.ticker } });
  };
}

function Eyebrow({ children }: { children: React.ReactNode }) {
  return <p className="text-xs font-semibold uppercase tracking-[0.14em] text-muted-foreground">{children}</p>;
}

function Illustrative() {
  return (
    <span className="rounded-full border border-border px-2 py-0.5 text-[11px] font-medium text-muted-foreground">
      Illustrative example
    </span>
  );
}

function WidgetCard({ children, className = '' }: { children: React.ReactNode; className?: string }) {
  return (
    <div className={`rounded-2xl border border-border bg-card p-4 sm:p-5 shadow-[0_8px_30px_rgb(0_0_0/0.06)] ${className}`}>
      {children}
    </div>
  );
}

function Feature({ id, eyebrow, title, body, points, widget, flip = false }: {
  id?: string; eyebrow: string; title: string; body: string; points?: string[]; widget: React.ReactNode; flip?: boolean;
}) {
  return (
    <section id={id} className="scroll-mt-20 grid grid-cols-1 md:grid-cols-2 gap-8 md:gap-12 items-center">
      <div className={flip ? 'md:order-2' : ''}>
        <Eyebrow>{eyebrow}</Eyebrow>
        <h2 className="mt-2 text-[26px] md:text-[32px] leading-[1.15] font-semibold tracking-tight text-foreground">{title}</h2>
        <p className="mt-3 text-[15px] leading-relaxed text-muted-foreground">{body}</p>
        {points && (
          <ul className="mt-4 space-y-2">
            {points.map(p => (
              <li key={p} className="flex items-start gap-2 text-[14px] text-foreground">
                <Check size={15} className="mt-0.5 shrink-0" /> <span>{p}</span>
              </li>
            ))}
          </ul>
        )}
      </div>
      <div className={flip ? 'md:order-1' : ''}>{widget}</div>
    </section>
  );
}

// ── hero search ────────────────────────────────────────────────────────────

function HeroSearch({ names }: { names: CoveredName[] }) {
  const open = useOpenName();
  const navigate = useNavigate();
  const [q, setQ] = useState('');
  const [focus, setFocus] = useState(false);
  const [active, setActive] = useState(-1);
  const inputRef = useRef<HTMLInputElement>(null);

  const matches = useMemo(() => {
    const s = q.trim().toLowerCase();
    if (!s) return [];
    const key = tickerKey(s);
    return names
      .filter(n => n.ticker.toLowerCase().includes(s) || tickerKey(n.ticker) === key
        || displayTicker(n.ticker).toLowerCase().startsWith(s) || n.name.toLowerCase().includes(s))
      .slice(0, 6);
  }, [q, names]);

  const submit = () => {
    const pick = active >= 0 ? matches[active] : matches.find(m => tickerKey(m.ticker) === tickerKey(q)) ?? null;
    if (pick) { open(pick); return; }
    const typed = q.trim().toUpperCase();
    if (!typed) { inputRef.current?.focus(); return; }
    // Not covered yet: a first analysis is a run, which needs a (free) account.
    navigate('/login', { state: { from: '/report', reason: 'run', ticker: typed } });
  };

  const showList = focus && q.trim().length > 0;

  return (
    <div className="relative w-full max-w-xl">
      <form
        onSubmit={e => { e.preventDefault(); submit(); }}
        className="flex items-center gap-2"
        role="search"
      >
        <div className="relative flex-1">
          <Search size={16} className="absolute left-3.5 top-1/2 -translate-y-1/2 text-muted-foreground/70" aria-hidden />
          <input
            ref={inputRef}
            value={q}
            onChange={e => { setQ(e.target.value); setActive(-1); }}
            onFocus={() => setFocus(true)}
            onBlur={() => setTimeout(() => setFocus(false), 150)}
            onKeyDown={e => {
              if (!showList || matches.length === 0) return;
              if (e.key === 'ArrowDown') { e.preventDefault(); setActive(a => Math.min(a + 1, matches.length - 1)); }
              else if (e.key === 'ArrowUp') { e.preventDefault(); setActive(a => Math.max(a - 1, -1)); }
              else if (e.key === 'Escape') setFocus(false);
            }}
            placeholder="Search a stock: NVDA, Tencent, 9988…"
            aria-label="Search a stock"
            autoComplete="off"
            className="w-full h-12 pl-10 pr-4 text-[15px] rounded-full bg-card border border-border focus:border-foreground focus:outline-none focus:ring-2 focus:ring-foreground/10 placeholder:text-muted-foreground/70 text-foreground shadow-sm"
          />
        </div>
        <button
          type="submit"
          className="h-12 px-5 rounded-full bg-foreground text-background text-[14px] font-semibold active:bg-foreground/85"
        >
          Search
        </button>
      </form>
      {showList && (
        <div className="absolute left-0 right-0 top-full mt-1.5 z-30 rounded-xl border border-border bg-card shadow-lg overflow-hidden text-left">
          {matches.map((m, i) => (
            <button
              key={m.ticker}
              type="button"
              onMouseDown={e => { e.preventDefault(); open(m); }}
              onMouseEnter={() => setActive(i)}
              className={`w-full flex items-center gap-3 px-3 py-2.5 border-b border-border/60 last:border-b-0 ${i === active ? 'bg-muted/60' : 'hover:bg-muted/60'}`}
            >
              <CompanyLogo ticker={m.ticker} name={m.name} size={28} />
              <span className="min-w-0 flex-1">
                <span className="block text-[14px] font-semibold text-foreground tabular-nums">{displayTicker(m.ticker)}</span>
                <span className="block text-xs text-muted-foreground truncate">{m.name || m.market}</span>
              </span>
              <span className="text-xs text-muted-foreground shrink-0">{m.run_id ? 'Read report' : 'Analyse'}</span>
            </button>
          ))}
          <button
            type="button"
            onMouseDown={e => { e.preventDefault(); navigate('/login', { state: { from: '/report', reason: 'run', ticker: q.trim().toUpperCase() } }); }}
            className="w-full px-3 py-2.5 text-left text-xs text-muted-foreground hover:bg-muted/60"
          >
            {matches.length === 0 ? `Not covered yet. ` : 'Another company? '}
            <span className="font-semibold text-foreground">Sign up free to analyse any listed stock</span>
          </button>
        </div>
      )}
    </div>
  );
}

function PopularChips({ names }: { names: CoveredName[] }) {
  const open = useOpenName();
  const byKey = new Map(names.map(n => [tickerKey(n.ticker), n]));
  const chips = POPULAR_CHIPS.map(t => byKey.get(tickerKey(t))).filter((n): n is CoveredName => !!n);
  return (
    <div className="flex flex-wrap justify-center gap-2 max-w-xl">
      {chips.map(n => (
        <button
          key={n.ticker}
          type="button"
          onClick={() => open(n)}
          className="inline-flex items-center gap-2 rounded-full border border-border bg-card pl-1 pr-3 h-9 min-h-9 text-[13px] font-medium text-foreground hover:bg-muted/60 active:bg-muted transition-colors"
          title={n.name || n.ticker}
        >
          <CompanyLogo ticker={n.ticker} name={n.name} size={26} />
          <span className="tabular-nums">{displayTicker(n.ticker)}</span>
        </button>
      ))}
    </div>
  );
}

// ── widgets ────────────────────────────────────────────────────────────────

function CoverageWidget({ names, live }: { names: CoveredName[]; live: boolean }) {
  const open = useOpenName();
  const [all, setAll] = useState(false);
  const rows = all ? names : names.slice(0, 7);
  const anyUpside = rows.some(r => upsidePct(r) != null);
  return (
    <WidgetCard className="p-0 sm:p-0 overflow-hidden">
      <div className="flex items-center justify-between px-4 pt-4 pb-2">
        <p className="text-[13px] font-semibold text-foreground">Covered stocks</p>
        <span className="text-xs text-muted-foreground">{live ? `${names.length} names · tap to read` : `${names.length} names`}</span>
      </div>
      <div className="grid grid-cols-[minmax(0,1fr)_auto_auto] gap-x-4 px-4 py-1.5 text-[11px] uppercase tracking-wider text-muted-foreground border-b border-border">
        <span>Company</span><span className="text-right">Rating</span><span className="text-right">{anyUpside ? 'Target · upside' : 'Target'}</span>
      </div>
      <div>
        {rows.map(n => {
          const up = upsidePct(n);
          return (
            <button
              key={n.ticker}
              type="button"
              onClick={() => open(n)}
              className="w-full grid grid-cols-[minmax(0,1fr)_auto_auto] items-center gap-x-4 px-4 py-2.5 text-left border-b border-border/60 last:border-b-0 hover:bg-muted/50"
            >
              <span className="flex items-center gap-2.5 min-w-0">
                <CompanyLogo ticker={n.ticker} name={n.name} size={26} />
                <span className="min-w-0">
                  <span className="block text-[13px] font-semibold text-foreground tabular-nums">{displayTicker(n.ticker)}</span>
                  <span className="block text-xs text-muted-foreground truncate">{n.name || n.market}</span>
                </span>
              </span>
              <span className="text-right text-xs font-semibold text-foreground">{n.rating ?? (n.run_id ? '' : '—')}</span>
              <span className="text-right text-xs tabular-nums text-foreground">
                {fmtTarget(n) ?? '—'}
                {up != null && <span className="ml-1 text-muted-foreground">{up >= 0 ? '+' : '−'}{Math.abs(up).toFixed(0)}%</span>}
              </span>
            </button>
          );
        })}
      </div>
      {names.length > 7 && (
        <button type="button" onClick={() => setAll(a => !a)}
                className="w-full py-2.5 text-xs font-medium text-muted-foreground hover:text-foreground border-t border-border">
          {all ? 'Show fewer' : `Show all ${names.length}`}
        </button>
      )}
      {!live && (
        <p className="px-4 pb-3 pt-1 text-[11px] text-muted-foreground">Ratings and targets appear here as each report is published.</p>
      )}
    </WidgetCard>
  );
}

/** A worked price target: the legs, their weights, and how the target follows. Numbers are made up and labelled so. */
function ValuationWidget() {
  const legs = [
    { label: 'Discounted cash flow', sub: '5-year forecast · WACC 8.9% · terminal growth 2.5%', value: 142, weight: 60 },
    { label: 'Peer multiples', sub: '12x EV/EBITDA, median of 9 regional peers', value: 128, weight: 40 },
  ];
  const iv = legs.reduce((s, l) => s + l.value * l.weight / 100, 0);
  const spot = 110;
  const capture = 0.6;
  const target = spot + capture * (iv - spot);
  return (
    <WidgetCard>
      <div className="flex items-center justify-between gap-2">
        <p className="text-[13px] font-semibold text-foreground">Price target, with the working</p>
        <Illustrative />
      </div>
      <div className="mt-4 space-y-3">
        {legs.map(l => (
          <div key={l.label} className="flex items-start justify-between gap-3">
            <div className="min-w-0">
              <p className="text-[13px] font-medium text-foreground">{l.label}</p>
              <p className="text-xs text-muted-foreground">{l.sub}</p>
            </div>
            <div className="text-right shrink-0">
              <p className="text-[13px] font-semibold tabular-nums text-foreground">${l.value.toFixed(2)}</p>
              <p className="text-xs text-muted-foreground tabular-nums">weight {l.weight}%</p>
            </div>
          </div>
        ))}
        <div className="h-px bg-border" />
        <div className="flex items-center justify-between text-[13px]">
          <span className="text-muted-foreground">Intrinsic value (weighted)</span>
          <span className="font-semibold tabular-nums text-foreground">${iv.toFixed(2)}</span>
        </div>
        <div className="flex items-center justify-between text-[13px]">
          <span className="text-muted-foreground">Price today</span>
          <span className="tabular-nums text-foreground">${spot.toFixed(2)}</span>
        </div>
        <div className="rounded-xl bg-surface-2 px-3 py-2.5 flex items-center justify-between">
          <span className="text-[13px] text-foreground">12-month target <span className="text-muted-foreground">= price + {Math.round(capture * 100)}% of the gap</span></span>
          <span className="text-[17px] font-bold tabular-nums text-foreground">${target.toFixed(2)}</span>
        </div>
      </div>
    </WidgetCard>
  );
}

function CitedResearchWidget() {
  return (
    <WidgetCard>
      <div className="flex items-center justify-between gap-2">
        <p className="text-[13px] font-semibold text-foreground">Research, with its sources</p>
        <Illustrative />
      </div>
      <p className="mt-3 text-[14px] leading-relaxed text-foreground">
        Management guided full-year revenue growth of 8–10%<sup className="text-muted-foreground">[1]</sup>, and the
        latest quarter's gross margin rose 120bp year on year<sup className="text-muted-foreground">[2]</sup>. The model
        uses the low end of guidance for year one.
      </p>
      <ol className="mt-3 space-y-1.5 border-t border-border pt-3 text-xs text-muted-foreground">
        <li className="flex gap-2"><span className="tabular-nums">[1]</span><FileText size={13} className="mt-px shrink-0" /><span>Annual results announcement, exchange filing</span></li>
        <li className="flex gap-2"><span className="tabular-nums">[2]</span><FileText size={13} className="mt-px shrink-0" /><span>Quarterly report, income statement</span></li>
      </ol>
    </WidgetCard>
  );
}

function FilingAlertWidget() {
  return (
    <div className="mx-auto w-full max-w-sm">
      <div className="mb-2 flex justify-end"><Illustrative /></div>
      <div className="rounded-2xl border border-border bg-card/95 p-3.5 shadow-[0_12px_40px_rgb(0_0_0/0.12)] flex gap-3">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-foreground text-background"><EquitableMark size={20} /></span>
        <div className="min-w-0">
          <div className="flex items-center justify-between gap-2">
            <p className="text-[13px] font-semibold text-foreground">Equitable</p>
            <p className="text-[11px] text-muted-foreground">now</p>
          </div>
          <p className="text-[13px] text-foreground">Material filing on a stock you follow</p>
          <p className="text-xs text-muted-foreground leading-snug">Profit warning filed with the exchange. Your report predates it: update the analysis to fold it in.</p>
        </div>
      </div>
      <div className="mt-2.5 rounded-2xl border border-border bg-card/70 p-3 flex gap-3 opacity-70">
        <span className="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-surface-2"><Bell size={16} /></span>
        <div className="min-w-0">
          <p className="text-[13px] text-foreground">Routine filing</p>
          <p className="text-xs text-muted-foreground">Judged not material. No alert sent.</p>
        </div>
      </div>
    </div>
  );
}

const MARKETS = [
  { name: 'United States', venues: 'NYSE · Nasdaq' },
  { name: 'Hong Kong', venues: 'HKEX' },
  { name: 'China A-shares', venues: 'Shanghai · Shenzhen' },
  { name: 'Japan', venues: 'Tokyo' },
  { name: 'Korea', venues: 'KOSPI · KOSDAQ' },
  { name: 'Singapore', venues: 'SGX' },
];

function MarketsWidget() {
  return (
    <div className="grid grid-cols-2 gap-2.5">
      {MARKETS.map(m => (
        <div key={m.name} className="rounded-xl border border-border bg-card px-3.5 py-3">
          <p className="text-[14px] font-semibold text-foreground">{m.name}</p>
          <p className="text-xs text-muted-foreground">{m.venues}</p>
        </div>
      ))}
    </div>
  );
}

function MobileWidget() {
  return (
    <div className="mx-auto w-[220px] rounded-[32px] border border-border bg-card p-2.5 shadow-[0_16px_50px_rgb(0_0_0/0.12)]">
      <div className="rounded-[24px] bg-background border border-border/60 px-3.5 pt-6 pb-4">
        <div className="mx-auto mb-4 h-1 w-12 rounded-full bg-border" />
        <p className="text-[11px] text-muted-foreground">Summary · Valuation · Risk · News</p>
        <div className="mt-3 h-2.5 w-24 rounded bg-foreground/80" />
        <div className="mt-2 h-6 w-28 rounded bg-foreground" />
        <div className="mt-4 h-16 rounded-lg bg-surface-2" />
        <div className="mt-3 space-y-1.5">
          <div className="h-2 rounded bg-surface-2" /><div className="h-2 w-5/6 rounded bg-surface-2" /><div className="h-2 w-2/3 rounded bg-surface-2" />
        </div>
      </div>
    </div>
  );
}

// ── pricing ────────────────────────────────────────────────────────────────

function planLines(p: PlanInfo, plans: PlansResponse): string[] {
  const out: string[] = [];
  if (p.id === 'free') {
    out.push('Read every covered report');
    out.push(`${p.credits} credits a month for your own analyses`);
  } else {
    out.push(`${p.credits} credits a month`);
  }
  const c = plans.credit_costs;
  if (p.id === 'free' && c) out.push(`A covered stock costs ${c.covered}, a first analysis ${c.new}`);
  if (p.pdf_export) out.push('PDF investment report');
  if (p.excel_export) out.push('Excel valuation workbook (live formulas)');
  out.push(isUnlimited(p.watchlist_limit) ? 'Unlimited watchlist' : `Watchlist up to ${p.watchlist_limit}`);
  if (p.addon) out.push(`Extra credits: ${p.addon.credits} for $${p.addon.price}`);
  return out;
}

function PricingSection() {
  const [plans, setPlans] = useState<PlansResponse | null>(null);
  const navigate = useNavigate();
  useEffect(() => { fetchPlans().then(setPlans).catch(() => setPlans(null)); }, []);
  if (!plans) return null;
  return (
    <section id="pricing" className="scroll-mt-20">
      <div className="text-center">
        <Eyebrow>Pricing</Eyebrow>
        <h2 className="mt-2 text-[26px] md:text-[32px] font-semibold tracking-tight text-foreground">Start free. No card.</h2>
        <p className="mt-2 text-[15px] text-muted-foreground">Reading a covered report is always free. Credits pay for analyses you run yourself.</p>
      </div>
      <div className="mt-8 grid grid-cols-1 md:grid-cols-3 gap-4">
        {plans.plans.map(p => {
          const featured = p.id === 'professional';
          return (
            <div key={p.id} className={`rounded-2xl border bg-card p-5 flex flex-col ${featured ? 'border-foreground ring-1 ring-foreground' : 'border-border'}`}>
              <p className="text-[15px] font-semibold text-foreground">{p.name}</p>
              <p className="mt-1">
                <span className="text-[30px] font-bold tabular-nums text-foreground">${p.price_monthly}</span>
                <span className="ml-1 text-sm text-muted-foreground">{p.id === 'free' ? 'no card needed' : '/ month'}</span>
              </p>
              <ul className="mt-4 space-y-2 flex-1">
                {planLines(p, plans).map(l => (
                  <li key={l} className="flex items-start gap-2 text-[13px] text-foreground"><Check size={14} className="mt-0.5 shrink-0" />{l}</li>
                ))}
              </ul>
              <button
                type="button"
                onClick={() => navigate(p.id === 'free' ? '/login' : '/pricing')}
                className={`mt-5 h-10 min-h-10 rounded-full text-[14px] font-semibold ${p.id === 'free' ? 'bg-foreground text-background' : 'border border-border text-foreground hover:bg-muted/60'}`}
              >
                {p.id === 'free' ? 'Create a free account' : 'See plan details'}
              </button>
            </div>
          );
        })}
      </div>
      <p className="mt-4 text-center text-xs text-muted-foreground">Billed monthly in USD. Cancel any time. A failed analysis uses no credits.</p>
    </section>
  );
}

// ── FAQ ────────────────────────────────────────────────────────────────────

function faqs(plans: PlansResponse | null): { q: string; a: string }[] {
  const free = plans?.plans.find(p => p.id === 'free');
  const c = plans?.credit_costs;
  return [
    { q: 'What is Equitable?',
      a: 'An equity research app. For a listed company it builds an analyst-style report: a valuation, a 12-month price target and rating, bull / base / bear scenarios, the risks, and research on the business with its sources.' },
    { q: 'How is the price target worked out?',
      a: 'Intrinsic value is a weighted blend of a discounted-cash-flow model and peer multiples drawn from the company\'s own market, each with its weight shown. The 12-month target moves from today\'s price toward that value. The report shows every leg, weight and main input, so you can check the working and disagree with it.' },
    { q: 'Which markets do you cover?',
      a: 'The United States, Hong Kong, China A-shares, Japan, Korea and Singapore. Each market is valued against its own peers and cost of capital rather than borrowing US numbers.' },
    { q: 'What is free?',
      a: `Reading any covered report, with or without an account. A free account adds ${free ? free.credits : 3} credits a month for your own analyses${c ? ` (a stock we already cover costs ${c.covered}, a first analysis of a new one ${c.new})` : ''}, and needs no card.` },
    { q: 'How accurate is it?',
      a: 'It is a model, and models are wrong. Figures come from filings, market data and web research, any of which can be stale or mistaken, and each report lists the data limitations it found. Read it as a structured starting point for your own work.' },
    { q: 'Is this investment advice?',
      a: 'No. Research and valuations are for information only and are not investment advice or a recommendation to buy or sell any security. Do your own research and consider your own circumstances.' },
  ];
}

function FaqSection() {
  const [plans, setPlans] = useState<PlansResponse | null>(null);
  useEffect(() => { fetchPlans().then(setPlans).catch(() => setPlans(null)); }, []);
  return (
    <section id="faq" className="scroll-mt-20 max-w-2xl mx-auto w-full">
      <h2 className="text-center text-[26px] md:text-[32px] font-semibold tracking-tight text-foreground">Questions</h2>
      <div className="mt-6 divide-y divide-border border-y border-border">
        {faqs(plans).map(f => (
          <details key={f.q} className="group py-4">
            <summary className="flex cursor-pointer list-none items-center justify-between gap-4 text-[15px] font-medium text-foreground">
              {f.q}
              <span className="text-muted-foreground transition-transform group-open:rotate-45 text-lg leading-none">+</span>
            </summary>
            <p className="mt-2 text-[14px] leading-relaxed text-muted-foreground">{f.a}</p>
          </details>
        ))}
      </div>
    </section>
  );
}

// ── page ───────────────────────────────────────────────────────────────────

export function LandingPage() {
  const navigate = useNavigate();
  const [names, setNames] = useState<CoveredName[]>(() => loadStaticNames());
  const [live, setLive] = useState(false);

  useEffect(() => {
    let alive = true;
    loadCovered().then(r => { if (alive) { setNames(r.names); setLive(r.live); } });
    return () => { alive = false; };
  }, []);

  const sample = names.find(n => n.run_id) ?? null;

  return (
    <div className="min-h-screen w-full bg-background text-foreground" style={{ paddingTop: 'env(safe-area-inset-top, 0px)' }}>
      {/* ── Top bar ─────────────────────────────────────────────────────── */}
      <header className="sticky top-0 z-40 bg-background/90 backdrop-blur border-b border-border/60">
        <div className="max-w-5xl mx-auto px-5 h-14 flex items-center justify-between">
          <div className="flex items-center gap-2">
            <EquitableMark size={24} />
            <span className="text-[16px] font-semibold tracking-tight">Equitable</span>
          </div>
          <nav className="flex items-center gap-1 sm:gap-3">
            <button type="button" onClick={() => scrollToId('pricing')} className="hidden sm:inline px-2 text-[14px] text-muted-foreground hover:text-foreground">Pricing</button>
            <button type="button" onClick={() => scrollToId('faq')} className="hidden sm:inline px-2 text-[14px] text-muted-foreground hover:text-foreground">FAQ</button>
            <Link to="/login" className="px-2 text-[14px] text-muted-foreground hover:text-foreground inline-flex items-center">Sign in</Link>
            <Link to="/login" className="h-9 min-h-9 px-4 rounded-full bg-foreground text-background text-[13px] font-semibold inline-flex items-center">Get started</Link>
          </nav>
        </div>
      </header>

      <main className="max-w-5xl mx-auto px-5">
        {/* ── Hero ──────────────────────────────────────────────────────── */}
        <section className="pt-14 md:pt-20 pb-14 flex flex-col items-center text-center">
          <h1 className="text-[36px] md:text-[56px] leading-[1.05] font-semibold tracking-tight max-w-3xl">
            An analyst for every stock, with the working shown.
          </h1>
          <p className="mt-4 max-w-xl text-[16px] md:text-[18px] leading-relaxed text-muted-foreground">
            Price targets, valuations and sourced research on US and Asian stocks. Read every covered report free.
          </p>
          <div className="mt-8 w-full flex flex-col items-center gap-4">
            <HeroSearch names={names} />
            <PopularChips names={names} />
          </div>
          <p className="mt-5 text-xs text-muted-foreground">US · Hong Kong · China · Japan · Korea · Singapore</p>
        </section>

        <div className="space-y-20 md:space-y-28 pb-20">
          <Feature
            id="coverage"
            eyebrow="Free to read"
            title="Every covered report, open to everyone."
            body="We keep reports on widely followed US and Hong Kong names up to date. Read any of them without an account; sign up only when you want to analyse a stock yourself."
            widget={<CoverageWidget names={names} live={live} />}
          />

          <Feature
            flip
            eyebrow="Price targets"
            title="A target you can check, not a number to trust."
            body="Each target comes from a discounted-cash-flow model and peer multiples from the company's own market. The report shows each leg, its weight and its inputs, and you can change the estimates and see the target recompute."
            points={['Bull, base and bear scenarios', 'Peers chosen from the same market', 'Excel workbook with live formulas on Professional']}
            widget={<ValuationWidget />}
          />

          <Feature
            eyebrow="Research"
            title="Research that says where it came from."
            body="The write-up on the business, guidance and risks cites filings, results and news, and each report lists the data it could not get rather than papering over it."
            widget={<CitedResearchWidget />}
          />

          <Feature
            flip
            eyebrow="Asia"
            title="Asia is not an afterthought."
            body="Hong Kong, China A-shares, Japan, Korea and Singapore are valued on their own peers, currencies and cost of capital, read from local exchange filings where we have them."
            widget={<MarketsWidget />}
          />

          <Feature
            eyebrow="Alerts"
            title="Told when a filing changes the story."
            body="We watch exchange filings for the companies you follow and judge whether each one is material. When it is, you get a push notification and the report says what its numbers do not reflect yet."
            widget={<FilingAlertWidget />}
          />

          <Feature
            flip
            eyebrow="Mobile first"
            title="Built for your phone."
            body="Install Equitable to your home screen and read reports, check targets and get alerts like a native app. It works just as well on a desktop."
            points={['Add to Home Screen on iPhone and Android', 'Push alerts on material filings']}
            widget={<div className="flex items-center justify-center gap-6"><MobileWidget /><span className="hidden md:flex flex-col gap-3 text-muted-foreground"><Smartphone size={20} /><Globe2 size={20} /></span></div>}
          />

          {sample && (
            <section className="rounded-2xl border border-border bg-card p-6 md:p-8 flex flex-col md:flex-row md:items-center md:justify-between gap-4">
              <div className="flex items-center gap-3">
                <CompanyLogo ticker={sample.ticker} name={sample.name} size={40} />
                <div>
                  <p className="text-[17px] font-semibold">See a real report</p>
                  <p className="text-[14px] text-muted-foreground">{sample.name || displayTicker(sample.ticker)}, read in full, no account needed.</p>
                </div>
              </div>
              <button type="button" onClick={() => navigate(`/report/${encodeURIComponent(sample.run_id!)}`)}
                      className="h-11 min-h-11 px-5 rounded-full bg-foreground text-background text-[14px] font-semibold inline-flex items-center justify-center gap-2">
                Open the report <ArrowRight size={16} />
              </button>
            </section>
          )}

          <PricingSection />
          <FaqSection />

          <section className="text-center">
            <h2 className="text-[26px] md:text-[32px] font-semibold tracking-tight">Pick a stock.</h2>
            <p className="mt-2 text-[15px] text-muted-foreground">Read a covered report now, or create a free account to analyse your own.</p>
            <div className="mt-6 flex justify-center gap-3">
              <button type="button" onClick={() => { window.scrollTo({ top: 0, behavior: 'smooth' }); }}
                      className="h-11 min-h-11 px-5 rounded-full border border-border text-[14px] font-semibold">Search stocks</button>
              <Link to="/login" className="h-11 min-h-11 px-5 rounded-full bg-foreground text-background text-[14px] font-semibold inline-flex items-center">Create a free account</Link>
            </div>
          </section>
        </div>
      </main>

      <footer className="border-t border-border">
        <div className="max-w-5xl mx-auto px-5 py-8 flex flex-col md:flex-row md:items-start md:justify-between gap-4 text-xs text-muted-foreground">
          <div className="max-w-xl leading-relaxed">
            Research and valuations are for information only and are not investment advice or an offer or recommendation
            to buy or sell any security. Models can be wrong; check the working and do your own research.
          </div>
          <div className="flex gap-4 shrink-0">
            <Link to="/pricing" className="hover:text-foreground">Pricing</Link>
            <Link to="/legal/terms" className="hover:text-foreground">Terms</Link>
            <Link to="/legal/privacy" className="hover:text-foreground">Privacy</Link>
            <Link to="/login" className="hover:text-foreground">Sign in</Link>
          </div>
        </div>
      </footer>
    </div>
  );
}

function loadStaticNames(): CoveredName[] {
  return STATIC_COVERED.map(s => ({
    ticker: s.ticker, name: s.name, market: s.market, run_id: null, run_at: null,
    rating: null, target: null, currency: null, status: null, price: null,
  }));
}
