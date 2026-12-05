/**
 * Compare stored reports (landing search, 2026-12-04).
 * Backend: app/backend/routes/compare.py (GET /reports/compare, GET /reports/compare/universe,
 * POST /reports/compare/narrative). Read-only over finished reports the user can already open: it never starts an
 * analysis and never spends a credit.
 */
import { API_BASE_URL } from '@/config';
import { errorFromResponse } from '@/lib/tier';
import { getStoredToken } from '@/contexts/auth-context';

export interface CompareScenario { target_12m: number | null; intrinsic_value: number | null; probability: number | null }
export interface CompareLeg { method: string; weight: number; value: number | null }
export interface CompareHistoryItem {
  run_id: string; run_at: string; rating: string | null; rating_code: string | null; rating_plain: string | null;
  target_12m: number | null; price: number | null;
}
export type FreshnessBand = 'fresh' | 'aging' | 'stale' | 'unknown';

export interface CompareRow {
  ticker: string;
  name: string;
  market: string | null;
  covered: boolean;
  own_report: boolean;
  run_id: string;
  run_at: string;
  freshness: { age_days: number | null; band: FreshnessBand };
  currency: string;                // listing currency of every money field on the row
  fx_to_usd: number | null;        // null = no rate, so no USD figure (never 1.0)
  fx_fallback: boolean;
  usd: { price: number | null; target_12m: number | null; intrinsic_value: number | null; consensus_target: number | null };
  target_vs_consensus_pct: number | null;
  sector: string | null;
  profile: string | null;
  industry: string | null;
  headline: string | null;
  rating: string | null;
  rating_code: string | null;
  rating_plain: string | null;     // Buy / Hold / Sell / Under review / Unrated (the page vocabulary)
  action: string | null;
  under_review: boolean;
  material_unreflected: boolean;
  price: number | null;
  price_as_of: string | null;
  target_12m: number | null;
  intrinsic_value: number | null;
  upside_to_target_pct: number | null;
  upside_to_iv_pct: number | null;
  tsr_12m_pct: number | null;
  excess_return_bps: number | null;
  benchmark: string | null;
  benchmark_return_pct: number | null;
  scenarios: { bear: CompareScenario; base: CompareScenario; bull: CompareScenario };
  consensus_target: number | null;
  consensus_currency: string | null;
  consensus_low: number | null;
  consensus_high: number | null;
  analyst_count: number | null;
  cost_of_capital_pct: number | null;
  growth_base_pct: number | null;
  fcf_margin_pct: number | null;
  terminal_growth_pct: number | null;
  terminal_value_share_pct: number | null;
  model_cagr10_pct: number | null;
  implied_cagr10_pct: number | null;
  legs: CompareLeg[];
  multiples: {
    pe: number | null; ev_ebitda: number | null; ev_revenue: number | null; pb: number | null;
    fcf_yield_pct: number | null; net_margin_pct: number | null; market_cap_usd: number | null;
  };
  risks: string[];
  change: { rating_change: string | null; prior_rating: string | null; prior_target: number | null; prior_date: string | null };
  hold_reason: string | null;
  history: CompareHistoryItem[];
}

export interface CompareInsight {
  kind: string;
  tickers: string[];
  values: Record<string, unknown>;
}

export interface CompareResult {
  query: {
    text: string | null;
    kind: 'tickers' | 'peers' | 'peers_of' | 'none';
    tickers: string[];
    unresolved: string[];
    peer: { markets: string[]; sectors: string[]; of: string | null; profile: string | null } | null;
    truncated: number;
    peer_total: number | null;
  };
  rows: CompareRow[];
  missing: { ticker: string; reason: string }[];
  insights: CompareInsight[];
  generated_at: string;
  limits: { max_tickers: number; fresh_days: number; stale_days: number };
  /** COMPARE_NARRATIVE on the server (default off, owner 2026-12-04); the AI summary button shows only when true. */
  narrative_enabled?: boolean;
}

export interface CompareName {
  ticker: string; name: string | null; market: string | null; currency: string | null;
  run_id: string; run_at: string; covered: boolean; sector: string | null; profile: string | null;
}

export interface CompareNarrative {
  narrative: string | null;
  status: 'ok' | 'disabled' | 'too_few' | 'unavailable' | 'withheld' | 'error';
}

function headers(json = false): HeadersInit {
  const token = getStoredToken();
  return { ...(json ? { 'Content-Type': 'application/json' } : {}), ...(token ? { Authorization: `Bearer ${token}` } : {}) };
}

async function getJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) throw await errorFromResponse(res);
  return res.json() as Promise<T>;
}

export function getCompare(q: string): Promise<CompareResult> {
  return getJson(`${API_BASE_URL}/reports/compare?q=${encodeURIComponent(q)}`, { headers: headers() });
}

/** The names the user can compare; fetched once per page load and shared (autocomplete on the landing search). */
let _universe: { at: number; rows: CompareName[] } | null = null;
let _inflight: Promise<CompareName[]> | null = null;
export function getCompareUniverse(): Promise<CompareName[]> {
  if (_universe && Date.now() - _universe.at < 5 * 60 * 1000) return Promise.resolve(_universe.rows);
  if (_inflight) return _inflight;
  _inflight = getJson<CompareName[]>(`${API_BASE_URL}/reports/compare/universe`, { headers: headers() })
    .then((rows) => { _universe = { at: Date.now(), rows }; return rows; })
    .catch(() => _universe?.rows ?? [])
    .finally(() => { _inflight = null; });
  return _inflight;
}

export function postCompareNarrative(tickers: string[]): Promise<CompareNarrative> {
  return getJson(`${API_BASE_URL}/reports/compare/narrative`, {
    method: 'POST', headers: headers(true), body: JSON.stringify({ tickers }),
  });
}
