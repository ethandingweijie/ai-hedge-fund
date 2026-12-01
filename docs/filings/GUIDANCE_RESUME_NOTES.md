# Guidance → valuation channel + TDnet forecast: resume notes (WIP, 2026-12-01)

Branch: worktree-agent-a355dd65d30967970 (reset to main 22effdf1, then WIP commit). Not pushed.

## Done (code written; targeted tests green before the frontend edits)
- Root cause found (Kioxia 285A.T): the extractor wrote +327% as 3.27 and `deep_research._guidance_rate` divides
  values in (1.5, 150] by 100 -> 0.0327. The research rationale itself says "327% YoY".
- Scope gate (`dcf_agent._scope_gate_check / _street_fallback_block / _apply_scope_gate`): gross = |diff| > 15pp AND
  (1+street)/(1+research) outside [0.67, 1.5]; falls back to FMP FY+1/FY+2 (revenue low/avg/high, base EBITDA margin in
  every scenario, EPS low/avg/high). Payload: applied=false, not_applied_reason, street_fallback, research_estimates,
  scope_gate; `estimates` = the street rows the DCF ran on (so the workbench rebuilds what ran).
- Margin/EPS carry (`guidance_forecast`): big margin gaps now stand when street or FY+1 EPS supports them
  (`_eps_implied_ebitda_margin`), sanity bounds; FY+1/FY+2 margins pinned as DCF years 1-2 (`_explicit_margin_pins`),
  EPS-implied margins where only EPS exists; `margin_carry` record (years, EPS estimate vs model, reason when not).
- Consensus EPS sanity: `dcf_agent._consensus_eps_sanity` (trailing / own EPS > 5 and value < 1) + normaliser rule
  for "%"/"growth" strings and own-EPS rule (no GUIDANCE_NORMALIZER_VERSION bump: nothing empties).
- `src/filings/tdnet_forecast.py`: summary iXBRL parser (IFRS + J-GAAP verified on 7203/6758/7011/7974/6367; 8306
  bank and 9984 -> None), `latest_forecast` (timeout, memory + `tdnet_forecasts` table cache, TDNET_FORECAST=off),
  `apply_to_block` (replaces guidance, anchors bear/base/bull, `_eps_filed`). Wired in `dcf_agent._apply_tdnet_forecast`.
  Filed EPS skips the share-count intervention; invariant 3 is n/a (not FAIL) for a filed EPS gap.
- Golden PINNED_ENV TDNET_FORECAST=off; tests/conftest sets it off session-wide.
- Frontend: reportTypes + GuidanceEstimatesPanel (street fallback, research-not-applied table, filed source/links,
  op income/margin/DPS, EPS note, margin carry). NOT yet type-checked (node_modules junction created, gitignored).

## Left
1. `tsc --noEmit` in app/frontend; fix errors.
2. PDF (`pdf_report._guidance_estimates_block_pdf`) and Excel (`valuation_workbook.guidance_tab`): show street
   fallback + research not applied, filed source/url, eps_fy1_note ("—"), margin_carry.
3. Tests with trimmed real payload shapes (Kioxia 8af51035, V e9c3a1c5 — copies in the session scratchpad
   run_285A.T.json / run_V.json; re-fetch from prod PG if gone), parser tests on a small synthetic iXBRL, apply_to_block.
4. Full suite with pipefail; goldens (V/AAPL may move from the margin pins; explain before GUIDANCE_UPDATE_REASON).
5. Sweep after on all 9 tickers (scratchpad sweep_all.sh after). Before: 285A.T 20,237; 7203.T 3,200; 6758.T 4,522;
   8035.T 4,989; 6501.T 6,738; V 233.18; AAPL 178.74; 09988.HK 121.82; D05.SI 44.23 (285A/V/09988 seeded with prod blocks).
   Partial after: 285A.T 35,502 (DCF leg 81k: peak 69% EBIT margin held — profile IDM/Foundry is not cyclical; owner
   decision: route Kioxia to a memory/cyclical profile), 7203.T 3,200 (DCF weight 0 in Automotive OEM), V 233.72.
6. Final commit + report. 8035.T / 6501.T tanshins are older than TDnet's ~31-day window -> no forecast until stored.
