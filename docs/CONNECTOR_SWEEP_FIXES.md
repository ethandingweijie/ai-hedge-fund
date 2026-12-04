# Connector sweep fixes (2026-12-04)

Branch `fix/connector-sweep-valuation`. Not pushed or merged: the owner signs off every valuation change.
Production inputs are the latest final `web_runs` rows (report date 2026-12-03), read from production Postgres in a
read-only session. "Before" figures reproduce production exactly. "After" figures use the engine's own arithmetic on
those inputs: leg value -> blend weight -> `target = [spot + capture x (IV - spot)] x (1 + Ke - dividend yield)`. The
capture rule and carry are unchanged. Ratings use the rule in `src/decisions/ratings.py`: 12-month TSR against the
market Ke, with a band of +/-500 bp. The published rating can also carry PM-layer overrides, so it is shown separately
where it differs.

---

## Issue 1: AAPL hardware segment priced on luxury houses (PROPOSED, needs the owner's approval)

**Root cause.** The SOTP leg reads the live NTM P/E median of the cross-market basket
`"Consumer Technology Ecosystem: Hardware"`. That basket is defined at `src/data/regional_comps.py:437` on main
(`SONY, RMS.PA, MC.PA, RACE`) and consumed by `dcf_agent._cte_live_pe` (`dcf_agent.py:175`) and the SOTP branch
(`dcf_agent.py` ~10676). The luxury names were not added by a bug. They were the owner's own 2026-11-25 spec, written
as "premium consumer hardware and luxury annuity brands", which carried forward the 2026-10-10 blended basket. The
median came out at 23.56x, above the 15-18x premium-OEM band in the same spec.

**Candidates (live FMP forward P/E, the same `fetch_name_multiples` NTM blend the XMKT refresh uses, 2026-12-04):**

| Basket | Members (NTM P/E) | Median (MAD trim) |
|---|---|---|
| Prod (luxury) | SONY 19.71, Hermes 27.19, LVMH 17.02, Ferrari 35.43 | 23.45x (prod 2026-12-03: 23.56x) |
| **C1 Branded consumer-device OEMs (recommended)** | SONY 19.71, Xiaomi 19.26, Logitech 17.16, Garmin 25.71, Nintendo 24.30 | **19.71x** |
| C2 C1 + PC/handset assemblers | C1 ex-Nintendo + HP 9.85, Dell 10.45, Lenovo 6.88, ASUS 9.15 | 13.80x |
| (Samsung) | 2.54x at the memory peak | trimmed as an outlier in any basket |

Recommendation: **C1**. These are consumer-facing, brand-led device makers with ecosystem attach, which is the closest
match to iPhone, Mac, iPad and Wearables. C2's PC assemblers sell into enterprise at 17-22% gross margin, against
Apple hardware's 36%. C1 still sits 1.7x above the owner's 15-18x band, so the band is the owner's call: accept the
live 19.7x, or pin the fixed 16.5x.

**Fix (implemented as PROPOSED).** The basket symbols are now `SONY, 1810.HK, LOGI, GRMN, 7974.T`, with the derivation
written beside them. Rollback is to restore the four old symbols. The steward's `_xmkt_missing_baskets`
(`src/monitoring/steward.py`) now also flags a basket whose members changed in code, so the next nightly hygiene pass
fetches them. Until that fetch the basket is short of its floor and the leg falls back to the fixed 16.5x (row "fixed"
below).

**AAPL before/after** (spot 344.63; the services leg, DCF and Shareholder Yield are unchanged; weights are 0.40 SOTP,
0.35 DCF, 0.25 Shareholder Yield):

| | HW P/E bear/base/bull | SOTP leg base | IV bear / base / bull | 12m target bear / base / bull | Rating (rule; published) |
|---|---|---|---|---|---|
| Before (luxury) | 21.42 / 23.56 / 25.70 | 223.81 | 136.27 / 166.61 / 198.11 | 264.51 / 281.20 / 298.53 | Underweight (TSR -18.1%); published Underweight |
| **After C1** | 17.92 / 19.71 / 21.50 | 202.39 | 129.19 / 158.04 / 188.04 | 260.62 / 276.49 / 292.99 | Underweight (-19.5%) |
| Alt C2 | 12.55 / 13.80 / 15.05 | 169.51 | 118.31 / 144.89 / 172.58 | 254.64 / 269.25 / 284.48 | Underweight (-21.6%) |
| Fixed 16.5x (fallback) | 15.0 / 16.5 / 18.0 | 184.53 | 123.28 / 150.90 / 179.64 | 257.37 / 272.56 / 288.37 | Underweight (-20.6%) |

Golden AAPL does not move: its frozen comps hold no XMKT rows, so it already prices on the 16.5x / 29x fallback.

**Owner decisions:** (1a) approve C1, choose C2, or keep the luxury set; (1b) whether the 15-18x band binds (cap the
live median at 18x) or is informational.

---

## Issue 2: macro overlay 1.5% in AAPL's WACC build

**Root cause.** For AAPL the overlay is **display-only**. AAPL's 10.29% is the firm CAPM: rf 5.06% (FRED DGS10) +
beta 1.192 x ERP 4.41% = Ke 10.32%, at a D/V of 0.5%. That rate replaced the table rate, and
`firm_capm.table_rate_replaced` = 8.25% + 1.5% = 9.75%. The connector published the replaced table build
(`app/backend/services/mcp_server.py:712` on main, `macro_overlay_pct`) as if it were the rate.

The overlay is still **applied** wherever the firm CAPM does not price: `sector_profiles.py:532` (`get_wacc`) and
`:4825` (`wacc_base_breakdown`) on main add `_MACRO_WACC_OVERLAY` (+150 bp risk-off, -50 bp risk-on) for the 16
`capm.FINANCIAL_PROFILES`. These are every bank variant, the insurers, Brokerage, Investment Bank, Mortgage/GSE, Card
Issuer, Holding Company and Asian Holding Company (`capm.applies`, `capm.py:234`). The overlay also applies to any
operating name whose firm CAPM cannot be formed (no market cap). Production is currently risk-off, so each of these
names carries +150 bp, capped at +1.0 pt by the bank leverage cap.

**Fix.** `sector_profiles.macro_wacc_overlay()` (`sector_profiles.py:115`) returns 0 under the owner's 2026-11-25
decision. `FIRM_CAPM=off` (the existing rollback lever) restores the overlay. The connector now publishes the firm
CAPM build (rf, beta, ERP, CRP, Ke, Kd, D/V, WACC) when one exists. It shows the table build only where the table is
the rate.

**Profiles changed:** 16 (the financial profiles) in WACC. Values move only where WACC feeds a weighted leg (holdcos'
DDM, Brokerage DCF). Banks and insurers price on their own Ke, so their IV is unchanged. Firm-CAPM profiles are
disclosure-only.

| Name | WACC before -> after | IV bear / base / bull before -> after | 12m target base | Rating |
|---|---|---|---|---|
| AAPL (prod) | 10.29% -> 10.29% (connector: "8.25% + 1.5% overlay" -> "firm CAPM Ke 10.32%") | 136.27 / 166.61 / 198.11 unchanged | 281.20 unchanged | Underweight unchanged |
| 09988.HK, 00700.HK, SNDK (prod) | firm CAPM, unchanged | unchanged | unchanged | unchanged |
| Golden BN4_SI (risk-on fixture) | 5.75% -> 6.25%; DDM 6.61 -> 6.04 | 7.91/10.44/13.05 -> 7.85/10.36/12.92 | 11.26 -> 11.24 | unchanged |
| Golden D05_SI (risk-on) | 5.75% -> 6.25% | 37.20/45.08/53.90 unchanged | 63.26 unchanged | unchanged |
| Golden 02888_HK (risk-off, capped) | 6.05% -> 5.05% (tv_pct +9%) | 245.59/302.43/364.04 unchanged | 286.63 unchanged | unchanged |
| Golden SCHW, forced risk-off (not a golden move) | 7.75% -> 6.25% | 49.83/66.45/83.98 -> 49.83/67.34/86.10 | 94.20 -> 94.68 | unchanged |
| Goldens 09988_HK, BABA, COST, MU, MELI, U96_SI | the replaced table rate's flag text only | unchanged | unchanged | unchanged |

**Owner decision (2a):** the same 2026-11-25 decision also moved the insider and research-risk loadings out of the
discount rate. They are still added for the 16 financial profiles (`dcf_agent.py` ~17410-17450, `not _use_firm_capm`).
Should they be removed there too? Not changed on this branch.

---

## Issue 3: EV/EBITDA (norm) implausibly low

### 09988.HK / 00700.HK: the peer EV restatement was not like-for-like (general defect, fixed)

**Root cause.** The leg is not wrong because of CNY vs HKD, the share count, or the subject's EBITDA. The peer multiple
is the problem: China Internet Platform at 3.804x. Since 2026-11-27 (option A) each peer's EV/EBITDA is restated onto
the subject's bridge, `on_subject_ev_basis` (`regional_comps.py:1940` on main). Peer EV x (1 - investments / EV).
BABA and Tencent count short-term investments as cash ("sti"). The restatement removed the peers' investments from
EV but left two things on FMP's basis:

1. **Minority interest.** FMP's EV omits it, while the subject's bridge deducts it (`dcf_agent._ev_to_equity_ps`).
   Once the investments are out, NCI is a large share of what is left. JD carries NCI of 64bn against an EV ex-STI of
   99bn, so its restated multiple fell to 3.07x. Baidu has 22bn NCI against 71bn, giving 3.50x.
2. **Non-operating income in the peer EBITDA.** FMP EBITDA = pretax + interest expense + D&A. JD shows 25.0bn
   against 17.5bn of operating EBITDA, and Baidu 19.3bn against 15.3bn. Trip's stored 4.95x was struck on a TTM that
   held a disposal gain; it reads 13.75x live.

The restated members were Kuaishou 1.37, JD 3.07, Baidu 3.50, Trip 4.11, NetEase 6.31, and Tencent 8.08 (or BABA
8.11), against the subjects' own 8.1x on the same basis.

**Fix (general, `src/data/regional_comps.py`).**
- The refresh stores `_ev_x_nci` (NCI / EV) for each member, plus `_ebitda_op_x` and `_ebit_op_x`. The last two are
  FMP EBITDA / EBIT over operating EBITDA / EBIT, taken from ratios-ttm margins, so no extra FMP call is needed
  (`non_operating_earnings_ratios`, line 1313).
- `on_subject_ev_basis` adds NCI back into every restated EV. On the "sti_lti" basis it also strips non-operating
  income from the TTM EBITDA / EBIT, lower-only. That mirrors the subject's existing
  `_operating_earnings_for_netted_holdings`. On "sti" it does not, because the subject's FMP EBITDA keeps its interest
  income too.
- Members stored before the next weekly refresh restate exactly as before. Production therefore moves at the
  Saturday comps refresh, and no golden moves.

**Before/after** (2026-11-28 production store, NCI shares from live FMP balance sheets; Kuaishou is now MAD-trimmed):

| | Peer EV/EBITDA | Leg bear / base / bull | IV bear / base / bull | 12m target bear / base / bull | Rating (rule; published) |
|---|---|---|---|---|---|
| 09988.HK before (spot 86.2; DCF 111.97, P/E(norm) 59.94, SOTP 135.16) | 3.804x | 37.84 / 47.82 / 57.79 | 57.43 / 99.45 / 169.07 | 81.90 / 97.73 / 123.94 | Overweight (TSR 15.8%); published Neutral |
| 09988.HK after | 5.384x | 50.27 / 64.39 / 78.50 | 59.92 / 102.76 / 173.21 | 82.84 / 98.97 / 125.50 | Overweight (17.3%): no change |
| 00700.HK before (spot 341.8; DCF 438.59, P/E(norm) 395.49) | 3.804x | 97.13 / 135.99 / 174.85 | 269.92 / 335.53 / 415.83 | 345.23 / 370.27 / 400.91 | Neutral (9.8%); published Neutral |
| 00700.HK after | 5.384x | 145.54 / 200.54 / 255.54 | 284.82 / 355.39 / 440.66 | 350.92 / 377.85 / 410.38 | Neutral (12.0%): no change |

**Residual, owner decision (3a).** On the "sti" basis the peers still capitalise their interest income and gains. If
peers also used operating EBITDA (option B), the median would be 6.41x, giving a BABA leg of 75.19 and a Tencent leg
of 242.64. Doing it properly needs operating EBITDA on both sides, keeping associates' income where the long-term
investments are not in the bridge. That requires interest income per member, which means an FMP income-statement
call per name, about +20% weekly calls. A second gap remains: on "sti_lti" the subject's five-year *normalised*
EBITDA (not the trailing figure) still carries non-operating income.

### SNDK: not a basis mismatch, so no code change

The leg is 5-year normalised EBITDA x the through-cycle Computer Hardware EV/EBITDA (13.47x). SNDK's own window is a
carve-out history, with EBITDA margins of FY22 17.8%, FY23 -25.0%, FY24 -3.6%, FY25 -17.0% and FY26 65.4%. FY25
includes the goodwill impairment, which FMP books as 1.88bn of otherExpenses. The mean margin is 7.5% x revenue 20.25bn
= 1.52bn, and the leg is **$23.25** (spot 101.12). Because the mid-cycle EBIT is loss-making, P/E (norm) declined and
its weight moved to this leg by the owner's 2026-12-01 rule, which leaves it at a 45% weight. This is the same family
as the open Kioxia 6.7% mid-cycle issue. Before = after on this branch (IV 68.11 / 168.03 / 229.77; targets
100.03 / 139.09 / 163.22; published Neutral).

**Owner decision (3b), with base leg and base IV at an unchanged 45% weight:**
- (a) Strip impairments from EBITDA history: 12.6% margin, leg $34.9, IV 173.3.
- (b) When the subject's history is shorter than a cycle or its mid-cycle is loss-making, use the memory basket's
  through-cycle EBITDA margin (Kioxia 10y mean 31.1%; MU 49.2%; SK hynix 50.2%). On Kioxia: leg ~$76.8, IV ~192.1.
- (c) Decline the normalised legs when mid-cycle is loss-making. Weight would go to EV/EBITDA (fwd, 253) and DCF (327),
  which overstates at the peak and is not recommended.

---

## Golden changes (re-recorded, reason in `tests/golden/CHANGELOG.md`)

Every change comes from Issue 2:
- BN4_SI: WACC 0.0575 -> 0.0625. DDM 6.61 / 5.50 / 8.25 -> 6.04 / 5.09 / 7.38. IV 7.91 / 10.44 / 13.05 ->
  7.85 / 10.36 / 12.92. Targets 10.35 / 11.26 / 12.21 -> 10.32 / 11.24 / 12.16. Calibration error_pct
  0.4339 -> 0.4030. pt_bridge bear total_return -0.0369 -> -0.0396.
- D05_SI: WACC 0.0575 -> 0.0625; nothing else.
- 02888_HK: WACC 0.0605 -> 0.0505; tv_pct base / bear / bull 0.5938 / 0.5814 / 0.6053 -> 0.6474 / 0.6358 / 0.6581.
  IV unchanged.
- 09988_HK, BABA, COST, MU, MELI, U96_SI: one forward_flag per scenario (the replaced table rate's text). No figure
  changes.
- AAPL, C38U_SI, FCX, SCHW, V: no change.

## Owner decisions needed

1a hardware basket (C1 recommended); 1b the 15-18x band; 2a insider and research loadings on financial profiles;
3a operating EBITDA on the "sti" basis (option B); 3b SNDK mid-cycle margin source.
