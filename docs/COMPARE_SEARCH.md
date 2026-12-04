# Compare search (landing page), 2026-12-04

Branch `feat/landing-compare-search`. Not deployed: nothing is merged to `main`.

## What it does

The landing search box now understands comparisons. Typing several names, "X vs Y", or a peer set opens a
Compare page (`#/compare?q=...`) that lays the latest stored report on each name side by side, with
comparison notes generated from the numbers.

* **Stored reports only.** Every figure comes from a finished report the user can already open: system reports
  (`web_runs.user_id IS NULL`, the covered universe) and the user's own reports. Other users' reports are never read.
  A comparison starts **no analysis** and spends **no credit**. A test pins that `queue_client.enqueue_analysis` is
  never called.
* **Names with no report** are listed separately as "No report yet on MOH, UNH". Each has a "Run an analysis of MOH"
  button: the normal paid run, using the same `runTicker` navigation as the covered-report bar. Nothing runs on its own.
* **No display-only valuation.** The page shows each report's own rating, target, intrinsic value, scenario targets,
  weighted legs (each at its own value from the method table, never a leg with zero weight) and assumptions. The only
  arithmetic is:
  * upside (the same target ÷ price − 1 the coverage list uses, and only when the report did not store it);
  * our target against consensus, shown only when both are in the same currency;
  * a "≈ US$" line that converts the same stored figure at today's exchange rate so listings in different currencies
    can be read together. It is never used to rank anything.
* **Optional AI summary.** It runs only when the user clicks "Summarise with AI". It makes one `deepseek-v4-flash`
  call over a facts block built from the rows, metered as `run_type=compare_narrative`. A numeric-leak guard withholds
  the summary if it contains any figure (two or more digits) that is not in the facts block. The page works fully
  without it, and the kill switch is `COMPARE_NARRATIVE=off`.

## Query grammar

The server reads the query authoritatively (`report_compare.parse_query`). The frontend (`lib/compareQuery.ts`) only
decides, as the user types, whether Enter goes to Compare rather than to a company search, a market question or a new
run. When in doubt it does not take over the input.

| Input | Read as |
|---|---|
| `NVDA vs AMD vs AVGO`, `nvda versus amd`, `NVDA v AMD` | explicit list |
| `compare MOH UNH CVS`, `comp NVDA AMD`, `对比 NVDA, AMD`, `比较 …` | explicit list (prefix stripped) |
| `NVDA, AMD & AVGO`, `NVDA + AMD`, `NVDA / AMD`, `NVDA and AMD`, `、` `，` | explicit list |
| `MOH UNH CVS` (space-separated) | list, when every token is ticker-shaped (capitals as typed, a digit, or a ticker we hold) |
| `9988 vs d05` | `09988.HK`, `D05.SI` (canonical tickers, any spelling) |
| `Broadcom vs NVIDIA` | resolved by covered-universe / report name (exact or unique prefix) |
| `China internet`, `Singapore banks`, `US semis`, `香港 银行` | peer set: market words and/or sector words |
| `peers of NVDA`, `NVDA peers`, `competitors of NVDA`, `NVDA 同业` | peers of a name: same profile (static ticker map), else same broad sector |

* Markets: US, HK, SG, CN (the China *region*: HK and A-share listings, covered "US-China" names, and any profile
  naming China), JP, KR. A US filter excludes China ADRs.
* Sectors: banks, insurers, internet, semiconductors, software, healthcare, REITs, telecom, energy, autos, consumer,
  crypto, industrials, financials, tech. They are matched against the report's sector, profile and industry, taken
  from `web_runs.sector` / `profile_name` and the static `TICKER_SECTOR_LOOKUP` / `SGX_TICKER_SECTOR_LOOKUP` (no
  payload is loaded to classify).
* A peer set lists covered names first, then the most recent. It is capped at 8 names (`MAX_TICKERS`), and the
  response says how many more there were.
* Words such as "Apple" or "tesla", typed in lower or mixed case and not resolvable, are reported as
  "Not recognised". They are never offered as a run on the symbol "APPLE".
* On the landing page, comparison takes priority over question mode, because "NVDA vs AMD vs AVGO" has 4+ words.
  A trailing `?` still means a market question. "Bank of America" and "Johnson & Johnson" stay company searches.

## Endpoint contract

All routes are signed-in only (`require_user`). The auth gate already 401s them when `AUTH_ENFORCED` is on. Blocking
work runs in `asyncio.to_thread`.

### `GET /reports/compare?q=<text>` or `?tickers=A,B,C`

```jsonc
{
  "query": {"text": "...", "kind": "tickers|peers|peers_of|none", "tickers": ["NVDA", "AMD"],
            "unresolved": ["..."], "truncated": 0, "peer_total": null,
            "peer": {"markets": ["SG"], "sectors": ["banks"], "of": null, "profile": null} },
  "rows": [{
    "ticker": "D05.SI", "name": "...", "market": "SG", "covered": false, "own_report": true,
    "run_id": "...", "run_at": "2026-11-28T14:58:11", "freshness": {"age_days": 6.3, "band": "fresh|aging|stale|unknown"},
    "currency": "SGD", "fx_to_usd": 0.75, "fx_fallback": false,
    "usd": {"price": 33.0, "target_12m": ..., "intrinsic_value": ..., "consensus_target": ...},   // null when no rate
    "rating": "Overweight", "rating_code": "OVERWEIGHT", "rating_plain": "Buy", "under_review": false,
    "price": 44.0, "price_as_of": "2026-11-28", "target_12m": ..., "intrinsic_value": ...,
    "upside_to_target_pct": ..., "upside_to_iv_pct": ..., "tsr_12m_pct": ..., "excess_return_bps": ...,
    "benchmark": "...", "benchmark_return_pct": ...,
    "scenarios": {"bear|base|bull": {"target_12m": ..., "intrinsic_value": ..., "probability": ...}},
    "consensus_target": ..., "consensus_currency": "SGD", "consensus_low": ..., "consensus_high": ...,
    "analyst_count": ..., "target_vs_consensus_pct": ...,
    "cost_of_capital_pct": ..., "growth_base_pct": ..., "fcf_margin_pct": ..., "terminal_growth_pct": ...,
    "terminal_value_share_pct": ..., "model_cagr10_pct": ..., "implied_cagr10_pct": ...,
    "legs": [{"method": "DCF", "weight": 0.25, "value": 267.47}],
    "multiples": {"pe": ..., "ev_ebitda": ..., "ev_revenue": ..., "pb": ..., "fcf_yield_pct": ..., "net_margin_pct": ..., "market_cap_usd": ...},
    "headline": "...", "risks": ["..."], "sector": "...", "profile": "...", "industry": "...",
    "change": {"rating_change": "...", "prior_rating": "...", "prior_target": ..., "prior_date": "..."},
    "history": [{"run_id": "...", "run_at": "...", "rating": "...", "rating_plain": "Hold", "target_12m": ..., "price": ...}],
    "hold_reason": null
  }],
  "missing": [{"ticker": "MOH", "reason": "no_report"}],
  "insights": [{"kind": "cheapest_vs_value", "tickers": ["A", "B"], "values": {"top": 30.0, "bottom": -5.0, "spread_pp": 35.0}}],
  "generated_at": "...", "limits": {"max_tickers": 8, "fresh_days": 7, "stale_days": 30}
}
```

* **Review holds** are applied on read, as the report applies them: rating "Under review", and target, intrinsic
  value, scenario targets and their USD lines set to null.
* **Estimate overrides** are applied on read, as `get_run_result` applies them: a run with an active override is
  re-read with it applied and is not cached.
* **Currency.** Every money field is in the listing (`trading_currency`) currency. `fx_to_usd` comes from
  `get_fx_rate_detail`. When no rate is available the USD figures are `null`, never 1.0.
* **Cache.** `compare_summaries (run_id PK, ticker, version, summary_json, created_at)` is a **new table**, created
  lazily with `CREATE TABLE IF NOT EXISTS`. No existing table is altered, so no `schema_guard` entry is needed.
  Bumping `EXTRACT_VERSION` re-reads older runs.

### `GET /reports/compare/universe`

Returns `[{ticker, name, market, currency, run_id, run_at, covered, sector, profile}]`: the names the user can
compare. It reads `web_runs` columns only and powers the compare-mode autocomplete.

### `POST /reports/compare/narrative` with body `{"tickers": [...2-8]}`

Returns `{narrative, status}`, where `status` is one of `ok | disabled | too_few | unavailable | withheld | error`.
The server rebuilds the rows from the stored reports and never uses figures sent by the client. Results are cached
for 24 h per facts hash.

## Insight rules (deterministic, `report_compare.insights`)

| kind | rule |
|---|---|
| `cheapest_vs_value` | highest and lowest intrinsic value vs price; needs ≥2 rated rows |
| `top_target_upside` | highest and lowest upside to the 12-month target; omitted when its leader is the same as the one above |
| `widest_consensus_gap` | largest absolute (our target ÷ consensus − 1), same currency only |
| `growth_vs_implied` | largest and smallest (model 10-year growth − growth implied by the price, reverse DCF): most and least demanding assumptions |
| `widest_scenario_range` | (bull − bear 12-month target) ÷ price, highest and lowest |
| `cost_of_capital_spread` | when the cost of capital differs by ≥1 point |
| `rating_split` / `rating_same` | grouped on the Buy / Hold / Sell vocabulary, so an old "Buy" and a new "Overweight" count as one opinion |
| `rating_changed` | the report's own `change_attribution.prior`, else the previous readable report; on the plain vocabulary |
| `stale_reports` | report older than 30 days |
| `mixed_report_dates` | reports priced more than 14 days apart |
| `under_review` | names under an owner review hold |
| `mixed_currencies` | more than one listing currency; flags fallback FX and names with no rate |

Rows under review are excluded from the ranking rules. The page words each insight through i18n templates
(`insightText` in `ComparePage.tsx`), and the narrative reads the same insights as facts.

## Layouts

Both layouts use one matrix: metrics run down a sticky left column and each report is a column.
Screenshots were checked in the local preview against a copy of the local sqlite archive.

* **Desktop** (`max-w-7xl`): the column header shows logo, ticker, company, "Listed in SGD" and "Your report" when it
  is the user's own run. Clicking the header opens `#/report/<run_id>`. The label column is 200 px and report columns
  are at least 170 px. Below the search box sit the example chips, the "What stands out" card with the AI summary
  button, the missing-names card, and then the matrix.
* **Mobile** (phone frame): the same page with a 112 px sticky label column and report columns of at least 140 px,
  scrolling sideways. Section headers span the full row and keep their title pinned left. Content clears the floating
  bottom nav.
* **Landing.** Typing "NVDA vs AV" switches the box to compare mode. The button reads "Compare", the company search
  and Pulse card step aside, and a dropdown offers only names with a stored report ("Report on file"). The hint
  "Compares our latest stored reports side by side. No new analysis, no credits." shows under the box. The rotating
  greeting gained "Try NVDA vs AMD to compare our reports."
* **Colour.** Monochrome throughout. Green and red appear only on upside figures (`Delta`, a price change). The
  freshness badge goes amber after a week, as on Coverage and History. The colour audit returns 0.
* **i18n.** All new strings go through `t()`, with 99 entries added to `zh.ts`. Chinese peer words parse server-side.

## Files

* `app/backend/services/report_compare.py`: parser, index, extraction and cache, rows, insights, narrative
* `app/backend/routes/compare.py`, registered in `app/backend/routes/__init__.py`
* `app/frontend/src/pages/ComparePage.tsx`, `src/lib/compareApi.ts`, `src/lib/compareQuery.ts`
* `app/frontend/src/pages/ReportPage.tsx`: landing compare mode; `src/App.tsx`: the `/compare` route (signed-in)
* `app/frontend/src/components/report/LandingGreeting.tsx`, `src/i18n/zh.ts`
* `tests/test_report_compare.py`: 35 tests

## Open questions for the owner

1. **Who may compare.** Compare is signed-in only and reads system reports plus the user's own. Should signed-out
   visitors compare covered (system) names, the way they can read covered reports? If so, add `/reports/compare` to
   `auth_gate.PUBLIC_READ_PATTERNS` and drop `require_user` for the system-only scope.
2. **AI summary default.** It is on (opt-in per click, about $0.001 a call, metered, never charged as a credit).
   Keep it, or set `COMPARE_NARRATIVE=off` until reviewed? Should it be a paid-plan feature (`billing.check_feature`)?
3. **Freshness bands.** Fresh means under 7 days (matching the amber badge), stale means over 30 days, and reports
   are mixed-date when more than 14 days apart. Are these right?
4. **"China" peer region.** It includes every HK listing (so HSBC or AIA would join "China banks") plus US-China and
   profile-named China names. Do you want an explicit China-exposure list instead?
5. **Row cap.** The cap is 8 names. Peer sets show covered names first, then the most recent.
6. **USD line.** Stored figures are converted at *today's* rate, not the report-date rate. Is that acceptable for
   reading across listings, or would you rather show listing currency only?
7. **History hide list.** Runs on `history_hidden_runs` are still readable here, as they are by direct link. Should
   Compare skip them?
8. **Navigation.** Compare is reachable from the landing search and by URL only. Do you want a menu entry
   (`nav-config.ts`) or a "Compare" action on Coverage and History rows?
