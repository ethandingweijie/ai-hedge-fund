# Trading houses: before / after (HELD for owner sign-off)

2026-12-02. Owner decision 2: the P/B (ROE vs CoE) leg's justified ROE is the **10-year median of reported ROE**
(a full commodity cycle), replacing the 5-year mean used in db96cf92. Weights P/E 0.5 / P/B 0.5 accepted (decision 1);
P/E on reported profit, no core strip (decision 3); fallback multiples row accepted (decision 8).

All three columns were run the same afternoon on the same engine path (`run_dcf_agent`, engine only, no LLM),
end date 2026-12-01, same spot quotes, on LOCAL copies of the comps store the db96cf92 build refreshed
(JPX 1,933 rows refreshed 2026-12-02T03:27Z; XMKT segment baskets 2026-12-02T03:53Z). No production writes.

* **Old profile**: code at 9f346c07 (Blended Industrial OpCo: Forward EV/EBIT 0.5 + FCF Yield 0.5).
* **db96cf92**: Trading House profile, P/B leg on the 5-year mean reported ROE (year-end equity).
* **New**: Trading House profile, P/B leg on the 10-year median reported ROE (profit attributable to owners of the
  parent / average shareholders' equity, FMP annual statements, fiscal years to 2017-03 .. 2026-03; all five houses
  have the full ten years, so no house fell back to a shorter window).

Values in yen per share; IV = intrinsic value (base); g = terminal growth (capped below CoE).

| Ticker | Spot | Old profile IV | db96cf92 IV (5y mean) | New IV (10y median) | New vs db96 | ROE used (new) | ROE db96 (5y mean) | CoE (firm CAPM) | g | Implied P/B (justified) | BVPS | P/B leg value | P/E leg (both) |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 8058.T Mitsubishi Corp. | 5,294 | 8,365 | 4,227 | **3,942** | -6.7% | 10.52% (10y median, 2017-03..2026-03) | 11.51% | 7.02% | 2.7% | 1.81x (was 2.04x) | 2,488 | 4,506 (was 5,076) | 3,378 @ 13.8x |
| 8001.T ITOCHU | 2,354 | 2,118 | 2,332 | **2,309** | -1.0% | 15.77% (10y median, 2017-03..2026-03) | 15.97% | 7.05% | 2.7% | 3.00x (was 3.05x) | 937 | 2,811 (was 2,856) | 1,807 @ 13.8x |
| 8031.T Mitsui & Co. | 4,784 | 6,513 | 6,081 | **4,881** | -19.7% | 10.54% (10y median, 2017-03..2026-03) | 13.92% | 7.01% | 2.7% | 1.82x (was 2.60x) | 3,061 | 5,566 (was 7,967) | 4,196 @ 14.2x |
| 8053.T Sumitomo Corp. | 1,649 | 3,199 | 1,902 | **1,857** | -2.4% | 12.19% (10y median, 2017-03..2026-03) | 12.64% | 7.51% | 2.7% | 1.97x (was 2.07x) | 963 | 1,900 (was 1,990) | 1,814 @ 14.3x |
| 8002.T Marubeni | 4,814 | 7,206 | 6,214 | **5,672** | -8.7% | 14.08% (10y median, 2017-03..2026-03) | 15.96% | 7.30% | 2.7% | 2.47x (was 2.88x) | 2,651 | 6,552 (was 7,636) | 4,793 @ 14.3x |

The P/E leg is unchanged by this decision (trailing reported profit attributable x the seven-house JPX basket's P/E,
the valued house excluded). 12-month base targets: 8058 7,171 / 5,166 / 5,042; 8001 2,393 / 2,471 / 2,463;
8031 5,920 / 5,490 / 5,050; 8053 2,556 / 1,832 / 1,816; 8002 6,324 / 5,581 / 5,381 (old / db96cf92 / new).

Old-profile legs (9f346c07): 8058 Forward EV/EBIT 6,583 (9.6x) + FCF Yield 10,148; 8001 2,320 + 1,917;
8031 Forward EV/EBIT 6,513 alone (FCF Yield uncomputable); 8053 2,047 + 4,350; 8002 6,649 + 7,764.

## ROE by year (profit attributable / average equity)

| Ticker | 2017-03 | 2018-03 | 2019-03 | 2020-03 | 2021-03 | 2022-03 | 2023-03 | 2024-03 | 2025-03 | 2026-03 | Median |
|---|---|---|---|---|---|---|---|---|---|---|---|
| 8058.T | 9.3% | 10.9% | 10.7% | 9.8% | 3.2% | 15.0% | 15.8% | 11.3% | 10.3% | 8.5% | 10.5% |
| 8001.T | 15.3% | 15.8% | 17.9% | 16.9% | 12.7% | 21.8% | 17.8% | 15.6% | 15.7% | 14.6% | 15.8% |
| 8031.T | 8.6% | 10.9% | 10.1% | 9.7% | 8.0% | 18.0% | 18.9% | 15.3% | 11.9% | 10.2% | 10.5% |
| 8053.T | 7.4% | 12.5% | 12.0% | 6.4% | -6.0% | 16.2% | 16.2% | 9.4% | 12.4% | 12.9% | 12.2% |
| 8002.T | 11.1% | 14.0% | 13.9% | -13.4% | 15.4% | 23.0% | 22.4% | 15.2% | 14.2% | 13.6% | 14.1% |

## Reading

* The 5-year mean (FY2022/3..FY2026/3) sits entirely on the post-2021 resource upcycle; the 10-year median spans
  the 2016-2020 trough and the Covid year, and a median is not moved by the two loss years (Sumitomo FY2021/3,
  Marubeni FY2020/3). Mitsui moves most (-19.7%): its 5-year mean 13.9% leaned on two 18-19% years.
* Average equity is the houses' own published ROE definition; the db96cf92 5-year mean used closing equity. On
  closing equity the 10-year medians are 10.3% / 15.2% / 10.4% / 11.8% / 13.6% (8058/8001/8031/8053/8002).
* The window used is stated on every P/B row (`ROE = 10-year median reported ROE (FY to 2017-03 .. 2026-03; ...)`,
  and `roe_window` in the leg trace). With fewer than ten years the median of what exists is taken (minimum five,
  "n of the 10-year window on file"); below five the 5-year mean stands and the row says so.
* Golden replay pins the ten-year fetch off (`PB_ROE_LONG_HISTORY=off`); no golden name is on this profile.
