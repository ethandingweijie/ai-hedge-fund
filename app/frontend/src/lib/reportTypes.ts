// ── Shared types for the analysis pipeline report ──────────────────────────

export interface MacroRegime {
  risk_appetite: string;
  rate_direction: string;
  dollar_trend: string;
  volatility_regime: string;
  recession_risk?: string;
}

export interface AgentSignal {
  signal: string;         // BUY | SELL | SHORT | HOLD
  conviction: number;     // 1-10
  time_horizon: string;
  price_target?: number;
  thesis_summary?: string;
  key_risks?: string[];
  cot_log?: string;
}

export interface AgentSignals {
  [agentKey: string]: {
    [ticker: string]: AgentSignal;
  };
}

export interface DebateResult {
  [ticker: string]: {
    triggered?: boolean;
    disagreement_core?: string;
    agent_a_rebuttal?: string;
    agent_b_rebuttal?: string;
    adjudication?: string;
    adjudicated_signal?: string;
    adjudicated_conviction?: number;
  };
}

export interface ScenarioCase {
  fair_value?: number;
  probability?: number;
  assumptions?: string;
  revenue_growth?: number;
  margin?: number;
  multiple?: number;
}

export interface ScenarioReconciliation {
  current_price?: number;
  blended_iv?: number;
  expected_value?: number;
  '12m_price_target'?: number;
  upside_to_pt_pct?: number;
  upside_to_iv_pct?: number;
  bear_iv?: number;
  downside_to_bear_pct?: number;
  skew_ratio?: number;
}

export interface ScenarioAnalysis {
  bull?: ScenarioCase;
  base?: ScenarioCase;
  bear?: ScenarioCase;
  expected_value?: number;
  current_price?: number;
  upside_pct?: number;
  // 12-month forward-multiple price target (different from long-term EV)
  '12m_price_target'?: number;
  '12m_targets_by_scenario'?: { bear?: number; base?: number; bull?: number };
  '12m_pt_method'?: string;
  reconciliation?: ScenarioReconciliation;
  ev_arithmetic_flag?: string;
}

export interface PowerLawAnalysis {
  score?: number;
  total_score?: number;
  scale_economies?: number;
  scale_economies_note?: string;
  scale_economies_concern?: string;
  network_effects?: number;
  network_effects_note?: string;
  network_effects_concern?: string;
  winner_take_most?: number;
  winner_take_most_note?: string;
  winner_take_most_concern?: string;
  switching_costs?: number;
  switching_costs_note?: string;
  switching_costs_concern?: string;
  data_ip_moat?: number;
  data_ip_moat_note?: string;
  data_ip_moat_concern?: string;
  interpretation?: string;
  multiple_implication?: string;
}

export interface ValueTrapCheck {
  rating?: 'RED' | 'AMBER' | 'GREEN' | 'NOT ASSESSED';
  /** The backend emits `status`; `rating` is the legacy name. */
  status?: 'RED' | 'AMBER' | 'GREEN' | 'NOT ASSESSED';
  evidence?: string;  // backend field name
  detail?: string;    // legacy alias
}

export interface ValueTrapAnalysis {
  dividend_sustainability?: ValueTrapCheck;
  structural_decline?: ValueTrapCheck;
  earnings_cash_mismatch?: ValueTrapCheck;
  /** Backend key (the frontend's earnings_cash_mismatch never matched it). */
  earnings_cashflow_mismatch?: ValueTrapCheck;
  insider_behaviour?: ValueTrapCheck;
  balance_sheet?: ValueTrapCheck;
  /** Backend key; since 2026-11-27 the deterministic check (risk_metrics.py). */
  balance_sheet_deterioration?: ValueTrapCheck;
  verdict?: string;          // "TRAP RISK HIGH" | "TRAP RISK MEDIUM" | "TRAP RISK LOW"
  overall_verdict?: string;  // legacy field name used by older pipeline runs
}

export interface DcfCase {
  intrinsic_value?: number;
  growth_rate?: number;
  margin_direction?: string;
  risk_flag?: string;
  terminal_value?: number;
  // Per-scenario per-method IV table (key = method name, value = $ per share)
  method_iv_table?: Record<string, number>;
  // Profile weights list — [{name, weight}] for method-weight columns
  profile_weights?: Array<{ name: string; weight: number }>;
  // The weight each leg actually carried in the blend (sums to 1).
  effective_weights?: Array<{ method: string; value_key: string; bucket: string; weight: number }>;
  methods_used?: string[];
  /** The basis a leg priced on, keyed by leg (dcf_agent `leg_notes`): the memory
   *  "P/E (norm)" leg's through-cycle P/E and its derivation (owner, 2026-12-01). */
  leg_notes?: Record<string, string> | null;
  forward_flags?: string[];
  // FX conversion metadata (populated when financials are not in USD)
  reported_currency?: string;
  fx_rate?: number;
  fx_note?: string;
  // Per-scenario terminal-value inputs (src/agents/analysis/dcf_agent.py,
  // `scenario_results[scenario]`) — already sent by the backend, previously
  // untyped/unused by the frontend.
  tgr?: number;                    // terminal growth rate used for this scenario
  fcf_margin_start?: number;       // Year-1 FCF margin assumption
  margin_delta_absolute?: number;  // ONE-SHOT FCF-margin shift applied Yr 1 and held to Yr 10
  /** @deprecated Misnomer for `margin_delta_absolute`; it never was an annual
   *  drift. Still emitted by the backend and the only key archived runs carry,
   *  so read it as a fallback. Do not scale by year. */
  margin_delta_per_year?: number;
  tv_pct?: number;                 // terminal value as a fraction of total intrinsic value
  /** Per-leg inputs the blend used (dcf_agent `leg_inputs`). Only the DCF
   *  projection is typed here — read via lib/dcfAssumptions.ts. */
  leg_inputs?: {
    DCF?: {
      growth_schedule?: number[] | null;
      projection_rows?: Array<{
        year_label?: string;
        growth_pct?: number | null;
        fcf_margin?: number | null;
      }> | null;
    } | null;
    [leg: string]: unknown;
  } | null;
}

// ── REIT-specific breakdown ────────────────────────────────────────────────
// Emitted by dcf_agent.py (src/agents/analysis/dcf_agent.py) for tickers in
// sector in {"RealEstate","REIT"} or profile_name contains "REIT".
// Every field is either a real number or null/undefined — the UI hides the
// sub-panel when the specific field is missing. Research-sourced fields
// (occupancy, WALE, subtype_mix, geographic_mix) are optional; derivable
// fields (nav_per_share, gross_asset_value) are always present when the
// underlying ingredients are.
export interface ReitBreakdown {
  subtype?: string;                 // e.g. "data_center", "retail", "industrial"
  // Absolute figures (for NAV Bridge + audit)
  ffo?: number | null;
  affo?: number | null;
  noi?: number | null;
  normalized_maintenance_capex?: number | null;
  maint_capex_pct?: number | null;
  total_debt?: number | null;
  cash?: number | null;
  shares?: number | null;
  // Per-share figures
  ffo_per_share?: number | null;
  affo_per_share?: number | null;
  dps?: number | null;
  // Multiples used
  cap_rate_used?: number | null;
  cap_rate_peer?: number | null;
  p_ffo_peer?: number | null;
  p_affo_peer?: number | null;
  // Research overrides (LLM-extracted from deep research)
  occupancy_rate?: number | null;
  wale_years?: number | null;
  leverage_ratio_research?: number | null;
  subtype_mix?: Record<string, number> | null;
  geographic_mix?: Record<string, number> | null;
  research_evidence?: string | null;
  // Pre-computed NAV bridge components (verification / display convenience;
  // the frontend also recomputes these from the raw inputs for transparency)
  gross_asset_value?: number | null;
  nav_total?: number | null;
  nav_per_share?: number | null;
  /** The NAV leg the blend used (2026-09-27); null = no NAV leg carries weight, no NAV headline. */
  nav_method?: string | null;
  nav_weight?: number | null;
  // Historical series for CLINT-style time-series bar charts
  npi_history?: Array<{ period: string; value: number | null }>;
  dpu_history?: Array<{ period: string; value: number | null }>;
}

// ── Bank-specific breakdown ────────────────────────────────────────────────
// Emitted by dcf_agent.py for any ticker where sector == "Financials" AND
// profile_name is in _BANK_PROFILE_CALIBRATION (Money Center Bank, Regional
// Bank, Investment Bank, Asset Manager, Mortgage/GSE, Insurance, FinTech,
// EM Bank, Money Center Bank (SG), etc.). Every field is either a real
// number or null — the UI gates tile-by-tile to gracefully degrade when a
// source is missing (FMP rolls bank line items into generic buckets;
// yfinance SGX coverage misses interest_income on some years).
export interface BankBreakdown {
  profile?: string;                 // e.g. "Money Center Bank"
  // Profile calibration constants (for threshold color-coding on the UI)
  coe?: number | null;
  target_roe?: number | null;
  target_cet1?: number | null;
  fade_years?: number | null;
  // Core latest-year ratios
  roe?: number | null;
  roa?: number | null;
  nim?: number | null;
  efficiency_ratio?: number | null;   // Cost / Income Ratio
  credit_cost_ratio?: number | null;
  tbv_per_share?: number | null;
  bvps?: number | null;
  total_equity?: number | null;
  total_assets?: number | null;
  // Realised return on TANGIBLE equity, and its gap to the RoTE actually
  // being valued (ggm_roe). Wide gaps mean the multiple rests on guidance
  // the filings do not yet show.
  rote?: number | null;
  rote_divergence_bps?: number | null;
  // P/TBV-based Fair Value (Gordon-growth identity)
  fair_p_tbv?: number | null;
  fair_value_per_share?: number | null;
  /** The leg behind the fair-value headline (GGM (P/B)) and its blend weight (2026-09-27). */
  fair_value_method?: string | null;
  fair_value_weight?: number | null;
  // True when this profile's method set deliberately excludes P/TBV (SG
  // money-center banks: GGM P/B supersedes it and they carry no goodwill).
  // The panel then drops the fair-value headline but keeps the book and
  // capital stats.
  ptbv_excluded?: boolean | null;
  primary_anchor?: string | null;
  // Gordon Growth inputs behind fair_p_tbv = (ROE − g) / (CoE − g).
  // ggm_provenance names the source of each input (research / broker /
  // profile) so the card can show where the assumptions came from.
  ggm_terminal_growth?: number | null;
  ggm_roe?: number | null;
  ggm_coe?: number | null;
  ggm_provenance?: string[] | null;
  ggm_source?: string | null;
  // Capital adequacy
  cet1_ratio?: number | null;
  cet1_buffer_bps?: number | null;
  cet1_surplus_usd?: number | null;
  // Capital return
  dividend_yield?: number | null;
  buyback_yield?: number | null;
  total_payout_ratio?: number | null;
  dps?: number | null;
  buybacks_usd?: number | null;
  // Research-sourced (nullable — only present on fresh runs with deep research)
  npl_ratio?: number | null;
  npl_coverage_ratio?: number | null;
  net_charge_offs_pct?: number | null;
  management_overlays_bn?: number | null;
  nim_rate_sensitivity_bps?: number | null;
  loan_growth_yoy?: number | null;
  deposit_growth_yoy?: number | null;
  loan_to_deposit_ratio?: number | null;
  forward_loan_growth_guidance?: string | null;
  forward_nim_guidance?: string | null;
  research_evidence?: string | null;
  // 5y history arrays (CLINT-style bar charts)
  roe_history?: Array<{ period: string; value: number | null }>;
  nim_history?: Array<{ period: string; value: number | null }>;
  bvps_history?: Array<{ period: string; value: number | null }>;
  ppop_history?: Array<{ period: string; value: number | null }>;
  cir_history?: Array<{ period: string; value: number | null }>;
  loans_history?: Array<{ period: string; value: number | null }>;
}

// ── Biopharma — pipeline asset schema (emitted today by _extract_pipeline_assets) ──
// Source: src/agents/industry/deep_research.py  `_extract_pipeline_assets`
// Propagated via state["data"]["pipeline_assets"][ticker] → RunResult.data.pipeline_assets
export interface BiopharmaPipelineAsset {
  name: string;
  phase?: string;                    // "preclinical" | "Ph1" | "Ph2" | "Ph3" | "Filed" | "Approved"
  peak_sales_usd?: number | null;    // raw $ (backend `_extract_pipeline_assets` field)
  peak_sales_bn?: number | null;     // $ billions (legacy field; peakBn() falls back to peak_sales_usd/1e9)
  launch_year?: number | null;
  indication?: string | null;
  therapeutic_area?: string | null;  // oncology | cns | rare | metabolic | cv | immunology | infectious_disease | other
  partner?: string | null;           // e.g. "MRK" for mRNA-4157
  evidence?: string | null;          // ≤300 char source citation
}

// ── Tech / SaaS metrics extractor output ─────────────────────────────────────
// Source: src/agents/industry/deep_research.py  `_extract_saas_metrics`
// Propagated via state["data"]["saas_metrics"][ticker] → RunResult.data.saas_metrics
// All fields are decimals (0.80-1.50 for NRR = 80%-150%) except months / raw
// scores. Fields are individually optional — tiles gate on presence.
export interface SaasMetrics {
  nrr_pct?: number | null;                // 0.80–1.50 (e.g. 1.26 = 126% NRR)
  gross_retention_pct?: number | null;    // 0.80–1.00
  cac_payback_months?: number | null;
  ltv_cac_ratio?: number | null;
  rule_of_40_score?: number | null;       // numeric score (growth % + FCF margin %)
  magic_number?: number | null;
  rpo_growth_yoy?: number | null;         // −0.20 to 0.80
  billings_growth_yoy?: number | null;
  evidence?: string | null;
}

// ── GS-style SOTP breakdown (Tier 1 report package) ─────────────────────────
// ── Guidance → estimates (owner, 2026-10-03) ─────────────────────────────────
// Built by deep research section 2G → deep_research._extract_guidance_estimates
// (a thinking pass on the research model), consumed by dcf_agent's guidance
// channel (years 1–E of each scenario's growth) and published at
// dcf_range[ticker].guidance_estimates by _guidance_estimates_payload.
export interface GuidanceRange { low?: number | null; mid?: number | null; high?: number | null }
export interface GuidanceAmountRange extends GuidanceRange { currency?: string | null; scale?: string | null }
export interface GuidanceScenarioRow {
  revenue_growth_fy1?: number | null;
  revenue_growth_fy2?: number | null;
  ebitda_margin_fy1?: number | null;
  ebitda_margin_fy2?: number | null;
  eps_fy1?: number | null;
  eps_fy2?: number | null;
}
export interface GuidanceEstimates {
  as_of?: string | null;
  fiscal_year_1?: string | null;
  fiscal_year_2?: string | null;
  guidance: {
    revenue_growth?: GuidanceRange | null;
    revenue?: GuidanceAmountRange | null;
    ebitda_margin?: GuidanceRange | null;
    eps?: GuidanceAmountRange | null;
    basis?: string | null;
    status?: string | null;
    quote?: string | null;
    source?: string | null;
    /** Owner D4 (2026-12-01): the TDnet 決算短信 forecast's extra lines and link (status "filed"). */
    operating_income?: GuidanceAmountRange | null;
    operating_margin?: GuidanceRange | null;
    net_income?: GuidanceAmountRange | null;
    dps?: GuidanceAmountRange | null;
    url?: string | null;
    pdf_url?: string | null;
    revised?: boolean | null;
  };
  consensus: {
    revenue_growth_fy1?: number | null; eps_fy1?: number | null; as_of?: string | null; source?: string | null;
    /** A quoted "EPS" rejected as a growth rate (V: 0.12); shown as "—" with this note. */
    eps_fy1_note?: string | null; eps_fy1_rejected?: number | null;
  };
  guidance_vs_consensus_pct?: number | null;
  track_record?: string | null;
  estimates: Record<string, GuidanceScenarioRow>;
  rationale?: string | null;
  confidence?: 'HIGH' | 'MEDIUM' | 'LOW' | string | null;
  citations?: string[];
  model?: string | null;
  /** True when the base DCF's years 1–E ran on these estimates. */
  applied: boolean;
  not_applied_reason?: string | null;
  channel?: {
    explicit?: number[];
    explicit_years?: number;
    fade_years?: number;
    engine_year1?: number | null;
    schedule?: number[];
    confidence?: string | null;
    source?: string | null;
  } | null;
  /** Owner, 2026-12-01: how the base estimate's margin and EPS reached DCF years 1-2, or why not. */
  margin_carry?: GuidanceMarginCarry | null;
  /** Scope gate (owner, 2026-12-01): the research's own estimates, NOT applied; `estimates` are the street's. */
  research_estimates?: Record<string, GuidanceScenarioRow> | null;
  research_confidence?: string | null;
  scope_gate?: { research_growth_fy1?: number; street_growth_fy1?: number; diff?: number; ratio?: number | null; analysts?: number; rule?: string } | null;
  street_fallback?: { applied?: boolean; available?: boolean; source?: string | null; analysts?: number | null; fy1_period?: string | null; currency?: string | null } | null;
  scope_checks?: { check: string; ok: boolean; detail: string; acted?: string }[] | null;
  /** Owner D4 (2026-12-01): the company's filed full-year forecast (TDnet 決算短信) the guidance was replaced with. */
  filed_forecast?: {
    fy_end?: string | null; revenue?: number | null; operating_income?: number | null; net_income?: number | null;
    eps?: number | null; dps?: number | null; operating_margin?: number | null; revenue_growth?: number | null;
    revenue_growth_note?: string | null; basis?: string | null; filing_date?: string | null; url?: string | null;
    source?: string | null; revised?: boolean | null; replaced_guidance_source?: string | null; anchored?: string | null;
  } | null;
}

export interface GuidanceMarginCarry {
  carried: boolean;
  reason?: string | null;
  margin_source?: string | null;
  years?: { year: number; fy: string; basis: string; estimate: number; ebit_margin: number; model_ebit_margin?: number | null }[];
  eps?: { year: number; fy: string; estimate: number; model: number; gap?: number | null; basis?: string | null }[];
}

export interface GuidanceForecastRow {
  year: number; revenue: number; growth: number; ebit_margin: number; ebit: number; net_income: number;
  eps?: number | null; ufcf: number; fcf_margin: number; capex?: number; capex_growth?: number; delta_nwc?: number;
  phase: 'guided' | 'fade' | 'steady' | string;
}
export interface GuidanceForecastInvariant { id: number; name: string; ok: boolean | null; detail: string }
export interface GuidanceForecast {
  scenario: string; archetype: string; archetype_name: string; horizon_years: number; fade_years: number;
  margin_source: string; margin_start: number; margin_target: number;
  deconstruction: Record<string, number | string | null>;
  flags: string[];
  history: Record<string, number | string | null>;
  rows: GuidanceForecastRow[];
  growth_schedule: number[]; fcf_margin_schedule: number[];
  terminal: { tgr: number; wacc: number; roic_terminal: number; reinvestment_rate: number | null; implied_exit_ev_ebitda: number | null; peer_ev_ebitda_median: number | null };
  invariants: GuidanceForecastInvariant[];
  target?: { metric: string; year_index: number; target_year: string; value: number; unit?: string | null; basis?: string | null; source?: string | null } | null;
  // Owner, 2026-10-03 (interactive agent): how the estimate was built, the inputs it ran on, and
  // the user override in force, if any.
  archetype_reason?: string | null;
  steps?: GuidanceForecastStep[];
  inputs?: ForecastInputs | null;
  overrides_applied?: Record<string, number> | null;
  override?: EstimateOverrideMeta | null;
}
export interface GuidanceForecastStep { n: number; title: string; detail: string }
export interface ForecastInputs {
  wacc?: number | null; tgr?: number | null; shares?: number | null; net_debt?: number | null; spot?: number | null;
  peer_ev_ebitda?: number | null; market_growth?: number | null; profile_name?: string | null; sector?: string | null;
  fcf_margin_base?: number | null; engine_growth_path?: number[] | null;
}
/** dcf_range[ticker].forecast_context: what the page rebuilds estimates from (dcf_agent, 2026-10-03). */
export interface ForecastContext {
  history: Record<string, number | string | null>;
  inputs: ForecastInputs;
  /** The three-statement model's inputs (owner, 2026-10-03). */
  opening_balance_sheet?: Record<string, number | string | null> | null;
  statement_assumptions?: Record<string, { value?: number | string | null; source?: string; needed_for?: string }> | null;
  statements_family_ok?: boolean;
  /** The bank / insurer earnings-and-capital model's inputs (step three, 2026-10-03). */
  bank_model?: { kind?: 'bank' | 'insurer' | string; opening?: Record<string, unknown>; assumptions?: Record<string, { value?: number | string | string[] | null; source?: string; needed_for?: string }> } | null;
  fiscal_year_1?: string | null;
  fiscal_year_2?: string | null;
}
/** The user's estimate overrides, in the shape estimate_override_service accepts. */
export interface EstimateOverrides {
  shared?: Partial<Record<'fade_years' | 'tax_rate' | 'capex_alpha' | 'nwc_intensity' | 'terminal_roic' | 'wacc' | 'tgr' | 'gross_margin' | 'sbc_pct' | 'interest_rate' | 'payout_ratio' | 'buyback_annual'
    | 'bank_loan_growth' | 'bank_nim' | 'bank_fee_growth' | 'bank_cost_to_income' | 'bank_credit_cost_bps' | 'bank_cet1_target' | 'ins_premium_growth' | 'ins_combined_ratio' | 'ins_investment_yield', number>>;
  scenarios?: Partial<Record<'bear' | 'base' | 'bull', Partial<GuidanceScenarioRow>>>;
  medium_term_target?: { metric: string; target_year: string; low?: number | null; mid?: number | null; high?: number | null; unit?: string | null } | Record<string, never> | null;
  rationale?: string;
}
export interface EstimateFigures { intrinsic_value?: number | null; dcf_value?: number | null; target?: number | null; '12m_price_target'?: number | null; expected_value?: number | null }
export interface EstimateOverrideMeta {
  id?: string | null; note?: string | null; created_at?: string | null; fields?: string[]; overrides?: EstimateOverrides | null;
  before?: EstimateFigures | null; after?: EstimateFigures | null;
}
export interface EstimateLegChange {
  metric: string; metric_before: number; metric_after: number; multiple: number; value_before: number | null; value_after: number; basis: string;
}
export interface EstimateScenarioResult {
  skipped: string | null; note?: string | null; dcf_weight: number;
  legs?: Record<string, EstimateLegChange>;
  forecast: GuidanceForecast | null;
  dcf: { value: number | null; pv_fcf_per_share: number; pv_tv_per_share: number; growth_schedule: number[]; margin_schedule: number[]; wacc: number; tgr: number } | null;
  intrinsic_value: number | null; target: number | null;
  before: { intrinsic_value: number | null; dcf_value: number | null; target: number | null };
}
/** POST /analysis/runs/{id}/estimates/preview and the `result` of a save. */
export interface EstimateRecompute {
  ticker: string; overrides: EstimateOverrides; fields: string[]; spot: number | null; capture: number | null;
  probabilities: Record<string, number>;
  scenarios: Record<'bear' | 'base' | 'bull', EstimateScenarioResult>;
  before: EstimateFigures; after: EstimateFigures; computed_at: string;
}
export interface EstimateAskResponse {
  answer: string; proposal: EstimateOverrides | null; proposal_valid: boolean; proposal_error: string | null; model: string;
  /** Brief footnotes the answer drew on (the [n] markers are stripped from `answer`). */
  sources?: { n: number | string; name: string; date?: string | null; url?: string | null }[];
}

// Emitted by src/agents/analysis/sotp_report_extras.build_sotp_breakdown at
// dcf_range[ticker].sotp_breakdown; null/absent for tickers without SOTP
// assumptions. Frontend gates on `dcfRange?.sotp_breakdown`.
export interface SotpRow {
  name: string;
  revenue_fwd?: number | null;
  ebit?: number | null;
  method?: string;
  multiple?: number | null;
  value?: number | null;
  implied_evrev?: number | null;
  rationale?: string;
  value_split_pct?: number | null;
}

export interface SotpFwdEstimate {
  period_end?: string;
  revenue?: number | null;
  ebit?: number | null;
  ebitda?: number | null;
  net_income?: number | null;
  source?: string;
}

export interface SotpElasticity {
  label: string;
  segment?: string | null;
  parameter?: string;
  base_value?: number | null;
  impact_per_share?: number | null;
  impact_pct?: number | null;
  elasticity?: number | null;
}

export interface SotpRevision {
  item: string;
  section?: string;
  old?: number | string | null;
  new?: number | string | null;
  delta_pct?: number | null;
}

export interface SotpScenario {
  per_share?: number | null;
  per_share_reporting?: number | null;
  applied?: string[];
}

export interface SotpAdjustment {
  label: string;
  amount: number;
}

export interface SotpBreakdown {
  /** The SOTP leg's weight in the blend -- only published when it carries one (2026-09-27). */
  weight?: number | null;
  /** Which SOTP leg this is: analyst, segments, look-through, published, FRE + carry (2026-10-03: one format). */
  method?: string;
  /** Column labels per leg: "Fwd Rev" / "EBIT" for the analyst table, "Revenue" / "EBITDA (est.)" for segments. */
  revenue_label?: string | null;
  earnings_label?: string | null;
  /** Bridge lines between the parts and NAV (growth premium, minority interest, corporate cost). */
  adjustments?: SotpAdjustment[] | null;
  reminders?: string[] | null;
  basis_note?: string | null;
  sentence?: string;
  reporting_currency?: string;
  rows?: SotpRow[];
  segment_value?: number | null;
  associates?: number | null;
  net_cash?: number | null;
  nav?: number | null;
  holdco_discount_pct?: number | null;
  holdco_discount?: number | null;
  final?: number | null;
  per_share?: number | null;
  per_share_reporting?: number | null;
  shares?: number | null;
  fx_to_reporting?: number | null;
  forward_estimates?: SotpFwdEstimate[];
  elasticities?: SotpElasticity[];
  scenarios?: Partial<Record<'bear' | 'bull', SotpScenario>>;
  snapshot?: Record<string, unknown> | null;
  revisions?: SotpRevision[];
  revisions_prev_run_at?: string;
  multiple_basis?: {
    summary?: string | null;
    jurisdiction?: { value?: number | null; basis?: string | null } | null;
    divergence_flags?: string[];
    segments?: Record<string, Record<string, unknown>>;
  } | null;
  sources?: Record<string, unknown>;
  confidence?: Record<string, unknown>;
  data_limitations?: string;
  /** Owner, 2026-12-02: a cross-check (weight 0), never a blend leg -- the profit-based segment SOTP. */
  cross_check?: boolean;
  /** The current-market derivation of each segment multiple (basket, members, median). */
  derivation?: SotpDerivation[] | null;
  vs_intrinsic_value?: number | null;
  complete?: boolean;
}

export interface SotpDerivation {
  segment: string;
  basket?: string | null;
  field: string;
  median: number;
  peer_count?: number | null;
  members?: { symbol?: string | null; name?: string | null; value?: number | null }[];
  trimmed?: (string | null)[];
}

// ── Tier 2.6: past-run PT track record (GS-style accountability strip) ──────
export interface PtHistoryPoint {
  run_at?: string;
  intrinsic_value?: number | null;
  price_target?: number | null;
  decision_pt?: number | null;
  price_at_run?: number | null;
  action?: string | null;
}

// ── M1 recency loop: prior report recap + freshness delta ────────────────────
// Emitted by src/pipeline.py phases 2.8/2.9 (data.prior_recap / data.freshness_delta,
// per-ticker dicts). Absent on first-ever runs for a ticker.
export interface PriorRecapJson {
  final_action?: string | null;
  price_target?: number | null;
  stop_loss?: number | null;
  entry_range?: Array<number | null>;
  position_size_pct?: number | null;
  time_horizon?: string | null;
  rationale?: string | null;
  price_at_run?: number | null;
  dcf_base_iv?: number | null;
  dcf_bear_iv?: number | null;
  dcf_bull_iv?: number | null;
  dcf_wacc?: number | null;
  power_law_score?: number | null;
  value_trap_verdict?: string | null;
  ev_upside_pct?: number | null;
  assumptions?: string[];
  catalysts?: string[];
  risks?: string[];
  llm_used?: boolean;
  /** The prior report's research rating label ("Underweight"), when it had one. */
  rating_label?: string | null;
}

export interface PriorRecap {
  run_id?: string;
  run_at?: string;
  age_days?: number;
  price_at_run?: number | null;
  final_action?: string | null;
  signal_score?: number | null;
  recap_text?: string;
  recap_json?: PriorRecapJson;
}

export interface FreshnessDeltaEvent {
  headline?: string;
  date?: string;
  relevance?: string;
}

export interface FreshnessDelta {
  material?: boolean | null;      // null = check unavailable
  events?: FreshnessDeltaEvent[];
  verdict?: string;
  based_on_run?: string | null;
  prior_run_at?: string | null;
}

/** Versions that produced a run (src/memory/report_change.model_stamp, owner 2026-12-16). */
export interface ModelStamp {
  build?: string | null;
  engine?: string | number | null;
  constants?: string | null;
  calibration?: string | null;
  pt_calibration?: string | null;
  profile?: string | null;
  routing?: string | null;
  stamped_at?: string | null;
}

/** What moved since the ticker's previous report, and why (src/memory/report_change.build). */
export interface SinceLastReport {
  prev_run_id?: string | null;
  prev_run_at?: string | null;
  cur_run_at?: string | null;
  iv_prev?: number | null;
  iv_cur?: number | null;
  iv_move?: number | null;
  target_move?: number | null;
  target_bridge?: {
    target_prev: number; target_cur: number; change: number;
    from_value: number; from_price: number; from_capture: number; capture: number;
  } | null;
  drivers: { kind: 'model' | 'company' | 'market'; label: string }[];
  headline: 'unchanged' | 'model' | 'company' | 'model_and_company' | 'market' | 'unexplained';
  changelog: { id: string; date: string; kind: 'method' | 'correction'; title?: string | null }[];
  prev_model?: ModelStamp | null;
  note?: string;
}

export interface DcfRange {
  model_stamp?: ModelStamp;
  since_last_report?: SinceLastReport;
  bull?: DcfCase;
  base?: DcfCase;
  bear?: DcfCase;
  wacc?: number;
  shares_outstanding?: number;
  revenue_base?: number;
  fcf_margin_base?: number;
  // 12m forward-multiple targets per scenario (from DCF agent)
  '12m_targets'?: { bear?: number | null; base?: number | null; bull?: number | null };
  // Wall Street analyst consensus 12m PT (FMP /stable/price-target-consensus).
  // null when ticker is HK/SG (FMP n/a) or when fetch fails. Used by V2 hero
  // card to render "vs Wall St $XXX" sanity line below the model PT.
  /** Present on runs since 2026-09-21. `unrated` = no IV, target or rating published. */
  rating_state?: RatingState | null;
  consensus_pt?: {
    high?:      number | null;
    low?:       number | null;
    consensus?: number | null;
    median?:    number | null;
  } | null;
  net_debt?: number;
  anchor_method?: string;
  profile?: string;
  reit_breakdown?: ReitBreakdown | null;
  bank_breakdown?: BankBreakdown | null;
  sotp_breakdown?: SotpBreakdown | null;
  /** Owner, 2026-12-02: the profit-based segment SOTP, published as a cross-check beside the blend (weight 0). */
  sotp_crosscheck?: SotpBreakdown | null;
  /** Management guidance → the model's bear/base/bull estimates and how the DCF used them
   *  (owner, 2026-10-03; dcf_agent._guidance_estimates_payload). GuidanceEstimatesPanel. */
  guidance_estimates?: GuidanceEstimates | null;
  /** The guidance-to-forecast table the DCF ran on (owner's five principles, 2026-10-03). */
  guidance_forecast?: GuidanceForecast | null;
  /** History ratios + leg inputs the page rebuilds estimates from (interactive agent, 2026-10-03). */
  forecast_context?: ForecastContext | null;
  /** The user's accepted estimate override in force on this run, applied on read. */
  estimate_override?: EstimateOverrideMeta | null;
  /** The bear and bull forecasts beside the base one (steps, rows, checks). */
  guidance_forecast_scenarios?: Partial<Record<'bear' | 'bull', GuidanceForecast>> | null;
  /** A user's earlier override carried into this run by the pipeline. */
  estimate_override_carried?: { run_id?: string | null; created_at?: string | null; note?: string | null; fields?: string[]; id?: string | null } | null;
  // Methodology-transparency fields — already emitted by
  // src/agents/analysis/dcf_agent.py (dcf_range[ticker] dict) but previously
  // untyped/unused on the frontend. See DcfMethodologyPanel.
  profile_rationale?: string;         // why this profile/method mix was chosen
  data_source?: 'guided' | 'analyst' | 'historical' | string;  // growth-rate provenance
  c_macro?: number;                   // macro confidence modifier; moves value only on the DCF fallback
  /** True when no profile resolved and the pure-DCF fallback priced the name. */
  profile_fallback_used?: boolean;
  calibration_error?: boolean;        // true when the DCF failed an internal sanity check
  calibration_note?: string;          // human-readable explanation when calibration_error is set
}

export interface RoutingDecision {
  sector?: string;
  raw_financials?: Record<string, unknown>;
  insider_summary?: string;
}

export interface RiskManagerOutput {
  [ticker: string]: {
    approved_position_size?: number;
    flags?: string[];
    notes?: string;
  };
}

// ═══════════════════════════════════════════════════════════════════════════
// Sector valuation card (Option B render). Built backend-side by
// `src/data/sector_kpi_framework.render_card_payload(profile_name, state, ticker)`
// and persisted in three places (per the persistence fix chain — see commits
// 1ac5490, 10ed937, d748ad4):
//   1. Pipeline return dict → web_runs.full_result_json (fresh runs)
//   2. _save_checkpoint partial_data → SSE progressive UI
//   3. ticker_signals.sector_card_json → archive (historical runs)
// Legacy sub-profiles (SaaS / REIT / Biopharma) intentionally omit this
// payload — the existing bespoke cards remain authoritative for them.
// ═══════════════════════════════════════════════════════════════════════════
export type SectorKpiAccent = 'blue' | 'green' | 'amber' | 'rose' | 'violet';
export type SectorKpiFormat =
  | 'pct'      // value is a 0–1 ratio, rendered × 100 (0.12 → "12.0%")
  | 'pct100'   // value already 0–100, rendered as-is ("12.0%")
  | 'bps'      // basis points, rendered "166 bps"
  | 'usd'      // absolute dollars, rendered "$N"
  | 'usd_b'    // value already in $billions, rendered "$N.NB"
  | 'x'        // multiple / ratio / score, rendered "N×"
  | 'int'      // count / duration, rendered as integer
  | 'string';  // opaque text rendered verbatim

export interface SectorKpi {
  key: string;
  label: string;
  value: number | string | null;
  format: SectorKpiFormat;
  decimals?: number | null;
  unit?: string | null;
  mandatory?: boolean;
  clamp_low?: number | null;
  clamp_high?: number | null;
}

export interface SectorKpiGroup {
  title: string;
  accent: SectorKpiAccent;
  kpis: SectorKpi[];
}

export interface SectorCardPayload {
  ticker: string;
  sector: string;
  profile_name: string;
  sub_profile?: string | null;
  anchor_methods: string[];
  groups: SectorKpiGroup[];
  source_priority?: string[];
}

/** data.report_disclosures[ticker] (src/utils/report_disclosures.py). Only the
 *  fields the web reads are typed; the PDF renders the rest. */
export interface ReportDisclosures {
  horizon?: string;
  as_of?: string | null;
  model?: string | null;
  data_sources?: string[];
  limitations?: string[];
  /** Plain-English degraded inputs for this run (research floor, missing
   *  statements, failed checks). Rendered by DataLimitationsBanner. */
  data_limitations?: string[];
  error?: string;
  [key: string]: unknown;
}

/** One partial FMP statement fetch (src/tools/api.py statement_gaps). */
export interface FmpDataGap {
  period: string;
  missing: string[];
}

export interface PipelineData {
  tickers?: string[];
  /** Disclosures + data limitations per ticker (owner, 2026-11-25). */
  report_disclosures?: Record<string, ReportDisclosures>;
  /** Partial FMP statement fetches during this run, per ticker. */
  fmp_data_gaps?: Record<string, FmpDataGap[]>;
  macro_regime?: MacroRegime;
  agent_weights?: Record<string, number>;
  routing_decision?: Record<string, RoutingDecision>;
  analyst_signals?: AgentSignals;
  industry_brief?: string;
  debate_result?: DebateResult;
  scenario_analysis?: Record<string, ScenarioAnalysis>;
  power_law_analysis?: Record<string, PowerLawAnalysis>;
  value_trap_analysis?: Record<string, ValueTrapAnalysis>;
  /** Owner, 2026-11-27: Balance sheet & risk card (src/agents/analysis/risk_metrics.py). */
  risk_metrics?: Record<string, RiskMetricsBlock>;
  dcf_range?: Record<string, DcfRange>;
  // Tier 2.6 — past-run PT track record per ticker (built at save time by
  // analysis_service._build_pt_history; oldest-first). Absent on the first
  // run for a ticker.
  price_target_history?: Record<string, PtHistoryPoint[]>;
  // M1 recency loop — recap of the previous report per ticker + freshness
  // delta (what materially changed since it). Absent on first-ever runs.
  prior_recap?: Record<string, PriorRecap>;
  freshness_delta?: Record<string, FreshnessDelta>;
  risk_manager_output?: RiskManagerOutput;
  // Deep research + citations
  deep_research_report?: string;
  deep_research_annotated?: string;   // report text with [n] markers inserted (no longer rendered; owner 2026-10-03)
  /** The brief's [n] citations resolved from the research notes (deep_research.resolve_brief_references). */
  industry_footnotes?: CitationRegistryEntry[];
  citation_registry?: CitationRegistryEntry[];
  /** P0-2 (owner, 2026-12-03): per-ticker source registry attached on read (src/utils/source_registry.py). */
  sources?: Record<string, SourceRegistry>;
  // Sector-specific valuation card (Option B). One entry per ticker; absent
  // for legacy sub-profiles (frontend gates on `sector_card?.[ticker]`).
  sector_card?: Record<string, SectorCardPayload>;
  // Card QA Agent audit (Phase 10.5 self-healing). One entry per ticker.
  // Surfaces in CardAuditBanner when severity >= warning. Absent on runs
  // that pre-date the QA agent landing.
  card_qa_audit?: Record<string, DdCardAudit>;
  card_qa_engine_error?: {
    exception_type: string;
    message: string;
    traceback?: string;
  } | null;
  // Per-ticker reason a dcf_range entry came back {} (e.g. "insufficient_history:
  // only_1_years_min_2") + the exception when the whole DCF engine crashed.
  // See DcfMethodologyPanel — surfaced so an empty valuation panel is
  // diagnosable instead of silently blank.
  dcf_skip_reasons?: Record<string, string>;
  dcf_engine_error?: {
    exception_type: string;
    message: string;
    traceback?: string;
  } | null;
  [key: string]: unknown;
}

// ── Card QA Agent (Phase 10.5 / src/agents/audit/) ────────────────────────
//
// Mirrors the Python persistence schema in src/agents/audit/card_qa_agent.py.
// Bump only when the Python schema's TOP-LEVEL shape changes — per-card
// schema versions are tracked separately in `qa_schema_versions`.

export interface DdCardAuditMetaCheck {
  passed: boolean;
  checks_run: string[];
  issues: string[];
  suggested_profile: string | null;
}

export interface DdCardAuditCardInspection {
  card: string;
  applies_when_passed: boolean;
  missing_mandatory: string[];
  missing_opportunistic: string[];
  judge_verdict: 'EXTRACTOR_DROPPED' | 'WRONG_PROFILE' | 'GENUINELY_ABSENT' | 'BUDGET_EXHAUSTED' | null;
  judge_reasoning: string | null;
  judge_evidence_quote: string | null;
  remediation_attempted: boolean;
  remediation_success: boolean | null;
}

export interface DdCardAuditRemediation {
  card: string;
  field: string;
  method: 'hinted_reextract';
  value_set: unknown;
}

export interface DdCardAuditFlag {
  card: string | null;     // null for meta_check flags
  field: string | null;
  reason: string;          // 'classification_likely_wrong' | 'wrong_profile_per_judge' |
                           // 'genuinely_absent_per_judge' | 'reextract_returned_not_found' |
                           // 'budget_exhausted_mid_run' | etc.
  context: string;
  evidence_quote: string;
  suggested_profile?: string | null;
}

export interface DdCardAudit {
  qa_version: string;
  qa_ran_at: string;
  qa_model: string;
  qa_schema_versions: Record<string, number>;
  meta_check: DdCardAuditMetaCheck | null;
  cards_inspected: DdCardAuditCardInspection[];
  auto_remediations: DdCardAuditRemediation[];
  human_review_flags: DdCardAuditFlag[];
  qa_cost_estimate_usd: number;
  qa_budget_hit: boolean;
}

// ── M2 D3: what the committee-free PM decided from ──────────────────────────
// Persisted by the portfolio manager as decision["decision_inputs"]; rendered
// by the "Decision inputs" card in both render paths.
export interface DecisionInputs {
  quantitative?: {
    band_action?: string;
    /** The executed decision (research_view.trade_action) and its rating label. */
    trade_action?: string | null;
    research_rating?: string | null;
    upside_to_iv_pct?: number | null;
    blended_iv?: number | null;
    expected_value?: number | null;
    price_target_12m?: number | null;
    ev_upside_pct?: number | null;
    vgpm_grades?: Record<string, string | null>;
    power_law_score?: number | null;
    trap_verdict?: string | null;
  };
  qualitative?: {
    research_tier?: string | null;
    digest_chars?: number;
    delta_material?: boolean | null;
    regulatory_watch?: string[];
    prior_catalysts?: string[];
  };
  gates?: string[];
  conviction?: { value?: number; notes?: string[] };
}

/** Research rating (src/decisions/ratings.py build_research_view). A view
 *  relative to a benchmark over 12 months; `trade_action` is its executable
 *  translation. Absent on runs before the rating layer and on runs with no
 *  12-month target. */
/** Why a valuation was withheld (dcf_range.rating_state, ratings.build_unrated_view). */
export interface UnratedReason {
  code?: 'pre_revenue' | 'no_valuation' | 'insufficient_methods' | 'input_required' | null;
  label?: string | null;
  reason?: string | null;
  weight_surviving?: number | null;
}

/** dcf_range[ticker].rating_state. "unrated" means the engine published NO
 *  intrinsic value, target or rating; `indicative_iv` is audit detail only and
 *  must never be rendered as a valuation. */
export interface RatingState extends UnratedReason {
  state: 'rated' | 'unrated';
  indicative_iv?: { bear?: number | null; base?: number | null; bull?: number | null } | null;
  note?: string | null;
}

/** D2 (owner, 2026-11-28): what the report stands on, disclosed beside the rating. */
export interface ResearchProvenance {
  research_as_of?: string | null;     // core research date
  research_tier?: string | null;
  news_from?: string | null;          // freshness check window
  news_to?: string | null;
  earnings_since_prior?: string | null;
}

/** Owner, 2026-12-02 (filing watcher): material filings made after the report, attached on read. */
export interface FilingWatchEvent {
  event_id: string; ticker: string; source: string; form?: string | null; title: string; url?: string | null;
  filed_at: string; severity?: 'high' | 'medium' | 'low' | null; direction?: string | null; drivers?: string[]; why?: string | null;
  /** Owner, 2026-12-05: 'news' = a material news event (a cluster of reputable reporting), not a regulatory filing. */
  kind?: 'news' | null;
  label?: string | null;
  sources?: { title?: string | null; url?: string | null; site?: string | null; published_at?: string | null }[];
  reputable_count?: number | null;
  item_count?: number | null;
}
export interface FilingWatch {
  since: string; count: number; highest: 'high' | 'medium'; events: FilingWatchEvent[];
  /** split of `count` (owner, 2026-12-05); absent on payloads attached before news events */
  filings?: number; news?: number;
}

/** D3 (owner, 2026-11-28): 'range' when the valuation methods disagree -- no single target is headlined. */
export interface Publication { mode: 'point' | 'range'; low?: number; high?: number; reason?: string }

export interface ResearchView {
  /** D8 (owner, 2026-11-28): tuned = owner-pinned sector profile; limited = general industry defaults. */
  coverage?: { level: 'tuned' | 'limited'; note?: string | null } | null;
  provenance?: ResearchProvenance | null;
  publication?: Publication | null;
  /** UNRATED is the absence of an opinion, not a fourth one: every figure
   *  below that depends on a target is then null. */
  research_rating: 'OVERWEIGHT' | 'NEUTRAL' | 'UNDERWEIGHT' | 'UNRATED';
  rating_label: string;              // "Overweight" … "Under Review" … "Unrated — pre-revenue"
  under_review: boolean;
  trade_action: 'BUY' | 'HOLD' | 'SELL';
  tactical_rating: string | null;
  structural_rating: string | null;
  benchmark: { code: string; name: string; market: string; expected_return: number; basis: string } | null;
  price: number | null;
  price_as_of: string | null;
  target_12m: number | null;
  intrinsic_value: number | null;
  capital_gain_12m: number | null;
  dividend_yield: number | null;
  dividend_known: boolean;
  projected_dps: number | null;
  tsr_12m: number | null;
  excess_return_bps: number | null;
  unrated?: UnratedReason | null;
  /** Owner, 2026-11-27: material news since the prior report -- folded into the
   *  estimates ('amended' / 'fresh') or not yet ('not_reflected', rating Under Review). */
  material_unreflected?: boolean;
  material_update?: { status: 'amended' | 'fresh' | 'not_reflected' | null; sentence: string } | null;
  filing_watch?: FilingWatch | null;
  callout: string;
  rating_definition: string;
  disclaimer: string;
  compliance: {
    status: 'clean' | 'explained_divergence' | 'under_review' | 'holdco_disclosure' | 'unrated';
    notes: string[];
  };
}

export interface RiskMetric {
  key: string;
  label: string;
  value?: number | null;
  /** Formatted value; null when the run did not have it (then `reason`). */
  display?: string | null;
  explain?: string;
  reason?: string;
  status?: 'RED' | 'AMBER' | 'GREEN' | null;
}

export interface RiskMetricsBlock {
  ticker?: string;
  is_bank?: boolean;
  currency?: string | null;
  latest_period?: string | null;
  metrics?: RiskMetric[];
  balance_sheet_check?: { status?: string; evidence?: string };
  /** One sentence naming each leverage/dilution metric past its threshold. */
  risk_line?: string | null;
}

export interface PortfolioDecision {
  action: string;        // BUY | SELL | SHORT | COVER | HOLD
  /** Computed sentences on what would make the rating or target wrong (PM, 2026-11-25). */
  risks_to_rating?: string[];
  position_size_pct?: number;
  entry_range?: [number, number];
  stop_loss?: number;
  price_target?: number;
  time_horizon?: string;
  rationale?: string;
  /** One bold line, at most 18 words, quantifying the catalyst (owner, 2026-10-03). */
  headline?: string;
  /** Owner, 2026-10-03: set by an estimate override applied on read; the agent's text is kept beside a rewrite. */
  price_target_override?: boolean;
  price_target_agent?: number | null;
  pm_regenerated_at?: string | null;
  rationale_agent?: string | null;
  headline_agent?: string | null;
  decision_inputs?: DecisionInputs;
  research_rating?: string | null;
  rating_label?: string | null;
  research_view?: ResearchView | null;
}

// ── VGPM Scorecard ─────────────────────────────────────────────────────────

export interface VgpmDimension {
  score: number;       // 0-100
  grade: string;       // A+ | A | A- | B+ | B | B- | C | D
  subs?: string[];     // sub-metric label strings
}

export interface VgpmResult {
  valuation?: VgpmDimension;
  growth?: VgpmDimension;
  profitability?: VgpmDimension;
  momentum?: VgpmDimension;
}

// ── Full run result ─────────────────────────────────────────────────────────

export interface RunResult {
  run_id: string;
  ticker: string;
  model_name?: string;
  run_at: string;
  data: PipelineData;
  decisions: Record<string, PortfolioDecision>;
  vgpm?: Record<string, VgpmResult>;
}

// ── History / list item ─────────────────────────────────────────────────────

export interface RunSummary {
  run_id: string;
  run_at: string;
  ticker: string;
  model_name?: string;
  regime?: string;
  sector?: string;
  final_action?: string;
  position_size_pct?: number;
  price_target?: number;
  stop_loss?: number;
  dcf_base_iv?: number;
  ev_upside_pct?: number;
  power_law_score?: number;
  value_trap_verdict?: string;
  vgpm_grades?: Record<string, string>;
}

export interface HistoryResponse {
  items: RunSummary[];
  total: number;
  page: number;
  page_size: number;
}

export interface ArchiveSummary {
  total_runs: number;
  sector_breakdown: Record<string, number>;
  action_breakdown: Record<string, number>;
}

// ── Screener ────────────────────────────────────────────────────────────────

export interface VgpmSummary {
  score: number;
  grade: string;
}

export interface ScreenerStock {
  symbol: string;
  companyName: string;
  sector: string;
  industry: string;
  marketCap: number | null;
  price: number | null;
  change_pct: number | null;
  volume: number | null;
  beta: number | null;
  exchange: string;
  country: string;
  vgpm: {
    valuation?:     VgpmSummary;
    growth?:        VgpmSummary;
    profitability?: VgpmSummary;
    momentum?:      VgpmSummary;
  } | null;
  vgpm_estimated: boolean;
  composite_score: number | null;
  /** Listing currency of price and marketCap (HK/SG rows: HKD, SGD, CNY, USD). */
  currency?: string;
  /** marketCap in USD; null when no FX rate was available. */
  marketCapUsd?: number | null;
  /** Screener themes the row belongs to (server-tagged: screener_ai.row_themes). */
  themes?: string[];
}

export interface ScreenerResponse {
  items: ScreenerStock[];
  /** Number of matching stocks in the whole universe (not just this page). */
  total: number;
  cached: boolean;
  /** US paging: offset of this page and whether another page exists. */
  offset?: number;
  limit?: number | null;
  has_more?: boolean;
  /** True when previous rows were served while a rebuild runs. */
  stale?: boolean;
  currency?: string;
}

export interface ScreenerQuote {
  price?: number;
  marketCap?: number;
  volume?: number;
  change_pct?: number | null;
  as_of?: string;
  stale?: boolean;
}

export interface ScreenerPricesResponse {
  quotes: Record<string, ScreenerQuote>;
  missing: string[];
  stale: string[];
  as_of: string;
}

// ── Watchlist ────────────────────────────────────────────────────────────────

export interface WatchlistItem {
  ticker:          string;
  companyName:     string;
  addedAt:         string;
  price:           number | null;
  change_pct:      number | null;
  vgpm: {
    valuation?:     VgpmSummary;
    growth?:        VgpmSummary;
    profitability?: VgpmSummary;
    momentum?:      VgpmSummary;
  } | null;
  composite_score: number | null;
}

// ── Citation registry ────────────────────────────────────────────────────────

export interface CitationRegistryEntry {
  ref_id: number;
  claim: string;
  source_name?: string;
  source_type?: string;   // "sec_filing" | "press_release" | "web" | "financial_data" | etc.
  date?: string;
  speaker?: string;
  quote?: string;         // verbatim cited text (used for inline [n] matching)
  url?: string;
  section?: string;
  verified?: boolean;
}

// ── Source registry (P0-2, owner 2026-12-03) ─────────────────────────────────
// Built on read by src/utils/source_registry.py: one deduplicated list per ticker and a map from the report's key
// numbers to the sources behind them. A field with no entry has no source: the UI shows no marker for it.

export type SourceType =
  | 'filing' | 'release' | 'transcript' | 'company_ir' | 'input'
  | 'data_api' | 'research' | 'search_result' | 'news';

export interface SourceItem {
  id: string;
  /** Display number, shared by the web markers, the Sources list and the PDF. */
  n: number;
  title: string;
  publisher?: string | null;
  type: SourceType | string;
  type_label?: string;
  date?: string | null;
  url?: string | null;
  alt_url?: string | null;
  /** Page / section / document reference. */
  where?: string | null;
  /** Verbatim quote, when the source carried one. */
  snippet?: string | null;
  /** What the report cites it for (research claims), up to five. */
  cited_for?: string[];
  verified?: boolean | null;
  /** Source quality from host and type (registry v2): "primary" | "established" | "low". */
  tier?: string | null;
  /** A grade the run itself recorded, verbatim (e.g. "secondary (aggregator / market research)"). */
  tier_note?: string | null;
  origin?: string | null;
}

/** A source dropped because it names a different company (registry v2); never numbered. */
export interface ExcludedSource {
  id: string;
  title: string;
  url?: string | null;
  type?: string;
  reason: string;
}

export interface SourceRegistry {
  version: number;
  items: SourceItem[];
  /** field key (e.g. "guidance", "street_consensus", "filed.revenue", "input.ppa") -> source ids */
  fields: Record<string, string[]>;
  /** citation_registry ref_id -> source id */
  research_refs?: Record<string, string>;
  /** industry brief [n] -> source id (null = the brief cited it but it was never resolved) */
  brief_refs?: Record<string, string | null>;
  counts?: Record<string, number>;
  /** Wrong-company sources: a brief_refs id listed here renders no marker. */
  excluded?: ExcludedSource[];
}

// ── SSE progress event ──────────────────────────────────────────────────────

export interface ProgressEvent {
  phase: string;
  status: string;
  summary: string;
  reasoning?: string;
  ticker?: string;
  timestamp?: string;
  /** Structured pipeline data emitted as soon as a phase completes — accumulated into liveData */
  partial_data?: Record<string, unknown>;
}
