# Loss-maker valuation path

Branch `feat/lossmaker-valuation`, 2026-12-04. The new path sits behind `LOSSMAKER_VALUATION`, which defaults to **off**. With the flag off the engine is byte-identical to `main`: every new line is gated, and golden replay pins the flag off. This document asks the owner to sign off the before/after and to set the proposed constants.

## 1. What happens today to a money-losing company

Traced through `src/agents/analysis/dcf_agent.py` (`run_dcf_agent`), on `main` at `aa9d0c48`:

1. **DCF basis.** The base margin is the five-year **mean** owner-earnings FCF margin. That is the unlevered owner-earnings basis when EBIT, D&A and capex exist for at least three years. Otherwise it is owner earnings (FCF less SBC), and failing that reported FCF. A structural turnaround (`_turnaround_margin`) uses the last two years instead.
2. **The OE<=0 cascade (task #18, D6).** When that base is <= 0:
   - If any year in the window had a positive margin, the DCF basis becomes the **median of the positive years**. The margin then fades from the trailing figure to that median over `_CASCADE_FADE_YEARS = 5` (`GATE_OE_CASCADE`, variant `median_positive`). For a growth company this anchors the DCF on its thinnest early-profit year. In the near-breakeven case in section 3 that is a 3.4% margin held forever, which puts the DCF at $26.88 against $109.57 on EV/Revenue.
   - If no year was positive, **every DCF-family leg is switched off** (`_dcf_family_disabled`). The blend then runs on multiples only (`variant: dcf_disabled`).
3. **FCF floor.** `FCF_MARGIN_FLOOR[sector]` clamps every projected year when the floor is negative (Tech −5%, so a −20% burner is projected at −5%). A positive floor (Consumer +2%) binds only the terminal year, and every earlier year below it raises the flag "FCF margin below the terminal FCF-margin floor ...". That flag is raised even when the DCF family is off and the projection carries no weight. The note then describes a figure that is not in the answer.
4. **Multiples with a negative denominator.** `P/E` returns None when EPS <= 0. `EV/EBITDA`, `EV/EBIT` and the forward legs do the same, or return a non-positive value that `_blend_methods` drops. Either way the leg lands in `legs_dropped` / `methods_unavailable`, and the report says it "could not be computed", as if data were missing. Its weight is renormalised pro rata over whatever survived, never onto a measure that applies to a loss-maker.
5. **Rating gate.** When less than 35% of the profile's intended weight survives, the name is **Unrated** (`insufficient_methods`) and the IV and target are blanked. An SBC-heavy SaaS on the Cybersecurity profile loses DCF (FCF+) 0.30, NRR-adj DCF 0.25 and P/E 0.15, keeps 30%, and goes unrated (section 3, SYN_SAAS).
6. **What already exists and is kept:**
   - Biopharma: the rNPV leg and the pipeline add-on.
   - `Rev DCF (Target Margin)`: an owner-set ramp, exempt from the OE gate.
   - Cyclicals: `cycle.measure`, the mid-cycle normalised legs, the memory through-cycle P/E, the peak swaps and the windfall.
   - The Forward P/E sanity gate (it rolls a non-positive NTM EPS leg on profiles that declare it).
   - The `Cash Runway` leg (net cash per share, used only on Pre-approval Biotech).

## 2. Design (what `LOSSMAKER_VALUATION=on` changes)

The pure logic is in `src/agents/analysis/lossmaker.py`. It is wired into `run_dcf_agent` in one block above the scenario loop (after the profile, the peer basket and the cycle measure are known), plus one per-scenario hook beside the existing add-ons.

**Detection (`detect`), from the data, never a ticker list.** The signals are four lines at or below zero: the owner-earnings margin (the window mean, which is the basis the DCF projects), net income, EBIT and EBITDA. A latest year alone below zero is a capex trough that `GATE_CAPEX_CYCLE_FADE` already handles, as for BABA and 9988.HK. The kind decides what happens:

| kind | rule | treatment |
|---|---|---|
| `biopharma` | biopharma sector or pipeline add-on profile | untouched: the rNPV path stays as it is |
| `cyclical` | `cycle.measure` says cyclical (profile or data) | stays on the normalised / through-cycle legs; a not-applicable trailing leg moves to its normalised spelling if normalised earnings are positive |
| `structural_decline` | one-way margin slide, or a loss-making mid-cycle (BA) | never reverted to a peer margin; leg rules and runway only |
| `pre_profit_growth` | owner-earnings margin <= 0 and growth >= `GROWTH_MIN` | **path-to-profitability DCF** + leg rules + runway |
| `other` | anything else (e.g. a GAAP loss with positive owner earnings) | leg rules + runway |

**Path-to-profitability DCF (pre-profit growth only).**
- Revenue follows the engine's own growth schedule (archetype curve and fade, unchanged).
- The FCF margin converges linearly from the **latest year's** margin to a steady-state target over `RAMP_YEARS`, then holds. It runs through the existing D6 fade mechanism (`_cascade_fade`), not a second projector.
- The target comes, in this order, from:
  1. An owner-set target margin (`valuation_constants.target_margin(ticker, profile)`, the same record `Rev DCF (Target Margin)` reads), with the owner's own `ramp_years`. Today that record covers Defense Tech & Space and RKLB.
  2. The **market**: the median EBIT margin of the *profitable* members of the subject's own market+profile peer basket. Each member's margin is its EV/Revenue divided by its EV/EBIT (one EV, so the ratio is EBIT / revenue). EV/EBIT exists only for members with a positive EBIT margin. At least 3 members are needed, from a live basket (industry, profile or sector basis, never a static table). No other market's basket is used.
- The FCF target is that EBIT margin after tax, at the company's filed rate or else its market's statutory rate (`_company_tax_rate`). This is the NOPAT basis `Rev DCF (Target Margin)` already uses. GAAP EBIT expenses SBC, so **full SBC stays a cost**.
- The derivation is published with the target (members, each member's EV/Revenue, EV/EBIT and margin, tax and source) and marked `PROPOSED`.
- The FCF floor is lifted for this name (`fcf_floor = -1`), so the burn years are projected as they are, the way `Rev DCF (Target Margin)` already does.
- The superseded OE<=0 line is removed from the flags, and `GATE_OE_CASCADE` is marked `superseded_by: GATE_LOSSMAKER_PATH`.
- The growth premium's ROIC quality gate does **not** read the projected ROIC, because that ROIC is the assumed peer margin coming back. The multiples legs therefore do not move because the DCF assumed profitability.
- If there is no target, there is no path. The engine keeps today's treatment and says why.
- WACC is the firm CAPM, unchanged, with no overlay.

**Not-applicable legs (`not_applicable_legs`).** A leg whose denominator is known and <= 0 is removed before the blend:
- P/E on net income, Forward P/E and PEG on NTM EPS
- EV/EBITDA, EV/EBIT and their forward versions
- the normalised legs on normalised earnings
- FCF Yield on reported FCF

It is published as `methods_not_applicable`, with its denominator and value. The disclosures say "do not apply to a loss-making company", not "could not be computed". Its weight (and its anchor flag) moves to a revenue multiple from the same basket: the profile's own EV/Revenue legs pro rata, or a new `EV/NTM Revenue` row. For a cyclical it moves to the normalised leg when normalised earnings are positive. It is never displayed, because a figure that does not feed the answer is not shown. A leg whose denominator is simply missing is left to its own None-return.

**Runway and dilution (`runway`, `apply_dilution`).**
- Runway is cash plus short-term investments, divided by the latest year's cash burn (reported FCF, which is cash; SBC is non-cash), times 12.
- Under `RUNWAY_THRESHOLD_MONTHS` the company is assumed to raise enough to restore the threshold, at spot less `ISSUE_DISCOUNT`. Every leg's per-share value becomes `(v x N + raise) / (N + new shares)`.
- The adjustment is applied to `method_values` before the blend, like the rNPV and windfall add-ons. The method table, the blend and the headline therefore carry the same figure.
- The adjustment is affine, so it is dilutive when the leg is above the issue price and accretive below it.
- A leg at or below zero is left as it is, so the blend still drops it. Without this rule the raise's own cash per share became the leg's value, and the IV was set by the assumed issue price, which is spot less the discount. LCID showed this (section C), and it was fixed on 2026-12-04 with a test.

**Output.** `dcf_range[t]["lossmaker"]` holds the state, the path with its target derivation, the not-applicable records and the runway. `dcf_range[t]["methods_not_applicable"]` is the list. There is a gate record `GATE_LOSSMAKER_PATH`. Forward flags carry one line per element that acted. These keys are absent when the flag is off.

**Proposed constants (owner sets them):**

| constant | proposed value |
|---|---|
| `RAMP_YEARS` | 7 |
| `GROWTH_MIN` | 10% |
| `RUNWAY_THRESHOLD_MONTHS` | 24 |
| `ISSUE_DISCOUNT` | 10% |
| `MIN_TARGET_PEERS` | 3 |
| member margin band | (0, 60%) |

## 3. Before / after

**Data, stated plainly.** No API keys or live data were used. Everything below is offline.
- **Part A (synthetic):** the line items are SYNTHETIC, shaped on public loss-makers but not any company's filings. They are run through the full `run_dcf_agent` with every data seam patched (the `tests/test_dcf_fixtures.py` method). The two SaaS cases price on the **real** frozen US "Mature SaaS" basket recorded in `tests/fixtures/golden/MELI/comps.json` (CRM, ADBE, NOW, INTU, WDAY, ADSK; captured 2026-09-16). It is injected as the peer basket so that the target margin has a genuine market derivation. In production the Cybersecurity profile would read its own label basket.
- **Part B:** the 14 recorded golden fixtures (production inputs), replayed with the flag off and on.

Reproduce with `python scripts/lossmaker_before_after.py` and `python scripts/lossmaker_before_after.py --golden`. Spot price is $100 for the SaaS cases, $8 for EV, $40 for chemicals and $12 for biotech.

### A. Synthetic loss-makers (base scenario)

| case | | rating | IV bear / base / bull | 12m target (base) | DCF weight | legs (weight, value) |
|---|---|---|---|---|---|---|
| SYN_SAAS: SBC-heavy SaaS (CRWD-shaped). OE margin −4% every year, GAAP loss, EBITDA +6%, growth 22% | before | **Unrated** (30% of weight computed) | — (indicative 66.27 / 84.03 / 101.78) | — (indicative 106.93) | 0 | EV/Revenue 0.67 @109.57, EV/EBITDA 0.33 @32.93 |
| | after | rated | 53.29 / **94.03** / 128.72 | 109.13 | 0.55 | DCF (FCF+) 0.30 @95.25, NRR-adj DCF 0.25 @95.25, EV/Revenue 0.35 @109.57, EV/EBITDA 0.10 @32.93; P/E not applicable |
| SYN_NEARBE: near-breakeven SaaS. OE −7%..−2% then +3.4% in the latest year | before | rated | 27.56 / **41.71** / 51.53 | 87.92 | 0.55 | DCF (FCF+) 0.30 @26.88, NRR-adj 0.25 @26.88, EV/Rev 0.20 @109.57, P/E 0.15 @4.80, EV/EBITDA 0.10 @42.90 |
| | after | rated | 43.97 / **82.17** / 114.05 | 106.51 | 0.55 | DCF (FCF+) 0.30 @100.45, NRR-adj 0.25 @100.45, multiples unchanged |
| SYN_EV: pre-profit EV maker. Every line negative, 17 months of cash | before | rated | 9.24 / **12.21** / 15.18 | 11.19 | 0 | EV/Revenue 0.64 @8.90, P/BV 0.36 @18.00 (EV/EBITDA "unavailable") |
| | after | rated | 8.63 / **11.25** / 13.88 | 10.54 | 0 | EV/Revenue 0.71 @8.80, P/BV 0.29 @17.38; EV/EBITDA not applicable; 5.8% dilution priced |
| SYN_CHEM: commodity chemical at a cycle trough (latest EBIT −2%) | before | rated | 20.50 / 28.72 / 36.94 | 36.75 | 0 | EV/EBITDA (norm) 0.50, P/BV 0.30, P/E (norm) 0.20 |
| | after | identical | 20.50 / 28.72 / 36.94 | 36.75 | 0 | identical (cyclical: normalised legs kept; 75-month runway) |
| SYN_BIO: pre-approval biotech (control) | before / after | identical | 6.76 / 8.56 / 10.36 | 11.28 | 0 | rNPV 1.00 (excluded as biopharma) |

**Why each material move happens:**

- **SYN_SAAS, Unrated → rated, base 94.03.**
  - Today the OE<=0 cascade finds no positive year and switches off 55% of the profile (both DCF legs), and P/E (15%) has a negative denominator. Only 30% survives, so the name is unrated.
  - After the change, the DCF runs the path. The margin goes from −3.6% (latest) to 22.2% over 7 years. That is a 28.1% median EBIT margin of the six profitable Mature SaaS members after 21% tax: CRM 29.2%, NOW 16.4%, ADBE 36.5%, INTU 29.8%, WDAY 12.8%, ADSK 27.1%. The DCF comes out at 95.25.
  - P/E is named not applicable and its 0.15 moves to EV/Revenue.
  - The bear/bull spread is wide (53 to 129) because the profile's scenario margin rule scales off the target. See open question 5.
- **SYN_NEARBE, base 41.71 → 82.17.**
  - Today the DCF projects the median of the positive years, which is the single +3.4% year, held for ever. The DCF is 26.88, a quarter of the EV/Revenue leg.
  - After the change, it converges from +3.4% to the same 22.2% target and the DCF is 100.45. The multiples are unchanged, and P/E stays because its net income is positive.
  - This is the largest move and the one the owner most needs to judge. It replaces "the business is worth what its thinnest year earned" with "the business converges to its market's profitable-peer margin in 7 years".
- **SYN_EV, base 12.21 → 11.25 (−7.9%).**
  - There is no path, because the static Automotive & EV table has no live basket and no owner target. The engine says so and keeps today's DCF treatment (off).
  - EV/EBITDA (0.15) moves from "unavailable, renormalised pro rata" to "not applicable, weight to EV/Revenue". That is −0.3% of IV, because the weight now goes to the lower EV/Revenue leg instead of being split with P/BV.
  - The runway is 16.7 months against 24, so a $440m raise at $7.20 (5.8% dilution) is priced into both legs. That is −7.5% of IV.
  - The stale "FCF margin below the terminal floor" note on a DCF that carries no weight is no longer published.
- **SYN_CHEM and SYN_BIO** do not move, by design. Cyclical names stay on normalised earnings, and biopharma stays on rNPV.

### B. Golden fixtures (recorded production inputs), flag off vs on

All 14 fixtures are **unchanged** in every scenario. None is a pre-profit grower. BN4.SI is detected as a loss-maker of kind `other`, because its consolidated owner-earnings mean is −10% for a holdco valued on its look-through. It moves nothing: every leg denominator is positive and there is no cash burn.

An earlier draft read the *latest* owner-earnings year as a signal. That flagged BABA and 9988.HK because of their FY26 AI-capex trough, which `GATE_CAPEX_CYCLE_FADE` already owns. Neither moved, but the detection now reads the window mean (see `test_detect_a_capex_trough_year_alone_is_not_a_lossmaker`).

| fixture | profile | IV bear / base / bull, flag off | flag on | detected |
|---|---|---|---|---|
| 02888_HK | Money Center Bank | 245.59 / 302.43 / 364.04 | same | no |
| 09988_HK | China Internet Platform | 71.75 / 88.98 / 169.67 | same | no |
| AAPL | Consumer Technology Ecosystem | 128.07 / 151.59 / 175.91 | same | no |
| BABA | China Internet Platform | 57.26 / 81.48 / 159.27 | same | no |
| BN4_SI | Asian Holding Company (Look-Through) | 7.91 / 10.44 / 13.05 | same | other |
| C38U_SI | S-REIT | 1.33 / 1.72 / 2.18 | same | no |
| COST | Membership / Subscription Retail | 338.23 / 454.63 / 580.45 | same | no |
| D05_SI | Money Center Bank (SG) | 37.20 / 45.08 / 53.90 | same | no |
| FCX | Base Metals | 47.22 / 67.00 / 86.77 | same | no |
| MELI | Hyper-Growth Platform | 2322.64 / 3227.95 / 4180.31 | same | no |
| MU | Memory / DRAM-NAND | 136.08 / 181.48 / 228.56 | same | no |
| SCHW | Brokerage | 49.83 / 67.34 / 86.10 | same | no |
| U96_SI | Conglomerate / Industrial (SG) | 2.33 / 3.71 / 6.67 | same | no |
| V | Payment Networks | 252.69 / 309.65 / 356.68 | same | no |

The golden set holds no loss-maker, so Part A is the only evidence of the path's effect. Before switching the flag on, the owner should run real names through it: CRWD, SNOW, RIVN, LCID, PLTR's history, and an HK/SG pre-profit name. Use a live local run on :8004 with the flag on, or record new golden fixtures for them (`scripts/record_golden_fixtures.py`, which needs live keys). Part C does this for eight names.

### C. Real names (recorded 2026-12-04)

**How these were recorded.**
- Eight names were recorded into `tests/fixtures/lossmaker_real/`, a new directory. The 14 goldens and their tests are untouched, and no golden baseline moves.
- Each fixture is one `run_dcf_agent` run under `golden_capture.Recorder`, using live FMP and no LLM calls. It was recorded with the flag off and then on, so that both paths' calls are in the fixture.
- Peer baskets came from a scratch copy of the **production** comps store (refreshed 2026-11-28; read-only SELECT). The local sqlite store was 58 days old, past `MAX_AGE_DAYS = 14`.
- ANT, 09866.HK (NIO) and 09868.HK (XPeng) freeze their LLM inputs from the latest production `web_runs` row (2026-12-03). CRWD, SNOW, RIVN, LCID and GRAB have no production run, so they are recorded from the lookup tables and carry no LLM inputs.
- `comps.json` keeps each field's `members_used`. The golden writer (`comps_from_entry`) drops it. As a result, **a standard golden fixture can never exercise the market-derived target**: it replays with no members, so the path is never applied.
- Every replay has 0 misses and equals its live run.
- Reproduce with `python scripts/lossmaker_before_after.py --real`. It is offline: one subprocess per fixture per mode.

**Results, base scenario. Spot is in the trading currency.** In the legs column, `w @ v` means the leg's weight and its per-share value.

| name (profile) | spot | flag | rating | IV bear / base / bull | 12m base | DCF w | legs (w @ v) |
|---|---|---|---|---|---|---|---|
| CRWD (Cybersecurity) | 268.13 | off | rated | 21.79 / 28.60 / 35.43 | 202.95 | 0.65 | DCF (FCF+) .35 @10.88, NRR-adj .29 @10.88, EV/Rev .24 @58.23, EV/EBITDA .12 @66.81; P/E unavailable |
| | | on | rated | 25.01 / **33.05** / 40.96 | 204.67 | 0.55 | DCF .30, NRR .25 @10.88, EV/Rev .35 @58.23, EV/EBITDA .10 @66.81; P/E not applicable |
| SNOW (Growth SaaS) | 291.86 | off | rated | 69.45 / 92.13 / 109.15 | 245.03 | 0 | EV/NTM Rev .18 @110.26, EV/Rev .06 @79.98, Fwd P/E .40 @76.28 (shown as effective weights) |
| | | on | rated | 31.40 / **75.04** / 102.89 | 238.43 | 0.80 | NRR-adj .35, DCF .25, Rev DCF (ARR) .20 all @68.13; EV/NTM Rev .15 @110.26, EV/Rev .05 @79.98 |
| RIVN (Auto & EV) | 12.49 | off | rated | 3.78 / 4.03 / 5.65 | 9.17 | 0 | EV/Rev .50 @4.83, P/BV .29 @4.72, EV/EBITDA .21 @1.22 |
| | | on | rated | 3.81 / **4.80** / 5.79 | 9.59 | 0 | EV/Rev .71 @4.83, P/BV .29 @4.72; path DCF −1.17 dropped |
| LCID (Auto & EV) | 2.73 | off | **Unrated** (20%) | — (indicative 3.07) | — | 0 | P/BV 1.00 @3.07; EV/Rev 0.00 dropped |
| | | on | **Unrated** (20%) | — (indicative 2.53) | — | 0 | P/BV 1.00 @2.53 (after dilution); EV/Rev 0.00 dropped |
| ANT (Mature SaaS) | 112.53 | off | rated | −11.97 / 4.74 / 61.84 | 82.62 | 0 | Fwd P/E 1.00 @4.74 (prod 2026-12-03: same 4.74 at 119.45) |
| | | on | rated | 19.34 / **19.34** / 50.72 | 72.82 | 0 | Fwd P/E .50 @4.74, EV/NTM Rev .50 @33.94; path DCF −10.22 dropped |
| GRAB (routed to Mature SaaS) | 2.78 | off | rated | 2.16 / 2.73 / 3.92 | 3.03 | 0.30 | Fwd P/E .35 @2.83, DCF .30 @3.14, EV/EBITDA .20 @3.70, FCF Yield .15 @0.41 |
| | | on | rated | 2.16 / **3.72** / 5.56 | 3.41 | 0.30 | same legs, DCF @6.41 |
| 09866.HK NIO (Auto & EV) | 20.02 | off | rated | 17.83 / 19.89 / 22.09 | 21.95 | 0 | EV/Rev .64 @29.57, P/BV .36 @2.94 (prod: 19.31) |
| | | on | rated | 17.63 / **25.99** / 29.20 | 24.29 | 0.30 | EV/Rev .50 @30.67, DCF .30 @33.36, P/BV .20 @3.23 |
| 09868.HK XPeng (Auto & EV) | 32.48 | off | rated | 21.13 / 21.95 / 35.61 | 31.85 | 0.60 | DCF .60 @17.80, P/BV .40 @28.17 (prod 2026-12-03: **Unrated**, DCF −0.40 dropped) |
| | | on | rated | 11.66 / **16.53** / 34.17 | 29.75 | 0.44 | DCF .44 @16.69, P/BV .30 @28.17, EV/NTM Rev .26 @2.96 |

**Detection, target, runway (flag on).**

| name | kind (signals ≤ 0) | target margin derivation | runway / dilution |
|---|---|---|---|
| CRWD | `other` (NI, EBIT; OE mean **+5.3%**, growth 22%) | no path (OE mean > 0) | no burn |
| SNOW | `pre_profit_growth` (all four; OE mean −20.0%, latest −13.3%) | US *Software − Application*, 8 members: SAP 29.5, SHOP 16.7, CRM 29.2, UBER 9.0, ADP 27.1, NOW 14.1, ADBE 36.5, CDNS 32.1 → median EBIT 28.1%, tax 21% (US statutory) → FCF 22.2%; −13.3% → 22.2% over 7y | no burn |
| RIVN | `pre_profit_growth` (all four; OE mean −185%, latest −60.2%) | US *Consumer Cyclical* **sector** basket, 3 members: TM 10.6, RACE 30.0, GM 2.1 → 10.6%, tax 21% → 8.4%; −60.2% → 8.4% over 7y | 26.5 months (cash 5.5bn, burn 2.5bn): none |
| LCID | `other` (all four; growth 7.4% < 10%) | no path (growth) | **2.9 months** (cash 0.94bn, burn 3.83bn): raise 6.72bn at 2.46, **89.6% dilution** |
| ANT | `pre_profit_growth` (all four; OE mean −1940%, latest −93.1%) | US *Mature SaaS*, 6: CRM 29.2, NOW 14.1, ADBE 36.5, INTU 30.8, ADSK 26.7, WDAY 12.2 → 28.0%, tax 21% → 22.1%; −93.1% → 22.1% over 7y | 572 months (cash 131.8bn): none |
| GRAB | `pre_profit_growth` (OE only; OE mean −10.7%, latest −7.7%) | US *Mature SaaS* (same 6) → 22.1%; −7.7% → 22.1% | no burn |
| NIO | `pre_profit_growth` (all four; OE mean −20.9%, latest −3.4%) | HKSE *Auto − Manufacturers*, 5: 1211 BYD 4.5, 0175 Geely 4.1, 2333 GWM 3.4, 1585 Yadea 7.0, 2451 1.5 → 4.1%, tax 25% (CN statutory) → 3.1%; −3.4% → 3.1% | 248 months: none |
| XPeng | `pre_profit_growth` (OE, NI, EBIT; OE mean −20.0%, latest **+6.2%**) | same HK basket → 3.1%; start capped at the target, so **3.1% flat** (today: median of positive years 6.2%) | no burn |

**Why each moved:**
- **CRWD +16%.** P/E (0.15) is not applicable on −0.16bn net income, and its weight moves to EV/Revenue. The DCF is unchanged.
- **SNOW −19%.** The DCF family (0.80) comes back on the path at 68.13, below the 92 multiples-only blend it replaces.
- **RIVN +19%.** EV/EBITDA at 1.22 is not applicable, and its 0.15 moves to EV/Revenue at 4.83. The path DCF is negative, so it is dropped.
- **LCID: no change in rating.** Dilution priced at 2.9 months of runway lowers P/BV from 3.07 to 2.53.
- **ANT 4.74 → 19.34.** EV/EBITDA and FCF Yield are not applicable, and their weight moves to EV/NTM Revenue at 33.94. The path DCF is negative, so it is dropped. Forward P/E at 4.74 still carries half the weight.
- **GRAB +36%.** The DCF converges to a SaaS margin, and the DCF leg moves from 3.14 to 6.41.
- **NIO +31%.**
  - The DCF comes back at 33.36.
  - EV/EBITDA moves to EV/Revenue.
  - The growth premium goes from 0.91 to 1.0, which raises the multiples (see concern 6).
- **XPeng −25%.**
  - The DCF margin falls from 6.2% to 3.1%.
  - Forward P/E (negative NTM EPS) is not applicable, and its 0.175 moves to a **new** EV/NTM Revenue row at 2.96.

**Concerns (flagged, not fixed unless stated):**
1. **LCID: the dilution map resurrected a dropped leg. FIXED, behind the flag.** Before the fix, EV/Revenue at 0.00 became 2.21 (the raise's cash per share), and LCID went from Unrated to **rated at base 2.30 against a 2.74 spot**. That IV was set by the assumed issue price. `apply_dilution` now leaves a leg at or below zero unchanged, tested in `test_dilution_never_turns_a_non_positive_leg_positive`. No constant was changed.
2. **A path that is applied but does nothing.**
   - RIVN and ANT start the ramp deep in burn (−60%, −93%), and a linear 7-year ramp gives a negative DCF, which is dropped.
   - The forward flag still says "Path to profitability: ... −93.1% → 22.1%" about a leg that carries no weight. That breaks the rule against display-only figures.
3. **ANT stays absurd: IV/spot 0.17.**
   - The engine values ANT on its FY2025 annual revenue of 4.6bn. TTM revenue (Q4-25 to Q3-26) is 35.3bn, about 7.7 times higher. Growth is capped at 22%.
   - Forward P/E on consensus EPS of 0.31 keeps 50% of the weight at 4.74.
   - Reported EBITDA of −41.9bn is non-operating fair-value loss (operating income is −8.1bn). The sign is the same, so the "not applicable" call still holds.
   - Neither problem is a loss-maker-path problem. The flag does not fix ANT.
4. **Inappropriate target baskets.**
   - GRAB is routed to *Mature SaaS* (it has no lookup profile), so a ride-hailing, delivery and fintech business converges to a 28% SaaS EBIT margin. It is also taxed at the US 21%, though GRAB is Singapore-domiciled.
   - RIVN's target comes from a 3-member **sector** basket that includes Ferrari (30%).
   - SNOW's application-software basket includes UBER and SHOP.
5. **XPeng: a start above the target is capped down to it.** `margin_path` never starts above the target. A grower whose latest owner earnings already beat the peer median is cut to that median.
6. **The multiples do move: NIO.** "Growth premium withheld" sets the premium to 1.0. Flag off, it was 0.91, a discount produced by a positive forward ROIC on the old projection. With the flag on, P/BV rises 9.9% and EV/Revenue rises 3.7%. Section 2's statement that the multiples do not move holds only when the flag-off premium is 1.0.
7. **Scenario spread.**
   - SNOW's bear goes from 69 to 31.
   - For ANT the bear equals the base (19.34), and with the flag off ANT publishes a **negative** bear IV (−11.97). That is pre-existing.
   - For GRAB the bear is unchanged while the base and bull rise.
8. **EV/NTM Revenue from a low-margin OEM basket.** HK auto trades at 0.20x NTM revenue, which gives XPeng 2.96 against a 32.48 spot. RIVN's EV/Revenue is 4.83 against 12.49. This bears on Q7.
9. **Display.** A per-share denominator prints with `:,.0f`, so XPeng's NTM EPS shows as "−1".
10. **XPeng off-mode replay does not match production.**
    - Production on 2026-12-03 has XPeng **Unrated**, with the DCF at −0.40 dropped.
    - This replay has it rated, with DCF 17.80 at a 6.2% median-of-positive margin.
    - The likely cause is the flags replay pins off (FILING_FACTS, CAPM_LIVE_RF, CYCLE_LONG_HISTORY and others) or a data change since then. This has not been investigated.
11. **CRWD.** IV/spot is 0.12 both before and after. It is on the full-SBC owner-earnings DCF (owner decision, not re-proposed). Its kind is `other`, because its OE mean is positive, so the flag only re-routes P/E.

## 4. Open questions for the owner

1. **Steady-state margin.**
   - Is "median EBIT margin of the profitable members of the same market+profile basket, after tax" the right target? Alternatives:
     - a top-quartile margin (for category leaders)
     - the subject's own guided long-term margin, when management states one (the guidance-forecast `medium_term_target`)
     - the owner-set `target_margins` entry, which already wins when recorded
   - Should a profile record a margin haircut for loss-makers that never reach peer scale?
2. **NOPAT vs FCF target.** The target is EBIT × (1 − tax), with no reinvestment drag in the steady state. This is the same basis as `Rev DCF (Target Margin)`. Should a sales-to-capital reinvestment charge apply once the charge is wired live (it is inert today)?
3. **Ramp length.** Proposed 7 years, linear. Should it scale with the gap (e.g. 1 year per 5pp) or follow the profile's archetype?
4. **Which kinds get the path.** Only `pre_profit_growth` (owner earnings <= 0 and growth >= 10%) is proposed. A near-breakeven grower (SYN_NEARBE) moves from the median-of-positive-years cascade to the path. Do you want that, or should the path apply only when no positive year exists?
5. **Scenario spread on the path.** The existing margin-move rule scales off the base margin, now the target. That gives bear 53 / bull 129 on SYN_SAAS. Should bear/bull move the target margin, the ramp length, or both?
6. **Runway threshold and issue discount.** The proposal is 24 months and 10%. Should a name with an undrawn revolver count it as cash? Should the dilution apply only when IV is above the issue price (it is accretive below)?
7. **Revenue leg for a not-applicable weight.** It moves to the basket's EV/Revenue. For low-gross-margin loss-makers (EVs, hardware), should it be EV/Gross-profit? The comps store holds no peer gross margin today, so that would need a new store field before it could be derived from the market.
8. **Structural decline / other.** These keep today's DCF (disabled when no positive year). Is that the treatment you want, or a turnaround model (cycle.py phase 3)?

## 5. Turning it on

- Locally: set `LOSSMAKER_VALUATION=on` in the backend and worker environment. It is read per run, so no restart of the code path is needed beyond the process env.
- In production: set the variable on both Railway services, the web service `ai-hedge-fund` and the worker. That should happen only after sign-off and after acceptance (or replacement) of the proposed constants in `src/agents/analysis/lossmaker.py`.
- Golden replay keeps the flag pinned off (`golden_capture.PINNED_ENV`). Turning it on in production does not move the goldens. A re-baseline is needed only if the owner decides the goldens should run with it on.
- To roll back: unset the variable, or set `LOSSMAKER_VALUATION=off`.

Files: `src/agents/analysis/lossmaker.py` (new), `src/agents/analysis/dcf_agent.py` (gated wiring), `src/utils/report_disclosures.py` (not-applicable and runway disclosures), `src/memory/golden_capture.py` (pin), `scripts/lossmaker_before_after.py` (harness), `tests/test_lossmaker_valuation.py`.
