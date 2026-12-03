/**
 * The covered universe as the landing page reads it (P0-3, owner 2026-12-03).
 *
 * GET /analysis/covered (public) lists the pre-run names: {ticker, name, market, run_id, run_at, rating, target,
 * currency, status}. The endpoint is built in parallel; until it is deployed (404), or when it fails, the landing
 * falls back to the static list below -- tickers and names only, no run, so a chip leads to sign-up / a new run
 * instead of a report. Read every field defensively: nothing here may break the landing.
 */
import { API_BASE_URL } from '@/config';
import { primeLogos } from '@/lib/logos';

export interface CoveredName {
  ticker: string;
  name: string;
  market: string;              // US | HK | ...
  run_id: string | null;       // null = no ready report: the chip starts the sign-up / run flow
  run_at: string | null;
  rating: string | null;
  target: number | null;
  currency: string | null;
  status: string | null;
  price: number | null;        // only when the endpoint carries one; upside is shown only then
}

/** The 35 pre-run names (owner, 2026-12-03). Names left blank where the listing is not certain: the endpoint names them. */
export const STATIC_COVERED: { ticker: string; name: string; market: string }[] = [
  { ticker: 'NVDA', name: 'NVIDIA', market: 'US' },
  { ticker: 'MSFT', name: 'Microsoft', market: 'US' },
  { ticker: 'AAPL', name: 'Apple', market: 'US' },
  { ticker: 'AMZN', name: 'Amazon', market: 'US' },
  { ticker: 'GOOGL', name: 'Alphabet', market: 'US' },
  { ticker: 'META', name: 'Meta Platforms', market: 'US' },
  { ticker: 'TSLA', name: 'Tesla', market: 'US' },
  { ticker: 'AVGO', name: 'Broadcom', market: 'US' },
  { ticker: 'AMD', name: 'Advanced Micro Devices', market: 'US' },
  { ticker: 'MU', name: 'Micron Technology', market: 'US' },
  { ticker: 'MRVL', name: 'Marvell Technology', market: 'US' },
  { ticker: 'INTC', name: 'Intel', market: 'US' },
  { ticker: 'SNDK', name: 'Sandisk', market: 'US' },
  { ticker: 'LLY', name: 'Eli Lilly', market: 'US' },
  { ticker: 'ANT', name: '', market: 'US' },
  { ticker: 'SPCX', name: '', market: 'US' },
  { ticker: '09988.HK', name: 'Alibaba Group', market: 'HK' },
  { ticker: '00700.HK', name: 'Tencent', market: 'HK' },
  { ticker: '01211.HK', name: 'BYD', market: 'HK' },
  { ticker: '01810.HK', name: 'Xiaomi', market: 'HK' },
  { ticker: '09618.HK', name: 'JD.com', market: 'HK' },
  { ticker: '09866.HK', name: 'NIO', market: 'HK' },
  { ticker: '03690.HK', name: 'Meituan', market: 'HK' },
  { ticker: '09888.HK', name: 'Baidu', market: 'HK' },
  { ticker: '09868.HK', name: 'XPeng', market: 'HK' },
  { ticker: '02015.HK', name: 'Li Auto', market: 'HK' },
  { ticker: '09999.HK', name: 'NetEase', market: 'HK' },
  { ticker: '02318.HK', name: 'Ping An Insurance', market: 'HK' },
  { ticker: '01698.HK', name: 'Tencent Music', market: 'HK' },
  { ticker: '09626.HK', name: 'Bilibili', market: 'HK' },
  { ticker: '02026.HK', name: '', market: 'HK' },
  { ticker: 'PDD', name: 'PDD Holdings', market: 'US' },
  { ticker: 'FUTU', name: 'Futu Holdings', market: 'US' },
  { ticker: 'JKS', name: 'JinkoSolar', market: 'US' },
  { ticker: 'LKNCY', name: 'Luckin Coffee', market: 'US' },
];

/** Popular chips under the landing search, in this order (all covered). */
export const POPULAR_CHIPS = ['NVDA', 'AAPL', 'MSFT', 'TSLA', '00700.HK', '09988.HK', '01810.HK', 'PDD', 'META', '03690.HK'];

const str = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v.trim() : null);
const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

function fromStatic(): CoveredName[] {
  return STATIC_COVERED.map(s => ({
    ticker: s.ticker, name: s.name, market: s.market, run_id: null, run_at: null,
    rating: null, target: null, currency: null, status: null, price: null,
  }));
}

/** HK codes are typed as "700", "0700", "00700" or "00700.HK"; compare on one form. */
export function tickerKey(t: string): string {
  const u = t.trim().toUpperCase();
  const hk = /^0*(\d{1,5})(\.HK)?$/.exec(u);
  return hk ? `${hk[1].padStart(5, '0')}.HK` : u;
}

/** The covered list: the endpoint's rows, else the static fallback. `live` says which one it is. Never throws. */
export async function loadCovered(): Promise<{ names: CoveredName[]; live: boolean }> {
  try {
    const res = await fetch(`${API_BASE_URL}/analysis/covered`);
    if (!res.ok) return { names: fromStatic(), live: false };
    const body = await res.json() as unknown;
    const rows = Array.isArray(body) ? body
      : Array.isArray((body as { names?: unknown })?.names) ? (body as { names: unknown[] }).names
      : Array.isArray((body as { covered?: unknown })?.covered) ? (body as { covered: unknown[] }).covered
      : Array.isArray((body as { items?: unknown })?.items) ? (body as { items: unknown[] }).items
      : null;
    if (!rows || rows.length === 0) return { names: fromStatic(), live: false };
    const staticByKey = new Map(STATIC_COVERED.map(s => [tickerKey(s.ticker), s]));
    const logos: Record<string, string | null> = {};
    const names = rows.flatMap((r): CoveredName[] => {
      const o = (r ?? {}) as Record<string, unknown>;
      const ticker = str(o.ticker);
      if (!ticker) return [];
      const fallback = staticByKey.get(tickerKey(ticker));
      if ('logo_url' in o) logos[ticker] = str(o.logo_url);
      return [{
        ticker,
        name: str(o.name) ?? fallback?.name ?? '',
        market: str(o.market) ?? fallback?.market ?? '',
        run_id: str(o.run_id),
        run_at: str(o.run_at),
        rating: str(o.rating),
        target: num(o.target),
        currency: str(o.currency),
        status: str(o.status),
        price: num(o.price) ?? num(o.current_price),
      }];
    });
    primeLogos(logos);
    return names.length ? { names, live: true } : { names: fromStatic(), live: false };
  } catch {
    return { names: fromStatic(), live: false };
  }
}
