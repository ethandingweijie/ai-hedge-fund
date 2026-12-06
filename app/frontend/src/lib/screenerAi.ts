/**
 * Describe a screen (P1-7) — filter types, the field catalogue mirror, the API
 * calls and the client-side filter test.
 *
 * FIELD_META mirrors app/backend/services/screener_ai.py FIELDS (labels,
 * units, where the value lives); tests/test_screener_ai.py fails when the
 * two drift. Units: pct = percent numbers (30 = 30%), x = multiple,
 * usd = absolute US dollars, score = 0-100.
 */
import { API_BASE_URL } from '@/config';
import { errorFromResponse } from '@/lib/tier';
import { getStoredToken } from '@/contexts/auth-context';
import type { ScreenerStock } from './reportTypes';

const BASE = API_BASE_URL;

export type FilterOp = 'eq' | 'in' | 'contains' | 'gt' | 'gte' | 'lt' | 'lte' | 'between';
export type FilterValue = number | string | number[] | string[];
export interface ScreenFilter { field: string; op: FilterOp; value: FilterValue }

export type FieldUnit = 'pct' | 'x' | 'usd' | 'score' | 'ratio';
/** control = a native screener control (market / sort); row = on the screener row;
 *  metrics = fetched from POST /screener/metrics. */
export type FieldSource = 'control' | 'row' | 'metrics';
export interface FieldMeta {
  label: string;
  kind: 'enum' | 'text' | 'number';
  source: FieldSource;
  unit?: FieldUnit;
  /** A multiple is only meaningful when positive (a loss-maker has no "P/E under 15"). */
  positiveOnly?: boolean;
}

export const FIELD_META: Record<string, FieldMeta> = {
  market: { label: 'Market', kind: 'enum', source: 'control' },
  sector: { label: 'Sector', kind: 'enum', source: 'row' },
  industry: { label: 'Industry', kind: 'text', source: 'row' },
  theme: { label: 'Theme', kind: 'enum', source: 'row' },
  exchange: { label: 'Exchange', kind: 'enum', source: 'row' },
  sort: { label: 'Sort', kind: 'enum', source: 'control' },
  market_cap_usd: { label: 'Market cap', kind: 'number', source: 'row', unit: 'usd' },
  composite: { label: 'Overall score', kind: 'number', source: 'row', unit: 'score' },
  score_valuation: { label: 'Valuation score', kind: 'number', source: 'row', unit: 'score' },
  score_growth: { label: 'Growth score', kind: 'number', source: 'row', unit: 'score' },
  score_profitability: { label: 'Profitability score', kind: 'number', source: 'row', unit: 'score' },
  score_momentum: { label: 'Momentum score', kind: 'number', source: 'row', unit: 'score' },
  beta: { label: 'Beta', kind: 'number', source: 'row', unit: 'ratio' },
  change_pct: { label: 'Day change', kind: 'number', source: 'row', unit: 'pct' },
  pe: { label: 'P/E', kind: 'number', source: 'metrics', unit: 'x', positiveOnly: true },
  fwd_pe: { label: 'Forward P/E', kind: 'number', source: 'metrics', unit: 'x', positiveOnly: true },
  pb: { label: 'P/B', kind: 'number', source: 'metrics', unit: 'x', positiveOnly: true },
  ev_ebitda: { label: 'EV/EBITDA', kind: 'number', source: 'metrics', unit: 'x', positiveOnly: true },
  ev_sales: { label: 'EV/Sales', kind: 'number', source: 'metrics', unit: 'x', positiveOnly: true },
  peg: { label: 'PEG', kind: 'number', source: 'metrics', unit: 'x', positiveOnly: true },
  div_yield: { label: 'Dividend yield', kind: 'number', source: 'metrics', unit: 'pct' },
  fcf_yield: { label: 'FCF yield', kind: 'number', source: 'metrics', unit: 'pct' },
  rev_growth: { label: 'Revenue growth', kind: 'number', source: 'metrics', unit: 'pct' },
  rev_cagr_3y: { label: 'Revenue CAGR (3y)', kind: 'number', source: 'metrics', unit: 'pct' },
  eps_growth: { label: 'EPS growth', kind: 'number', source: 'metrics', unit: 'pct' },
  fwd_rev_growth: { label: 'Forward revenue growth', kind: 'number', source: 'metrics', unit: 'pct' },
  fwd_eps_growth: { label: 'Forward EPS growth', kind: 'number', source: 'metrics', unit: 'pct' },
  net_margin: { label: 'Net margin', kind: 'number', source: 'metrics', unit: 'pct' },
  gross_margin: { label: 'Gross margin', kind: 'number', source: 'metrics', unit: 'pct' },
  roe: { label: 'ROE', kind: 'number', source: 'metrics', unit: 'pct' },
  roic: { label: 'ROIC', kind: 'number', source: 'metrics', unit: 'pct' },
  net_cash_pct_mcap: { label: 'Net cash / market cap', kind: 'number', source: 'metrics', unit: 'pct' },
  price_1y: { label: '1-year return', kind: 'number', source: 'metrics', unit: 'pct' },
  price_6m: { label: '6-month return', kind: 'number', source: 'metrics', unit: 'pct' },
  price_3m: { label: '3-month return', kind: 'number', source: 'metrics', unit: 'pct' },
  hq_score: { label: '100-question score', kind: 'number', source: 'metrics', unit: 'pct' },
  hq_quant: { label: '100-question quantitative', kind: 'number', source: 'metrics', unit: 'pct' },
  hq_qual: { label: '100-question qualitative', kind: 'number', source: 'metrics', unit: 'pct' },
};

/** Equitable's own examples, one per market the screener holds (China via its
 *  Hong Kong listings) plus the 100-question checklist. Each one parses on the
 *  deterministic path, so clicking an example never costs a model call. */
export const EXAMPLE_PROMPTS = [
  'Chinese internet names with net cash and P/E below 20',
  'Singapore REITs yielding over 6%',
  'US software with revenue growth above 25% and positive margins',
  'Hong Kong banks under 1x book',
  'Japanese banks under 1x book',
  'Korean chip stocks with P/E under 15',
  'US names scoring over 70% on the 100-question checklist',
];

// ── API ────────────────────────────────────────────────────────────────────

function authHeaders(): Record<string, string> {
  const token = getStoredToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

async function call<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) throw await errorFromResponse(res);
  return res.json() as Promise<T>;
}

export interface ParseResult {
  filters: ScreenFilter[];
  unparsed: string[];
  explanation: string;
  notes: string[];
  source: 'rules' | 'ai' | 'rules_partial';
  cached: boolean;
}

export function parseScreen(query: string, signal?: AbortSignal): Promise<ParseResult> {
  return call<ParseResult>(`${BASE}/screener/parse`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ query }),
    signal,
  });
}

export type MetricMap = Record<string, Record<string, number>>;

export function getScreenerMetrics(symbols: string[], signal?: AbortSignal):
    Promise<{ metrics: MetricMap; missing: string[] }> {
  return call(`${BASE}/screener/metrics`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify({ symbols }),
    signal,
  });
}

export interface SavedScreen {
  id: string;
  name: string;
  query: string;
  filters: ScreenFilter[];
  created_at: string;
  updated_at: string;
}

export function listSavedScreens(): Promise<{ items: SavedScreen[] }> {
  return call(`${BASE}/screener/saved`, { headers: authHeaders() });
}

export function createSavedScreen(body: { name: string; query: string; filters: ScreenFilter[] }): Promise<SavedScreen> {
  return call(`${BASE}/screener/saved`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...authHeaders() },
    body: JSON.stringify(body),
  });
}

export function deleteSavedScreen(id: string): Promise<{ deleted: boolean }> {
  return call(`${BASE}/screener/saved/${encodeURIComponent(id)}`, { method: 'DELETE', headers: authHeaders() });
}

// ── formatting ─────────────────────────────────────────────────────────────

function fmtOne(unit: FieldUnit | undefined, v: number): string {
  const n = (x: number) => (Math.round(x * 100) / 100).toString();
  if (unit === 'pct') return `${n(v)}%`;
  if (unit === 'x') return `${n(v)}x`;
  if (unit === 'usd') {
    if (Math.abs(v) >= 1e12) return `$${n(v / 1e12)}T`;
    if (Math.abs(v) >= 1e9) return `$${n(v / 1e9)}B`;
    if (Math.abs(v) >= 1e6) return `$${n(v / 1e6)}M`;
    return `$${n(v)}`;
  }
  return n(v);
}

const OP_SYMBOL: Record<FilterOp, string> = {
  eq: '', in: 'in', contains: '~', gt: '>', gte: '≥', lt: '<', lte: '≤', between: '',
};

/** Theme ids -> labels (screener_ai.THEMES; rows carry the ids in `themes`). */
export const THEME_LABELS: Record<string, string> = {
  china_tech: 'China tech incl. internet platforms',
  ecommerce: 'E-commerce platforms',
};

export function describeFilter(f: ScreenFilter): string {
  const meta = FIELD_META[f.field];
  const label = meta?.label ?? f.field;
  if (f.field === 'theme') return THEME_LABELS[String(f.value)] ?? String(f.value);
  if (f.field === 'market' && Array.isArray(f.value)) return `Markets: ${(f.value as string[]).join(', ')}`;
  if (f.field === 'industry' && Array.isArray(f.value)) return `${label}: ${(f.value as string[]).join(' or ')}`;
  if (Array.isArray(f.value)) {
    if (meta?.kind === 'number' && f.value.length === 2) {
      const [lo, hi] = f.value as number[];
      return `${label} ${fmtOne(meta.unit, lo)} – ${fmtOne(meta.unit, hi)}`;
    }
    return `${label} ${OP_SYMBOL[f.op]} ${(f.value as string[]).join(', ')}`.replace(/\s+/g, ' ');
  }
  if (typeof f.value === 'number') return `${label} ${OP_SYMBOL[f.op]} ${fmtOne(meta?.unit, f.value)}`;
  return `${label} ${OP_SYMBOL[f.op]} ${f.value}`.replace(/\s+/g, ' ');
}

/** The input box edits a value in a friendlier scale: market cap in $ billions. */
export function toEditScale(field: string, v: number): number {
  return FIELD_META[field]?.unit === 'usd' ? v / 1e9 : v;
}
export function fromEditScale(field: string, v: number): number {
  return FIELD_META[field]?.unit === 'usd' ? v * 1e9 : v;
}
export function editSuffix(field: string): string {
  const u = FIELD_META[field]?.unit;
  return u === 'usd' ? '$B' : u === 'pct' ? '%' : u === 'x' ? 'x' : '';
}

// ── client-side test ───────────────────────────────────────────────────────

const VGPM_DIM: Record<string, 'valuation' | 'growth' | 'profitability' | 'momentum'> = {
  score_valuation: 'valuation', score_growth: 'growth',
  score_profitability: 'profitability', score_momentum: 'momentum',
};

/** USD market cap of a row (HK/SG rows carry marketCapUsd); null when unknown. */
export function rowCapUsd(r: ScreenerStock): number | null {
  if (r.marketCapUsd !== undefined) return r.marketCapUsd ?? null;
  return (!r.currency || r.currency === 'USD') ? r.marketCap : null;
}

function numericValue(field: string, r: ScreenerStock, metrics: MetricMap): number | null {
  if (field === 'market_cap_usd') return rowCapUsd(r);
  if (field === 'composite') return r.composite_score ?? null;
  if (field === 'beta') return r.beta ?? null;
  if (field === 'change_pct') return r.change_pct ?? null;
  const dim = VGPM_DIM[field];
  if (dim) return r.vgpm?.[dim]?.score ?? null;
  const v = metrics[r.symbol]?.[field];
  return typeof v === 'number' && Number.isFinite(v) ? v : null;
}

/** True when the row passes; a row with no value for the field fails (cannot verify -> exclude). */
/** The market a row is listed in, from its symbol (the merged "All markets" view mixes them). */
export function rowMarket(r: ScreenerStock): 'US' | 'HK' | 'SG' | 'JP' | 'KR' {
  const s = (r.symbol || '').toUpperCase();
  if (s.endsWith('.HK')) return 'HK';
  if (s.endsWith('.SI')) return 'SG';
  if (s.endsWith('.T')) return 'JP';
  if (s.endsWith('.KS') || s.endsWith('.KQ')) return 'KR';
  return 'US';
}

export function rowPasses(f: ScreenFilter, r: ScreenerStock, metrics: MetricMap): boolean {
  const meta = FIELD_META[f.field];
  // A list of markets narrows the merged view; a single market is the control (the page switches to it).
  if (f.field === 'market' && f.op === 'in' && Array.isArray(f.value)) return (f.value as string[]).includes(rowMarket(r));
  if (!meta || meta.source === 'control') return true;
  if (f.field === 'sector') {
    const s = (r.sector || '').trim();
    const sec = (!s || s === 'Unknown') ? 'Other' : s;
    const want = Array.isArray(f.value) ? (f.value as string[]) : [String(f.value)];
    return want.includes(sec);
  }
  if (f.field === 'industry') {
    const ind = (r.industry || '').toLowerCase();
    const want = Array.isArray(f.value) ? (f.value as string[]) : [String(f.value)];
    return want.some(w => ind.includes(String(w).toLowerCase()));
  }
  if (f.field === 'theme') return (r.themes || []).includes(String(f.value));
  if (f.field === 'exchange') {
    const want = Array.isArray(f.value) ? (f.value as string[]) : [String(f.value)];
    return want.includes((r.exchange || '').toUpperCase());
  }
  const v = numericValue(f.field, r, metrics);
  if (v == null) return false;
  if (meta.positiveOnly && v <= 0) return false;
  switch (f.op) {
    case 'gt': return v > (f.value as number);
    case 'gte': return v >= (f.value as number);
    case 'lt': return v < (f.value as number);
    case 'lte': return v <= (f.value as number);
    case 'between': {
      const [lo, hi] = f.value as number[];
      return v >= lo && v <= hi;
    }
    default: return true;
  }
}

/** Has the row got a value to test for this filter? (for the "no data" count) */
export function rowHasData(f: ScreenFilter, r: ScreenerStock, metrics: MetricMap): boolean {
  const meta = FIELD_META[f.field];
  if (!meta || meta.kind !== 'number') return true;
  return numericValue(f.field, r, metrics) != null;
}

export function needsMetrics(filters: ScreenFilter[]): boolean {
  return filters.some(f => FIELD_META[f.field]?.source === 'metrics');
}
