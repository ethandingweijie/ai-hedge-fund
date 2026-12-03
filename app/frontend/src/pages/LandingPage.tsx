/**
 * LandingPage -- the signed-out front door (P0-3, owner 2026-12-03).
 *
 * Deliberately minimal (owner, 2026-12-03): no tagline, no marketing sections, no list. The page is
 *   - Equitable mark + name, the app's existing strapline (the login page's), sign in / get started
 *   - a ticker search with company logos: a covered name (looked up in /analysis/covered, static names on a 404)
 *     opens its report; anything else goes to sign-up (a first analysis is a run, which needs a free account)
 *   - one short pricing row from /billing/plans
 *   - footer: what is free, not investment advice, legal links
 * Signed-in visitors are sent to the app by the route (App.tsx). Free-tier rules: billing.FREE_TIER.
 */
import { useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate } from 'react-router-dom';
import { Search } from 'lucide-react';
import { EquitableMark } from '@/components/brand/EquitableMark';
import { CompanyLogo } from '@/components/CompanyLogo';
import { loadCovered, STATIC_COVERED, tickerKey, type CoveredName } from '@/lib/landingCoverage';
import { fetchPlans, type PlansResponse } from '@/lib/tier';
import { useI18n } from '@/i18n';

const displayTicker = (t: string) => t.replace(/\.HK$/i, '').replace(/^0+(?=\d{4}$)/, '');

/** A covered name opens its report; anything else goes to sign-up for a first analysis. */
function useOpenName() {
  const navigate = useNavigate();
  return (n: { ticker: string; run_id?: string | null }) => {
    if (n.run_id) navigate(`/report/${encodeURIComponent(n.run_id)}`);
    else navigate('/login', { state: { from: '/report', reason: 'run', ticker: n.ticker } });
  };
}

function TickerSearch({ names }: { names: CoveredName[] }) {
  const { t } = useI18n();
  const open = useOpenName();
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
    open({ ticker: typed });
  };
  const showList = focus && q.trim().length > 0;

  return (
    <div className="relative w-full">
      <form onSubmit={e => { e.preventDefault(); submit(); }} role="search">
        <div className="relative">
          <Search width={16} height={16} className="absolute left-3 top-1/2 -translate-y-1/2 text-muted-foreground/70" aria-hidden />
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
            placeholder={t('Ticker or company')}
            aria-label={t('Ticker or company')}
            autoComplete="off"
            className="w-full h-11 pl-9 pr-4 text-[14px] rounded-full bg-card border border-border focus:border-foreground/40 focus:outline-none placeholder:text-muted-foreground/70 text-foreground shadow-sm"
          />
        </div>
      </form>
      {showList && (
        <div className="absolute top-full left-0 right-0 mt-1 rounded-lg border border-border bg-card shadow-lg max-h-80 overflow-y-auto z-20">
          {matches.map((m, i) => (
            <button
              key={m.ticker}
              type="button"
              onMouseDown={e => { e.preventDefault(); open(m); }}
              onMouseEnter={() => setActive(i)}
              className={`w-full text-left px-3 py-2 text-[13px] border-b border-border/60 last:border-b-0 flex items-center gap-3 ${i === active ? 'bg-muted/60' : 'hover:bg-muted/60'}`}
            >
              <CompanyLogo ticker={m.ticker} name={m.name} size={26} />
              <div className="min-w-0 flex-1">
                <div className="font-semibold tabular-nums text-foreground">{displayTicker(m.ticker)}</div>
                <div className="text-xs truncate text-muted-foreground">{m.name || m.market}</div>
              </div>
            </button>
          ))}
          <button
            type="button"
            onMouseDown={e => { e.preventDefault(); open({ ticker: q.trim().toUpperCase() }); }}
            className="w-full px-3 py-2 text-left text-xs text-muted-foreground hover:bg-muted/60"
          >
            <span className="font-semibold text-foreground">{t('Analyse')} {q.trim().toUpperCase()}</span> · {t('free account')}
          </button>
        </div>
      )}
    </div>
  );
}

function PricingRow() {
  const [plans, setPlans] = useState<PlansResponse | null>(null);
  useEffect(() => { fetchPlans().then(setPlans).catch(() => setPlans(null)); }, []);
  if (!plans) return null;
  return (
    <div className="flex flex-wrap items-baseline gap-x-6 gap-y-1 text-[13px]">
      {plans.plans.map(p => (
        <span key={p.id} className="text-muted-foreground">
          <span className="font-semibold text-foreground">{p.name}</span>{' '}
          <span className="tabular-nums text-foreground">${p.price_monthly}</span>
          {p.id === 'free' ? '' : '/mo'} · {p.credits} credits/mo
        </span>
      ))}
      <Link to="/pricing" className="underline underline-offset-2 text-muted-foreground hover:text-foreground">Plans</Link>
    </div>
  );
}

function staticNames(): CoveredName[] {
  return STATIC_COVERED.map(s => ({
    ticker: s.ticker, name: s.name, market: s.market, run_id: null, run_at: null,
    rating: null, target: null, currency: null, status: null, price: null,
  }));
}

export function LandingPage() {
  const { t } = useI18n();
  const [names, setNames] = useState<CoveredName[]>(staticNames);
  useEffect(() => {
    let alive = true;
    loadCovered().then(r => { if (alive) setNames(r.names); });
    return () => { alive = false; };
  }, []);

  return (
    <div className="min-h-screen w-full flex flex-col bg-background text-foreground" style={{ paddingTop: 'env(safe-area-inset-top, 0px)' }}>
      <header className="border-b border-border">
        <div className="max-w-3xl mx-auto px-5 h-14 flex items-center justify-between">
          <span className="flex items-center gap-2.5">
            <EquitableMark size={26} />
            <span className="text-[17px] font-semibold tracking-tight">{t('Equitable')}</span>
          </span>
          <nav className="flex items-center gap-2">
            <Link to="/login" className="px-2 text-[14px] text-muted-foreground hover:text-foreground inline-flex items-center">{t('Sign in')}</Link>
            <Link to="/login" className="h-9 min-h-9 px-4 rounded-full bg-foreground text-background text-[13px] font-semibold inline-flex items-center">{t('Get started')}</Link>
          </nav>
        </div>
      </header>

      <main className="flex-1 max-w-3xl w-full mx-auto px-5 pt-8 pb-12">
        <p className="text-[15px] text-muted-foreground">{t('Investment research, on every market that matters.')}</p>
        <div className="mt-4"><TickerSearch names={names} /></div>
        <div className="mt-8"><PricingRow /></div>
      </main>

      <footer className="border-t border-border">
        <div className="max-w-3xl mx-auto px-5 py-6 space-y-3 text-xs text-muted-foreground leading-relaxed">
          <p>Covered reports are free to read without an account. A free account (no card) adds monthly credits to analyse any listed stock.</p>
          <p>Research and valuations are for information only and are not investment advice or a recommendation to buy or sell any security.</p>
          <div className="flex gap-4">
            <Link to="/legal/terms" className="hover:text-foreground">Terms</Link>
            <Link to="/legal/privacy" className="hover:text-foreground">Privacy</Link>
            <Link to="/pricing" className="hover:text-foreground">Plans</Link>
          </div>
        </div>
      </footer>
    </div>
  );
}
