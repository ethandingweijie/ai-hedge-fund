// ── API client for the analysis service ────────────────────────────────────
import type {
  ArchiveSummary,
  EstimateAskResponse,
  EstimateFigures,
  EstimateOverrides,
  EstimateRecompute,
  HistoryResponse,
  RunResult,
  ScreenerResponse,
  ScreenerStock,
  ScreenerPricesResponse,
  WatchlistItem,
} from './reportTypes';
import { API_BASE_URL } from '@/config';
import { errorFromResponse } from '@/lib/tier';
import { getStoredToken } from '@/contexts/auth-context';

const BASE = API_BASE_URL;

// ── Helper ─────────────────────────────────────────────────────────────────

function _authHeaders(): HeadersInit {
  const token = getStoredToken();
  return token ? { Authorization: `Bearer ${token}` } : {};
}

async function fetchJson<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, init);
  if (!res.ok) {
    // A 402 is a plan limit: surface the server's message, not the raw body.
    throw await errorFromResponse(res);
  }
  return res.json() as Promise<T>;
}

// ── Analysis endpoints ─────────────────────────────────────────────────────

/** Start a pipeline run — returns the raw Response so the caller can stream SSE. */
export function startAnalysisRun(
  ticker: string,
  model = 'qwen3.8-flash',
  askId?: string,   // a verified market-development question to fold into this run (POST /analysis/ask)
): Promise<Response> {
  // M2 Track E: the investor committee is decommissioned — the run body
  // carries ticker + model only. Old servers tolerated the extra key;
  // new servers ignore it, so there is nothing to send.
  return fetch(`${BASE}/analysis/run`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify(askId ? { ticker, model, ask_id: askId } : { ticker, model }),
  });
}

/** Pulse — Gemini-Flash-style instant recall (SSE). Read-only: never starts
 * a pipeline run. Returns the raw Response so the caller can stream beats. */
export function pulseTicker(ticker: string, signal?: AbortSignal): Promise<Response> {
  return fetch(`${BASE}/analysis/pulse?ticker=${encodeURIComponent(ticker)}`, { signal });
}

/** A saved run's export: the report as a PDF, or the valuation model as Excel. */
export type RunExportKind = 'pdf' | 'xlsx';

const _EXPORT_PATH: Record<RunExportKind, string> = { pdf: 'report.pdf', xlsx: 'workbook' };

/**
 * Download a run export. Sends the auth header explicitly: this is a file
 * download, not a JSON call. The server names the file (Content-Disposition).
 */
export async function downloadRunExport(runId: string, kind: RunExportKind, ticker?: string): Promise<void> {
  const qs = ticker ? `?ticker=${encodeURIComponent(ticker)}` : '';
  const res = await fetch(`${BASE}/analysis/runs/${encodeURIComponent(runId)}/${_EXPORT_PATH[kind]}${qs}`, {
    headers: _authHeaders(),
  });
  if (!res.ok) {
    throw await errorFromResponse(res);
  }
  const blob = await res.blob();
  const cd = res.headers.get('Content-Disposition') || '';
  const m = /filename="?([^";]+)"?/i.exec(cd);
  const name = m ? m[1] : `${ticker || 'run'}_${kind === 'pdf' ? 'report.pdf' : 'valuation.xlsx'}`;
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}

/** Fetch the full result for a completed run. */
export function getRunResult(runId: string): Promise<RunResult> {
  return fetchJson<RunResult>(`${BASE}/analysis/runs/${runId}`);
}

// ── Interactive valuation agent (owner, 2026-10-03) ─────────────────────────
// The user edits the estimates the agent built from guidance; the server recomputes
// forecast → DCF leg → blend → targets deterministically, and a saved override is
// applied on read so the page, the PDF and the workbook agree.

/** Recompute with the user's overrides; nothing is saved. */
export function previewEstimateOverride(runId: string, ticker: string, overrides: EstimateOverrides): Promise<EstimateRecompute> {
  return fetchJson(`${BASE}/analysis/runs/${encodeURIComponent(runId)}/estimates/preview`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify({ ticker, overrides }),
  });
}

/** Save the override (one active per run and ticker) and get the run as every surface now reads it. */
export function saveEstimateOverride(runId: string, ticker: string, overrides: EstimateOverrides, note?: string):
  Promise<{ override: { id: string; ticker: string; note: string | null; created_at: string }; result: EstimateRecompute; run: RunResult }> {
  return fetchJson(`${BASE}/analysis/runs/${encodeURIComponent(runId)}/estimates`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify({ ticker, overrides, note: note ?? null }),
  });
}

/** Revert to the agent's estimates. */
export function clearEstimateOverride(runId: string, ticker: string): Promise<{ cleared: number; run: RunResult }> {
  return fetchJson(`${BASE}/analysis/runs/${encodeURIComponent(runId)}/estimates?ticker=${encodeURIComponent(ticker)}`, {
    method: 'DELETE', headers: { ..._authHeaders() },
  });
}

/** Rewrite the PM rationale and headline on the overridden run (one LLM call, on request). */
export function regeneratePmText(runId: string, ticker: string): Promise<{ pm: { rationale: string; headline?: string | null; regenerated_at: string }; run: RunResult }> {
  return fetchJson(`${BASE}/analysis/runs/${encodeURIComponent(runId)}/estimates/regenerate?ticker=${encodeURIComponent(ticker)}`, {
    method: 'POST', headers: { ..._authHeaders() },
  });
}

/** GET /model-accuracy/estimate-overrides: the latest active user estimate override per ticker. */
export interface CarriedEstimateOverride {
  id: string; run_id: string; ticker: string; user_id?: number | null; note?: string | null; created_at: string;
  overrides: EstimateOverrides; fields: string[]; before?: EstimateFigures | null; after?: EstimateFigures | null;
}

/** Model Accuracy: the user estimate overrides the next run of each ticker will carry. */
export function getCarriedEstimateOverrides(): Promise<{ rows: CarriedEstimateOverride[]; carry_enabled: boolean }> {
  return fetchJson(`${BASE}/model-accuracy/estimate-overrides`, { headers: { ..._authHeaders() } });
}

export function revokeCarriedEstimateOverride(ticker: string): Promise<{ ticker: string; revoked: number }> {
  return fetchJson(`${BASE}/model-accuracy/estimate-overrides/${encodeURIComponent(ticker)}/revoke`, { method: 'POST', headers: { ..._authHeaders() } });
}

/** Ask the agent about its estimates; it answers from the run's trace and may propose an override. */
export function askEstimateAgent(runId: string, ticker: string, question: string, history: { role: 'user' | 'agent'; content: string }[]): Promise<EstimateAskResponse> {
  return fetchJson(`${BASE}/analysis/runs/${encodeURIComponent(runId)}/estimates/ask`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify({ ticker, question, history }),
  });
}

/** Permanently delete a run from the archive. */
export function deleteRun(runId: string): Promise<{ deleted: string }> {
  return fetchJson(`${BASE}/analysis/runs/${encodeURIComponent(runId)}`, { method: 'DELETE' });
}

/**
 * Cancel an in-flight run and clear what it leaves behind.
 *
 * Cancel used to be client-only: the browser stopped reading the SSE stream
 * while the server ran on to completion, holding its dedup slot and leaving a
 * partial web_runs row that showed as a run stuck forever. This tells the
 * backend to stop and clean up.
 *
 * Deliberately never rejects: cancelling is a UI affordance and must not leave
 * the user stuck on a progress bar because the cleanup call failed.
 */
export function cancelAnalysisRun(
  ticker: string,
): Promise<{ cancelled: boolean; rows_removed?: number } | null> {
  return fetchJson<{ cancelled: boolean; rows_removed?: number }>(
    `${BASE}/analysis/cancel/${encodeURIComponent(ticker)}`,
    { method: 'POST' },
  ).catch(() => null);
}

/** R3: Assumption Watch payload — the steward's open challenges, variant
 * drivers and source hit-rates for one ticker (Assumption Watch card). */
export interface AssumptionWatchPayload {
  ticker: string;
  enabled: boolean;
  open_challenges?: Array<{
    id: string;
    field_key: string;
    anomaly_type: string;
    evidence: string;
    status: string;
    outcome_note?: string | null;
  }>;
  variant_drivers?: Array<{
    field_key: string;
    source: string;
    house_view?: string;
    street_view?: string;
    gap_pct: number;
  }>;
  track_record?: Record<string, {
    hit_rate: number | null;
    n: number;
    low_track_record: boolean;
  }>;
  watch_text?: string;
}

export function getAssumptionWatch(ticker: string): Promise<AssumptionWatchPayload> {
  return fetchJson(
    `${BASE}/research/ideas/analyst-docs/watch/${encodeURIComponent(ticker)}`,
  );
}

// ── P1 Portfolio — holdings + indicator dashboard ──────────────────────────

export interface HoldingRow {
  id: number;
  ticker: string;
  quantity: number;
  avg_cost: number;
  opened_at: string | null;
  notes: string | null;
  added_at: string | null;
  /** Dashboard-enriched fields (GET /portfolio only).
   *  price / avg_cost / market_value / cost_basis / unrealized_pnl are in the
   *  line's listing `currency` (HKD, SGD, USD…); the *_usd fields are FX'd. */
  currency?: string;
  fx_to_usd?: number;
  price?: number | null;
  market_value?: number | null;
  cost_basis?: number | null;
  unrealized_pnl?: number | null;
  market_value_usd?: number | null;
  cost_basis_usd?: number | null;
  unrealized_pnl_usd?: number | null;
  pnl_pct?: number | null;
  weight_pct?: number | null;
  iv_upside_pct?: number | null;
  signals?: {
    run_at?: string | null;
    decision?: string | null;
    position_size_pct?: number | null;
    price_target?: number | null;
    dcf_base_iv?: number | null;
    iv_bear?: number;
    iv_base?: number;
    iv_bull?: number;
    wacc?: number | null;
    anchor_method?: string | null;
    profile?: string | null;
    sector?: string | null;
    expected_value?: number | null;
    price_target_12m?: number | null;
    assumption_divergence?: string[];
    vgpm_composite?: number | null;
  } | null;
}

export interface PortfolioDashboard {
  holdings: HoldingRow[];
  /** Totals and weights are in base_currency (USD). */
  summary: {
    base_currency?: string;
    currencies?: string[];
    total_market_value: number | null;
    total_cost_basis: number | null;
    total_unrealized_pnl: number | null;
    total_pnl_pct: number | null;
    position_count: number;
    top_weight_pct: number | null;
  };
  sector_exposure: Record<string, number>;
  prices_at: string;
}

export function getPortfolioDashboard(): Promise<PortfolioDashboard> {
  return fetchJson(`${BASE}/portfolio`, { headers: { ..._authHeaders() } });
}

// ── Model Accuracy (admin) ─────────────────────────────────────────────────

export interface CalibrationFold {
  cutoff: string; test_end: string; train: number; test: number;
  live_miss_pct: number | null; cand_miss_pct: number | null; improved: boolean;
}

export interface CalibrationCard {
  id: string;
  kind: 'calibration';
  /** Self-learning layer: iv (weights + market multiplier), pt (capture + probability shrink), est (guidance / archetype growth adjustments, gate reviews). */
  family?: 'iv' | 'pt' | 'est';
  title: string;
  changes: string[];
  status: string;
  stage: string;
  horizon: string;
  label: string;
  created_at: string;
  promoted_at: string | null;
  backtest: { passed: boolean; reasons: string[]; folds: CalibrationFold[] };
  shadow: {
    days_in_shadow: number;
    eligible_for_promotion: boolean;
    reasons: string[];
    horizons: Record<string, { n_touched: number; live_miss_pct: number | null; cand_miss_pct: number | null }>;
  } | null;
  actions: { promote: boolean; rollback: boolean; dismiss: boolean };
}

export interface DiagnosticCard {
  id: string;
  kind: 'diagnostic';
  category: 'bias' | 'method' | 'shared_bias' | 'routing';
  severity: number;
  title: string;
  detail: string;
  group: string;
  horizon: string;
  /** 'calibration' only when a proposal in shadow or live moves this group. */
  action: 'code_change' | 'calibration' | 'no_proposal';
  /** True below the 180-day verdict horizons: an early read, not a verdict. */
  early_read?: boolean;
  n?: number | null;
}

export interface ModelAccuracyOverview {
  generated_at: string;
  labels: Record<string, number>;
  active: CalibrationCard | null;
  /** One live version per calibration family (iv / pt / est). */
  actives?: Record<string, CalibrationCard>;
  proposals: CalibrationCard[];
  history: CalibrationCard[];
  diagnostics: DiagnosticCard[];
  diagnostics_horizon: string | null;
  /** The diagnostics horizon is shorter than 180 days. */
  diagnostics_early_read?: boolean;
  versions_total?: number;
  eligible_count: number;
}

export interface CalibrationDetail {
  card: CalibrationCard;
  cohort: {
    version_id: string; n_frozen: number;
    horizons: Record<string, { n: number; live_miss_pct: number | null; cand_miss_pct: number | null }>;
  } | null;
  events: Array<{ action: string; actor: string | null; reason: string | null; at: string }>;
}

export function getModelAccuracyOverview(): Promise<ModelAccuracyOverview> {
  return fetchJson(`${BASE}/model-accuracy/overview`, { headers: { ..._authHeaders() } });
}

export function getModelAccuracyBadge(): Promise<{ eligible: number }> {
  return fetchJson(`${BASE}/model-accuracy/badge`, { headers: { ..._authHeaders() } });
}

// ── Self-learning layer (2026-10-04): what every loop has learned ───────────

export interface LearningCell {
  n: number; bias: number | null; mae: number | null; status: 'ok' | 'insufficient'; need?: number;
  beat_consensus_share: number | null; in_band_share: number | null;
}
export interface LearningScorecard {
  group_by: string; period_kind: string; n_rows: number;
  groups: Record<string, Record<string, LearningCell>>;
}
export interface LearningCredibilityCell { n: number; beat_rate?: number; hit_rate?: number; status: string }
export interface LearningBlock { status?: string; error?: string }
export interface LearningOverview {
  generated_at: string;
  ledger: LearningBlock & { rows?: number; override_carried?: number; unrated?: number; cache_copy?: number; last_recorded_at?: string | null; enabled?: boolean };
  estimates: LearningBlock & { fy?: Record<string, LearningScorecard>; q_track?: Record<string, LearningScorecard>; counts?: Record<string, number>; min_n?: number };
  guidance: LearningBlock & { n?: number; tickers?: Record<string, LearningCredibilityCell>; markets?: Record<string, LearningCredibilityCell>; best?: string[]; worst?: string[] };
  scenarios: LearningBlock & Record<string, LearningBlock & { n?: number; need?: number; mean_predicted?: Record<string, number>; realised_share?: Record<string, number> }>;
  gates: LearningBlock & { gates?: Record<string, { HELPED: number; FALSE_ALARM: number; NEUTRAL: number; UNSCORABLE: number; n_judged: number; false_alarm_share: number | null; helped_share: number | null; status: string }>; min_n?: number };
  overrides: LearningBlock & {
    n_overrides?: number; n_scored_rows?: number;
    horizons?: Record<string, { n: number; agent_median_miss_pct: number | null; user_median_miss_pct: number | null; user_closer_share: number | null; status: string }>;
    fields_changed?: Record<string, number>;
    estimate_fields?: { n: number; user_closer: number; user_closer_share: number | null };
  };
  prior_misses: LearningBlock & { cells?: number; gaps?: Array<{ market: string; profile: string; n: number; median_miss_pct: number; reason: string }>; profile_lessons_active?: number; enabled?: boolean; prior_misses_enabled?: boolean };
  families: LearningBlock & Record<string, { version_id: string } | null>;
  kill_switches: Record<string, { what: string; state: 'on' | 'off'; value: string | null }>;
}

export function getLearningOverview(): Promise<LearningOverview> {
  return fetchJson(`${BASE}/model-accuracy/learning/overview`, { headers: { ..._authHeaders() } });
}

/** GET /model-accuracy/learning/maturity: agent-only ledger runs per run date (read-only counts). */
export interface LearningMaturity {
  ledger_runs: number;
  runs_by_date: Record<string, number>;
  ticker_days_by_date: Record<string, number>;
}

export function getLearningMaturity(): Promise<LearningMaturity> {
  return fetchJson(`${BASE}/model-accuracy/learning/maturity`, { headers: { ..._authHeaders() } });
}

export function getLearningEstimates(groupBy: string, periodKind: 'fy' | 'q_track' = 'fy'): Promise<LearningScorecard> {
  return fetchJson(`${BASE}/model-accuracy/learning/estimates?group_by=${encodeURIComponent(groupBy)}&period_kind=${periodKind}`,
    { headers: { ..._authHeaders() } });
}

export interface SegmentMemoryCell {
  year: string;
  fiscal_year?: string;
  revenue?: number;
  profit?: number | null;
  margin?: number | null;
  profit_measure?: string | null;
  revenue_url?: string;
  revenue_quote?: string;
  profit_url?: string | null;
}

export interface SegmentMemoryTicker {
  ticker: string;
  company: string;
  sotp_basis: string;
  error?: string;
  currency?: string;
  retrieved?: string;
  model?: string;
  citation_coverage?: number;
  profit_coverage?: number;
  years?: string[];
  segments?: { name: string; years: SegmentMemoryCell[] }[];
  reconciliation?: Record<string, {
    segment_sum: number; fmp_revenue: number | null;
    segment_gap: number | null; total_gap: number | null;
  }>;
  resegmentation?: string;
  notes?: string[];
  source?: string;
  listings?: string[];
  review?: SegmentMemoryReview;
  live_effect?: {
    applies: boolean;
    reason?: string;
    method?: string;
    margin_basis?: string;
    mapping?: { memory: string; row: string; share: number; margin_avg3: number | null }[];
    needed?: string[];
    supplied?: string[];
    missing?: string[];
  };
  division_ebitda?: {
    division: string; value: number; currency: string; scale: string; fiscal_year?: string;
    measure?: string; includes_share_of_associates?: boolean; source_url?: string; quote?: string;
  }[];
  division_ebitda_missing?: string[];
  history_error?: string;
}

export interface SegmentMemoryReview {
  /** 'omitted': an industry input the owner ruled out (the figure was not the input it claimed to be). */
  status: 'pending' | 'accepted' | 'revoked' | 'changed_since_acceptance' | 'omitted' | 'unknown';
  reviewer?: string | null;
  reviewed_at?: string | null;
  stale?: boolean;
  memory_key?: string;
}

export function reviewSegmentMemory(ticker: string, action: 'accept' | 'revoke'): Promise<SegmentMemoryReview> {
  return fetchJson(`${BASE}/model-accuracy/segment-memory/${encodeURIComponent(ticker)}/${action}`, {
    method: 'POST', headers: { ..._authHeaders() },
  });
}

export interface SegmentMemory {
  status: string;
  updated: string | null;
  model: string | null;
  tickers: SegmentMemoryTicker[];
}

/** An industry input FMP does not carry (PV-10, backlog, maintenance capex),
 *  cited as the filing prints it and checked against FMP; review-gated. */
export interface CitedFigure {
  value?: number | null;
  currency?: string | null;
  scale?: string | null;
  period_label?: string | null;
  source_url?: string | null;
  quote?: string | null;
}

export interface SotpInputSegment {
  name: string;
  revenue: CitedFigure;
  margin?: { value?: number | null; period_label?: string | null } | null;
  multiple: { metric: 'pe' | 'ev_rev'; low: number; high: number };
  ev_sales_fallback?: { low: number; high: number } | null;
}

export interface IndustryInputRow {
  ticker: string;
  company?: string | null;
  kind: 'pv10' | 'backlog' | 'maintenance_capex' | 'rate_base' | 'fcf_guidance' | 'sotp' | 'pipeline' | 'embedded_value' | 'alt_manager' | 'nav' | 'ppa';
  value?: number | null;
  currency?: string | null;
  scale?: string | null;
  period?: string | null;
  source_url?: string | null;
  quote?: string | null;
  detail?: Record<string, unknown> & {
    /** kind === 'sotp': every figure with its period label (owner, 2026-09-24). */
    fiscal_year?: string | null;
    segments?: SotpInputSegment[];
    net_cash?: CitedFigure | null;
    associates?: CitedFigure | null;
    holdco_discount_pct?: number | null;
  };
  checks: { check: string; ok: boolean | null; detail: string }[];
  ok?: boolean | null;
  model?: string | null;
  built_at?: string | null;
  status: SegmentMemoryReview['status'];
  reviewer?: string | null;
  reviewed_at?: string | null;
  stale?: boolean;
  /** 'actual' unless the pre-fill answered with a period that is not the latest reported one. */
  basis?: string;
  /** Where the figure came from: sec_10k / sec_10q / annual_report_verified / null for a pre-fill. */
  source?: string | null;
  /** The owner's audited range for this figure, checked in the row's checks. */
  ground_truth?: { low_usd?: number; high_usd?: number; note?: string } | null;
  omitted_reason?: string | null;
  remark?: string | null;
  /** Management guidance as a delta on the audited baseline; applies only while the
   *  forward overlay is switched on, and only once accepted on its own. */
  overlay?: {
    delta_pct?: number | null;
    guidance_value?: number | null;
    currency?: string | null;
    scale?: string | null;
    period?: string | null;
    source_url?: string | null;
    quote?: string | null;
    note?: string | null;
    status: SegmentMemoryReview['status'];
  } | null;
  overlay_allowed?: boolean;
}

export function getIndustryInputs(): Promise<{ rows: IndustryInputRow[]; kinds: string[] }> {
  return fetchJson(`${BASE}/model-accuracy/industry-inputs`, { headers: { ..._authHeaders() } });
}

export function reviewIndustryInput(ticker: string, kind: string, action: 'accept' | 'revoke',
                                    overlay = false): Promise<SegmentMemoryReview> {
  return fetchJson(
    `${BASE}/model-accuracy/industry-inputs/${encodeURIComponent(ticker)}/${encodeURIComponent(kind)}/${action}`
    + (overlay ? '?overlay=true' : ''),
    { method: 'POST', headers: { ..._authHeaders() } });
}

// ── Dynamic multiples: the quarterly update log (owner, 2026-09-21) ────────
export interface DynamicMultipleRun {
  run_id: string;
  run_at: string;
  trigger: string;
  summary: {
    totals?: Record<string, number>;
    markets?: Record<string, Record<string, number>>;
  };
}

export interface DynamicMultipleRow {
  exchange: string;
  level: string;
  key: string;
  field: string;
  multiple: number;
  baseline?: number | null;
  band_lo?: number | null;
  band_hi?: number | null;
  market_now?: number | null;
  source: string;
  pinned: number | boolean;
  effective_at: string;
}

export interface DynamicMultiplesLog {
  runs: DynamicMultipleRun[];
  coverage: Record<string, { baskets_with_history: number; multiple_slots: number; multiples_live: number }>;
  reached_valuations: {
    baskets_used: number;
    baskets_used_since_last_update: number;
    tickers: number;
    by_basket: { exchange: string; level: string; key: string; field: string; tickers: number; last_used: string }[];
  };
  multiples: DynamicMultipleRow[];
  switches: { auto_update_enabled: boolean; valuations_read_enabled: boolean };
}

export function getDynamicMultiples(): Promise<DynamicMultiplesLog> {
  return fetchJson(`${BASE}/model-accuracy/dynamic-multiples`, { headers: { ..._authHeaders() } });
}

export function pinDynamicMultiple(row: { exchange: string; level: string; key: string; field: string },
                                   value: number): Promise<DynamicMultipleRow> {
  return fetchJson(`${BASE}/model-accuracy/dynamic-multiples/pin`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify({ ...row, value }),
  });
}

export function unpinDynamicMultiple(row: { exchange: string; level: string; key: string; field: string },
): Promise<DynamicMultipleRow> {
  return fetchJson(`${BASE}/model-accuracy/dynamic-multiples/unpin`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify(row),
  });
}

export function getSegmentMemory(): Promise<SegmentMemory> {
  return fetchJson(`${BASE}/model-accuracy/segment-memory`, { headers: { ..._authHeaders() } });
}

export function getCalibrationDetail(id: string): Promise<CalibrationDetail> {
  return fetchJson(`${BASE}/model-accuracy/calibration/${encodeURIComponent(id)}`, {
    headers: { ..._authHeaders() },
  });
}

function _calibrationAction(id: string, action: 'promote' | 'rollback' | 'dismiss', reason = '') {
  const q = reason ? `?reason=${encodeURIComponent(reason)}` : '';
  return fetchJson<Record<string, unknown>>(
    `${BASE}/model-accuracy/calibration/${encodeURIComponent(id)}/${action}${q}`,
    { method: 'POST', headers: { ..._authHeaders() } },
  );
}

export const promoteCalibration = (id: string) => _calibrationAction(id, 'promote');
export const rollbackCalibration = (id: string, reason: string) => _calibrationAction(id, 'rollback', reason);
export const dismissCalibration = (id: string) => _calibrationAction(id, 'dismiss');

export function addHolding(body: {
  ticker: string; quantity: number; avg_cost: number;
  opened_at?: string | null; notes?: string | null;
}): Promise<HoldingRow> {
  return fetchJson(`${BASE}/portfolio/holdings`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify(body),
  });
}

export function updateHolding(id: number, body: {
  quantity?: number; avg_cost?: number;
  opened_at?: string | null; notes?: string | null;
}): Promise<HoldingRow> {
  return fetchJson(`${BASE}/portfolio/holdings/${id}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify(body),
  });
}

export function deleteHolding(id: number): Promise<{ removed: number }> {
  return fetchJson(`${BASE}/portfolio/holdings/${id}`, {
    method: 'DELETE',
    headers: { ..._authHeaders() },
  });
}

// ── P2 Portfolio — crisis replay ───────────────────────────────────────────

export interface ReplayMacroSnapshot {
  risk_appetite: string;
  rate_direction: string;
  dollar_trend: string;
  volatility_regime: string;
  recession_risk: string;
  notes?: string;
}

export interface ReplayBenchStats {
  spy_return_pct: number;
  spy_max_dd_pct: number;
  qqq_return_pct: number;
  qqq_max_dd_pct: number;
}

/** One GICS sector's window return during an event (via its SPDR ETF).
 * Sorted best→worst by the library. Sector ETFs that didn't exist yet
 * (XLRE pre-2015, XLC pre-2018) are honestly absent, never zero-filled. */
export interface ReplaySectorPerf {
  sector: string;
  symbol: string;
  return_pct: number;
}

/** Full GICS sector ETF universe — used to name which sectors were not
 * yet listed during an event (absent from sector_performance). */
export const ALL_SECTOR_ETFS: { sector: string; symbol: string }[] = [
  { sector: 'Technology', symbol: 'XLK' },
  { sector: 'Financials', symbol: 'XLF' },
  { sector: 'Energy', symbol: 'XLE' },
  { sector: 'Health Care', symbol: 'XLV' },
  { sector: 'Consumer Discretionary', symbol: 'XLY' },
  { sector: 'Consumer Staples', symbol: 'XLP' },
  { sector: 'Industrials', symbol: 'XLI' },
  { sector: 'Materials', symbol: 'XLB' },
  { sector: 'Utilities', symbol: 'XLU' },
  { sector: 'Real Estate', symbol: 'XLRE' },
  { sector: 'Communication Services', symbol: 'XLC' },
];

/** Event library metadata (GET /portfolio/replay/events). */
export interface ReplayEventMeta {
  key: string;
  name: string;
  window: { start: string; end: string };
  benchmarks: ReplayBenchStats;
  macro: ReplayMacroSnapshot;
  tags: string[];
  sector_performance: ReplaySectorPerf[];
}

export interface ReplayHoldingImpact {
  ticker: string;
  covered: boolean;
  window_return_pct: number | null;
  max_dd_pct: number | null;
  beta: number | null;
}

/** One event inside a completed replay result. */
export interface ReplayEventResult {
  key: string;
  name: string;
  window: { start: string; end: string };
  macro: ReplayMacroSnapshot;
  tags: string[];
  sector_performance: ReplaySectorPerf[];
  benchmarks: {
    curated: ReplayBenchStats;
    live: ReplayBenchStats;
    cross_check: 'ok' | 'divergent';
    divergent_keys: string[];
  };
  holdings: ReplayHoldingImpact[];
  portfolio: {
    window_return_pct: number | null;
    max_dd_pct: number | null;
    covered_weight_pct: number | null;
  };
  excluded: string[];
  regime_similarity: {
    matches: number;
    of: number;
    matched_dims: string[];
    today: Record<string, string | null>;
    then: ReplayMacroSnapshot;
  };
}

export interface ReplayResult {
  event_count: number;
  /** Sorted most-similar-regime first by the engine. */
  events: ReplayEventResult[];
  holdings_snapshot: {
    tickers: string[];
    position_count: number;
    snapshot_hash: string;
    weight_basis: string;
  };
}

/** POST /portfolio/replay response: cached result, or a job to poll. */
export interface ReplayStartResponse {
  cached: boolean;
  running?: boolean;    // true when deduped onto an in-flight job
  job_id?: string;
  snapshot_hash?: string;
  result?: ReplayResult; // present when cached: true
}

export interface ReplayJobStatus {
  job_id: string;
  kind: string;
  ticker: string | null;
  status: 'pending' | 'running' | 'completed' | 'failed';
  started_at: string;
  finished_at: string | null;
  progress_msg: string | null;
  result: { snapshot_hash: string; result: ReplayResult } | null;
  error: string | null;
}

/** The curated event library. The route itself is unauthenticated, but
 * prod runs a global auth gate (AUTH_ENFORCED) that rejects anonymous
 * requests — so attach the token like every other call. */
export function getReplayEvents(): Promise<{ events: ReplayEventMeta[] }> {
  return fetchJson(`${BASE}/portfolio/replay/events`, {
    headers: { ..._authHeaders() },
  });
}

/** Start (or dedupe/serve cached) a replay of the current holdings. */
export function startPortfolioReplay(): Promise<ReplayStartResponse> {
  return fetchJson(`${BASE}/portfolio/replay`, {
    method: 'POST',
    headers: { ..._authHeaders() },
  });
}

/** One-shot status of a replay job (scoped to the requesting user). */
export function getPortfolioReplayJob(jobId: string): Promise<ReplayJobStatus> {
  return fetchJson(`${BASE}/portfolio/replay/jobs/${encodeURIComponent(jobId)}`, {
    headers: { ..._authHeaders() },
  });
}

/**
 * Poll a replay job to a terminal state. Mirrors pollComplacencyJob
 * semantics (transient network errors retried, job failures propagated).
 * Replays are far shorter than research jobs — typical wall is seconds
 * (cached prices) to a few minutes cold — hence the tighter defaults.
 */
export async function pollPortfolioReplayJob(
  jobId: string,
  opts: {
    pollIntervalMs?: number;
    timeoutMs?: number;
    maxFailures?: number;
    onProgress?: (status: ReplayJobStatus) => void;
  } = {},
): Promise<ReplayJobStatus> {
  const pollIntervalMs = opts.pollIntervalMs ?? 4000;
  const timeoutMs = opts.timeoutMs ?? 10 * 60 * 1000;
  const maxFailures = opts.maxFailures ?? 6;
  const start = Date.now();
  let consecutiveFailures = 0;

  while (true) {
    if (Date.now() - start > timeoutMs) {
      throw new Error(`Replay job ${jobId} timed out after ${Math.round(timeoutMs / 1000)}s of polling`);
    }
    let status: ReplayJobStatus;
    try {
      status = await getPortfolioReplayJob(jobId);
      consecutiveFailures = 0;
    } catch (e) {
      consecutiveFailures += 1;
      if (consecutiveFailures > maxFailures) {
        throw new Error(
          `Replay job ${jobId} polling failed ${consecutiveFailures} times in a row — giving up. Last error: ${(e as Error).message}`,
        );
      }
      await new Promise((r) => setTimeout(r, pollIntervalMs));
      continue;
    }
    opts.onProgress?.(status);
    if (status.status === 'completed') return status;
    if (status.status === 'failed') {
      throw new Error(status.error || `Replay job ${jobId} failed (no error message)`);
    }
    await new Promise((r) => setTimeout(r, pollIntervalMs));
  }
}

// ── P5 Portfolio — what-if crisis simulator ────────────────────────────────

export interface WhatIfMeta {
  categories: string[];
  reference_events: {
    key: string; name: string;
    window: { start: string; end: string };
    spy_return_pct: number; qqq_return_pct: number;
  }[];
  /** Known short/inverse products: confirmed / assumed / unknown. */
  product_map: {
    ticker: string;
    name?: string;
    underlying?: string;
    leverage?: number;
    confidence: 'confirmed' | 'assumed' | 'unknown';
  }[];
}

export interface WhatIfSectorImpact {
  sector: string;
  symbol: string | null;
  est_return_pct: number;
  rationale: string;
}

export interface WhatIfAssumption {
  metric: string;
  watch_for: string;
  timing: string;
  /** P6 (SCENARIO_VERSION ≥ 6): the GICS sector this assumption governs. */
  linked_sector?: string | null;
  /** P6: pp shift applied to that sector's scenario return if it holds true. */
  if_true_shift_pp?: number | null;
}

export interface WhatIfRecommendation {
  action: 'SHORT' | 'BUY' | 'GOLD' | 'CASH' | 'HOLD' | string;
  instrument: string;
  rationale: string;
  confidence: number;
}

/** One holding's deterministic skeleton estimate (computed BEFORE the LLM;
 * product rows carry the closed-form leverage/time-decay figures). */
export interface WhatIfHoldingSkeleton {
  ticker: string;
  kind: 'equity' | 'product' | 'unknown_product';
  sector: string | null;
  gics: string | null;
  est_impact_pct: number | null;
  anchor_pct: number | null;
  weight_basis: number;
  no_decay_return_pct?: number | null;
  decay_drag_pp?: number | null;
  vol_pct?: number | null;
  vol_source?: string | null;
  horizon_days?: number | null;
  product?: {
    name?: string;
    underlying?: string;
    leverage?: number;
    confidence?: 'confirmed' | 'assumed' | 'notes' | string;
    hint?: string;
  };
}

export interface WhatIfResult {
  category: string;
  concerns: string;
  horizon_days: number;
  reference_event: ReplayEventMeta | null;
  search: {
    recommended: boolean;
    reasons: string[];
    used: boolean;
    unavailable: boolean;
  };
  skeleton: {
    holdings: WhatIfHoldingSkeleton[];
    portfolio_est_impact_pct: number | null;
    covered_weight_pct: number | null;
  };
  llm: {
    scenario_summary: string;
    sector_impacts: WhatIfSectorImpact[];
    assumptions_to_watch: WhatIfAssumption[];
    most_affected_sectors: string[];
    hedged_sectors: string[];
    holding_impacts: { ticker: string; est_impact_pct: number; rationale: string }[];
    recommendations: WhatIfRecommendation[];
    search_evidence_used: boolean;
  } | null;
  warnings: string[];
  model: { name: string; cost_usd_est: number };
}

export interface WhatIfStartResponse {
  cached: boolean;
  running?: boolean;
  job_id?: string;
  scenario_hash?: string;
  result?: WhatIfResult; // present when cached: true
}

export interface WhatIfJobStatus {
  job_id: string;
  kind: string;
  ticker: string | null;
  status: 'pending' | 'running' | 'completed' | 'failed';
  started_at: string;
  finished_at: string | null;
  progress_msg: string | null;
  result: {
    scenario_hash: string;
    result: WhatIfResult;
    /** P6: set when the run was published to the joint scenario memory. */
    library_scenario_id?: string;
    /** P6 (assumption-check jobs): the check row. */
    verdict?: string;
    method?: string;
    evidence?: string;
    source?: string;
    user_name?: string;
    checked_at?: string;
  } | null;
  error: string | null;
}

export interface WhatIfRequest {
  category: string;
  concerns: string;
  reference_key?: string | null;
  search_override?: 'auto' | 'always' | 'never';
  horizon_days?: number;
  /** P6: publish the completed scenario to the shared library (default on). */
  share?: boolean;
  /** P6: forked-from library scenario id ("build on this"). */
  parent_id?: string | null;
}

// ── P6 — joint scenario memory + assumption tracking ────────────────────────

export interface WhatIfLibraryEntry {
  scenario_id: string;
  category: string;
  concerns_excerpt: string;
  reference_key: string | null;
  horizon_days: number | null;
  created_by_name: string | null;
  created_at: string;
  parent_id: string | null;
  build_count: number;
  notes_count: number;
  author_portfolio_est_pct: number | null;
  summary_excerpt: string;
  assumption_status_tally: Record<string, number>;
}

export interface WhatIfAssumptionCheck {
  check_id: string;
  user_name: string | null;
  checked_at: string;
  method: 'deep_research' | 'market_data' | string;
  verdict: string;
  evidence: string;
  source: string;
}

export interface WhatIfLibraryAssumption {
  assumption_id: string;
  idx: number;
  metric: string;
  watch_for: string;
  timing: string;
  linked_sector: string | null;
  if_true_shift_pp: number | null;
  /** Deterministic sensitivity on the AUTHOR's portfolio (v6+ rows only). */
  author_delta: {
    linked_gics: string | null;
    shift_pp: number;
    base_portfolio_est_pct: number | null;
    adjusted_portfolio_est_pct: number | null;
    delta_pp: number;
    affected_tickers: string[];
  } | null;
  status: 'open' | 'confirmed' | 'disconfirmed' | 'inconclusive' | string;
  updated_at: string;
  latest_check: WhatIfAssumptionCheck | null;
  checks_count: number;
}

export interface WhatIfNote {
  note_id: string;
  user_id: number | null;
  user_name: string | null;
  note: string;
  created_at: string;
}

export interface WhatIfScenarioDetail {
  scenario_id: string;
  category: string;
  concerns: string;
  reference_key: string | null;
  horizon_days: number | null;
  created_by: number | null;
  created_by_name: string | null;
  created_at: string;
  build_count: number;
  parent: {
    scenario_id: string;
    category: string;
    created_at: string;
    created_by_name: string | null;
  } | null;
  children_count: number;
  result: WhatIfResult;
  assumptions: WhatIfLibraryAssumption[];
  notes: WhatIfNote[];
}

export interface WhatIfCompareResult {
  scenario_id: string;
  horizon_days: number;
  skeleton: {
    holdings: WhatIfHoldingSkeleton[];
    portfolio_est_impact_pct: number | null;
    covered_weight_pct: number | null;
  };
  assumption_sensitivities: {
    assumption_id: string;
    metric: string;
    linked_sector: string | null;
    if_true_shift_pp: number | null;
    linked_gics: string | null;
    shift_pp: number;
    base_portfolio_est_pct: number | null;
    adjusted_portfolio_est_pct: number | null;
    delta_pp: number;
    affected_tickers: string[];
  }[];
  computed_at: string;
}

export function getWhatIfLibrary(limit = 50): Promise<WhatIfLibraryEntry[]> {
  return fetchJson(`${BASE}/portfolio/what-if/library?limit=${limit}`, {
    headers: { ..._authHeaders() },
  });
}

export function getWhatIfScenario(scenarioId: string): Promise<WhatIfScenarioDetail> {
  return fetchJson(`${BASE}/portfolio/what-if/library/${encodeURIComponent(scenarioId)}`, {
    headers: { ..._authHeaders() },
  });
}

export function addWhatIfNote(scenarioId: string, text: string): Promise<WhatIfNote> {
  return fetchJson(`${BASE}/portfolio/what-if/library/${encodeURIComponent(scenarioId)}/notes`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify({ text }),
  });
}

/** Deterministic viewer-portfolio skeleton under a shared scenario — no LLM. */
export function compareWhatIfToHoldings(scenarioId: string): Promise<WhatIfCompareResult> {
  return fetchJson(`${BASE}/portfolio/what-if/library/${encodeURIComponent(scenarioId)}/compare`, {
    method: 'POST',
    headers: { ..._authHeaders() },
  });
}

export function startAssumptionCheck(
  assumptionId: string,
  method: 'deep_research' | 'market_data',
): Promise<{ running: boolean; deduped: boolean; job_id: string }> {
  return fetchJson(
    `${BASE}/portfolio/what-if/assumptions/${encodeURIComponent(assumptionId)}/check`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json', ..._authHeaders() },
      body: JSON.stringify({ method }),
    },
  );
}

export function getWhatIfMeta(): Promise<WhatIfMeta> {
  return fetchJson(`${BASE}/portfolio/what-if/meta`, {
    headers: { ..._authHeaders() },
  });
}

export function startWhatIf(body: WhatIfRequest): Promise<WhatIfStartResponse> {
  return fetchJson(`${BASE}/portfolio/what-if`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify(body),
  });
}

export function getWhatIfJob(jobId: string): Promise<WhatIfJobStatus> {
  return fetchJson(`${BASE}/portfolio/what-if/jobs/${encodeURIComponent(jobId)}`, {
    headers: { ..._authHeaders() },
  });
}

/** Poll a what-if job to a terminal state (same semantics as the replay
 * poller; the single DeepSeek call makes typical wall 10-60 s). */
export async function pollWhatIfJob(
  jobId: string,
  opts: {
    pollIntervalMs?: number;
    timeoutMs?: number;
    maxFailures?: number;
    onProgress?: (status: WhatIfJobStatus) => void;
  } = {},
): Promise<WhatIfJobStatus> {
  const pollIntervalMs = opts.pollIntervalMs ?? 4000;
  const timeoutMs = opts.timeoutMs ?? 10 * 60 * 1000;
  const maxFailures = opts.maxFailures ?? 6;
  const start = Date.now();
  let consecutiveFailures = 0;

  while (true) {
    if (Date.now() - start > timeoutMs) {
      throw new Error(`What-if job ${jobId} timed out after ${Math.round(timeoutMs / 1000)}s of polling`);
    }
    let status: WhatIfJobStatus;
    try {
      status = await getWhatIfJob(jobId);
      consecutiveFailures = 0;
    } catch (e) {
      consecutiveFailures += 1;
      if (consecutiveFailures > maxFailures) {
        throw new Error(
          `What-if job ${jobId} polling failed ${consecutiveFailures} times in a row — giving up. Last error: ${(e as Error).message}`,
        );
      }
      await new Promise((r) => setTimeout(r, pollIntervalMs));
      continue;
    }
    opts.onProgress?.(status);
    if (status.status === 'completed') return status;
    if (status.status === 'failed') {
      throw new Error(status.error || `What-if job ${jobId} failed (no error message)`);
    }
    await new Promise((r) => setTimeout(r, pollIntervalMs));
  }
}

/** Fetch paginated history with optional filters. */
export function getHistory(params: {
  ticker?: string;
  sector?: string;
  regime?: string;
  action?: string;
  date_from?: string;
  date_to?: string;
  page?: number;
  page_size?: number;
}): Promise<HistoryResponse> {
  const qs = new URLSearchParams();
  if (params.ticker) qs.set('ticker', params.ticker);
  if (params.sector) qs.set('sector', params.sector);
  if (params.regime) qs.set('regime', params.regime);
  if (params.action) qs.set('action', params.action);
  if (params.date_from) qs.set('date_from', params.date_from);
  if (params.date_to) qs.set('date_to', params.date_to);
  if (params.page != null) qs.set('page', String(params.page));
  if (params.page_size != null) qs.set('page_size', String(params.page_size));
  return fetchJson<HistoryResponse>(`${BASE}/analysis/runs?${qs}`, { headers: _authHeaders() });
}

/** Fetch archive summary (counts by sector and action). */
export function getArchiveSummary(): Promise<ArchiveSummary> {
  return fetchJson<ArchiveSummary>(`${BASE}/analysis/summary`);
}

export interface CompanySearchResult {
  ticker:   string;
  name:     string;
  exchange: string;
  type:     string;
}

/** Search companies by name or ticker (FMP + yfinance fallback). */
export function searchCompanies(q: string, limit = 8): Promise<CompanySearchResult[]> {
  return fetchJson(`${BASE}/analysis/search?q=${encodeURIComponent(q)}&limit=${limit}`);
}

// ── Covered universe (owner, 2026-12-03, P0-1) ──────────────────────────────
// Names the system keeps a finished report on. Public: readable before sign-in.
export interface CoveredName {
  ticker:       string;
  name:         string;
  market:       string;            // 'US' | 'HK' | 'US-China' | 'CN' | 'JP'
  currency:     string;            // listing currency of target / spot
  run_id:       string | null;
  run_at:       string | null;     // naive server timestamp (parseBackendIso)
  rating:       string | null;     // 'Overweight' | 'Neutral' | 'Underweight' | 'Under review'
  rating_code:  string | null;
  target:       number | null;
  spot:         number | null;     // price the report was run against
  iv?:          number | null;     // base intrinsic value (listing currency); null when no valuation is published
  upside_pct:   number | null;
  under_review: boolean;
  status:       'ready' | 'queued' | 'missing';
  refreshing:   boolean;
}
export function getCoverage(): Promise<CoveredName[]> {
  return fetchJson(`${BASE}/analysis/covered`);
}

// ── Public methodology changelog + corrections log (owner, 2026-12-16) ─────────────────────────────────────
export interface ChangelogEntry {
  id: string;
  date: string;
  kind: 'method' | 'correction';
  markets?: string[];
  title: string;
  summary: string;
  effect?: string;
  fix?: string;
  commit?: string;
}
export function getChangelog(): Promise<{ entries: ChangelogEntry[] }> {
  return fetchJson(`${BASE}/analysis/changelog`);
}

// ── ETF look-through (owner, 2026-12-09) ────────────────────────────────────
// GET /etf/list is public (the landing search tags these "ETF"); GET /etf/{ticker} is signed in and spends 1 credit
// only when the page publishes a look-through value (once per fund per window_hours).
export interface EtfListEntry {
  ticker:   string;
  name:     string;
  listing:  string;                // 'US' | 'HK' | 'CN' | 'SG' | 'KR' | 'JP'
  kind:     string;                // broad | sector | country | bond | commodity | leveraged | inverse
  scope:    'in' | 'out';
  holdings: 'fmp' | 'unavailable';
}
export interface EtfList { funds: EtfListEntry[]; credits: number; window_hours: number; coverage_threshold: number }

export interface EtfHoldingRow {
  ticker:        string;
  name:          string | null;
  market:        string | null;
  weight:        number;           // fraction of the fund (as reported)
  norm_weight:   number;           // fraction of the holdings list the look-through normalises over
  basis:         'valued' | 'no_report' | 'no_value' | 'under_review' | 'no_ratio';
  ratio:         number | null;    // IV / price; 1.0 at market; null when no value is published
  contribution:  number | null;    // norm_weight * (ratio - 1): this row's part of the headline
  report_ticker: string | null;
  run_id:        string | null;
  run_at:        string | null;
  rating:        string | null;
  rating_code:   string | null;
  under_review:  boolean;
  iv:            number | null;
  price:         number | null;
  currency:      string | null;
  // Valued through the same company's report on another listing (GOOG via GOOGL, BABA via 09988.HK): the report used,
  // report-listing shares per holding share and the FX applied to BOTH its IV and spot (the ratio is the report's).
  // reason 'no_fx_display': no rate, figures shown in the report's currency.
  via:           { kind: 'share_class' | 'dual_listing'; report_ticker: string | null; shares: number | null;
                   fx?: number | null; fx_pair?: string | null; fx_source?: string | null;
                   reason?: string | null } | null;
}
export interface EtfLookThrough {
  rows:               EtfHoldingRow[];
  other:              { count: number; weight: number; norm_weight: number; valued_count: number; contribution: number | null } | null;
  covered_weight:     number;
  coverage_threshold: number;
  gross_upside:       number | null;
  fee:                number | null;
  upside:             number | null;
  publishable:        boolean;
  reason:             string | null;
  holdings_count:     number;
}
export interface EtfSignal {
  verdict?: string | null; direction?: string | null; composite?: number | null; justification?: string | null;
  as_of?: string | null; created_at?: string | null; label?: string | null;
  region?: string | null; etf?: string | null; primary?: boolean; source?: string;
}
export interface EtfPage {
  ticker:          string;
  name:            string;
  issuer:          string | null;
  asset_class:     string | null;
  expense_ratio:   number | null;  // fraction a year
  aum:             number | null;
  aum_currency:    string | null;
  price:           number | null;
  holdings_count:  number;
  top_holdings:    { ticker: string; name: string | null; weight: number; market: string | null }[];
  sector_weights:  { sector: string; weight: number }[];
  country_weights: { country: string; weight: number }[];
  market_weights:  Record<string, number>;
  fetched_at:      string | null;
  /** Holdings borrowed from a sibling fund on the same index (owner, 2026-12-10). */
  holdings_source?: { ticker?: string; index: string; name?: string | null; provider?: string | null;
                     as_of?: string | null } | null;
  scope:           { in_scope: boolean; code: string; kind: string | null; sentence: string | null; listed: boolean; reason: string | null };
  coverage_threshold: number;
  look_through:    EtfLookThrough | null;
  headline:        string | null;
  signals:         { fundflow: EtfSignal | null; momentum: EtfSignal | null };
  billing:         { charged: boolean; credits: number; reason: string; window_hours: number };
}

export function getEtfList(): Promise<EtfList> {
  return fetchJson(`${BASE}/etf/list`);
}

export function getEtfPage(ticker: string): Promise<EtfPage> {
  return fetchJson(`${BASE}/etf/${encodeURIComponent(ticker)}`, { headers: _authHeaders() });
}

// ── Market questions (owner, 2026-11-28) ─────────────────────────────────────
export interface AskTicker {
  ticker:     string;
  name:       string;
  why:        string;
  run_type:   'covered' | 'new' | 'premium';
  credits:    number;
  unit?:      'run' | 'credit';   // Free is metered in runs (owner, 2026-12-04)
  can_update: boolean;
  latest:     { run_id: string; run_at: string; final_action?: string | null; price_target?: number | null; own?: boolean } | null;
}
export interface AskResult {
  ask_id:       string;
  question:     string;
  answer:       string;
  development:  { headline: string; date: string; summary: string } | null;
  verified:     boolean;
  verification: string;
  sources:      { title: string; url: string; date: string; fact: string }[];
  tickers:      AskTicker[];
}

/** Answer a question about a recent market development (one web search; free, capped per day). */
export async function askMarket(question: string, ticker?: string, signal?: AbortSignal): Promise<AskResult> {
  const res = await fetch(`${BASE}/analysis/ask`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify(ticker ? { question, ticker } : { question }),
    signal,
  });
  if (!res.ok) throw await errorFromResponse(res);
  return res.json();
}

/** PDPA self-service deletion (owner, 2026-11-28): erases the signed-in user's personal data. */
export async function deleteAccount(): Promise<void> {
  const res = await fetch(`${BASE}/auth/me`, { method: 'DELETE', headers: { ..._authHeaders() } });
  if (!res.ok) throw await errorFromResponse(res);
}

/** Resolve a ticker symbol to its company profile (name, sector, industry). */
export function getCompanyName(ticker: string): Promise<{ ticker: string; name: string; sector?: string | null; industry?: string | null }> {
  return fetchJson(`${BASE}/analysis/company/${encodeURIComponent(ticker.toUpperCase())}`);
}

/** Batch-resolve company names for multiple tickers in a single request. */
export function getCompanyNames(tickers: string[]): Promise<Record<string, { name: string; sector?: string | null; industry?: string | null }>> {
  if (!tickers.length) return Promise.resolve({});
  return fetchJson(`${BASE}/analysis/companies?tickers=${encodeURIComponent(tickers.join(','))}`);
}

export interface PopularTicker {
  ticker:     string;
  price:      number | null;
  change:     number | null;
  change_pct: number | null;
}

/** Return the most-searched tickers with their day-over-day price change. */
export function getPopularTickers(limit = 15): Promise<PopularTicker[]> {
  return fetchJson(`${BASE}/analysis/popular-tickers?limit=${limit}`);
}

// ── Intelligence types ──────────────────────────────────────────────────────

export interface IntelligenceData {
  ticker: string;
  insider_activity:  Record<string, unknown>;
  analyst_revisions: Record<string, unknown>;
  news_sentiment:    Record<string, unknown>;
  earnings_quality:  Record<string, unknown>;
  short_interest:    Record<string, unknown>;
}

/** Fetch all 5 intelligence signals live from FMP + yfinance. */
export function getIntelligence(ticker: string): Promise<IntelligenceData> {
  return fetchJson(
    `${BASE}/analysis/intelligence/${encodeURIComponent(ticker.toUpperCase())}`,
  );
}

// ── News types ──────────────────────────────────────────────────────────────

export interface NewsArticle {
  id?: string;
  title: string;
  text: string;
  url: string;
  publishedDate: string;
  site: string;
  image: string;
  symbol: string;
  /** Provenance, not quality: 'regulatory' is the company or exchange
   *  speaking, 'authoritative' a recognised wire, 'aggregator' everything
   *  else. It RANKS and labels; it never decides what is shown, because an
   *  unrecognised Chinese or Singaporean publisher is the only coverage
   *  those tickers have. */
  tier?: 'regulatory' | 'authoritative' | 'aggregator';
}

export interface NewsFeed {
  tickers: string[];
  /** Tickers that had to be fetched on this request rather than served warm. */
  cold: string[];
  articles: NewsArticle[];
}

/** Latest news for one ticker, served from the backend store. */
export function getCompanyNews(
  ticker: string,
  limit = 10,
): Promise<{ ticker: string; articles: NewsArticle[]; no_coverage?: boolean }> {
  return fetchJson(
    `${BASE}/analysis/news/${encodeURIComponent(ticker.toUpperCase())}?limit=${limit}`,
  );
}

/** Merged news across everything on the watchlist — what the user monitors. */
export function getNewsFeed(limit = 40): Promise<NewsFeed> {
  return fetchJson(`${BASE}/analysis/news/feed?limit=${limit}`);
}

// ── News terminal + earnings calendar (owner, 2026-12-06) ──────────────────

/** 'ticker' = one company (the report's News tab), with `ticker`. */
export type TerminalScope = 'mine' | 'holdings' | 'watchlist' | 'covered' | 'ticker';

export interface TerminalReportLink {
  run_id: string | null;
  name?: string | null;
  rating?: string | null;
  target?: number | null;
  currency?: string | null;
}

export interface TerminalStory {
  id: string;
  kind: 'news' | 'filing';
  ticker: string;
  headline: string;
  url?: string | null;
  first_at: string;
  last_at: string;
  item_count: number;
  reputable_count: number;
  reputable_outlets: string[];
  triggers: string[];
  sources: { title?: string | null; url?: string | null; site?: string | null; published_at?: string | null }[];
  judged: boolean;
  material: boolean;
  severity?: string | null;
  direction?: string | null;
  drivers: string[];
  why?: string | null;
  importance: number;
  importance_basis: string;
  form_label?: string;
  category?: string | null;
  report?: TerminalReportLink;
}

export interface TerminalFeed {
  scope: TerminalScope;
  tickers: string[];
  hours: number;
  total: number;
  shown: number;
  stories: TerminalStory[];
  as_of: string;
}

export function getNewsTerminal(params: {
  scope?: TerminalScope; minImportance?: number; sort?: 'latest' | 'top'; hours?: number; ticker?: string;
  limit?: number;
}): Promise<TerminalFeed> {
  const q = new URLSearchParams();
  if (params.scope) q.set('scope', params.scope);
  if (params.ticker) q.set('ticker', params.ticker);
  if (params.limit) q.set('limit', String(params.limit));
  if (params.minImportance) q.set('min_importance', String(params.minImportance));
  if (params.sort) q.set('sort', params.sort);
  if (params.hours) q.set('hours', String(params.hours));
  return fetchJson(`${BASE}/analysis/news/terminal?${q.toString()}`);
}

export interface EarningsRow {
  ticker: string;
  name?: string | null;
  status: 'scheduled' | 'awaiting' | 'results_filed' | 'reported' | 'no_data';
  next: { date: string; days: number; eps_estimate: number | null; revenue_estimate: number | null } | null;
  last: {
    date: string;
    eps_actual: number | null; eps_estimate: number | null; eps_surprise_pct: number | null;
    revenue_actual: number | null; revenue_estimate: number | null; revenue_surprise_pct: number | null;
    revenue_basis_mismatch: boolean;
  } | null;
  results_filing: { filed_at: string; title?: string | null; url?: string | null; source?: string } | null;
  report?: TerminalReportLink;
}

export interface EarningsCalendar {
  scope: TerminalScope;
  tickers: string[];
  days: number;
  recent: EarningsRow[];
  upcoming: EarningsRow[];
  later: EarningsRow[];
  source: string;
  as_of: string;
}

export function getEarningsCalendar(scope?: TerminalScope, days = 60, ticker?: string): Promise<EarningsCalendar> {
  const q = new URLSearchParams({ days: String(days) });
  if (scope) q.set('scope', scope);
  if (ticker) q.set('ticker', ticker);
  return fetchJson(`${BASE}/analysis/earnings-calendar?${q.toString()}`);
}

// ── Financials types ────────────────────────────────────────────────────────

export interface FinancialsItem {
  date: string;
  period_label: string;
  revenue: number | null;
  net_income: number | null;
  operating_income: number | null;
}

export interface FinancialsResponse {
  ticker: string;
  period_type: string;
  /** Reporting currency of the figures (CNY for Tencent, USD for HSBC); absent on older backends. */
  currency?: string | null;
  items: FinancialsItem[];
}

/** Fetch income-statement time-series from FMP via the backend proxy. */
export function getFinancials(
  ticker: string,
  period: 'annual' | 'quarter' = 'annual',
): Promise<FinancialsResponse> {
  return fetchJson(
    `${BASE}/analysis/financials/${encodeURIComponent(ticker.toUpperCase())}?period=${period}`,
  );
}

// ── Screener ────────────────────────────────────────────────────────────────

/** One page of the US screener (FMP universe merged with internal VGPM
 *  grades). Filters, sort and paging apply server-side to the whole
 *  universe; `total` / `has_more` describe it. */
export function getScreenerStocks(params: {
  sector?: string;
  exchange?: string;
  country?: string;
  marketCapMin?: number;
  marketCapMax?: number;
  limit?: number;
  offset?: number;
  sort?: 'score' | 'marketCap' | 'price' | 'change' | 'symbol';
  order?: 'asc' | 'desc';
  refresh?: boolean;
  /** false skips the server's live-quote overlay (default true). */
  live?: boolean;
} = {}, signal?: AbortSignal): Promise<ScreenerResponse> {
  const q = new URLSearchParams();
  if (params.sector)                  q.set('sector', params.sector);
  if (params.exchange)                q.set('exchange', params.exchange);
  if (params.country)                 q.set('country', params.country);
  if (params.marketCapMin != null)    q.set('marketCapMin', String(params.marketCapMin));
  if (params.marketCapMax != null)    q.set('marketCapMax', String(params.marketCapMax));
  if (params.limit != null)           q.set('limit', String(params.limit));
  if (params.offset != null)          q.set('offset', String(params.offset));
  if (params.sort)                    q.set('sort', params.sort);
  if (params.order)                   q.set('order', params.order);
  if (params.refresh)                 q.set('refresh', 'true');
  if (params.live === false)          q.set('live', 'false');
  return fetchJson<ScreenerResponse>(`${BASE}/screener/stocks?${q}`, { signal });
}

/** Direct FMP profile lookup for a single ticker — fallback when not in screener batch. */
export function lookupScreenerTicker(symbol: string): Promise<ScreenerStock> {
  return fetchJson<ScreenerStock>(`${BASE}/screener/lookup?symbol=${encodeURIComponent(symbol.toUpperCase())}`);
}

/** HKEX universe with VGPM scores (peer-relative within HK). Rows carry
 *  currency + marketCapUsd. */
export function getHkScreenerStocks(refresh = false, signal?: AbortSignal): Promise<ScreenerResponse> {
  return fetchJson<ScreenerResponse>(`${BASE}/screener/hk-stocks${refresh ? '?refresh=true' : ''}`, { signal });
}

export function getSgScreenerStocks(refresh = false, signal?: AbortSignal): Promise<ScreenerResponse> {
  return fetchJson<ScreenerResponse>(`${BASE}/screener/sg-stocks${refresh ? '?refresh=true' : ''}`, { signal });
}

/** Japan (TSE) and Korea (KOSPI + KOSDAQ) screeners, added 2026-12-06; same response shape as HK/SG. */
export function getJpScreenerStocks(refresh = false, signal?: AbortSignal): Promise<ScreenerResponse> {
  return fetchJson<ScreenerResponse>(`${BASE}/screener/jp-stocks${refresh ? '?refresh=true' : ''}`, { signal });
}

export function getKrScreenerStocks(refresh = false, signal?: AbortSignal): Promise<ScreenerResponse> {
  return fetchJson<ScreenerResponse>(`${BASE}/screener/kr-stocks${refresh ? '?refresh=true' : ''}`, { signal });
}

/** Live quotes for up to 200 symbols: {quotes, missing, stale, as_of}.
 *  `stale` symbols' prices are not live (provider failed / delisted). */
export function getScreenerPrices(
  symbols: string[],
  signal?: AbortSignal,
): Promise<ScreenerPricesResponse> {
  return fetchJson<ScreenerPricesResponse>(
    `${BASE}/screener/prices?symbols=${symbols.map(encodeURIComponent).join(',')}`, { signal });
}

// ── Watchlist ────────────────────────────────────────────────────────────────

export function getWatchlist(): Promise<WatchlistItem[]> {
  return fetchJson<WatchlistItem[]>(`${BASE}/watchlist`);
}

export function addToWatchlist(ticker: string): Promise<WatchlistItem> {
  return fetchJson<WatchlistItem>(`${BASE}/watchlist`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ticker }),
  });
}

export function removeFromWatchlist(ticker: string): Promise<{ removed: string }> {
  return fetchJson<{ removed: string }>(`${BASE}/watchlist/${encodeURIComponent(ticker)}`, {
    method: 'DELETE',
  });
}

/** Fetch price history and key financial metrics for a ticker.
 *  Matches app/backend/routes/analysis.py `get_stock_data`'s `metrics` dict. */
export function getStockData(ticker: string, period = '1y'): Promise<{
  ticker: string;
  history: { date: string; close: number }[];
  metrics: {
    market_cap?: number;
    revenue?: number;
    free_cash_flow?: number;
    net_margin?: number;
    pe_ratio?: number;
    price_to_sales?: number;
    revenue_growth?: number;
    ev_to_ebitda?: number;
    return_on_equity?: number;
    return_on_assets?: number;
    return_on_invested_capital?: number;
    free_cash_flow_yield?: number;
    total_cash?: number;
    total_debt?: number;
    net_cash?: number;
    fifty_two_week_high?: number;
    fifty_two_week_low?: number;
    price_to_book?: number;
    eps_ttm?: number;
    dividend_yield?: number;
    day_high?: number;
    day_low?: number;
    prev_close?: number;
    volume?: number;
  };
}> {
  return fetchJson(`${BASE}/analysis/stock/${encodeURIComponent(ticker.toUpperCase())}?period=${period}`);
}

// ── Revenue segmentation (FMP product + geographic) ─────────────────────────

export interface RevenueSegment {
  name: string;
  revenue: number;
  pct: number | null;
  yoy_pct: number | null;
}

export interface RevenueSegmentation {
  ticker: string;
  fiscal_year: number | null;
  period: string | null;
  currency: string | null;
  total_revenue: number | null;
  segments: RevenueSegment[];
}

/** Product-level revenue breakdown for a ticker. FMP-backed; US tickers
 *  get the best coverage. Empty `segments` = company doesn't report. */
export function getRevenueProductSegmentation(ticker: string, period: 'annual' | 'quarter' = 'annual'): Promise<RevenueSegmentation> {
  return fetchJson(`${BASE}/analysis/revenue-segmentation/${encodeURIComponent(ticker.toUpperCase())}?period=${period}`);
}

/** Geographic revenue breakdown for a ticker. Same shape as product
 *  segmentation — segment names are regions instead of product lines. */
export function getRevenueGeoSegmentation(ticker: string, period: 'annual' | 'quarter' = 'annual'): Promise<RevenueSegmentation> {
  return fetchJson(`${BASE}/analysis/revenue-geo-segmentation/${encodeURIComponent(ticker.toUpperCase())}?period=${period}`);
}

/** Owner, 2026-12-03 (P1-6): one fiscal year-end reading of the company's own multiple. */
export interface MultipleHistoryPoint {
  date: string;
  fiscal_year: string | null;
  value: number;
}

/** The company's own multiple over five fiscal year-ends against `current` (the report's own reading). */
export interface MultipleHistory {
  ticker: string;
  field: string;
  label: string;
  n: number;
  current: number | null;
  avg_5y: number | null;
  sd_5y: number | null;
  min: number | null;
  max: number | null;
  z: number | null;
  sentence: string | null;
  series: MultipleHistoryPoint[];
  excluded: { date: string; fiscal_year: string | null; value: number; reason: string }[];
  basis: string;
  current_basis: string;
  as_of: string;
  available: boolean;
}

export function getMultipleHistory(ticker: string, field: string, current: number | null): Promise<MultipleHistory> {
  const q = new URLSearchParams({ field });
  if (current != null && Number.isFinite(current)) q.set('current', String(current));
  return fetchJson(`${BASE}/analysis/multiple-history/${encodeURIComponent(ticker.toUpperCase())}?${q.toString()}`,
    { headers: _authHeaders() });
}

// ── Research Ideas ──────────────────────────────────────────────────────────
//
// Endpoints expose research artifacts that live outside the main pipeline.
// v1 surfaces SW46 — software-46 cohort using the Cassandra Unchained /
// Scion methodology (Tragic Algebra owner earnings, AICT tiering, IV15).

export type AICTTier = 'Fortress' | 'Castle' | 'Chapel' | 'Stone' | 'Wood';
// Published labels since the 2026-12 method; runs persisted earlier carry
// the legacy 'Not-TT' / 'Near-TT' / 'TT*' (normalise with normaliseTATier).
export type TATier   = 'NOT-TT' | 'NEAR-TT' | 'TT' | 'N/A' | 'Not-TT' | 'Near-TT' | 'TT*';

export function normaliseTATier(t: TATier | string | null | undefined): 'NOT-TT' | 'NEAR-TT' | 'TT' | 'N/A' {
  switch (t) {
    case 'NOT-TT': case 'Not-TT': return 'NOT-TT';
    case 'NEAR-TT': case 'Near-TT': return 'NEAR-TT';
    case 'TT': case 'TT*': return 'TT';
    default: return 'N/A';
  }
}

export interface SW46IdeaMeta {
  id: string;
  name: string;
  blurb: string;
  ticker_count: number;
  last_run_at: string | null;
  headline_metric_label?: string;
  // SW46-specific:
  last_pooled_delta_e?: number | null;
  // Complacency-specific:
  last_gate_passers?: number | null;
  // Idea-of-the-Day specific:
  is_ai_generated?: boolean;
  latest_idea_ticker?: string | null;
  latest_idea_id?: string | null;
  latest_idea_hypothesis?: string | null;
  latest_idea_conviction?: number | null;
  // Richer hero-card fields (thematic context)
  latest_idea_mode?: ContrarianIdeaMode | string | null;
  latest_idea_region?: string | null;
  latest_idea_sector?: string | null;
  latest_idea_company?: string | null;
  latest_idea_theme?: string | null;
  latest_idea_catalyst?: string | null;
  latest_idea_vehicle?: string | null;
  // HK50-specific:
  last_avg_growth?: number | null;
  last_avg_dividend?: number | null;
  top5_growth?: Array<{ ticker: string; name: string; score: number | null }>;
  top5_dividend?: Array<{ ticker: string; name: string; score: number | null }>;
  // Momentum-specific (dual-direction long + short):
  as_of?: string | null;
  long_count?: number | null;
  short_count?: number | null;
  is_dual_direction?: boolean;
  top_long_sectors?: MomentumSectorPreview[];
  top_short_sectors?: MomentumSectorPreview[];
  lead_long_tickers?: MomentumTickerPreview[];
  lead_short_tickers?: MomentumTickerPreview[];
  // Fund Flow-specific (geographic rotation). Reuses long_count/short_count
  // for inflow/outflow counts so the shared card chrome needs no special case.
  flow_headline?: string | null;
  flow_regime?: string | null;
  flow_summary_source?: string | null;
  top_inflow_regions?: FundFlowRegionPreview[];
  top_outflow_regions?: FundFlowRegionPreview[];
  // 100-Question screener-specific:
  active_pass_count?: number | null;
  on_deck_count?: number | null;
  cooloff_count?: number | null;
}

export interface FundFlowRegionPreview {
  region: string;
  label: string | null;
  emoji: string | null;
  composite: number | null;
  verdict: string | null;
  rel_flow_z: number | null;
  implied_flow_21d: number | null;
}

export interface MomentumSectorPreview {
  etf: string;
  label: string | null;
  composite: number | null;
  verdict: string | null;
}

export interface MomentumTickerPreview {
  ticker: string;
  name: string | null;
  verdict: string | null;
  composite: number | null;
  sector_aligned: boolean | null;
  sector: string | null;
}

export interface SW46TragicAlgebraYear {
  fiscal_year: number;
  net_income: number | null;
  sbc_expense: number | null;
  cash_tax_withholding: number | null;
  cash_tax_withholding_estimated: boolean;
  buybacks: number | null;
  share_change: number | null;
  avg_share_price: number | null;
  unfunded_comp: number | null;
  genuine_buyback_return: number | null;
  is_net_diluter: boolean | null;
  omega: number | null;
  owner_earnings: number | null;
  delta_e: number | null;
  // 2026-12 issuance basis (absent on legacy runs)
  employee_cash_proceeds?: number | null;
  employee_cash_proceeds_source?: string;
  cash_cost?: number | null;
  issuance_value?: number | null;
  shares_issued_to_employees?: number | null;
  issuance_price?: number | null;
  omega_basis?: 'filed' | 'proxy' | 'none';
  omega_components?: Record<string, number>;
  vest_price_drift?: number | null;
  // 2026-12-05: false = loss year, left out of the pooled ΔE
  in_pool?: boolean;
}

/** Capital-cycle signal (capex / D&A vs own history and sector peers). */
export interface SW50CapitalCycle {
  phase: 'heavy' | 'elevated' | 'normal' | 'harvest' | 'n/a';
  fade: boolean;
  intensity: number | null;
  own_median_intensity: number | null;
  ppe_growth: number | null;
  sector: string | null;
  sector_median_intensity: number | null;
  sector_peers: number;
  cost_of_capital: number | null;
  notes: string[];
}

export type IV15Block = {
  iv15_total: number | null;
  iv15_per_share: number | null;
  iv15_ddm_total: number | null;
  iv15_buffett_total: number | null;
  base_oe: number | null;
  base_oe_source: 'pooled_de_forward' | 'latest' | 'median' | 'forward_ni' | 'forward_margin' | 'none';
  forward_net_income?: number | null;
  retention_used?: number | null;
  retention_source?: string | null;
  other_expense_after_tax?: number;
  na_reason?: string | null;
  capital_cycle_fade?: boolean;
  growth_path?: number[];
  required_return_used: number;
  growth_year1_5: number | null;
  growth_year6_10: number | null;
  growth_year11_15: number | null;
  terminal_multiple_used: number | null;
  shares_outstanding: number | null;
};

export interface SW46TickerResult {
  ticker: string;
  name: string;
  price: number | null;
  market_cap: number | null;
  fwd_revenue_growth: number | null;
  rank: number | null;
  aict: {
    tier: AICTTier;
    published_tier?: string | null;
    differs_from_published?: boolean;
    growth_haircut: number;
    terminal_multiple: number;
    blend_buffett_weight: number;
    ai_ownership?: string | null;
    ai_threat?: string | null;
    rationale?: string | null;
    rule_check?: string | null;
    read_confidence?: string | null;
    rule_note?: string | null;
  };
  tragic_algebra: {
    years: SW46TragicAlgebraYear[];
    pooled_delta_e: number | null;
    window_years?: number;
    loss_years_excluded?: number;
    avg_owner_earnings: number | null;
    latest_owner_earnings: number | null;
    median_owner_earnings: number | null;
    positive_oe_years: number;
    sum_net_income: number | null;
    sbc_trend: number | null;
    ta_tier: TATier;
    ta_tier_reason?: string | null;
    estimated_c_years: number;
    filed_omega_years?: number;
    proxy_omega_years?: number;
  };
  roic: {
    owner_earnings: number | null;
    interest_income: number | null;
    capital_lease_payments: number | null;
    other_expense_adjustments: number;
    other_expense_items?: Record<string, number>;
    numerator: number | null;
    total_capital: number | null;
    lt_operating_leases: number | null;
    net_cash: number | null;
    net_cash_items?: Record<string, number>;
    capital_profile?: string;
    cash_rule?: string | null;
    purchase_obligations: number;
    other_capital: number;
    other_capital_items?: Record<string, number>;
    other_capital_sources?: Record<string, string | null>;
    denominator: number | null;
    roic: number | null;
    // forensic capital layer (2026-12-05)
    finance_lease_liabilities?: number | null;
    lt_operating_leases_source?: string | null;
    excluded_capital_items?: Record<string, number>;
    purchase_obligation_type?: string | null;
    forensic?: SW50Forensic;
  };
  // 2026-12 additions (absent on legacy runs)
  sector?: string | null;
  capital_cycle?: SW50CapitalCycle | null;
  quote_symbol?: string | null;
  currency?: string;
  reported_currency?: string | null;
  fx_rate_applied?: number | null;
  general?: boolean;
  on_map?: boolean;
  published?: SW50PublishedAnchor | null;
  flags?: string[];
  iv15: IV15Block;
  iv12: IV15Block | null;
  iv18: IV15Block | null;
  ivb_pct: number | null;
  p_iv12: number | null;
  p_iv18: number | null;
  justification: string | null;
  composite: {
    shareholder_bucket: number;
    quality_bucket: number;
    valuation_bucket: number;
    total: number;
    pts_ta_tier: number;
    pts_delta_e: number;
    pts_sbc_trend: number;
    pts_aict_tier: number;
    pts_roic: number;
    pts_growth: number;
    pts_p_iv15: number;
    p_iv15: number | null;
    iv15_negative?: boolean;
    iv15_na?: boolean;
  };
  error?: string | null;
}

/** Forensic capital build-up (server-life cap, CIP, unoccupied leases), each
 * value cited to the filing in src/research_ideas/data/sw50_forensic_capital.json. */
export interface SW50Forensic {
  available?: boolean;
  server_life?: number | null;
  server_gross?: number | null;
  server_cap_charge?: number;
  cip?: number | null;
  cip_charge?: number;
  cip_charge_published_basis?: number | null;
  cip_server_share?: number | null;
  building_life?: number | null;
  leases_not_commenced?: number | null;
  purchase_obligation_type?: string | null;
  notes?: string[];
  [k: string]: unknown;
}

/** The investor's own published row (dated). Display only. */
export interface SW50PublishedAnchor {
  as_of: string;
  rank: number | null;
  tier: string | null;
  price: number | null;
  iv15: number | null;
  p_iv15: number | null;
  score: number | null;
  currency: string;
  tier_read_confidence?: string | null;
  /** Since the 2026-12-12 set: previous-edition rank, IV at 8%, implied long-run return (or its note). */
  rank_prev?: number | null;
  iv8?: number | null;
  implied_return?: number | null;
  implied_return_note?: string | null;
}

export interface SW46Cohort {
  run_id: string | null;
  created_at: string | null;
  cohort_pooled_delta_e: number | null;
  ticker_count: number;
  failed_tickers: Array<{ ticker: string; reason: string }>;
  results: SW46TickerResult[];
  method_version?: string | null;
  anchor_as_of?: string | null;
  anchor_source?: string | null;
  anchor_footnotes?: string[];
  anchor_rows?: Array<{ rank: number; ticker: string; tier: string; general: boolean; on_map: boolean;
    currency: string; price: number; iv15: number; p_iv15: number | null; score: number;
    rank_prev?: number | null; iv8?: number | null; implied_return?: number | null; implied_return_note?: string | null }>;
}

export interface SW46RunHeader {
  run_id: string;
  created_at: string;
  cohort_pooled_delta_e: number | null;
  ticker_count: number;
  failed_tickers: Array<{ ticker: string; reason: string }>;
}

export function listResearchIdeas(): Promise<{ ideas: SW46IdeaMeta[] }> {
  return fetchJson(`${BASE}/research/ideas`);
}

export function getSW46Cohort(): Promise<SW46Cohort> {
  return fetchJson(`${BASE}/research/ideas/sw46`);
}

export function getSW46Ticker(ticker: string): Promise<SW46TickerResult> {
  return fetchJson(`${BASE}/research/ideas/sw46/${encodeURIComponent(ticker.toUpperCase())}`);
}

export function refreshSW46(opts: { historyYears?: number; maxWorkers?: number } = {}): Promise<{
  run_id: string;
  created_at: string;
  cohort_pooled_delta_e: number | null;
  ticker_count: number;
  failed_tickers: Array<{ ticker: string; reason: string }>;
}> {
  const q = new URLSearchParams();
  if (opts.historyYears != null) q.set('history_years', String(opts.historyYears));
  if (opts.maxWorkers  != null) q.set('max_workers',   String(opts.maxWorkers));
  return fetchJson(`${BASE}/research/ideas/sw46/refresh?${q}`, { method: 'POST' });
}

export function listSW46Runs(limit = 20): Promise<{ runs: SW46RunHeader[] }> {
  return fetchJson(`${BASE}/research/ideas/sw46/runs?limit=${limit}`);
}

// ── HK50 ("Long China / HK") two-screener cohort ────────────────────────────
//
// One 50-name China/HK universe scored by TWO independent 0-100 screens
// (High Growth + High Dividend). A single payload carries both scores per row;
// the UI derives the Growth ranking, the Dividend ranking, and the top-5 of
// each client-side. IV15 is AICT-modulated only for software / internet names.

export interface HK50MetricResult {
  value: number | null;
  source: string;   // primary | yfinance | fmp_growth | compute | structural | missing
}

export interface HK50IV15Detail {
  aict: string;                     // "—" for non-software/internet names
  currency: string;
  haircut: number | null;
  terminal_multiple: number | null;
  blend_weight_a: number | null;
  base_eps: number | null;          // E0 fed to IV15 (Method-E adjusted for ADR/FMP names)
  e0_raw: number | null;            // E0 before the SBC retention haircut
  oe_retention: number | null;      // (N - C - max(0, SBC - B)) / N, clamped [0.30, 1.00]
  unfunded_comp: number | null;     // max(0, SBC - B), reporting currency
  sbc_pct_ni: number | null;        // SBC / NI
  is_net_diluter: boolean | null;   // buybacks < SBC
  oe_cash_tax_estimated: boolean | null;
  stage1_growth: number | null;
  iv_gordon: number | null;
  iv_buffett: number | null;
  iv15: number | null;
  price: number | null;
  p_iv15: number | null;
  valuation_points: number | null;
  // SW50 engine (method "sw50-2026-12", owner 2026-12-05); absent on older runs
  method?: string | null;
  reported_currency?: string | null;
  fx_rate_applied?: number | null;
  forward_net_income?: number | null;
  base_oe?: number | null;
  pooled_delta_e?: number | null;
  ta_tier?: string | null;
  ta_window_years?: number | null;
  omega_filed_years?: number | null;
  omega_proxy_years?: number | null;
  roic?: number | null;
  capital_profile?: string | null;
  other_expense_after_tax?: number | null;
  capital_cycle_phase?: string | null;
  capex_intensity?: number | null;
  sector?: string | null;
  growth_path?: number[];
  iv15_negative?: boolean;
  na_reason?: string | null;
  flags?: string[];
  // Trust layer (owner, 2026-12-05): what is sourced vs still a proxy
  proxy_basis?: boolean;
  proxies?: string[];
  sourced?: string[];
  disclosure_filing?: string | null;
  return_basis?: string | null;
  growth_cap?: number | null;
  payout?: number | null;
  cet1_ratio?: number | null;
  embedded_value?: number | null;
  value_of_new_business?: number | null;
  estimates_currency?: string | null;
}

// Qualitative overlay (dimensions 1 Policy + 5 Moat) — PARALLEL to the two
// pure quant screens; never summed into growth_score / dividend_score. Filled
// by a curated seed at cohort-build time, then upgraded in place by the
// Phase-2 LLM deep-research background job (source flips curated → hybrid/llm).
export type HK50PolicyTier = 'Tailwind' | 'Favorable' | 'Neutral' | 'Headwind' | 'Crackdown' | '—';
export type HK50MoatTier   = 'Fortress' | 'Castle' | 'Chapel' | 'Stone' | 'Wood' | '—';
export type HK50Conviction =
  | 'HIGH-CONVICTION'
  | 'SOLID'
  | 'QUANT-RICH'      // great screen masking a policy/moat trap
  | 'QUAL-SUPPORT'
  | 'WATCH'
  | 'POLICY-RISK'     // active crackdown / Wood moat hard-override
  | 'UNSCORED';

export interface HK50QualDimension {
  dimension: 'policy' | 'moat';
  score_0_100: number | null;
  tier: string;                     // PolicyTier or MoatTier label
  n_scored: number;
  mean_confidence: number;
  summary: string;
  indicators: Record<string, QualIndicatorScore>;
}

export interface HK50Qualitative {
  hk_ticker: string;
  sector: string;
  policy: HK50QualDimension | null;
  moat: HK50QualDimension | null;
  conviction: HK50Conviction;
  source: 'unscored' | 'curated' | 'llm' | 'hybrid';
  flags: string[];
  assessed_at: string | null;
  cost_usd: number;
  incomplete: boolean;              // true while the LLM pass is mid-stream
}

export interface HK50TickerResult {
  ticker: string;                   // reported ticker (ADR or HK)
  hk_ticker: string;                // canonical HK ticker (or native ADR)
  name: string;
  route_label: string;              // "ADR/FMP" | "HK/AKShare+yf"
  currency: string;
  growth_score: number;
  dividend_score: number;
  lead: 'Growth' | 'Dividend';
  lead_score: number;               // max(growth_score, dividend_score) — ranks the pool
  aict_tier: string;
  price: number | null;
  iv15: number | null;
  p_iv15: number | null;
  metrics: Record<string, HK50MetricResult>;
  iv15_detail: HK50IV15Detail;
  growth_rank: number | null;
  dividend_rank: number | null;
  // Dynamic-universe membership (output of the screen, not hand-curated):
  in_cohort: boolean;               // true = inside the displayed top-50
  cohort_rank: number | null;       // 1..N within the displayed cohort (null on bench)
  membership: 'member' | 'promoted' | 'relegated' | 'bench';
  qualitative?: HK50Qualitative | null;
  error?: string | null;
}

export interface HK50CohortDelta {
  ticker: string;
  name: string;
  lead_score: number;
  reason?: string;                  // present on relegated entries
}

export interface HK50Cohort {
  run_id: string | null;
  created_at: string | null;
  ticker_count: number;             // = displayed_count (back-compat)
  avg_growth: number | null;
  avg_dividend: number | null;
  median_p_iv15: number | null;
  lead_growth_count: number;
  // Dynamic-universe membership summary:
  eligible_count: number;           // names scored this run (the full pool, ~100)
  displayed_count: number;          // names in the cohort (<= 50)
  enter_threshold: number;
  stay_threshold: number;
  promoted: HK50CohortDelta[];
  relegated: HK50CohortDelta[];
  failed_tickers: Array<{ ticker: string; reason: string }>;
  results: HK50TickerResult[];      // ALL scored names, ranked by lead_score desc
}

export interface HK50RunHeader {
  run_id: string;
  created_at: string;
  ticker_count: number;
  avg_growth: number | null;
  avg_dividend: number | null;
  median_p_iv15: number | null;
  lead_growth_count: number;
  failed_tickers: Array<{ ticker: string; reason: string }>;
}

export function getHK50Cohort(): Promise<HK50Cohort> {
  return fetchJson(`${BASE}/research/ideas/hk50`);
}

export function getHK50Ticker(ticker: string): Promise<HK50TickerResult> {
  return fetchJson(`${BASE}/research/ideas/hk50/${encodeURIComponent(ticker.toUpperCase())}`);
}

export function refreshHK50(opts: { maxWorkers?: number } = {}): Promise<{
  run_id: string;
  created_at: string;
  ticker_count: number;
  avg_growth: number | null;
  avg_dividend: number | null;
  median_p_iv15: number | null;
  lead_growth_count: number;
  failed_tickers: Array<{ ticker: string; reason: string }>;
}> {
  const q = new URLSearchParams();
  if (opts.maxWorkers != null) q.set('max_workers', String(opts.maxWorkers));
  return fetchJson(`${BASE}/research/ideas/hk50/refresh?${q}`, { method: 'POST' });
}

export function listHK50Runs(limit = 20): Promise<{ runs: HK50RunHeader[] }> {
  return fetchJson(`${BASE}/research/ideas/hk50/runs?limit=${limit}`);
}

// ── HK50 Phase-2 qualitative deep-research (background job) ──────────────────
//
// Kicks off the LLM Policy+Moat pass over the top-N names by lead screen score.
// The quant cards must already exist (run refreshHK50 first). Returns a job id;
// poll getHK50Job() until status is 'completed' | 'failed'. Rows are patched
// live in the cohort payload as each name's sub-metrics stream in, so a plain
// getHK50Cohort() re-fetch mid-job shows the overlay filling in.

export interface HK50QualJob {
  job_id: string;
  kind: string;
  ticker: string | null;
  status: 'pending' | 'running' | 'completed' | 'failed';
  started_at: string | null;
  finished_at: string | null;
  progress_msg: string | null;
  result: Record<string, unknown> | null;
  error: string | null;
}

export function runHK50DeepResearch(
  opts: { topN?: number; forceRefresh?: boolean } = {},
): Promise<{ job_id: string; status: string; started_at: string | null; deduped: boolean }> {
  const q = new URLSearchParams();
  if (opts.topN != null) q.set('top_n', String(opts.topN));
  if (opts.forceRefresh != null) q.set('force_refresh', String(opts.forceRefresh));
  return fetchJson(`${BASE}/research/ideas/hk50/qual-deep-research?${q}`, { method: 'POST' });
}

export function getHK50Job(jobId: string): Promise<HK50QualJob> {
  return fetchJson(`${BASE}/research/ideas/hk50/jobs/${encodeURIComponent(jobId)}`);
}

// Manual Policy+Moat deep-research for ONE cohort name (drill-in drawer). Runs
// the same LLM pass as the batch, scoped to a single ticker, as a background
// job. Polls via getHK50Job(); the cohort row is patched live.
export function runHK50TickerQual(
  ticker: string,
  opts: { forceRefresh?: boolean } = {},
): Promise<{ job_id: string; status: string; started_at: string | null; deduped: boolean }> {
  const q = new URLSearchParams();
  if (opts.forceRefresh != null) q.set('force_refresh', String(opts.forceRefresh));
  const qs = q.toString();
  return fetchJson(
    `${BASE}/research/ideas/hk50/qual/${encodeURIComponent(ticker)}${qs ? `?${qs}` : ''}`,
    { method: 'POST' },
  );
}

// ── Complacency Detector (Ackman 4-pillar equity screener) ──────────────────

export type ComplacencyVerdict =
  | 'Strong-Short'
  | 'Watch'
  | 'Borderline'
  | 'Pass'
  | 'N/A';

export type QualConvictionLabel = 'EXCEPTIONAL' | 'BOTH' | 'QUANT-ONLY' | 'QUAL-ONLY' | 'PASS';

export interface QualEvidence {
  source: string;
  quote: string;
  date: string | null;
  url: string | null;
}

export interface QualIndicatorScore {
  indicator: string;
  score: number;            // 0-5
  confidence: number;       // 0-1
  summary: string;
  evidence: QualEvidence[];
  scored_at: string | null;
  model_used: string | null;
}

export interface QualitativeAssessment {
  indicators: Record<string, QualIndicatorScore>;
  composite: number;
  max_possible: number;
  composite_normalized: number;    // 0-1
  conviction_label: QualConvictionLabel;
  assessed_at: string | null;
  cost_usd: number;
  incomplete: boolean;
}

export interface PutRecommendation {
  strike: number;
  strike_pct_otm: number;       // negative; -0.12 == 12% OTM
  expiry: string;               // ISO yyyy-mm-dd
  days_to_expiry: number;
  bid: number | null;
  ask: number | null;
  mid: number | null;
  implied_volatility: number | null;
  open_interest: number | null;
  volume: number | null;
  rationale: string;
  contract_symbol: string | null;
}

export interface ComplacencyTickerResult {
  ticker: string;
  name: string;
  sector: string | null;
  industry: string | null;
  price: number | null;
  market_cap: number | null;
  rank: number | null;
  // Pillar inputs
  ev_sales: number | null;
  ev_sales_sector_median: number | null;
  ev_sales_relative: number | null;
  fcf_yield_ttm: number | null;
  altman_z: number | null;
  piotroski: number | null;
  ad_ratio_4q_avg: number | null;
  eps_revision_yoy: number | null;
  sma200_extension: number | null;
  rsi_weekly: number | null;
  range_position: number | null;
  // Pillar scores (0-2)
  val_score: number;
  beh_score: number;
  tech_score: number;
  qual_score: number;
  composite: number;
  passes_gate: boolean;
  verdict: ComplacencyVerdict;
  flag_notes: string[];
  justification: string | null;
  put_recommendation: PutRecommendation | null;
  options_data_freshness: string | null;
  qualitative: QualitativeAssessment | null;
  aggregate_score: number | null;
  aggregate_quant_pts: number | null;
  aggregate_qual_pts: number | null;
  error?: string | null;
}

export interface ComplacencyCohort {
  run_id: string | null;
  created_at: string | null;
  universe: string;
  ticker_count: number;
  gate_passers: number;
  failed_tickers: Array<{ ticker: string; reason: string }>;
  results: ComplacencyTickerResult[];
}

export interface ComplacencyRunHeader {
  run_id: string;
  created_at: string;
  universe: string;
  ticker_count: number;
  gate_passers: number;
  failed_tickers: Array<{ ticker: string; reason: string }>;
}

export function getComplacencyCohort(): Promise<ComplacencyCohort> {
  return fetchJson(`${BASE}/research/ideas/complacency`);
}

export function getComplacencyTicker(ticker: string): Promise<ComplacencyTickerResult> {
  return fetchJson(`${BASE}/research/ideas/complacency/${encodeURIComponent(ticker.toUpperCase())}`);
}

// ─── Async-job pattern for long-running Complacency ops ─────────────────
// Cohort refresh and force-qual re-scoring can take 5-10 minutes. iOS
// Safari kills synchronous fetches that long. So the backend now returns
// a job_id immediately; we poll for completion.

export interface ComplacencyJobHandle {
  job_id: string;
  status: 'pending' | 'running' | 'completed' | 'failed';
  started_at: string | null;
  deduped?: boolean;   // true if existing in-flight job was returned
}

export interface ComplacencyJobStatus {
  job_id: string;
  kind: 'refresh' | 'score_adhoc' | 'qual_sweep';
  ticker: string | null;
  status: 'pending' | 'running' | 'completed' | 'failed';
  started_at: string;
  finished_at: string | null;
  progress_msg: string | null;
  result: unknown;       // refresh: cohort summary; score_adhoc: ComplacencyTickerResult
  error: string | null;
}

/**
 * Kick off ad-hoc scoring (with optional forceQual) as a background job.
 * Returns immediately with {job_id}; poll getComplacencyJob() to await result.
 *
 * Used for:
 *   1. Brand-new ticker not in the curated universe (full fresh score)
 *   2. Existing-cohort ticker with forceQual=true (re-runs qualitative,
 *      patches cohort row, recomputes aggregate)
 *
 * Takes ~10-15 sec quant-only; ~4-6 min with forceQual + deep research.
 */
export function startComplacencyAdhocScore(
  ticker: string,
  opts: { forceQual?: boolean } = {},
): Promise<ComplacencyJobHandle> {
  const q = new URLSearchParams();
  if (opts.forceQual) q.set('force_qual', 'true');
  const qs = q.toString() ? `?${q.toString()}` : '';
  return fetchJson(
    `${BASE}/research/ideas/complacency/score/${encodeURIComponent(ticker.toUpperCase())}${qs}`,
    { method: 'POST' },
  );
}

/** Kick off a full cohort refresh as a background job. */
export function startComplacencyRefresh(opts: { maxWorkers?: number } = {}): Promise<ComplacencyJobHandle> {
  const q = new URLSearchParams();
  if (opts.maxWorkers != null) q.set('max_workers', String(opts.maxWorkers));
  return fetchJson(
    `${BASE}/research/ideas/complacency/refresh?${q}`,
    { method: 'POST' },
  );
}

/**
 * Kick off an on-demand qualitative sweep of the FULL 50-ticker universe
 * (gate-passers first). Cache-first: tickers whose 10 indicators are all
 * fresh + high-confidence are skipped unless force=true.
 */
export function startComplacencyQualSweep(opts: { force?: boolean } = {}): Promise<ComplacencyJobHandle> {
  const q = new URLSearchParams();
  if (opts.force) q.set('force', 'true');
  return fetchJson(
    `${BASE}/research/ideas/complacency/qual-sweep?${q}`,
    { method: 'POST' },
  );
}

/** Poll status for a background job (one shot). */
export function getComplacencyJob(jobId: string): Promise<ComplacencyJobStatus> {
  return fetchJson(`${BASE}/research/ideas/complacency/jobs/${encodeURIComponent(jobId)}`);
}

/**
 * Poll the job until it reaches a terminal state (completed | failed).
 *
 *   • Polls every `pollIntervalMs` (default 5s).
 *   • Calls `onProgress(status)` on every poll so the UI can update.
 *   • Tolerates transient network errors (logs but keeps polling) up to
 *     `maxFailures` consecutive (default 6 = ~30s downtime tolerance).
 *   • Hard-fails after `timeoutMs` total (default 15 min).
 *
 * iOS-friendly: when Safari kills the polling fetch on backgrounding,
 * the next successful poll picks up wherever the job actually is.
 */
export async function pollComplacencyJob(
  jobId: string,
  opts: {
    pollIntervalMs?: number;
    timeoutMs?: number;
    maxFailures?: number;
    onProgress?: (status: ComplacencyJobStatus) => void;
  } = {},
): Promise<ComplacencyJobStatus> {
  const pollIntervalMs = opts.pollIntervalMs ?? 5000;
  const timeoutMs = opts.timeoutMs ?? 15 * 60 * 1000;
  const maxFailures = opts.maxFailures ?? 6;
  const start = Date.now();
  let consecutiveFailures = 0;

  while (true) {
    if (Date.now() - start > timeoutMs) {
      throw new Error(`Job ${jobId} timed out after ${Math.round(timeoutMs / 1000)}s of polling`);
    }

    // ── Fetch the current status (network errors retry, job-result errors propagate) ──
    let status: ComplacencyJobStatus;
    try {
      status = await getComplacencyJob(jobId);
      consecutiveFailures = 0;
    } catch (e) {
      consecutiveFailures += 1;
      if (consecutiveFailures > maxFailures) {
        throw new Error(
          `Job ${jobId} polling failed ${consecutiveFailures} times in a row — giving up. Last error: ${(e as Error).message}`,
        );
      }
      // Transient network error — wait and retry on next tick
      await new Promise((r) => setTimeout(r, pollIntervalMs));
      continue;
    }

    // Report progress on every successful poll
    opts.onProgress?.(status);

    // Terminal states — propagate failures DIRECTLY (don't bury them in the
    // network-error retry loop, which the original implementation did and
    // surfaced legitimate job failures as misleading "polling failed N times".)
    if (status.status === 'completed') return status;
    if (status.status === 'failed') {
      throw new Error(status.error || `Job ${jobId} failed (no error message)`);
    }

    // Still pending / running — wait then poll again
    await new Promise((r) => setTimeout(r, pollIntervalMs));
  }
}

// ─── Legacy compatibility shims ─────────────────────────────────────────
// Kept so existing callers that expect a promise-of-result still work; they
// now go through the async-job pattern internally.

export async function scoreComplacencyTickerAdhoc(
  ticker: string,
  opts: { forceQual?: boolean; onProgress?: (s: ComplacencyJobStatus) => void } = {},
): Promise<ComplacencyTickerResult & { _persisted_to_cohort?: boolean }> {
  const handle = await startComplacencyAdhocScore(ticker, { forceQual: opts.forceQual });
  // Force-qual with deep-research escalation can take 10-15+ min in the worst
  // case (4-5 indicators each running 60-90s of Qwen web search). Bump the
  // poll timeout from the 15-min default to 25 min when forceQual is set.
  const timeoutMs = opts.forceQual ? 25 * 60 * 1000 : 15 * 60 * 1000;
  const final = await pollComplacencyJob(handle.job_id, {
    onProgress: opts.onProgress,
    timeoutMs,
  });
  return final.result as ComplacencyTickerResult & { _persisted_to_cohort?: boolean };
}

export async function refreshComplacency(opts: {
  maxWorkers?: number;
  onProgress?: (s: ComplacencyJobStatus) => void;
} = {}): Promise<{
  run_id: string;
  created_at: string;
  universe: string;
  ticker_count: number;
  gate_passers: number;
  failed_tickers: Array<{ ticker: string; reason: string }>;
}> {
  const handle = await startComplacencyRefresh({ maxWorkers: opts.maxWorkers });
  const final = await pollComplacencyJob(handle.job_id, { onProgress: opts.onProgress });
  return final.result as {
    run_id: string;
    created_at: string;
    universe: string;
    ticker_count: number;
    gate_passers: number;
    failed_tickers: Array<{ ticker: string; reason: string }>;
  };
}

/**
 * On-demand qualitative sweep of the full universe (gate-passers first).
 * The 50-ticker sweep can run 30-60+ min (3-ticker parallelism, ~1-3 min
 * per scored ticker), so the poll timeout is 90 min — well above the 15-min
 * default. Heartbeats arrive via onProgress from the job's progress_msg.
 */
export async function sweepComplacency(opts: {
  force?: boolean;
  onProgress?: (s: ComplacencyJobStatus) => void;
} = {}): Promise<{
  universe: number;
  scored: number;
  fresh_skipped: number;
  failed: Array<{ ticker: string; reason: string }>;
  force: boolean;
  gate_passers_first: string[];
}> {
  const handle = await startComplacencyQualSweep({ force: opts.force });
  const final = await pollComplacencyJob(handle.job_id, {
    onProgress: opts.onProgress,
    timeoutMs: 90 * 60 * 1000,
  });
  return final.result as {
    universe: number;
    scored: number;
    fresh_skipped: number;
    failed: Array<{ ticker: string; reason: string }>;
    force: boolean;
    gate_passers_first: string[];
  };
}

export function listComplacencyRuns(limit = 20): Promise<{ runs: ComplacencyRunHeader[] }> {
  return fetchJson(`${BASE}/research/ideas/complacency/runs?limit=${limit}`);
}


// ── Momentum (turning & accelerating, long + short) ─────────────────────────
//
// Two-layer signed-momentum screen. The SAME scorer runs on sector ETFs and
// tickers, producing three signed pillars (STATE / TURN / ACCELERATION) that
// sum to a -6..+6 composite. Positive => long, negative => short. The ticker
// layer carries a sector-alignment overlay flagging the highest-conviction
// names (direction agrees with its sector ETF).

export type MomentumVerdict =
  | 'Accelerating-Long'
  | 'Turning-Long'
  | 'Neutral'
  | 'Turning-Short'
  | 'Accelerating-Short';

export type MomentumDirection = 'LONG' | 'SHORT' | 'NEUTRAL';

// Shared scored shape (returned by score_series for both sectors and tickers).
export interface MomentumScore {
  r_5d: number | null;
  r_21d: number | null;
  r_63d: number | null;
  r_126d: number | null;
  r_252d: number | null;
  r_12_1: number | null;
  ma_stack: number;                 // +1 / 0 / -1
  macd_hist: number | null;
  rsi: number | null;
  adx: number | null;
  accel_roc: number | null;
  return_slope: number | null;
  volume_ratio: number | null;
  days_since_turn: number | null;
  state_score: number;
  turn_score: number;
  accel_score: number;
  composite: number;                // -6..+6
  signal_strength: number;          // 0-100 = |composite|/6
  verdict: MomentumVerdict;
  direction: MomentumDirection;
  passes_gate: boolean;
  flag_notes: string[];
  justification: string | null;
}

export interface MomentumSectorResult extends MomentumScore {
  etf: string;
  sector: string | null;
  label: string | null;
  group: string | null;             // "macro" | "thematic"
  bars: number;
  composite_1m: number | null;      // composite ~1 month ago (rank a month ago)
  composite_3m: number | null;      // composite ~3 months ago (rank a quarter ago)
}

export interface MomentumTickerResult extends MomentumScore {
  ticker: string;
  name: string;
  sector: string | null;
  sector_etf: string | null;
  price: number | null;
  rank: number | null;
  bars: number;
  sector_aligned: boolean | null;
  sector_direction: MomentumDirection | null;
  sector_composite: number | null;
  error?: string | null;
}

export interface MomentumCohort {
  run_id: string | null;
  created_at: string | null;
  as_of: string | null;
  universe: string;
  ticker_count: number;
  long_count: number;
  short_count: number;
  sectors: MomentumSectorResult[];
  failed_tickers: Array<{ ticker: string; reason: string }>;
  results: MomentumTickerResult[];
}

export interface MomentumRunHeader {
  run_id: string;
  created_at: string;
  as_of: string | null;
  universe: string;
  ticker_count: number;
  long_count: number;
  short_count: number;
  failed_tickers: Array<{ ticker: string; reason: string }>;
}

export function getMomentumCohort(): Promise<MomentumCohort> {
  return fetchJson(`${BASE}/research/ideas/momentum`);
}

export function getMomentumTicker(ticker: string): Promise<MomentumTickerResult> {
  return fetchJson(`${BASE}/research/ideas/momentum/${encodeURIComponent(ticker.toUpperCase())}`);
}

export function getMomentumSectors(): Promise<{
  as_of: string | null;
  created_at: string | null;
  sectors: MomentumSectorResult[];
}> {
  return fetchJson(`${BASE}/research/ideas/momentum/sectors`);
}

/**
 * Trigger a fresh momentum cohort run. Synchronous (returns once persisted) —
 * no LLM calls, so a full ~75-ticker + sector run completes in well under a
 * minute. `asOf` (ISO yyyy-mm-dd) points the screen at a historical date for
 * validation (e.g. inside the software sell-down window).
 */
export function refreshMomentum(opts: { asOf?: string; maxWorkers?: number } = {}): Promise<{
  run_id: string;
  created_at: string;
  as_of: string | null;
  ticker_count: number;
  long_count: number;
  short_count: number;
  failed_tickers: Array<{ ticker: string; reason: string }>;
}> {
  const q = new URLSearchParams();
  if (opts.asOf) q.set('as_of', opts.asOf);
  if (opts.maxWorkers != null) q.set('max_workers', String(opts.maxWorkers));
  const qs = q.toString();
  return fetchJson(`${BASE}/research/ideas/momentum/refresh${qs ? `?${qs}` : ''}`, { method: 'POST' });
}

export function listMomentumRuns(limit = 20): Promise<{ runs: MomentumRunHeader[] }> {
  return fetchJson(`${BASE}/research/ideas/momentum/runs?limit=${limit}`);
}


// ── Fund Flow (geographic rotation) ─────────────────────────────────────────
//
// The same three-pillar signed engine as the sector momentum screen, applied
// to MONEY instead of price. Two quantities travel together and must not be
// confused in the UI:
//
//   cmf_z_21 / rel_flow_z — tape-derived flow pressure, in SIGMA off a
//     region's own baseline. Present for every region every day. Never render
//     these as dollars or as a percentage of assets.
//   implied_flow_* — measured issuer creation/redemption, in DOLLARS. Real
//     money, but null wherever the share-count feed is stale, which is why it
//     corroborates the composite rather than driving it.

export type FlowVerdict =
  | 'Accelerating-Inflow'
  | 'Turning-Inflow'
  | 'Neutral'
  | 'Turning-Outflow'
  | 'Accelerating-Outflow';

export type FlowDirection = 'INFLOW' | 'OUTFLOW' | 'NEUTRAL';

export type ImpliedQuality = 'good' | 'partial' | 'stale' | 'none';

export interface FlowSparkPoint {
  d: string;                          // ISO date
  v: number;                          // flow pressure, sigma
}

export interface FundFlowRegionResult {
  region: string;                     // "JP"
  label: string;                      // "Japan"
  emoji: string | null;
  bloc: string | null;                // "Developed" | "Asia EM" | "Benchmark"
  etf: string;
  basket: string[];
  is_benchmark: boolean;
  bars: number;

  aum: number | null;
  tape_flow_5d: number | null;        // signed accumulation dollars (NOT flow)
  tape_flow_21d: number | null;
  tape_flow_63d: number | null;
  tape_flow_126d: number | null;
  tape_flow_252d: number | null;
  avg_daily_turnover: number | null;

  // The composite is scored on the 1-month window; 3/6/12-month reads sit
  // alongside so a month can be judged against the longer trend.
  cmf_21: number | null;              // -1..+1 raw
  cmf_5: number | null;
  cmf_63: number | null;
  cmf_126: number | null;
  cmf_252: number | null;
  cmf_z_21: number | null;            // sigma off own baseline
  cmf_z_63: number | null;
  cmf_z_126: number | null;
  cmf_z_252: number | null;
  cmf_z_delta_21: number | null;
  mfi_14: number | null;              // 0..100
  flow_breadth_21: number | null;     // 0..1
  turnover_surge: number | null;      // 21d / 63d turnover
  flow_z_21: number | null;
  flow_slope_21: number | null;
  days_since_turn: number | null;

  pressure_score: number;             // -2..+2
  turn_score: number;
  accel_score: number;
  composite: number;                  // -6..+6
  signal_strength: number;            // 0-100
  composite_1m: number | null;        // where the composite stood N ago
  composite_3m: number | null;
  composite_6m: number | null;
  composite_12m: number | null;

  verdict: FlowVerdict;
  direction: FlowDirection;
  passes_gate: boolean;

  rel_flow_z: number | null;          // own pressure - world pressure, sigma
  rel_flow_z_1m: number | null;
  rel_flow_z_delta: number | null;    // the rotation axis

  price_composite: number | null;     // -6..+6 from the momentum engine
  price_verdict: string | null;
  r_21d: number | null;
  r_63d: number | null;
  r_126d: number | null;
  r_252d: number | null;
  fx_drag_21d: number | null;         // unhedged 1m return - hedged 1m return
  divergence: string | null;          // confirming | flow-leads | price-leads

  implied_flow_21d: number | null;    // measured USD
  implied_flow_63d: number | null;
  implied_flow_126d: number | null;
  implied_flow_252d: number | null;
  implied_flow_21d_pct_aum: number | null;
  implied_flow_63d_pct_aum: number | null;
  implied_flow_126d_pct_aum: number | null;
  implied_flow_252d_pct_aum: number | null;
  implied_quality: ImpliedQuality;

  spark: FlowSparkPoint[];
  flag_notes: string[];
  justification: string | null;
  data_notes: string[];
}

export interface FundFlowSummary {
  headline: string;
  regime: string;
  net_implied_flow_21d: number | null;
  implied_coverage: number;
  inflow_count: number;
  outflow_count: number;
  key_flows: string[];
  key_changes: string[];
  implications: string[];
  watch_items: string[];
  summary_source: 'deepseek' | 'deterministic';
  model_used: string | null;
}

export interface FundFlowCohort {
  run_id: string | null;
  created_at: string | null;
  as_of: string | null;
  universe: string;
  region_count: number;
  inflow_count: number;
  outflow_count: number;
  summary: FundFlowSummary | null;
  regions: FundFlowRegionResult[];
  benchmarks: FundFlowRegionResult[];
  failed_regions: Array<{ region: string; reason: string }>;
}

export interface FundFlowRunHeader {
  run_id: string;
  created_at: string;
  as_of: string | null;
  universe: string;
  region_count: number;
  inflow_count: number;
  outflow_count: number;
  failed_regions: Array<{ region: string; reason: string }>;
}

export function getFundFlowCohort(): Promise<FundFlowCohort> {
  return fetchJson(`${BASE}/research/ideas/fundflow`);
}

export function getFundFlowRegion(region: string): Promise<FundFlowRegionResult> {
  return fetchJson(`${BASE}/research/ideas/fundflow/${encodeURIComponent(region.toUpperCase())}`);
}

export function getFundFlowSummary(): Promise<{
  as_of: string | null;
  created_at: string | null;
  summary: FundFlowSummary | null;
}> {
  return fetchJson(`${BASE}/research/ideas/fundflow/summary`);
}

/**
 * Trigger a fresh geographic fund-flow run. Synchronous — ~27 ETFs plus one
 * DeepSeek summary call, around a minute end to end. `narrate: false` skips
 * the model and keeps the deterministic summary.
 */
export function refreshFundFlow(opts: {
  asOf?: string; maxWorkers?: number; narrate?: boolean;
} = {}): Promise<{
  run_id: string;
  created_at: string;
  as_of: string | null;
  region_count: number;
  inflow_count: number;
  outflow_count: number;
  summary_source: string | null;
  failed_regions: Array<{ region: string; reason: string }>;
}> {
  const q = new URLSearchParams();
  if (opts.asOf) q.set('as_of', opts.asOf);
  if (opts.maxWorkers != null) q.set('max_workers', String(opts.maxWorkers));
  if (opts.narrate === false) q.set('narrate', 'false');
  const qs = q.toString();
  return fetchJson(`${BASE}/research/ideas/fundflow/refresh${qs ? `?${qs}` : ''}`, { method: 'POST' });
}

export function listFundFlowRuns(limit = 20): Promise<{ runs: FundFlowRunHeader[] }> {
  return fetchJson(`${BASE}/research/ideas/fundflow/runs?limit=${limit}`);
}


// ── Research Idea of the Day (contrarian deep-value) ─────────────────────

export interface ContrarianSource {
  title: string;
  url: string | null;
  date: string | null;
}

export type ContrarianIdeaMode =
  | 'deep_value'
  | 'thematic_geographic'
  | 'thematic_sector'
  | 'special_situation';

export interface ContrarianIdea {
  idea_id: string;
  ticker: string;
  company_name: string;
  sector: string | null;
  industry: string | null;
  market_cap_usd: number | null;
  // Thematic / methodology fields (new — backwards-compatible)
  idea_mode?: ContrarianIdeaMode | null;
  theme?: string | null;
  region?: string | null;
  industry_theme?: string | null;
  expression_vehicle?: 'stock' | 'adr' | 'etf' | string | null;
  // Core thesis fields
  hypothesis: string;
  deep_value_angle: string;
  asymmetric_angle: string;
  contrarian_angle: string;
  primary_catalyst: string;
  catalyst_timeline: string | null;
  key_risks: string[];
  conviction_score: number;
  deep_value_score: number;
  asymmetry_score: number;
  contrarian_score: number;
  sources: ContrarianSource[];
  generated_at: string;
  model_used: string;
  cost_usd: number | null;
  _shortlisted?: boolean;
  _deleted_at?: string | null;
}

export interface ContrarianChatMessage {
  message_id: string;
  idea_id: string;
  role: 'user' | 'assistant';
  content: string;
  created_at: string;
  cost_usd: number | null;
}

export interface ContrarianShortlistEntry {
  idea_id: string;
  shortlisted_at: string;
  user_note: string | null;
  idea_snapshot: ContrarianIdea;
}

export function getIdeaOfTheDay(): Promise<{ idea: ContrarianIdea | null }> {
  return fetchJson(`${BASE}/research/ideas/idea-of-the-day`);
}

export function getContrarianIdea(ideaId: string): Promise<ContrarianIdea> {
  return fetchJson(`${BASE}/research/ideas/idea-of-the-day/${encodeURIComponent(ideaId)}`);
}

export function listRecentContrarianIdeas(limit = 10): Promise<{ ideas: ContrarianIdea[] }> {
  return fetchJson(`${BASE}/research/ideas/idea-of-the-day/list?limit=${limit}`);
}

/**
 * Kick off a fresh idea generation as a background job. Returns immediately
 * with {job_id}; reuses the existing complacency_job_store + poll helper.
 */
export function startContrarianGeneration(
  opts: { mode?: ContrarianIdeaMode } = {},
): Promise<ComplacencyJobHandle> {
  const q = opts.mode ? `?mode=${encodeURIComponent(opts.mode)}` : '';
  return fetchJson(
    `${BASE}/research/ideas/idea-of-the-day/generate${q}`,
    { method: 'POST' },
  );
}

export async function generateContrarianIdea(opts: {
  onProgress?: (s: ComplacencyJobStatus) => void;
  mode?: ContrarianIdeaMode;
} = {}): Promise<ContrarianIdea> {
  const handle = await startContrarianGeneration({ mode: opts.mode });
  const final = await pollComplacencyJob(handle.job_id, { onProgress: opts.onProgress });
  return final.result as ContrarianIdea;
}

export function deleteContrarianIdea(ideaId: string): Promise<{ deleted: boolean; idea_id: string }> {
  return fetchJson(`${BASE}/research/ideas/idea-of-the-day/${encodeURIComponent(ideaId)}`, {
    method: 'DELETE',
  });
}

export function getContrarianChat(ideaId: string): Promise<{ idea_id: string; messages: ContrarianChatMessage[] }> {
  return fetchJson(`${BASE}/research/ideas/idea-of-the-day/${encodeURIComponent(ideaId)}/chat`);
}

export function postContrarianChat(
  ideaId: string,
  content: string,
): Promise<{ user_message: ContrarianChatMessage; assistant_message: ContrarianChatMessage }> {
  return fetchJson(
    `${BASE}/research/ideas/idea-of-the-day/${encodeURIComponent(ideaId)}/chat`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ content }),
    },
  );
}

export function addContrarianToShortlist(
  ideaId: string,
  userNote?: string,
): Promise<ContrarianShortlistEntry> {
  return fetchJson(
    `${BASE}/research/ideas/idea-of-the-day/${encodeURIComponent(ideaId)}/shortlist`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ user_note: userNote ?? null }),
    },
  );
}

export function listContrarianShortlist(limit = 50): Promise<{ shortlist: ContrarianShortlistEntry[] }> {
  return fetchJson(`${BASE}/research/ideas/idea-of-the-day/shortlist/all?limit=${limit}`);
}

export function removeContrarianFromShortlist(ideaId: string): Promise<{ removed: boolean; idea_id: string }> {
  return fetchJson(
    `${BASE}/research/ideas/idea-of-the-day/shortlist/${encodeURIComponent(ideaId)}`,
    { method: 'DELETE' },
  );
}

// ── Robo Strategy (deterministic asset-allocation recommender) ──────────────
// Field naming mirrors the backend exactly: snake_case at the response
// envelope (etf_portfolio, total_investment, ...) and camelCase on each
// holding item (allocationPercent, expenseRatio, ...) — the backend's own
// mixed casing, ported straight from the "Robo Strategy" prototype's TS
// engine field names, not a frontend-side translation layer.

export type RoboRiskTolerance = 'conservative' | 'moderate' | 'aggressive';
export type RoboTimeHorizon = '<3 years' | '3-7 years' | '7-15 years' | '15+ years';

/** Canonical 11-sector taxonomy, matching the Screener's US sector field
 * values exactly so sector weights apply consistently to live candidates. */
export const ROBO_SECTORS = [
  'Technology', 'Healthcare', 'Consumer Cyclical', 'Financial Services',
  'Communication Services', 'Consumer Defensive', 'Energy', 'Industrials',
  'Basic Materials', 'Real Estate', 'Utilities',
] as const;

// 4-way geography taxonomy: US / Europe / Asia-Pacific / Emerging Markets.
// Hong Kong is deliberately grouped under Emerging Markets (with China),
// not Asia-Pacific — in this app HK exposure is a Greater-China proxy, so
// it shares the lever a user actually reaches for to dial up China/HK.
export const ROBO_REGIONS = ['US', 'Europe', 'Asia-Pacific', 'Emerging Markets'] as const;

export interface RoboQuestionnaire {
  risk_tolerance: RoboRiskTolerance;
  time_horizon: RoboTimeHorizon;
  sector_preferences: Record<string, number>;
  geography_preferences: Record<string, number>;
  investment_amount: number;
}

export interface RoboTopHolding {
  asset: string | null;
  name: string | null;
  weightPercentage: number;
}

export interface RoboHolding {
  ticker: string;
  name: string;
  category?: string | null;
  sector: string | null;
  region: string | null;
  allocationPercent: number;
  amount: number;
  shares: number;
  price: number;
  expenseRatio?: number | null;
  riskLevel?: string | null;
  topHoldings?: RoboTopHolding[];
}

export interface RoboBreakdowns {
  sector: Record<string, number>;
  geography: Record<string, number>;
  risk: Record<string, number>;
}

/** One company reached THROUGH the funds in the plan. */
export interface RoboLookthroughPosition {
  symbol: string;
  name: string;
  allocationPercent: number;
  amount: number;
  viaFunds: { ticker: string; contributionPct: number; direct: boolean }[];
}

/** Look-through from the fund plan to the companies it actually owns.
 *
 * resolved + uncovered + non_equity always sums to the plan. `uncovered_pct`
 * is the share of equity-fund weight whose constituents aren't stored (a
 * fund's holdings list is truncated), and is reported rather than spread
 * over the visible rows — so every position is a floor, never inflated. */
export interface RoboEquityLookthrough {
  positions: RoboLookthroughPosition[];
  position_count: number;
  resolved_pct: number;
  uncovered_pct: number;
  non_equity_pct: number;
  top_concentration_pct: number;
  coverage: Record<string, number>;
}

export interface RoboPortfolio {
  etf_portfolio: RoboHolding[];
  stock_portfolio: RoboHolding[];
  etf_breakdowns: RoboBreakdowns;
  stock_breakdowns: RoboBreakdowns;
  /** Absent on portfolios generated before the look-through shipped. */
  etf_equity_lookthrough?: RoboEquityLookthrough;
  total_investment: number;
  generated_at: string;
}

export interface RoboProfileResponse {
  answers: RoboQuestionnaire | null;
  portfolio: RoboPortfolio | null;
}

/** Load the logged-in user's saved questionnaire draft + last-generated
 * portfolio, if any (both null for a first-time user). */
export function getRoboProfile(): Promise<RoboProfileResponse> {
  return fetchJson(`${BASE}/robo-strategy/profile`, { headers: _authHeaders() });
}

/** Generate (or regenerate) a recommended portfolio from questionnaire
 * answers. Synchronous — no job/poll needed, this is arithmetic over an
 * already-cached/live-fetched universe, not a multi-minute LLM job. Also
 * persists the answers + result server-side for the logged-in user. */
export function generateRoboPortfolio(answers: RoboQuestionnaire): Promise<RoboPortfolio> {
  return fetchJson(`${BASE}/robo-strategy/generate`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify(answers),
  });
}

// ── Chat (per-ticker discussion) endpoints ──────────────────────────────────

export interface ChatMessage {
  id: number;
  ticker: string;
  user_id: number;
  author_name: string;
  content: string;
  created_at: string;
  edited_at: string | null;
  is_deleted: boolean;
  parent_message_id: number | null;
  reply_count: number;
  like_count: number;
  liked_by_me: boolean;
}

export interface ChatMessageListResponse {
  messages: ChatMessage[];
  has_more: boolean;
}

/** Fetch a page of top-level messages for a ticker's thread, newest-first
 * page (returned oldest-first for display) via `beforeId`, or everything
 * newer than `sinceId` for polling. */
export function getChatMessages(
  ticker: string,
  params?: { limit?: number; beforeId?: number; sinceId?: number },
): Promise<ChatMessageListResponse> {
  const qs = new URLSearchParams();
  if (params?.limit != null) qs.set('limit', String(params.limit));
  if (params?.beforeId != null) qs.set('before_id', String(params.beforeId));
  if (params?.sinceId != null) qs.set('since_id', String(params.sinceId));
  const query = qs.toString();
  return fetchJson(
    `${BASE}/chat/${encodeURIComponent(ticker)}/messages${query ? `?${query}` : ''}`,
    { headers: _authHeaders() },
  );
}

/** Fetch all replies (one level) to a top-level message. */
export function getChatReplies(ticker: string, messageId: number): Promise<ChatMessage[]> {
  return fetchJson(
    `${BASE}/chat/${encodeURIComponent(ticker)}/messages/${messageId}/replies`,
    { headers: _authHeaders() },
  );
}

/** Post a new top-level message to a ticker's thread. */
export function postChatMessage(ticker: string, content: string): Promise<ChatMessage> {
  return fetchJson(`${BASE}/chat/${encodeURIComponent(ticker)}/messages`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify({ content }),
  });
}

/** Reply to a top-level message (server rejects replying to a reply). */
export function postChatReply(ticker: string, messageId: number, content: string): Promise<ChatMessage> {
  return fetchJson(`${BASE}/chat/${encodeURIComponent(ticker)}/messages/${messageId}/replies`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ..._authHeaders() },
    body: JSON.stringify({ content }),
  });
}

/** Soft-delete a message (author-only; server enforces). */
export function deleteChatMessage(ticker: string, messageId: number): Promise<{ deleted: boolean }> {
  return fetchJson(`${BASE}/chat/${encodeURIComponent(ticker)}/messages/${messageId}`, {
    method: 'DELETE',
    headers: _authHeaders(),
  });
}

/** Toggle the current user's like on a message. */
export function toggleChatLike(ticker: string, messageId: number): Promise<{ liked: boolean; like_count: number }> {
  return fetchJson(`${BASE}/chat/${encodeURIComponent(ticker)}/messages/${messageId}/like`, {
    method: 'POST',
    headers: _authHeaders(),
  });
}

export interface ChatActiveTicker {
  ticker: string;
  message_count: number;
  last_activity_at: string;
}

/** Tickers with at least one message, ranked by most recent activity —
 * powers the Discuss landing page's active-discussions list. */
export function getActiveChatTickers(limit = 12): Promise<ChatActiveTicker[]> {
  return fetchJson(`${BASE}/chat/active-tickers?limit=${limit}`, { headers: _authHeaders() });
}


// ── 100-Question Screener (FengHe-style quant+qual funnel) ─────────────────
//
// Composite is a flat aggregation (yes / answered) across ALL answered
// questions, quant + qual combined. Tiers: Active Pass >=65%, On-Deck
// 55-64%, Cool-off <55% (180-day lockout in a later phase).

export type HundredQTier = 'active_pass' | 'on_deck' | 'cooloff' | 'not_evaluated';

export interface HundredQEvidence {
  source: string;
  quote: string;
  date: string | null;
  url: string | null;
}

export interface HundredQQuestionAnswer {
  question_id: string;
  pillar: string;
  label: string;
  q_type: 'quant' | 'qual';
  answer: boolean | null;      // null = data_unavailable, excluded from denominator
  raw_value: string | null;
  threshold_desc: string | null;
  source: string | null;
  evaluated_at: string | null;
  confidence: number | null;
  evidence: HundredQEvidence[];
  /** Scoring scale (P2-8): insufficient = qualitative answer below the confidence gate, not scored. */
  answer_state?: HundredQAnswerState | null;
  /** The model's lean when the answer was set aside as not enough evidence. */
  model_answer?: boolean | null;
  /** The yes/no test a qualitative question is judged on. */
  rubric?: string | null;
}

export type HundredQAnswerState = 'yes' | 'no' | 'insufficient' | 'unavailable';

export interface HundredQPillarScore {
  pillar: string;
  label: string;
  questions_answered: number;
  questions_yes: number;
  questions_insufficient?: number;
  questions_total?: number;
  pillar_pct: number | null;
}

export interface HundredQPillarRollup {
  yes: number;
  answered: number;
  insufficient: number;
  total: number;
  pct: number | null;
}

export interface HundredQScaleQuestion {
  question_id: string;
  pillar: string;
  label: string;
  q_type: 'quant' | 'qual';
  scale: string | null;
  alias_of: string | null;
  scored: boolean;
  not_scored_reason?: string | null;
}

export interface HundredQScale {
  method: {
    answers: { state: HundredQAnswerState; label: string; scores: number | null }[];
    qual_min_confidence: number;
    composite: string;
    tiers: { active_pass: number; on_deck: number };
  };
  pillars: { pillar: string; label: string; qualitative: boolean; questions: HundredQScaleQuestion[] }[];
}

export interface HundredQTickerResult {
  ticker: string;
  name: string;
  sector: string | null;
  industry: string | null;
  price: number | null;
  market_cap: number | null;
  question_ledger: HundredQQuestionAnswer[];
  pillar_scores: HundredQPillarScore[];
  quant_composite_pct: number | null;
  qual_composite_pct: number | null;
  composite_pct: number | null;
  tier: HundredQTier;
  rank: number | null;
  evaluated_at: string | null;
  error: string | null;
}

export interface HundredQWatchlistRow {
  ticker: string;
  company_name: string | null;
  sector: string | null;
  industry: string | null;
  tier: HundredQTier;
  composite_pct: number | null;
  quant_composite_pct: number | null;
  qual_composite_pct: number | null;
  entered_tier_at: string | null;
  cooloff_until: string | null;
  last_quant_run_at: string | null;
  last_qual_run_at: string | null;
  last_full_eval_at: string | null;
  run_id: string | null;
  /** Per-pillar rollups from stored answers, same confidence gate as the ticker view (P2-8). */
  pillars?: Partial<Record<string, HundredQPillarRollup>>;
  /** US, CN (mainland, Hong Kong or A-share listing), SG, JP or KR (owner, 2026-12-07). */
  market?: string;
}

export interface HundredQCohortSummary {
  ticker_count: number;
  tier_counts: Partial<Record<HundredQTier, number>>;
  latest_run: {
    run_id: string;
    created_at: string;
    run_type: string;
    trigger_ticker: string | null;
    trigger_type: string | null;
    ticker_count: number;
    finished_at: string | null;
  } | null;
}

export interface HundredQTierHistoryRow {
  id: number;
  ticker: string;
  from_tier: string | null;
  to_tier: string;
  composite_pct: number | null;
  changed_at: string;
  run_id: string;
  reason: string | null;
}

export interface HundredQJobStatus {
  job_id: string;
  kind: string;
  ticker: string | null;
  status: 'pending' | 'running' | 'completed' | 'failed';
  started_at: string;
  finished_at: string | null;
  progress_msg: string | null;
  result: { run_id: string; ticker_count: number; tier_counts: Record<string, number>; failed_tickers: unknown[] } | null;
  error: string | null;
}

export function getHundredQCohort(): Promise<HundredQCohortSummary> {
  return fetchJson(`${BASE}/research/ideas/hundred-q`);
}

export function getHundredQTier(tier: HundredQTier): Promise<{ tier: HundredQTier; tickers: HundredQWatchlistRow[] }> {
  return fetchJson(`${BASE}/research/ideas/hundred-q/tiers/${tier}`);
}

export function getHundredQScale(): Promise<HundredQScale> {
  return fetchJson(`${BASE}/research/ideas/hundred-q/scale`);
}

export function getHundredQTicker(ticker: string): Promise<HundredQTickerResult> {
  return fetchJson(`${BASE}/research/ideas/hundred-q/${encodeURIComponent(ticker.toUpperCase())}`);
}

export function getHundredQTickerHistory(ticker: string): Promise<{ ticker: string; history: HundredQTierHistoryRow[] }> {
  return fetchJson(`${BASE}/research/ideas/hundred-q/${encodeURIComponent(ticker.toUpperCase())}/history`);
}

/** Kick off a full quant-batch refresh as a background job (returns immediately). */
export function refreshHundredQ(): Promise<{ job_id: string; status: string; resumed?: boolean }> {
  return fetchJson(`${BASE}/research/ideas/hundred-q/refresh`, { method: 'POST' });
}

export function getHundredQJob(jobId: string): Promise<HundredQJobStatus> {
  return fetchJson(`${BASE}/research/ideas/hundred-q/jobs/${encodeURIComponent(jobId)}`);
}

/** Poll a hundred_q job until it reaches a terminal state. Mirrors pollComplacencyJob. */
export async function pollHundredQJob(
  jobId: string,
  opts: { pollIntervalMs?: number; timeoutMs?: number; onProgress?: (s: HundredQJobStatus) => void } = {},
): Promise<HundredQJobStatus> {
  const pollIntervalMs = opts.pollIntervalMs ?? 5000;
  const timeoutMs = opts.timeoutMs ?? 15 * 60 * 1000;
  const start = Date.now();
  while (true) {
    if (Date.now() - start > timeoutMs) {
      throw new Error(`Job ${jobId} timed out after ${Math.round(timeoutMs / 1000)}s of polling`);
    }
    const status = await getHundredQJob(jobId);
    opts.onProgress?.(status);
    if (status.status === 'completed' || status.status === 'failed') return status;
    await new Promise((r) => setTimeout(r, pollIntervalMs));
  }
}

/** Ad-hoc single-ticker rescore (UI "Force rescore" button). forceQual=true
 * re-scores every registered qualitative question, not just cache-stale ones. */
export function rescoreHundredQTicker(ticker: string, opts: { forceQual?: boolean } = {}): Promise<HundredQTickerResult> {
  const q = new URLSearchParams();
  if (opts.forceQual) q.set('force_qual', 'true');
  const qs = q.toString() ? `?${q.toString()}` : '';
  return fetchJson(`${BASE}/research/ideas/hundred-q/${encodeURIComponent(ticker.toUpperCase())}/rescore${qs}`, { method: 'POST' });
}

// ── Notifications (owner, 2026-12-02): the bell + web push ──────────────────

export interface AppNotification {
  id: string; kind: 'filing' | 'news_event' | 'test' | string; ticker: string | null; title: string; body: string | null;
  url: string | null; severity: 'high' | 'medium' | 'low' | null; created_at: string; read_at: string | null;
}
export interface NotificationPrefs { push_enabled: boolean; push_min_severity: 'high' | 'medium'; muted: string[] }

export function getNotifications(limit = 50): Promise<{ items: AppNotification[]; unread: number }> {
  return fetchJson(`${BASE}/notifications?limit=${limit}`, { headers: _authHeaders() });
}
export function getUnreadCount(): Promise<{ unread: number }> {
  return fetchJson(`${BASE}/notifications/unread-count`, { headers: _authHeaders() });
}
export function markNotificationsRead(ids?: string[]): Promise<{ marked: number; unread: number }> {
  return fetchJson(`${BASE}/notifications/read`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', ..._authHeaders() }, body: JSON.stringify({ ids: ids ?? null }),
  });
}
export function getPushConfig(): Promise<{ enabled: boolean; public_key: string | null; devices: number }> {
  return fetchJson(`${BASE}/notifications/push/config`, { headers: _authHeaders() });
}
export function savePushSubscription(sub: { endpoint: string; keys: { p256dh: string; auth: string } }): Promise<{ subscribed: boolean }> {
  return fetchJson(`${BASE}/notifications/push/subscribe`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', ..._authHeaders() }, body: JSON.stringify(sub),
  });
}
export function removePushSubscription(endpoint: string): Promise<{ removed: number }> {
  return fetchJson(`${BASE}/notifications/push/unsubscribe`, {
    method: 'POST', headers: { 'Content-Type': 'application/json', ..._authHeaders() }, body: JSON.stringify({ endpoint }),
  });
}
export function sendTestPush(): Promise<{ created: boolean; devices: number; delivered: number }> {
  return fetchJson(`${BASE}/notifications/push/test`, { method: 'POST', headers: _authHeaders() });
}
export function getNotificationPrefs(): Promise<NotificationPrefs> {
  return fetchJson(`${BASE}/notifications/prefs`, { headers: _authHeaders() });
}
export function putNotificationPrefs(p: Partial<NotificationPrefs>): Promise<NotificationPrefs> {
  return fetchJson(`${BASE}/notifications/prefs`, {
    method: 'PUT', headers: { 'Content-Type': 'application/json', ..._authHeaders() }, body: JSON.stringify(p),
  });
}

// ── Owner console (owner, 2026-12-02): the valuation steward's queue, issues and review holds ──

/** A holdco template change the steward proposes (kind "template_update"): what moved, before -> after. */
export interface TemplateDiff {
  stakes_changed: { stake: string; listed: string; stake_pct_before?: number | null; stake_pct_after?: number | null;
    shares_before?: number | null; shares_after?: number | null }[];
  added: { stake: string; listed: string; stake_pct?: number | null; shares?: number | null }[];
  removed: { stake: string; listed: string; stake_pct?: number | null; shares?: number | null }[];
  net_debt: { before?: number | null; after?: number | null; as_of_before?: string | null; as_of_after?: string | null;
    change_pct?: number | null; material?: boolean } | null;
  discount: { before?: number[] | null; after?: number[] | null; shift?: number | null; material?: boolean } | null;
  value: { before?: number | null; after?: number | null; currency?: string | null; change_pct?: number | null } | null;
  derivation?: string;
  material?: boolean;
}
/** A captive-finance input change the steward proposes (kind "captive_input_update"): old vs new figures. */
export interface CaptiveDiff {
  ticker: string; arm?: string | null; currency?: string | null;
  as_of_before?: string | null; as_of_after?: string | null;
  rows: { label: string; before?: number | null; after?: number | null; change_pct?: number | null;
    unit: 'money' | 'ratio' | 'rate' }[];
  source?: string | null; source_url?: string | null; where?: string | null; fx_source?: string | null;
  checks?: string[]; version_before?: number | string | null;
}
/** A route the routing review proposes (kind "routing_update", 2026-12-15): which lessons fired, now vs suggested. */
export interface RoutingSuggestion {
  sector?: string | null; profile?: string | null; subcohort?: string | null; basis?: string | null;
}
export interface StewardProposal {
  id: string; created_at: string; ticker: string; kind: string; status: string;
  causes: { code: string; why: string; template_version?: number; diff?: TemplateDiff;
    captive_version?: number; captive?: CaptiveDiff;
    routing_version?: number; signals?: { lesson: string; detail: string }[];
    current?: RoutingSuggestion & { label?: string | null }; suggested?: RoutingSuggestion }[] | null;
  before: { iv?: number | null; target?: number | null; spot?: number | null; currency?: string | null; profile?: string | null; run_at?: string | null;
    template_version?: number | string | null; built_as_of?: string | null;
    as_of?: string | null; tangible_equity?: number | null; net_debt?: number | null; input_version?: number | string | null } | null;
  after: { iv?: number | null; target?: number | null; target_move?: number | null; review?: boolean; currency?: string | null;
    accepted_version?: number | null; revalue_error?: string | null } | null;
  decided_at: string | null; decided_by: string | null; note: string | null; run_id: string | null;
}
export interface StewardIssue {
  fingerprint: string; kind: string; ticker: string | null; title: string; severity: string;
  first_seen: string; last_seen: string; seen_count: number; regressions: number;
}
export interface ReviewHold { ticker: string; reason: string; created_at: string }
export interface StewardOverview {
  digest: Record<string, unknown> | null; digest_text: string | null;
  pending: StewardProposal[]; running: StewardProposal[]; decided: StewardProposal[];
  issues: StewardIssue[]; holds: ReviewHold[];
}

const _ownerJson = (method: string, body?: unknown): RequestInit => ({
  method, headers: { 'Content-Type': 'application/json', ..._authHeaders() }, body: body === undefined ? undefined : JSON.stringify(body),
});

export function getStewardOverview(): Promise<StewardOverview> {
  return fetchJson(`${BASE}/owner/steward`, { headers: _authHeaders() });
}
export function runStewardPass(): Promise<{ digest_text: string }> {
  return fetchJson(`${BASE}/owner/steward/run`, _ownerJson('POST'));
}
/** Covered universe builder pass now (owner, 2026-12-03): system runs, no credit. max overrides the per-pass cap. */
export function runCoveredBuild(max?: number, tickers?: string[]):
    Promise<{ enabled: boolean; error?: string; enqueued: { ticker: string; reason: string }[]; skipped: { ticker: string; why: string }[] }> {
  return fetchJson(`${BASE}/owner/covered/build`, _ownerJson('POST', { max: max ?? null, tickers: tickers ?? null }));
}
export function approveStewardProposal(id: string, note = '', revalue = false):
    Promise<{ status: string; run_id?: string | null; accepted_version?: number; revalue_error?: string }> {
  return fetchJson(`${BASE}/owner/steward/proposals/${encodeURIComponent(id)}/approve`, _ownerJson('POST', { note, revalue }));
}
export function rejectStewardProposal(id: string, note: string): Promise<{ status: string }> {
  return fetchJson(`${BASE}/owner/steward/proposals/${encodeURIComponent(id)}/reject`, _ownerJson('POST', { note }));
}
export function settleStewardIssue(fp: string, note: string): Promise<{ status: string }> {
  return fetchJson(`${BASE}/owner/steward/issues/${encodeURIComponent(fp)}/settle`, _ownerJson('POST', { note }));
}
export function reopenStewardIssue(fp: string): Promise<{ status: string }> {
  return fetchJson(`${BASE}/owner/steward/issues/${encodeURIComponent(fp)}/reopen`, _ownerJson('POST'));
}
export function placeReviewHold(ticker: string, reason: string): Promise<ReviewHold> {
  return fetchJson(`${BASE}/owner/holds`, _ownerJson('POST', { ticker, reason }));
}
export function liftReviewHold(ticker: string, note = ''): Promise<{ active: boolean }> {
  return fetchJson(`${BASE}/owner/holds/${encodeURIComponent(ticker)}/lift`, _ownerJson('POST', { note }));
}
