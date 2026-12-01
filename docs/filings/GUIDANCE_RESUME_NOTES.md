# Guidance → valuation channel + TDnet forecast: status (2026-12-01)

Branch: worktree-agent-a355dd65d30967970 (based on main 22effdf1). WIP d733f8df, then the final commit. Not pushed.

Complete: scope gate with street fallback, margin/EPS carry into DCF years 1-2, consensus EPS sanity, TDnet 決算短信
forecast (src/filings/tdnet_forecast.py) replacing web guidance for Japan, web card (desktop + mobile share
GuidanceEstimatesPanel), PDF block, Excel Guidance tab, tests (tests/test_guidance_channel_fixes_20261201.py with
trimmed prod fixtures in tests/fixtures/guidance/).

Open for the owner:
- 285A.T profile: "IDM / Foundry" is not cyclical, so with the street's boom margin carried into years 1-2 the
  engine holds a ~69% EBIT margin to the terminal (DCF leg ~81k vs spot ~9.5k). Recommendation: pin Kioxia to the
  memory / cyclical treatment (KR memory basket, MU-style cycle peak) so the margin reverts to mid-cycle.
- Merge with the P0 branch (9f613664): src/filings/__init__.py is added on both branches (take P0's). P0's
  tdnet_xbrl.parse_tdnet_summary_xbrl also reads the forecast contexts; after merge, latest_forecast can parse with it
  (keep apply_to_block, the cache and the timeout here) once parity is checked on the 7203/6758/7011/7974/6367 zips.
- TDnet lists ~31 days: names whose last 決算短信 is older (8035.T, 6501.T today) get no filed forecast until a run
  inside the window stores one.
