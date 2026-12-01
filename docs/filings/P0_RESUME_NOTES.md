# Filing value plan P0: resume notes (WIP, paused 2026-12-01)

Branch: this worktree branch, reset onto local `main` 22effdf1 (the worktree had been created off upstream
origin/main). Not pushed. The plan itself (`docs/filings/filing_value_plan_20261201.md`) is uncommitted in the main
checkout, not on this branch.

## Done (built, unit-tested)
- `src/filings/`: `tdnet_xbrl.parse_tdnet_summary_xbrl(zip_bytes, fy_end_hint=None)` (shared with the JP guidance
  agent; IFRS, J-GAAP incl. bank, forecast + ranges, shares), `tdnet_facts`, `sec_facts` (companyfacts, newest-concept
  rule, multi-class cover sum, stale cover ignored), `store` (new `filing_facts` table, PG/sqlite, soft-fail),
  `phase.run_filing_facts` (FILING_FACTS=off kill switch), `reconcile` (flag-only; RECONCILE_OVERRIDE switch; share
  withhold >15% unexplained), `verify` (D1 matcher, `apply_to_state`).
- J-GAAP element names probed live on Nintendo 7974.T and MUFG 8306.T (plus Toyota/Sony IFRS).
- DCF: reconcile after the share-count block (before FX), overrides under the switch, withhold via the unrated
  path (code `filing_reconciliation_failed`), payload key `input_reconciliation`; filed checks appended to
  `input_checks` (-> data limitations on web/PDF).
- Pipeline: facts run on the edgar front-block leg; merged; returned as `filing_facts` + `citation_verification`;
  D1 applied after Phase 3 and after Phase 4.
- Citation honesty: deep_research prompt `verified=true` instructions and label-based rule removed; `_fin_cite_label`
  now "data provider: FMP; source document: ..."; registry entries default unverified; server citations labelled
  `matched_server_citation`; citation_auditor Phase 0 keyword upgrade deleted (note: the auditor is not called by
  the pipeline today, so `apply_to_state` in pipeline.py is the effective path).
- Surfaces: report_disclosures data_sources line, Excel Data Gaps rows + Checks info rows, PDF footnote marks matched
  figures. No new web card (DataLimitationsBanner is already in all three render paths).
- Golden: PINNED_ENV FILING_FACTS=off, RECONCILE_OVERRIDE=off; conftest defaults FILING_FACTS=off.
- tests/test_filings_p0.py: 41 pass (incl. an AAPL golden-replay withhold test).

## Before/after (engine only, local sqlite copy)
| Ticker | Recon | Notes |
|---|---|---|
| AAPL | ok (rev/NI/equity exact; shares 0.0001%) | IV 178.74 unchanged |
| MSFT | ok (all exact) | IV 642.99 unchanged |
| V | ok on rev/NI/equity; shares not_run | cover count dimensional only; equity concept = total incl. NCI |
| 7203.T | equity ok, shares ok; rev/NI not_comparable (Q2 vs FY) | IV unchanged |
| 6758.T | no facts this run (TDnet lookup returned none, 3.0s; likely FMP earnings-date call failed) | IV moved between the two DCF runs because the FMP quote failed in the 2nd run (shares fell back to line_items) -- NOT from this code; rerun |
| 285A.T | DCF produced nothing both runs; no TDnet tanshin in window | check dcf_skip_reasons (script now records skip0) |
No ticker withheld.

## Left / next step
1. Full suite: was at 29% with no failures when stopped. Rerun:
   `set -o pipefail; PYTHONUTF8=1 .venv/Scripts/python.exe -m pytest tests -q -p no:cacheprovider`.
2. Rerun 6758.T and 285A.T: scratchpad `p0/sweep_ba.py` (uses a copy of the local run_archive.db).
3. Review the diff, then a final (non-WIP) commit. Not unverified yet: US-GAAP JP tanshin element names; PG upsert
   path of `filing_facts` (sqlite only tested).
