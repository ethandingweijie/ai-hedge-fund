# Filing value plan P0: status (2026-12-01)

Branch: this worktree branch, reset onto local `main` 22effdf1 (the worktree had been created off upstream
origin/main). Not pushed; the owner reviews the before/after before any push. The plan itself
(`docs/filings/filing_value_plan_20261201.md`) is uncommitted in the main checkout, not on this branch.

## Built
- `src/filings/`: `tdnet_xbrl.parse_tdnet_summary_xbrl(zip_bytes, fy_end_hint=None)` (shared with the JP guidance
  work -- keep the signature stable; IFRS, J-GAAP incl. bank, forecast + ranges, shares), `tdnet_facts`,
  `sec_facts` (companyfacts, newest-concept rule, multi-class cover sum, stale cover ignored), `store` (new
  `filing_facts` table, PG/sqlite, soft-fail), `phase.run_filing_facts` (FILING_FACTS=off kill switch),
  `reconcile` (flag-only; RECONCILE_OVERRIDE switch; share withhold >15% unexplained), `verify` (D1 matcher,
  `apply_to_state`).
- DCF: reconcile after the share-count block (before FX), overrides under the switch, withhold via the unrated
  path (code `filing_reconciliation_failed`), payload key `input_reconciliation`; filed checks appended to
  `input_checks` (-> data limitations on web/PDF).
- Pipeline: facts on the edgar front-block leg; returned as `filing_facts` + `citation_verification`; D1 applied after
  Phase 3 and Phase 4 (the citation auditor is not called by the pipeline today).
- Citation honesty, surfaces (data sources line, Excel Data Gaps + Checks info rows, PDF footnote mark), golden
  pinning (FILING_FACTS=off, RECONCILE_OVERRIDE=off), conftest default off.

## Before/after (engine only, local sqlite copy, 2026-12-01; flag-only, so no value moves)
| Ticker | Filed source | Revenue | Net income | Equity | Shares | Withheld |
|---|---|---|---|---|---|---|
| AAPL | 10-K 2026-09-26 | ok 0% | ok 0% | ok 0% | ok 0.0001% | no |
| MSFT | 10-K 2026-06-30 | ok 0% | ok 0% | ok 0% | ok 0.0001% | no |
| V | 10-K 2026-09-30 | ok 0% | ok 0% | ok 0% (total-equity concept) | not run (cover count only dimensional) | no |
| 7203.T | 決算短信 Q2 | not comparable (6m vs FY) | not comparable | ok 0% (FY-end comparative) | ok 0.0001% | no |
| 6758.T | 決算短信 Q2 | not comparable | not comparable | ok 0% | not run (summary has no share counts) | no |
| 285A.T | none (no tanshin in TDnet's 31-day window of FMP earnings dates) | - | - | - | - | no |

## Open
- Postgres: verified against a recording cursor only (DDL split, %s placeholders, no literal % in SQL, dict rows);
  the SQL constructs match agent_lessons (PG in prod). Not run against a real PG server.
- US-GAAP JP tanshin element names (suffix `US`) not probed.
- Japanese flows are only comparable after a Q4 (full-year) tanshin; EDINET/有報 (P1-2) closes this.
