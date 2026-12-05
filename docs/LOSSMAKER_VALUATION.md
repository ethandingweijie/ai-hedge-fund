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
- The FCF margin converges linearly from the **latest year's** margin to a steady-state target over a ramp that scales with the gap (2026-12-05, below), then holds. It runs through the existing D6 fade mechanism (`_cascade_fade`), not a second projector.
- The target comes, in this order, from:
  1. An owner-set target margin (`valuation_constants.target_margin(ticker, profile)`, the same record `Rev DCF (Target Margin)` reads), with the owner's own `ramp_years`. Today that record covers Defense Tech & Space and RKLB.
  2. The **market**: the median EBIT margin of the *profitable* members of the subject's own market+profile peer basket. Each member's margin is its EV/Revenue divided by its EV/EBIT (one EV, so the ratio is EBIT / revenue). EV/EBIT exists only for members with a positive EBIT margin. At least 5 members are needed, from the subject's own industry or profile basket (rule of 2026-12-05, below; the 2026-12-04 draft accepted 3 members and sector baskets). No other market's basket is used.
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

**Changes of 2026-12-05 (owner "go" on the 2026-12-04 fixes and recommendations).** All behind the same flag; off is unchanged.
- **Stale fiscal-year base (defect 1).** When trailing-twelve-month revenue differs from the latest fiscal year's by at least `STALE_BASE_GAP` (PROPOSED 50%), the latest row's flows roll to the sum of the four newest quarters, and the balance sheet moves to the newest quarter (`ttm_base`). The four quarters must be newer than the year end, 75-105 days apart (a half-yearly reporter's rows are not quarters) and all carry revenue. A flow missing from any quarter keeps its fiscal-year figure and is named in the flag. It is **scoped to a loss-making fiscal year** (net income or EBIT ≤ 0 on the latest annual row): rolled for every name, it moved the golden MU (a memory cyclical into its peak) from 181 to 498 base, so extending it is open question 9. It is published as `dcf_range[t]["ttm_base"]` with a disclosure.
- **Own-market basket rule (defect 2).** The target margin and the revenue-multiple fallback need an **industry or profile** basket of at least 5 members from the subject's own market (`basket_problem`, `MIN_TARGET_PEERS = MIN_BASKET_MEMBERS = 5`). Refused: a sector basket, a static table, another market's basket, EV/Revenue and EV/EBIT from different baskets, and a profile basket when the profile was picked by the classifier's fallback ladder rather than assigned (router, lookup table or override). Fewer than 5 profitable members carrying both multiples means no market target. With no qualifying basket there is no path, and a not-applicable leg's weight is **not** moved: the leg stays in the method set, drops as it does today and is renormalised, and the flag says why.
- **Tax (defect 2).** Company filed rate (median of at least two years), else the statutory rate of the company's domicile (FMP profile `country`: US, HK, SG, CN or JP), else the old listing-market rule.
- **No display-only figures (defect 3).** A path whose DCF carries no weight in any scenario is withdrawn: the "Path to profitability" line is replaced by "Path to profitability not used: the DCF on the path is not positive in any scenario ...", the gate is marked not applied, and `path` keeps only `withdrawn_target` for audit. Where the DCF carries weight in some scenarios only, the flag says which. Under the flag, a dropped non-positive leg is named without its value ("Non-positive leg dropped: DCF is not positive (30% of intended weight renormalised ...)"). A not-applicable leg's per-share denominator prints with two decimals.
- **Ramp scales with the gap (Q3).** `ramp_years = ceil(|target - latest| / 5pp)`, bounded to 3-10 years (`RAMP_PP_PER_YEAR`, `RAMP_MIN_YEARS`, `RAMP_MAX_YEARS`, all PROPOSED). An owner-set record's own ramp still wins.
- **Fade down (Q3).** A latest margin above the target fades down to it over the ramp; it is no longer cut to the target in year 0.
- **Scenarios vary the ramp (Q5).** Bear takes 1.5x the base ramp, bull 0.75x, bounded to 3 years and the 10-year horizon (`SCENARIO_RAMP`, PROPOSED). The target is the same in every scenario and the margin multiplier is not applied on the path (`md_abs = 0`). A guidance forecast that holds the margin at history (no guided margin) gives way to the path; a guided margin governs and the path says so.
- **Undrawn committed credit (Q6).** The SEC companyfacts parser now reads `LineOfCreditFacilityRemainingBorrowingCapacity` (newest annual filing, at most 18 months old) into `filing_facts[t]["liquidity"]`. The runway counts it as liquidity and the flag names the concept and the cash-only runway. Only US filers have it, and only where the filing tags it. Golden and loss-maker replays pin `FILING_FACTS` off, so none of the recorded names exercises it.
- **EV/Gross profit for low-gross-margin loss-makers (Q7).** A loss-maker whose own gross margin is below `LOW_GROSS_MARGIN` (PROPOSED 25%) moves its not-applicable weight to a new `EV/Gross Profit` row instead of a revenue multiple. The leg prices TTM gross profit on the basket's median EV / gross profit. The comps store gains `ev_gross_profit`: each member's EV/Revenue over its TTM gross margin, from the `ratios-ttm` call the refresh already makes (`grossProfitMarginTTM`), band 0.1-200x, restated onto the subject's EV basis like the other EV fields. It needs the same qualifying basket. With gross profit not positive, neither EV/Gross profit nor a revenue multiple prices the business and the weight is renormalised. With the flag off, the field is dropped from the peer dict, so no run shows it.
- **Profitable history is not pre-profit (Meituan).** A new kind, `profitable_history`: at least `PROFIT_HISTORY_YEARS` (PROPOSED 2) window years with EBIT > 0. It ranks after cyclical and structural decline and before pre-profit growth. It gets the leg rules and runway, never the path to a peer margin.
- **Destination legs the profile excludes.** A not-applicable weight never moves to a leg the profile excludes (China Internet Platform excludes EV/NTM Revenue). The record says so and the weight is renormalised.
- **P/E (norm) denominator.** P/E (norm) is judged on what the leg prices: the memory through-cycle EPS, else the normalised net income without pre-profit ramp years (non-cyclical, non-bank), else the 5-year mean.

**Second round of 2026-12-05 (owner "go" on the stress-test recommendations; section 6). Behind the same flag:**
- **A withdrawn path restores the flag-off DCF state (IONQ).**
  - When the path is withdrawn, the name is valued again in the same run with the path suppressed (`state["data"]["_lossmaker_suppress_path"]`).
  - Nothing computed on the path, such as a negative DCF that an unrated name would otherwise publish as its indicative value, survives.
  - The withdrawn record (`path.withdrawn`, `path.restored`), a "Path to profitability not used" line and the gate record are kept.
- **No TTM roll for a biopharma or a fiscal year under the pre-revenue floor (CRSP).** "Biopharma" means the sector, or an FMP industry that is biotech, pharmaceutical or drug. The floor is `PRE_REVENUE_FLOOR`, the engine's own 10m.
- **Runway burn is operating cash flow less maintenance capex (CRWV).**
  - Maintenance capex is the accepted figure where one is recorded. Otherwise it is D&A capped at total capex, the proxy the Distributable CF Yield leg already uses.
  - Without operating cash flow, reported FCF stands in. The flag names the basis.
- **`profitable_history` and `turnaround` never move a not-applicable weight to a revenue multiple (INTC, CRWD).**
  - The weight goes to the normalised spelling (P/E (norm), EV/EBITDA (norm)) when its denominator is positive.
  - Otherwise the leg stays and is renormalised as today.
- **An owner-set target record keeps its base ramp, and bear / bull vary it 1.5× / 0.75× (RKLB: 8 / 5 / 4).** `Rev DCF (Target Margin)` reads the scenario's ramp on the path.
- **`turnaround` kind (BA).** A structural decline with a `valuation_constants.json["turnaround_margins"]` record (`turnaround_margin()`, the same shape as `target_margins`) is a turnaround.
  - Its normalised EBIT becomes the owner-set through-cycle EBIT margin × current revenue, which prices EV/EBIT (norm).
  - It is published as `lossmaker.turnaround` with the margin, its basis and the replaced figure. It never gets a peer margin.
- **EV/Gross profit guard.** The store field is computed only for members with a positive TTM operating margin. At valuation, the leave-one-out median ratio must be ≤ `EVGP_LOO_MAX`, and the record publishes the basket, its members and the range (`lossmaker.ev_gross_profit_basket`).

**Constants (owner sets them):**

| constant | proposed value | basis |
|---|---|---|
| `RAMP_PP_PER_YEAR`, `RAMP_MIN_YEARS`, `RAMP_MAX_YEARS` | 5pp per year, 3-10 years | **ACCEPTED 2026-12-05** |
| `RAMP_YEARS` | 7 | kept only as the default when no gap is known |
| `SCENARIO_RAMP` | bear 1.5x, base 1.0x, bull 0.75x | **ACCEPTED 2026-12-05**; applies to an owner-set ramp too |
| `GROWTH_MIN` | 10% | unchanged |
| `PROFIT_HISTORY_YEARS` | 2 | **ACCEPTED 2026-12-05** |
| `RUNWAY_THRESHOLD_MONTHS` | 24 | unchanged |
| `ISSUE_DISCOUNT` | 10% | unchanged |
| `MIN_TARGET_PEERS`, `MIN_BASKET_MEMBERS` | 5 | **ACCEPTED 2026-12-05** |
| `STALE_BASE_GAP` | 50% | **ACCEPTED 2026-12-05**; never for a biopharma or a fiscal year under `PRE_REVENUE_FLOOR` (10m, the engine's own) |
| `LOW_GROSS_MARGIN` | 25% | **ACCEPTED 2026-12-05** (US auto median 14.8%, HKSE 13.7%) |
| `EVGP_LOO_MAX` | 1.75 | ACCEPTED 2026-12-05: screened baskets 1.29 (US) and 1.60 (HK); the unscreened XPeng basket 2.44 fails (section 3C) |
| `turnaround_margins` BA | 7.8% EBIT | ACCEPTED 2026-12-05: Boeing's own 2009-2018 median (section 6) |
| member margin band | (0, 60%) | unchanged |

## 3. Before / after

**Data, stated plainly.** No API keys or live data were used. Everything below is offline.
- **Part A (synthetic):** the line items are SYNTHETIC, shaped on public loss-makers but not any company's filings. They are run through the full `run_dcf_agent` with every data seam patched (the `tests/test_dcf_fixtures.py` method). The two SaaS cases price on the **real** frozen US "Mature SaaS" basket recorded in `tests/fixtures/golden/MELI/comps.json` (CRM, ADBE, NOW, INTU, WDAY, ADSK; captured 2026-09-16). It is injected as the peer basket so that the target margin has a genuine market derivation. In production the Cybersecurity profile would read its own label basket.
- **Part B:** the 14 recorded golden fixtures (production inputs), replayed with the flag off and on.

Reproduce with `python scripts/lossmaker_before_after.py` and `python scripts/lossmaker_before_after.py --golden`. Spot price is $100 for the SaaS cases, $8 for EV, $40 for chemicals and $12 for biotech.

### A. Synthetic loss-makers (base scenario; re-run 2026-12-05)

| case | | rating | IV bear / base / bull | 12m target (base) | DCF weight | legs (weight, value) |
|---|---|---|---|---|---|---|
| SYN_SAAS: SBC-heavy SaaS (CRWD-shaped). OE margin −4% every year, GAAP loss, EBITDA +6%, growth 22% | before | **Unrated** (30% of weight computed) | — (indicative 66.27 / 84.03 / 101.78) | — | 0 | EV/Revenue 0.67 @109.57, EV/EBITDA 0.33 @32.93 |
| | after | rated | 62.59 / **95.85** / 124.25 | 109.54 | 0.55 | DCF (FCF+) 0.30 @98.55, NRR-adj DCF 0.25 @98.55, EV/Revenue 0.35 @109.57, EV/EBITDA 0.10 @32.93; P/E not applicable; ramp 6y (bear 9 / bull 4) |
| SYN_NEARBE: near-breakeven SaaS. OE −7%..−2% then +3.4% in the latest year | before | rated | 27.56 / **41.71** / 51.53 | 87.92 | 0.55 | DCF (FCF+) 0.30 @26.88, NRR-adj 0.25 @26.88, EV/Rev 0.20 @109.57, P/E 0.15 @4.80, EV/EBITDA 0.10 @42.90 |
| | after | rated | 56.51 / **86.11** / 109.29 | 107.38 | 0.55 | DCF (FCF+) 0.30 @107.61, NRR-adj 0.25 @107.61, multiples unchanged; ramp 4y (bear 6 / bull 3) |
| SYN_EV: pre-profit EV maker. Every line negative, 17 months of cash | before | rated | 9.24 / **12.21** / 15.18 | 11.19 | 0 | EV/Revenue 0.64 @8.90, P/BV 0.36 @18.00 (EV/EBITDA "unavailable") |
| | after | rated | 9.12 / **11.92** / 14.72 | 11.03 | 0 | EV/Revenue 0.64 @8.80, P/BV 0.36 @17.38; EV/EBITDA not applicable, weight **not** moved (static basket, no qualifying basket); 5.8% dilution priced |
| SYN_CHEM: commodity chemical at a cycle trough (latest EBIT −2%) | before / after | identical | 20.50 / 28.72 / 36.94 | 36.75 | 0 | EV/EBITDA (norm) 0.50, P/BV 0.30, P/E (norm) 0.20 (cyclical; 75-month runway) |
| SYN_BIO: pre-approval biotech (control) | before / after | identical | 6.76 / 8.56 / 10.36 | 11.28 | 0 | rNPV 1.00 (excluded as biopharma) |

Changes from the 2026-12-04 run, all from the owner's 2026-12-05 decisions:
- **SYN_SAAS and SYN_NEARBE.** The ramp now scales with the gap: 25.8pp gives 6 years, 18.8pp gives 4. Bear and bull vary the ramp rather than the margin, so the bear rises from 53.29 to 62.59 on SAAS.
- **SYN_EV.** The weight move is withdrawn, because a static table is not a qualifying basket. The −0.3% from moving the weight is gone; the dilution remains.

The 2026-12-04 commentary below is kept for the record. Its numbers are the 2026-12-04 run.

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

Re-run 2026-12-05 after the rebase onto main ca4473f4: all 14 fixtures are **unchanged** flag on vs off in every scenario. 09988.HK, BABA, BN4.SI and SCHW have different flag-off figures from 2026-12-04 because of main's own changes since then (the table shows today's). None is a pre-profit grower. BN4.SI is detected as a loss-maker, now of kind `profitable_history` (it was `other`), because its consolidated owner-earnings mean is −10% for a holdco valued on its look-through while EBIT was positive in at least two window years. It moves nothing: every leg denominator is positive and there is no cash burn. The stale-base roll does not touch MU (see section 2).

An earlier draft read the *latest* owner-earnings year as a signal. That flagged BABA and 9988.HK because of their FY26 AI-capex trough, which `GATE_CAPEX_CYCLE_FADE` already owns. Neither moved, but the detection now reads the window mean (see `test_detect_a_capex_trough_year_alone_is_not_a_lossmaker`).

| fixture | profile | IV bear / base / bull, flag off | flag on | detected |
|---|---|---|---|---|
| 02888_HK | Money Center Bank | 245.59 / 302.43 / 364.04 | same | no |
| 09988_HK | China Internet Platform | 72.72 / 89.68 / 170.54 | same | no |
| AAPL | Consumer Technology Ecosystem | 128.07 / 151.59 / 175.91 | same | no |
| BABA | China Internet Platform | 57.97 / 81.99 / 159.91 | same | no |
| BN4_SI | Asian Holding Company (Look-Through) | 7.88 / 10.40 / 12.98 | same | profitable_history |
| C38U_SI | S-REIT | 1.33 / 1.72 / 2.18 | same | no |
| COST | Membership / Subscription Retail | 338.23 / 454.63 / 580.45 | same | no |
| D05_SI | Money Center Bank (SG) | 37.20 / 45.08 / 53.90 | same | no |
| FCX | Base Metals | 47.22 / 67.00 / 86.77 | same | no |
| MELI | Hyper-Growth Platform | 2322.64 / 3227.95 / 4180.31 | same | no |
| MU | Memory / DRAM-NAND | 136.08 / 181.48 / 228.56 | same | no |
| SCHW | Brokerage | 49.83 / 67.62 / 86.56 | same | no |
| U96_SI | Conglomerate / Industrial (SG) | 2.33 / 3.71 / 6.67 | same | no |
| V | Payment Networks | 252.69 / 309.65 / 356.68 | same | no |

The golden set holds no loss-maker, so Part A is the only evidence of the path's effect. Before switching the flag on, the owner should run real names through it: CRWD, SNOW, RIVN, LCID, PLTR's history, and an HK/SG pre-profit name. Use a live local run on :8004 with the flag on, or record new golden fixtures for them (`scripts/record_golden_fixtures.py`, which needs live keys). Part C does this for ten names.

### C. Real names (re-recorded 2026-12-05; second owner round applied)

**How these were recorded.**
- Ten names are in `tests/fixtures/lossmaker_real/`: the eight from 2026-12-04, plus Meituan (03690.HK) and Guardian Metal (GMTL). They were all re-recorded on 2026-12-05 with the fixes in place. The 14 goldens are untouched.
- Each fixture is one `run_dcf_agent` run under `golden_capture.Recorder`, recorded flag off and then flag on.
  - Data: live FMP, with no LLM calls.
  - Peer baskets: a scratch copy of the **production** comps store (refreshed 2026-11-28, read-only SELECT).
  - EV/Gross profit: the scratch copy was given the new `ev_gross_profit` field for the US and HKSE *Auto − Manufacturers* industry baskets, computed by the new refresh code (`ev_gross_profit_from_ttm`) from live `ratios-ttm` rows. Production's store has no such field until its next weekly refresh, so in production today these legs would have no basket and the weight would be renormalised.
- ANT, NIO, XPeng and Meituan freeze their LLM inputs from the latest production `web_runs` row (2026-12-03). The others have no production run.
- The replay now also restores that run's archived guidance-forecast block (`archived_state_patch`, defect 4).
- RIVN, LCID, NIO and XPeng were re-recorded again after the EV/Gross profit guard changed the store field (below).
- Every replay has 0 misses. Reproduce with `python scripts/lossmaker_before_after.py --real`. `tests/test_lossmaker_real.py` pins the defects on these fixtures, one fresh interpreter per replay.

**Results.** Spot is in the trading currency. `w @ v` means the leg's weight and its per-share value.

| name (profile) | spot | flag | rating | IV bear / base / bull | 12m target bear / base / bull | DCF w | legs (w @ v) |
|---|---|---|---|---|---|---|---|
| CRWD (Cybersecurity) | 267.31 | off | rated | 21.79 / 28.60 / 35.43 | 199.74 / 202.36 / 205.00 | 0.65 | DCF (FCF+) .35 @10.88, NRR-adj .29 @10.88, EV/Rev .24 @58.23, EV/EBITDA .12 @66.81 |
| | | on | rated | **identical** (21.79 / 28.60 / 35.43) | identical | 0.65 | P/E not applicable; `profitable_history` with no positive normalised leg, so its weight is renormalised as today (was +16% on EV/Revenue before the second round) |
| SNOW (Growth SaaS) | 293.19 | off | rated | 69.45 / 92.13 / 109.15 | 237.22 / 245.99 / 252.56 | 0 | EV/NTM Rev, EV/Rev, Fwd P/E (DCF family off) |
| | | on | rated | 44.55 / **71.96** / 94.41 | 227.60 / 238.19 / 246.87 | 0.80 | NRR-adj .35, DCF .25, Rev DCF (ARR) .20 all @64.28; EV/NTM Rev .15 @110.26, EV/Rev .05 @79.98 |
| RIVN (Auto & EV) | 12.31 | off | rated | 3.78 / 4.03 / 5.65 | 8.93 / 9.07 / 9.97 | 0 | EV/Rev .50 @4.83, P/BV .29 @4.72, EV/EBITDA .21 @1.22 |
| | | on | rated | 3.33 / **4.16** / 4.99 | 9.14 (base) | 0 | EV/Rev .50 @4.83, P/BV .29 @4.72, **EV/Gross Profit .21 @1.84**; no path (sector basket) |
| LCID (Auto & EV) | 2.73 | off | **Unrated** (20%) | — (indicative 2.30 / 3.07 / 3.83) | — | 0 | P/BV 1.00 @3.07; EV/Rev dropped (≤ 0) |
| | | on | **Unrated** (20%) | — (indicative 2.45 / 2.54 / 2.64) | — | 0 | P/BV 1.00 @2.54 after 88.2% dilution; EV/EBITDA kept out (gross profit < 0) |
| ANT (Mature SaaS) | 126.00 | off | rated | −29.95 / 4.74 / 61.84 | 0.32 / 92.29 / 114.37 | 0 | Fwd P/E 1.00 @4.74 |
| | | on | rated | 28.86 / **33.30** / 74.12 | 85.52 / 87.98 / 110.52 | 0.30 | Fwd P/E .35 @5.57, DCF (2-stage) .30 @64.92, EV/NTM Rev .35 @33.94; on TTM flows |
| GRAB (ladder → Mature SaaS) | 2.79 | off | rated | 2.16 / 2.73 / 3.92 | 2.82 / 3.04 / 3.49 | 0.30 | Fwd P/E .35 @2.83, DCF .30 @3.14, EV/EBITDA .20 @3.70, FCF Yield .15 @0.41 |
| | | on | rated | **identical** | identical | 0.30 | identical; path refused (ladder basket) |
| 09866.HK NIO (Auto & EV) | 20.02 | off | rated | 17.83 / 19.89 / 22.10 | 21.16 / 21.95 / 22.80 | 0 | EV/Rev .64 @29.57, P/BV .36 @2.94 |
| | | on | rated | 20.90 / **23.52** / 26.32 | 23.60 (base) | 0 | EV/Rev .50 @29.57, P/BV .29 @2.94, **EV/Gross Profit .21 @36.83**; path withdrawn (guided margin governs), name re-valued without it |
| 09868.HK XPeng (Auto & EV) | 32.48 | off | **Unrated** (20%) | — (indicative 21.12 / 28.16 / 34.92) | — | 0 | P/BV 1.00 @28.16 (prod 2026-12-03: Unrated, indicative 28.26) |
| | | on | rated | 17.91 / **24.96** / 32.92 | 33.02 (base) | 0.44 | DCF .44 @21.18, P/BV .30 @28.16, **EV/Gross Profit .26 @27.78** |
| 03690.HK Meituan (China Internet Platform) | 64.95 | off | rated | 21.16 / 26.24 / 30.40 | 48.20 / 51.04 / 53.37 | 0.46 | DCF .46 @23.15, EV/EBITDA (norm) .31 @30.63, P/E (norm) .23 @26.60 (prod: 56.79 with SOTP (analyst), see below) |
| | | on | rated | **identical** | identical | 0.46 | identical; kind `profitable_history`, runway 82 months |
| GMTL (pre-revenue tungsten) | — | off / on | **not valued** | — | — | — | `insufficient_history: only_1_years_min_2` in both modes |

**Detection, target, ramp, runway (flag on).**

| name | kind (signals ≤ 0; why) | target margin derivation | ramp (bear / base / bull) | runway / dilution |
|---|---|---|---|---|
| CRWD | `profitable_history` (NI, EBIT; 2 window years EBIT > 0, OE mean +5.3%) | none (kind never gets the path) | — | no burn |
| SNOW | `pre_profit_growth` (all four; OE mean −20.0%, latest −13.3%, growth 22%) | US industry *Software − Application*, 8 profitable members: SAP 29.5, SHOP 16.7, CRM 29.2, UBER 9.0, ADP 27.1, NOW 14.1, ADBE 36.5, CDNS 32.1 → median EBIT 28.1%; × (1 − 21% US statutory, domicile US) → FCF **22.2%** | −13.3% → 22.2%: gap 35.5pp → **8y** (10 / 8 / 6) | no burn |
| RIVN | `pre_profit_growth` (all four; OE mean −185%) | **refused**: EV/EBIT comes from the *Consumer Cyclical* sector basket (32 members), not an industry/profile basket. The previous TM/RACE/GM intersection is gone | — (DCF stays off as today) | 42.2 months (burn = OCF less maintenance capex, 1.56bn; was 26.5 on FCF): none |
| LCID | `other` (all four; growth 7.4% < 10%) | none (growth) | — | **3.3 months** (cash 0.94bn, burn 3.41bn = OCF less maintenance capex): raise 5.89bn at 2.48, **88.2% dilution** |
| ANT | `pre_profit_growth` (all four on the TTM row; latest −16.8%) | US profile *Mature SaaS*, 6: CRM 29.2, NOW 14.1, ADBE 36.5, INTU 30.8, ADSK 26.7, WDAY 12.2 → 28.0% × (1 − 21%) → **22.1%** | −16.8% → 22.1%: 38.9pp → **8y** (10 / 8 / 6) | 572 months: none |
| GRAB | `pre_profit_growth` (OE only; OE mean −10.7%; 1 year EBIT > 0) | **refused**: *Mature SaaS* was picked by the classifier's fallback ladder (FMP industry "Software − Application"), not assigned | — (today's cascade: median of positive years 13.6%) | no burn |
| NIO | `pre_profit_growth` (all four; OE mean −20.9%, latest −3.4%) | HKSE industry *Auto − Manufacturers*, 5: 1211 BYD 4.5, 0175 Geely 4.1, 2333 GWM 3.4, 1585 Yadea 7.0, 2451 Luyuan 1.5 → 4.1% × (1 − 25% CN statutory, domicile CN) → 3.1%. **Withdrawn**: the guidance forecast carries a guided margin in every scenario, and it governs | — | 248 months: none |
| XPeng | `pre_profit_growth` (OE, NI, EBIT; OE mean −20.0%, latest **+6.2%**) | same HK basket → **3.1%** | +6.2% → 3.1% **fading down**: 3.1pp → 3y floor (4 / 3 / 3) | no burn |
| Meituan | `profitable_history` (NI, EBIT, EBITDA in the latest year; 2 window years EBIT > 0; OE mean +0.13%) | none | — | 92 months: none |
| GMTL | not reached (skipped before the agent's valuation) | — | — | — |

**EV/Gross profit derivation (Q7) and its guard (owner, 2026-12-05).** The multiple is the median of the subject's own-market industry basket. Each value is restated onto the subject's EV basis and the subject is excluded.

- **Guard part 1, at refresh:** only members with a positive TTM operating margin (`operatingProfitMarginTTM` > 0, read from the `ratios-ttm` call the refresh already makes) carry an EV/Gross profit.
- **Guard part 2, at valuation (`EVGP_LOO_MAX` = 1.75, ACCEPTED 2026-12-05):** leave each member out in turn; the highest leave-one-out median may not exceed the lowest by more than 1.75×.
- **Why part 1.** Before the guard, the HK median was **1.73× for XPeng and 3.85× for NIO from the same basket**. Each was the other's member: NIO at 0.27× and XPeng at 4.15× were loss-makers' own multiples.

| subject | basket | members after the guard: EV/Gross profit | median | leave-one-out range (ratio) |
|---|---|---|---|---|
| NIO and XPeng (same) | HKSE *Auto − Manufacturers* | 1211 BYD 3.85, 0175 Geely 0.49, 2333 GWM 5.10, 1585 Yadea 1.73, 2451 Luyuan 6.29 | **3.85×** | 2.79-4.47 (1.60) |
| RIVN and LCID (same) | US *Auto − Manufacturers* | TM 5.88, RACE 17.22, GM 9.96, F 7.59, STLA 1.93, BLBD 5.46 | **6.73×** | 5.88-7.59 (1.29) |

- **How 1.75 was set.**
  - The two screened baskets measure 1.60 and 1.29.
  - The unscreened XPeng basket measures 2.44 (0.27-6.29, with NIO in it) and fails.
  - The unscreened NIO basket measures 1.43, which shows that the operating-margin screen, not the ratio, removes the leave-one-out disagreement.
- **Who drops out.** The screen removes TSLA (a store outlier anyway), HMC (no TTM operating margin on FMP), XPEV, HOG, RIVN and LCID from the US basket, and the NEV makers and other loss-makers from the HK one.
- **Trigger.** A gross margin below `LOW_GROSS_MARGIN` = 25% (ACCEPTED 2026-12-05). The evidence is the two baskets' TTM gross margins:
  - US auto: median 14.8% (16 members). Every member is below 25% except Ferrari (52.2%).
  - HKSE auto: median 13.7% (15). The highest is Seres at 24.3%.

**Root causes of the four defects, and what changed.**
1. **ANT's stale base.** The engine anchors every flow on the last annual row by design; only the balance sheet is refreshed quarterly.
   - ANT's FY2025 revenue (4.585bn) is real, but its trailing four quarters are 35.28bn (×7.70).
   - Fixed at the source: `ttm_base` rolls the flows to the trailing four quarters when they differ from the fiscal year by ≥ 50%.
   - FMP returns no quarterly cash-flow statements for ANT, so FCF, capex and SBC stay annual. The flag names them.
   - The roll is **scoped to a loss-making fiscal year** (net income or EBIT ≤ 0). Applied to every name, it moved the golden MU (a memory cyclical into its peak) from 181 to 498 base. Extending it is open question 9.
   - Result: ANT rated at 33.30 (was 4.74). The DCF on the path carries 0.30 at 64.92, and EV/EBITDA and FCF Yield move to EV/NTM Revenue.
   - Forward P/E (consensus EPS) still carries 0.35 at 5.57. IV/spot is 0.26.
2. **Wrong baskets.**
   - RIVN: its EV/EBIT cell came from the *sector* basket (32 Consumer Cyclical members), while its EV/Revenue came from the industry basket. The intersection of profitable members was TM, RACE and GM.
   - GRAB: it has no assigned profile. The classifier's fallback ladder routed FMP's "Software − Application" industry to Mature SaaS, and the tax came from the US listing.
   - Fix (`basket_problem`, domicile tax):
     - Both multiples must come from the same industry or profile basket on the subject's exchange, with at least 5 profitable members.
     - A ladder-picked profile does not qualify.
     - Tax is the domicile's statutory rate when no filed rate exists.
   - RIVN, GRAB and LCID now get no path, and the flag says why. NIO and XPeng (HK basket, CN 25%) and ANT and SNOW (US, 21%) still qualify.
3. **Display-only negative DCF.** The path line was written before the scenario loop knew whether the DCF carried weight.
   - The path is now withdrawn after the loop when no scenario's DCF carries weight, or when a guided margin governs every scenario (NIO). The line is replaced with the reason.
   - A dropped non-positive leg is named without its value.
4. **XPeng replay vs production.** `golden_state.build_state` never rebuilds the guidance-estimates block; it is archived only inside `dcf_range[t]`.
   - In production, that forecast held XPeng's margin at history (−1.0%), so the DCF was −0.40 and dropped, and the name was Unrated.
   - Without the block, the replay fell to the OE cascade's 6.2% median-of-positive-years, so the DCF was 17.80 and the name was rated.
   - Fix: harness only. `archived_state_patch` restores the archived block, and the 14 goldens are untouched. The replay is now Unrated, indicative 28.16 vs production 28.26.
   - The residual 0.3% is `CAPM_LIVE_RF`, which replay pins off (rf 4.94% vs 5.06%).

**Meituan (03690.HK), as the coordinator asked.**
- **Before the fix, `detect` said `other`.** Every loss-line signal except owner earnings is ≤ 0 in the latest year (FY2025). The window's mean OE margin is +0.13%, so it missed `pre_profit_growth` by 0.13pp of margin.
- **That treatment was wrong in spirit and fragile.** Meituan earned EBIT in two of the window years, and a small further loss would have sent it down the pre-profit path to a peer margin.
- **The rule (generic, not per ticker).** New kind `profitable_history`: at least 2 window years with EBIT > 0 (`PROFIT_HISTORY_YEARS`, PROPOSED). It ranks after cyclical and structural decline, and before pre-profit growth. It never gets the path. A company that has already been profitable is valued on its own normalised history, not converged to a peer median.
- **Meituan is now `profitable_history`.** Its legs are already normalised (EV/EBITDA (norm), P/E (norm)), so nothing is not-applicable. The runway is 82 months, and **the valuation is identical** flag off and on.
- The same rule moved CRWD (2 profitable EBIT years) and BN4.SI from `other` to `profitable_history`. Since the second round (owner, 2026-12-05) a `profitable_history` name's not-applicable weight goes to a positive normalised leg, else it is renormalised as today, never to a revenue multiple. CRWD is therefore identical flag off and on.
- **Replay vs production (56.79).**
  - Production's base includes the `SOTP (analyst)` leg at 115.04 with weight 0.35.
  - The SOTP assumptions are an LLM-extracted block that the archive does not keep, so the replay reports that leg as unavailable and the base is 26.24.
  - This is a replay limitation, the same family as defect 4. The archived block is not in `web_runs`, so it cannot be restored.
- **The P/E (norm) leg** prices the normalised net income (the through-cycle EPS when present), not the FY2025 loss. Its not-applicable test now reads the same denominator, so the leg is no longer called not applicable on a loss it does not price.

**GMTL (Guardian Metal, pre-revenue tungsten developer).**
- The engine drops revenue-≤ 0 rows. One year has revenue, so the run stops with `dcf_skip_reason = insufficient_history: only_1_years_min_2` before any multiple or DCF is computed.
- There is no value, no target and no rating, and nothing divides by zero. That is the honest outcome.
- **Recommendation (a proposed build, not built):** a pre-revenue resource route for project NAV.
  - Value: the filed feasibility study's after-tax NPV, risked by stage (PEA, PFS, DFS, permitted, financed), less corporate G&A, plus cash.
  - Dilution: priced through the runway.
  - Prerequisites: an owner-set stage-risk table and a filed-study extractor.
  - Until then, an explicit "not valued: pre-revenue developer" state is correct. See section 6 for the archetype test.

**Concerns that remain (not fixed):**
1. **EV/Gross profit fragility: FIXED 2026-12-05** by the guard above. NIO and XPeng now read the same 3.85×.
2. **The multiples moved on NIO: RESOLVED by the re-run.** The withdrawn path now re-values NIO without it, so EV/Revenue (29.57) and P/BV (2.94) equal the flag-off figures. The growth premium no longer changes.
3. **ANT, CRWD and SNOW remain far below spot** (IV/spot 0.26, 0.11, 0.25).
   - CRWD's is the owner's full-SBC DCF.
   - ANT's Forward P/E on consensus EPS (0.35 weight at 5.57) is the remaining drag.
   - None is a path defect.
4. **The undrawn-credit runway is not exercised here.** Every replay pins `FILING_FACTS` off, so no recorded name reads the filed liquidity block. LCID and IONQ, the names short of runway, are therefore valued on cash only here; a live run with `FILING_FACTS=on` would add any tagged undrawn facility.
5. **EV/Gross profit (with the guard) exists only in the scratch store.** Production gets the field at the next weekly comps refresh after this ships. Until then, RIVN, NIO and XPeng would renormalise instead.

## 4. Open questions for the owner

Answered on 2026-12-05 (owner "go"): questions 3, 5, 6 (revolver half) and 7 below are decided and built. The rest stay open.

**Second round, decided 2026-12-05 (owner "go" on the Phase-2 recommendations). All of it is built behind the flag:**
- **D1. Constants ACCEPTED:**
  - EV/Gross profit trigger: gross margin below 25%
  - EV/Gross profit multiple: the own-market industry-basket median, restated to the subject's basis
  - ramp: 5pp per year, bounded to 3-10 years
  - scenario ramps: bear 1.5×, bull 0.75×
  - stale-base gap: 50%
  - minimum profitable members: 5
  - `profitable_history`: 2 years

  With them, a **guard on the EV/Gross profit median**:
  - members must be profitable at the operating line (screened at refresh)
  - the leave-one-out median ratio must stay ≤ `EVGP_LOO_MAX` = 1.75 (ACCEPTED 2026-12-05; derivation in section 3C)
- **D2. Runway burn** = operating cash flow less maintenance capex: the accepted maintenance capex, else D&A capped at total capex. Undrawn committed facilities count. (CRWV)
- **D3. `profitable_history`:** a not-applicable weight goes to the normalised legs when normalised earnings are positive, otherwise it is renormalised. It never goes to a revenue multiple. (INTC, CRWD)
- **D4. Owner target-margin record:** keeps its base ramp, and bear / bull vary it 1.5× / 0.75×. (RKLB: 8 / 5 / 4)
- **D5. New `turnaround` kind** on an owner-set through-cycle margin (`turnaround_margins`). BA's 7.8% is ACCEPTED (owner, 2026-12-05), from its own 2009-2018 history (section 6).
- **Bugs (no decision needed):**
  - A withdrawn path restores the flag-off DCF state (IONQ).
  - No TTM roll for biopharma or below the pre-revenue floor (CRSP).
- **Next (not in this round, owner):** gap 7 (deep-tech routing), gap 9 (consensus forward legs adding SBC back; would move flag-off values) and gap 11 (listing guard).

1. **Steady-state margin.** *Open.* The market target now needs an industry or profile basket of at least 5 own-market members (owner rule, 2026-12-05). Is "median EBIT margin of the profitable members, after tax" still the right statistic? Alternatives:
   - a top-quartile margin, for category leaders
   - the company's own guided long-term margin (`medium_term_target`). Today a guidance forecast with a guided margin governs the DCF, and the path gives way to it.
   - the owner-set `target_margins` entry, which already wins when it is recorded
2. **NOPAT vs FCF target.** *Open.* EBIT × (1 − tax), with no reinvestment drag. Should a sales-to-capital charge apply once it is wired live?
3. **Ramp length.** **Decided 2026-12-05:** the ramp scales with the gap, one year per 5pp between the latest (TTM) margin and the target, rounded up and bounded to 3-10 years. A start above the target fades **down** to it rather than being capped. *Built; constants PROPOSED.*
4. **Which kinds get the path.** *Open.* Only `pre_profit_growth`. On 2026-12-05 a `profitable_history` kind was added (at least 2 years of EBIT > 0 in the window: Meituan). It never gets the path. Should a near-breakeven grower with a positive latest year (SYN_NEARBE) keep it?
5. **Scenario spread on the path.** **Decided 2026-12-05:** bear and bull vary the **ramp length**, not the target. Bear takes 1.5× the base ramp and bull 0.75×, bounded to 3 years and the 10-year horizon. The profile's margin multiplier is not applied on the path. *Built; multipliers PROPOSED.*
6. **Runway.** **Decided 2026-12-05 (revolver):** undrawn committed credit facilities count as liquidity where filed data has them (SEC `LineOfCreditFacilityRemainingBorrowingCapacity`, disclosed with the cash-only runway). *Built; US filers only.* *Open:* the 24 months and 10% constants; whether dilution should apply only when IV is above the issue price.
7. **Revenue leg for a not-applicable weight.** **Decided 2026-12-05:** for automakers and low-gross-margin hardware, the weight moves to EV/Gross profit, derived from the market basket. *Built:* the store field `ev_gross_profit`, the `EV/Gross Profit` leg, and a gross margin below 25% (PROPOSED) as the trigger. The production store fills the field from the next weekly refresh. Until then the leg has no basket, and the weight is renormalised as today. The derivation for the two auto baskets is in section 3C.
8. **Structural decline / other / profitable history.** *Open.* These keep today's DCF. Should they get a turnaround model (cycle.py phase 3) instead?
9. **New, 2026-12-05: extend the stale-base roll to profitable names?** *Open.* Rolled for every name, the golden MU (a memory cyclical into its peak) moves from 181 to 498. The roll is therefore scoped to a loss-making fiscal year (net income or EBIT ≤ 0).
10. **New, 2026-12-05: a pre-revenue developer (GMTL).** *Open.* The engine skips it (`insufficient_history`: one year with revenue). See section 3C.

## 5. Turning it on

- Locally: set `LOSSMAKER_VALUATION=on` in the backend and worker environment. It is read per run, so no restart of the code path is needed beyond the process env.
- In production: set the variable on both Railway services, the web service `ai-hedge-fund` and the worker. That should happen only after sign-off and after acceptance (or replacement) of the proposed constants in `src/agents/analysis/lossmaker.py`.
- Golden replay keeps the flag pinned off (`golden_capture.PINNED_ENV`). Turning it on in production does not move the goldens. A re-baseline is needed only if the owner decides the goldens should run with it on.
- To roll back: unset the variable, or set `LOSSMAKER_VALUATION=off`.

Files: `src/agents/analysis/lossmaker.py` (new), `src/agents/analysis/dcf_agent.py` (gated wiring), `src/utils/report_disclosures.py` (not-applicable and runway disclosures), `src/memory/golden_capture.py` (pin), `scripts/lossmaker_before_after.py` (harness), `src/data/regional_comps.py` (`ev_gross_profit`, domicile country), `src/data/sector_profiles.py` (flag-off exclusion of `ev_gross_profit`), `src/filings/sec_facts.py` (undrawn credit), `tests/test_lossmaker_valuation.py`, `tests/test_lossmaker_real.py`, `tests/fixtures/lossmaker_real/`.

## 6. Stress test by archetype (2026-12-05, test-and-report only)

**Scope.** Six archetypes, 19 names, each recorded into `tests/fixtures/lossmaker_real/` the same way as section 3C:
- one `run_dcf_agent` run under `golden_capture.Recorder`, flag off then on
- live FMP, with no LLM calls
- the production comps store copy (2026-11-28)

No valuation method was built for this section. Where a method is missing, it is listed as a **proposed build**. GMTL, SNOW and the section-3C names reuse their fixtures. Reproduce with `python scripts/lossmaker_before_after.py --real`.

Re-run on 2026-12-05 after the second owner round (all six decisions built). Every replay has 0 misses except BA. BA's live run asked FRED for the BBB spread, and its replay asks for the high-yield series (the synthetic rating differs between the live and replayed inputs). BA carries no DCF weight, so the figures are equal to the live run's (indicative 53.56 / 92.52 / 133.41 in both).

**Diagnostics.**
- **A. Runway and dilution loop.** Cash plus short-term investments, the latest year's burn (reported FCF), runway months, the raise and the new shares. *Fail:* the loop prices a raise that the business would not make in that form, or misses liquidity it has.
- **B. SBC as a real cost.**
  - FMP's EBITDA is GAAP operating income plus D&A, so SBC stays a cost in every reported-EBITDA leg and in the owner-earnings DCF. *Pass.*
  - Legs on **analyst consensus** (Forward P/E, Forward EV/EBITDA) price adjusted earnings that add SBC back. *Fail* when one carries weight; the number given is SBC / revenue.
- **C. Negative gross margin.** *Fail:* a revenue multiple prices a business whose TTM gross margin is ≤ 0. The engine has no gross-margin path anywhere: no leg projects a gross-margin inflection.

### Matrix

IV is bear / base / bull, flag off → on. "12m" is the base 12-month target. Spot is in the trading currency. "n/a" means a leg was not applicable (flag on).

| archetype | name (profile) | kind | legs carrying weight (on) / n/a | IV off → on | 12m off → on | rating | A runway | B SBC | C GM | failure cause |
|---|---|---|---|---|---|---|---|---|---|---|
| Biotech | VKTX | not reached | — | not valued | — | — | — | — | no revenue | `insufficient_history: only_0_years` (no revenue year): never reaches the biopharma rNPV route |
| | SMMT (Pre-approval Biotech) | not reached | rNPV unavailable | indicative 0.79 both | — | Unrated (revenue 0.7m < 10m floor) | — | — | no revenue | no accepted pipeline inputs, so no rNPV |
| | CRSP (Pre-approval Biotech) | not reached | rNPV unavailable | indicative 16.88 both | — | Unrated (revenue 3.5m < 10m floor) | — | — | **−226%** (TTM, collaboration revenue) | no rNPV (no pipeline inputs). **Fixed 2026-12-05:** a biopharma or a fiscal year under the 10m floor is never rolled to TTM. Before the fix, TTM revenue of 25.2m (×7.17) crossed the floor and the reason changed to "0% computed" |
| Junior miners | GMTL | not reached | — | not valued | — | — | — | — | no revenue | `only_1_years` (section 3C) |
| | PPTA | not reached | — | not valued | — | — | — | — | no revenue | `only_0_years` |
| | LAC | not reached | — | not valued | — | — | — | — | no revenue | `only_0_years` |
| Hyper-growth SaaS / AI infra | SNOW (Growth SaaS) | `pre_profit_growth` | NRR-adj DCF .35, DCF .25, Rev DCF (ARR) .20 @64.28; EV/NTM Rev .15, EV/Rev .05 | 69.45 / 92.13 / 109.15 → 44.55 / **71.96** / 94.41 | 245.99 → 238.19 (spot 293.19) | rated | no burn (FCF > 0) | pass on; **off: Fwd P/E .40 (SBC 34.1% of revenue)** | 66% | path to 22.2% over 8y from the US *Software − Application* basket (section 3C) |
| | DDOG (Growth SaaS) | not a loss-maker (OE mean > 0) | DCF family .80 @16.67, EV/NTM Rev .15, EV/Rev .05 | 20.06 / 28.31 / 35.23 both | 145.13 (spot 186.54) | rated | — | pass (full-SBC DCF; SBC 21.9%) | 80% | IV/spot 0.15 is the full-SBC DCF (owner decision, as CRWD) |
| | NBIS (AI Infra / Neocloud) | not a loss-maker | DCF .45 @77.27, EV/EBITDA .25 @123.73 (EV/Rev 0.00 dropped) | 58.18 / 88.88 / 107.06 both | 107.58 (spot 101.65) | rated | — | pass | 78% | — |
| | CRWV (AI Infra / Neocloud) | `pre_profit_growth` (OE, NI) | EV/Rev .64 @113.52, EV/EBITDA .36 @463.10; path withdrawn (DCF < 0), re-valued without it | 180.32 / 180.32 / 215.43 → 188.06 / **238.37** / 288.00 | 130.35 → 163.70 (spot 47.94) | rated | **pass since 2026-12-05:** burn = OCF less maintenance capex is not negative, so there is no raise (before: FCF burn 20.4bn, 3.3 months, 59.5% dilution) | pass (SBC 12.3%) | 68% | the roll to TTM (×1.93) lifts EV/Revenue 23.21 → 113.52 through leverage (EV less ~41bn net debt). **EV/EBITDA at 463.10 per share (9.7× spot) is a pre-existing figure, the same flag off.** The withdrawn target came from *Software − Infrastructure* (MSFT 52%, PLTR 51%, ORCL 37% ...), not a GPU cloud |
| Deep-tech | JOBY (**Airlines**) | `other` (growth −6.6%) | P/BV 1.00; n/a Fwd EV/EBITDA, P/E (norm), weight renormalised | indicative 3.73 → 3.90 | — | Unrated (30%) | 38.5 months (OCF less maintenance capex): none | — (SBC 239% of revenue) | 29% (FY −30%) | routed to *Airlines* by the industry map. The cyclical normalisation gives **normalised NI −246.7bn**, a nonsense figure that now prints in the n/a flag |
| | RKLB (Defense Tech & Space) | `pre_profit_growth` | EV/Fwd Rev .45 @11.21, Rev DCF (Target Margin) .35 @20.91, EV/Rev .20 @11.80 | 10.82 / 14.72 / 29.11 → 12.83 / **14.72** / 15.73 | 38.43 → 38.43 (spot 55.93) | rated | 264 months: none | pass (SBC 11.8%) | 34% | **owner-set record used** (16.5% EBIT, 15-18%, ×(1 − 21%) = 13.0% FCF). **Since 2026-12-05** bear and bull vary the owner's 5-year ramp (8 / 5 / 4 years). On the path the profile's margin shift is off, so the bull no longer carries it (off: 29.11); ramp variation alone gives a narrower spread |
| | IONQ (**Mature Platform**) | `pre_profit_growth` | none; path withdrawn, re-valued without it | indicative 2.54 → 1.32 | — | Unrated (0%) | **17.4 months**: raise 379m at 27.89, 3.0% dilution | — (SBC 240%) | 22% | **Fixed 2026-12-05:** the withdrawn path restores the flag-off DCF state (before: "the only figure ... is not positive (−7.52)", indicative −7.52). 1.32 vs 2.54 is the TTM base and the dilution. Mature Platform basket (META, SPOT, UBER, EBAY, BKNG) |
| Cyclical trough | WOLF (IDM / Foundry) | `other` | EV/Rev 1.00 @104.60 (n/a FCF Yield, renormalised) | indicative 104.60 both | — | Unrated (10%) | 31.4 months: none | — | **fail: −21.9% TTM GM priced on EV/Revenue** (indicative only) | revenue multiple on negative unit economics; no gross-margin path |
| | AA (Base Metals) | not a loss-maker | EV/EBITDA (norm) 1.00 @63.47 | 47.21 / 63.47 / 79.72 both | 55.16 (spot 37.18) | rated | — | pass | 24% | — |
| | BA (Commercial Aerospace & Engines) | **`turnaround`** (was `structural_decline`) | EV/EBIT (norm) .55 @141.62, EV/EBITDA .45 @92.52 | indicative 53.56 / 92.52 / 133.41 → **rated** 77.94 / **119.30** / 161.54 | — → 162.57 (spot 169.49) | Unrated (25%) → rated | 280 months: none | pass | 9% | **Built 2026-12-05:** normalised EBIT at the owner-set through-cycle margin 7.8% (ACCEPTED) × revenue 89.46bn = 6.98bn prices EV/EBIT (norm) on the basket's 19.70× |
| Distressed | INTC (IDM / Foundry) | `profitable_history` (4 profitable EBIT years) | EV/EBITDA .54 @50.07, DCF .31 @4.26, EV/Rev .15 @108.71; n/a P/E, FCF Yield (renormalised) | 45.00 / 45.00 / 51.57 → **identical** | 58.25 → 58.25 (spot 58.51) | rated | 323 months: none | pass | 43% | **Fixed 2026-12-05:** no positive normalised leg prices P/E or FCF Yield, so the weight is renormalised as today (before: 0.35 moved to EV/Revenue at 1.86× spot, +50% base) |
| | PTON (Leisure Products) | not a loss-maker (FCF > 0) | Fwd P/E .40 @5.20, Fwd EV/EBITDA .40 @6.78, FCF Yield .20 @9.12 | 5.71 / 6.62 / 7.58 both | 6.85 (spot 5.93) | rated | — | **fail: 0.80 of weight on consensus forward legs (SBC 8.1%)** | 61% | — |
| | WBA | **stale, delisted** (taken private 2025) | (Forward P/E .64, EV/EBITDA .36, profile *Managed Care*) | (9.43 / 29.04 / 39.79) | — | — | — | — | — | FMP still serves statements to 2025-05-31, a last quote of 11.98 and **no price history**. The engine valued it anyway (`TICKER_SECTOR_LOOKUP` routes it to Managed Care). **Excluded from the matrix as not listed**; the fixture is not committed |

**BA: structural decline or cyclical?**
- **What the engine says.**
  - `detect` returns `structural_decline` because `cycle.measure` marks a structural slide or a loss-making mid-cycle, and that ranks before `profitable_history`.
  - Signals: only the owner-earnings margin is ≤ 0 (window mean −3.0%, latest +0.05%). Net income, EBIT and EBITDA are positive in the latest year, and 2 window years have EBIT > 0.
  - The flag changes nothing. BA is Unrated today because the profile's EV/EBIT (norm), SOTP (analyst) and P/E legs cannot compute on the loss years.
- **The case for cyclical.**
  - Commercial aerospace is a long-cycle, backlog-driven business.
  - The losses come from program and quality events (production caps, a strike, fixed-price programme charges), not from lost demand.
  - Peers on the same programmes earn through-cycle margins.
- **The case for structural decline.**
  - Five years of negative mean owner earnings.
  - Repeated equity raises and margin erosion.
  - There is no evidence in the data that the slide has turned.
- **Decision (owner, 2026-12-05): a `turnaround` kind** on an owner-set through-cycle margin, wired through `valuation_constants.json["turnaround_margins"]` (same shape as `target_margins`; `turnaround_margin()`).
- **The margin, ACCEPTED by the owner 2026-12-05 (derived, not picked silently): 7.8% EBIT.**

  | source | EBIT margin |
  |---|---|
  | Boeing's own **2009-2018 median** (FMP annual statements: 3.0, 7.8, 8.5, 7.8, 7.6, 8.2, 7.7, 6.5, 11.1, 11.9) | **7.8%** (interquartile 7.6-8.5%) |
  | 2006-2018 median | 7.8% |
  | US Aerospace & Defense large cohort: GE 22.0, RTX 13.0, LMT 11.1, GD 10.5, HWM 27.6, NOC 13.5, TDG 45.2, HONA 19.1 | median 16.3% |
  | its primes RTX / LMT / GD / NOC | median 12.2% |

  The own-history figure is proposed. The basket is lifted by component and engine makers whose aftermarket margins Boeing's airframe business does not earn.
- **The result.** Normalised EBIT = 7.8% × 89.46bn = 6.98bn. That prices EV/EBIT (norm) at 141.62 on the basket's 19.70×, so BA is **rated at 119.30 base** (bear 77.94, bull 161.54) against a 169.49 spot. Before, it was Unrated (25%).

### Ranked gaps and PROPOSED fixes

| # | gap (names) | evidence | fix | status (2026-12-05) |
|---|---|---|---|---|
| 1 | **Pre-revenue names are never valued** (VKTX, PPTA, LAC, GMTL; SMMT and CRSP without pipeline inputs) | `insufficient_history` before any method; the biotech rNPV runs only on accepted pipeline inputs | **Proposed builds:** (a) project NAV for developers: the filed study's after-tax NPV, risked by stage, less G&A, plus cash, with dilution through the runway; (b) auto-proposed pipeline inputs for biotechs with none. Until built, publish an explicit "not valued: pre-revenue" state instead of a skip | **built (gap 1, section 7)**: Unrated entry naming the method and the input's state; project_nav kind; PENDING pre-fills for GMTL, PPTA, LAC, VKTX (SMMT's check failed); stage-risk table and rates PROPOSED |
| 2 | **A withdrawn path leaked a negative DCF** (IONQ) | unrated with "the only figure ... is not positive (−7.52)" | a withdrawn path re-values the name with the path suppressed (`_lossmaker_suppress_path`), so the flag-off DCF state stands; the withdrawn record and a flag line are kept | **built** |
| 3 | **The stale-base roll fired on lumpy biotech revenue** (CRSP) | TTM 25.2m vs FY 3.5m crossed the 10m floor | no roll for a biopharma (sector or FMP industry) or a fiscal year under `PRE_REVENUE_FLOOR` (10m, the engine's own) | **built** |
| 4 | **Runway read debt-funded growth capex as an equity raise** (CRWV) | FCF burn 20.4bn; 59.5% dilution priced | burn = operating cash flow less maintenance capex: the accepted maintenance capex where recorded, else **D&A capped at total capex** (the proxy the Distributable CF Yield leg already uses); undrawn committed facilities count (`FILING_FACTS=on`) | **built** (owner decision 2) |
| 5 | **profitable_history n/a weight went to a revenue multiple** (INTC +50%, CRWD +16%) | INTC EV/Revenue 108.71 vs spot 58.51 | to the normalised spelling when its denominator is positive, else renormalised; never a revenue multiple (also for `turnaround`) | **built** (owner decision 3): INTC and CRWD equal flag off |
| 6 | **An owner-set ramp flattened the scenarios** (RKLB) | the record's ramp set all three scenarios | the owner's base ramp stays; bear / bull × 1.5 / 0.75 (8 / 5 / 4 years), read by `Rev DCF (Target Margin)` too | **built** (owner decision 4) |
| 7 | **Deep-tech routes to the wrong profile and basket** (JOBY → Airlines, IONQ → Mature Platform, CRWV → Software − Infrastructure target) | normalised NI −246.7bn (JOBY); META/BKNG margins as IONQ's target; MSFT/PLTR as a GPU cloud's | refuse industry-map routing and peer-margin targets for names whose revenue is under 10× the pre-revenue floor or whose OE mean is below −100%; route to an owner-set target record (the RKLB model) or no path | **built (gap 7, section 7)**: four deep-tech / GPU-cloud profiles and own-profile baskets behind the flag |
| 8 | **A revenue multiple prices negative unit economics** (WOLF) | EV/Revenue 104.60 on −21.9% gross margin (indicative only) | extend the LCID rule: TTM gross profit ≤ 0 means no revenue multiple. **Proposed build:** a gross-margin inflection path (unit-economics bridge) | **built (gap 8)**: no revenue multiple at GM ≤ 0; the unit-economics bridge stays PROPOSED (not built) |
| 9 | **Consensus forward legs add SBC back** (PTON 0.80, ANT 0.35, GRAB 0.35, SNOW off 0.40) | adjusted consensus EPS/EBITDA excludes SBC | restate consensus to a GAAP basis: subtract the latest year's SBC per share (after tax for EPS) before the multiple. This changes flag-off values for profitable names too | **built (gap 9, general, not behind the flag)**: golden V re-baselined; before/after in section 7 for owner sign-off |
| 10 | **The EV/Gross profit median was fragile** (NIO 3.85× vs XPeng 1.73×) | section 3C | members must be profitable at the operating line (refresh), and the leave-one-out ratio ≤ `EVGP_LOO_MAX` 1.75 (ACCEPTED 2026-12-05; derivation in 3C) | **built** (owner decision 1): both read 3.85× |
| 11 | **Delisted names are still valued** (WBA) | stale statements, no EOD history, last quote 11.98 | listing guard: no EOD price in 30 days (or FMP `isActivelyTrading` false) → "not listed", no value | **built (gap 11, a bug fix, flag off too)** |
| 12 | **BA had no turnaround treatment** | Unrated; indicative 92.52 on EV/EBITDA alone | `turnaround` kind: a structural decline with a `turnaround_margins` record is valued on normalised EBIT at that margin × revenue | **built** (owner decision 5); the margin (7.8%) ACCEPTED 2026-12-05 |
| 13 | **CRWV's EV/EBITDA leg is 463.10 per share (9.7× spot)**, flag off and on | pre-existing | investigate the EBITDA / net-debt basis for a lease-heavy GPU cloud | **built (gap 13, a bug fix, flag off too)**: EV/EBITDA priced on the basket's operating basis |

No new multiple is proposed in this section. The only market-derived multiple in the build is EV/Gross profit, derived in section 3C.

## 7. Gaps built, review fixes and CFA D7 (2026-12-05)

Branch `feat/lossmaker-gaps`. The flag stays **off**. Everything below is PROPOSED for owner sign-off unless marked
ACCEPTED.

### 7A. What was built

| item | gap | change | flag off |
|---|---|---|---|
| 1 | 13 | EV/EBITDA priced on the basket's operating basis (CRWV's 463.10 leg) | bug fix, moves flag off |
| 2 | 11 | listing guard: no EOD price in 30 days → "not listed", no value (WBA) | bug fix, moves flag off |
| 3 | 7 | deep-tech and GPU-cloud names route to their own profile and basket | identical |
| 4 | 8 | no revenue multiple at a gross margin at or below zero (WOLF) | identical |
| 5 | 1 | pre-revenue names get an Unrated entry that names the method (project NAV / rNPV) and the input's review state; PENDING pre-fills for GMTL, PPTA, LAC, VKTX | identical |
| 6 | 9 | consensus forward legs restated net of SBC (`SBC_ADJUSTED_SHARE` 0.5, `SBC_MATERIAL_MARGIN` 0.5%, kill switch `CONSENSUS_SBC_RESTATE`) | **general, moves flag off**; golden V re-baselined |

### 7B. Review fixes F1-F10

Each strict xfail in `tests/test_lossmaker_review.py` (reviewer commit 71268841) now passes and its marker is removed.
F9 already passed on this branch before the fix (gap 13 refuses the infinite EV/EBITDA leg); its marker came off on
the cherry-pick.

| fix | rule now |
|---|---|
| F1 | a non-positive path DCF votes at its own value, never renormalised away; a negative blend is floored at 0 (limited liability), stated |
| F2 (owner) | eligibility phases in continuously on growth and the start-to-target margin gap (`phase_in`) |
| F3 | banks, insurers, lenders and managed care: no path, no moved weight, no EV/GP, no runway |
| F4 | a cyclical is never TTM-rolled |
| F5 (owner) | a loss-making FY with 4 newer quarters always rolls to TTM; growth on the same basis; `GROWTH_MIN` replaced by a 5%→15% phase-in |
| F6 | the not-applicable test reads the denominator the leg prices (NTM consensus EBITDA under E23, net of SBC under gap 9); an n/a leg carries weight 0 |
| F7 | weight moved onto a row the profile lacked does not count toward the 35% coverage gate |
| F8 | one path decision per issuer, from the primary listing's basket |
| F9 | isfinite guards; missing cash → runway "not assessed", stated |
| F10 | bear ≠ base at the ramp cap (bear may run to 1.5× the horizon); a profitable year needs EBIT margin ≥ 3%; the except block undoes everything; withdraw reasons name a profile with no weighted DCF leg |

PROPOSED constants: `GROWTH_PHASE_LO/HI` 5% / 15% (the old 10% cliff is the midpoint); `GAP_PHASE_FULL` 10pp;
`STALE_BASE_GAP` 0; `PROFIT_HISTORY_MARGIN` 3% (one-offs flip break-even years; Meituan's ~5% and 11% years clear
it); bear ramp up to ceil(horizon × 1.5); financial markers; `LOSSMAKER_DUAL_LISTINGS` (03896.HK→KC, 02390.HK→ZH).

**Owner proposal (F10, not built):** XPeng's HKSE `Auto - Manufacturers` basket holds two-wheelers (Yadea 1585.HK,
Luyuan 2451.HK; Luyuan EV/EBIT 58.7×). EV/GP members BYD 3.85, Geely 0.49, GWM 5.10, Yadea 1.73, Luyuan 6.29
(median 3.85). Without the two-wheelers 3 members remain (< 5). Options: a curated China NEV OEM basket (BYD, Geely,
GWM, Li Auto, NIO, XPeng, Leapmotor, Seres, GAC) or a two-wheeler exclusion.

**Finding for the owner:** the TTM roll (F5) is not in F3's exclusion list, so a financial whose FY was a loss still
rolls to TTM: LMND flag on 11.29 vs off 13.50, OSCR 49.04 vs 38.06 (OSCR's TTM is profitable, so it is not a
loss-maker after the roll). Decide whether financials keep the fiscal-year base.

### 7C. Cliff table (synthetic SaaS on the real MELI Mature SaaS basket; base IV, before → after F1-F10)

| cliff | before | after |
|---|---|---|
| growth 9.95% / 10.00% | 109.57 → 81.56 (−26%) | 89.47 → 89.40 (smooth) |
| OE sign (SBC 20.01% / 19.99%) | 52.30 / 52.36 ("other"), path 98.55 a hair away | 106.03 / 106.04 |
| TTM ×1.49 / ×1.51 | 102.81 → 139.28 | 137.61 → 139.28 |
| TTM ×0.51 / ×0.49 | 102.81 → 60.32 | 62.25 → 60.32 |
| profitable_history (two 0.1% EBIT years) | Unrated (ind. 109.57) | 102.84 (no cliff) |
| burn −65% / −70% | 49.10 → 96.71 (rises with deeper burn) | 49.10 → 34.50 (−75%: 31.03) |
| runway 23.9 / 24.1 months; cash 0.1→3.0bn | monotone | monotone |

Remaining cliffs (not in scope, named): basket members 5→4 (104.91 → 109.57, +4%); gross margin 24.9% / 25.1%
(99.41 / 103.51, +4%); EV/GP leave-one-out 1.74 / 1.76 (80.81 → 101.49, +26%); the 2-year count in
`PROFIT_HISTORY_YEARS`. **Bear:** the bear ramp now runs to 15 years and the non-positive DCF votes, so the bear falls
hard: FCF −10% 49.56 → 45.42, −20% 49.06 → 25.96, −40% 44.19 → 8.66, −50% and deeper floored at 0.

### 7D. Real loss-makers (bear / base / bull)

`off` = flag off on this branch; `on (pre-review)` = flag on before F1-F10; `on` = after F1-F10; `on + D7` = after
CFA D7 (7E).

| name | off | on (pre-review) | on | on + D7 |
|---|---|---|---|---|
| 03690_HK | 21.16 / 26.24 / 30.4 | 21.16 / 26.24 / 30.4 | 23.69 / 29.62 / 34.71 | 23.69 / 29.62 / 34.71 |
| 09866_HK | 17.83 / 19.89 / 22.1 | 20.9 / 23.52 / 26.32 | 17.99 / 20.41 / 22.84 | 17.99 / 20.41 / 22.84 |
| 09868_HK | Unrated (ind. 28.16) | 17.91 / 24.96 / 32.92 | 8.38 / 12.37 / 16.37 | 8.38 / 12.37 / 16.37 |
| AA | 47.21 / 63.47 / 79.72 | 47.21 / 63.47 / 79.72 | 47.21 / 63.47 / 79.72 | 47.21 / 63.47 / 79.72 |
| ANT | Unrated (ind. 4.63) | 28.86 / 33.3 / 74.12 | 18.46 / 33.15 / 82.75 | 18.44 / 33.12 / 82.69 |
| BA | Unrated (ind. 92.52) | 77.94 / 119.3 / 161.54 | 77.94 / 119.3 / 161.54 | 77.94 / 119.3 / 161.54 |
| CRSP | Unrated (ind. 16.88) | Unrated (ind. 16.88) | Unrated (ind. 16.88) | Unrated (ind. 16.88) |
| CRWD | 17.3 / 24.03 / 30.77 | 17.3 / 24.03 / 30.77 | 16.52 / 20.68 / 25.98 | 16.52 / 20.68 / 25.98 |
| CRWV | -81.03 / 23.21 / 47.58 | 89.51 / 144.09 / 198.67 | 89.51 / 144.09 / 198.67 | 89.51 / 144.09 / 198.67 |
| DDOG | 20.06 / 28.31 / 35.23 | 20.06 / 28.31 / 35.23 | 20.06 / 28.31 / 35.23 | 20.06 / 28.31 / 35.23 |
| GMTL | Unrated | Unrated | Unrated | Unrated |
| GRAB | 1.21 / 2.05 / 3.22 | 1.21 / 2.05 / 3.22 | 1.21 / 2.05 / 3.22 | 1.21 / 2.05 / 3.22 |
| INTC | 41.54 / 41.54 / 47.87 | 41.54 / 41.54 / 47.87 | 42.94 / 54.99 / 63.16 | 42.94 / 54.99 / 63.16 |
| IONQ | Unrated (ind. 2.54) | Unrated (ind. 1.0) | Unrated (ind. 1.0) | Unrated (ind. 1.0) |
| JOBY | Unrated (ind. 3.73) | Unrated (ind. 1.41) | Unrated (ind. 1.41) | Unrated (ind. 1.41) |
| LAC | Unrated | Unrated | Unrated | Unrated |
| LCID | Unrated (ind. 3.07) | Unrated (ind. 2.54) | Unrated (ind. 2.55) | Unrated (ind. 2.55) |
| NBIS | -21.86 / 77.27 / 80.11 | -21.86 / 34.2 / 39.32 | -21.86 / 34.2 / 39.32 | -21.86 / 34.2 / 39.32 |
| PPTA | Unrated | Unrated | Unrated | Unrated |
| PTON | 2.89 / 3.74 / 4.6 | 2.89 / 3.74 / 4.6 | 2.89 / 3.74 / 4.6 | 2.89 / 3.74 / 4.6 |
| RIVN | 3.78 / 4.79 / 5.8 | 3.33 / 4.16 / 4.99 | 4.57 / 5.52 / 6.48 | 4.57 / 5.52 / 6.48 |
| RKLB | 10.82 / 14.72 / 29.11 | 12.83 / 14.72 / 15.73 | 10.4 / 11.57 / 12.24 | 10.4 / 11.57 / 12.32 |
| SMMT | Unrated (ind. 0.79) | Unrated (ind. 0.79) | Unrated (ind. 0.79) | Unrated (ind. 0.79) |
| SNOW | Unrated (ind. 102.69) | 44.55 / 71.96 / 94.41 | 32.89 / 47.84 / 66.8 | 32.86 / 47.75 / 66.55 |
| VKTX | Unrated | Unrated | Unrated | Unrated |
| WOLF | Unrated (ind. 104.6) | Unrated (ind. -18.15) | Unrated (ind. -18.15) | Unrated (ind. -18.15) |

Review fixtures (`tests/fixtures/lossmaker_review`):

| name | off | on (pre-review) | on | on + D7 |
|---|---|---|---|---|
| 02390_HK | Unrated (ind. 42.8) | Unrated (ind. 42.8) | Unrated (ind. 14.06) | Unrated (ind. 14.06) |
| 03896_HK | Unrated (ind. -3.43) | 0.64 / 1.3 / 1.65 | Unrated (ind. -2.84) | Unrated (ind. -2.84) |
| 09626_HK | Unrated (ind. 176.08) | Unrated (ind. 176.08) | Unrated (ind. 176.08) | Unrated (ind. 176.08) |
| 09660_HK | Unrated (ind. 0.08) | 1.78 / 1.92 / 2.13 | Unrated (ind. 1.35) | Unrated (ind. 1.3) |
| 377300_KS | Unrated (ind. 23684.17) | Unrated (ind. 23684.17) | Unrated (ind. 23684.17) | Unrated (ind. 23684.17) |
| 4755_T | 4632.92 / 4927.5 / 5273.53 | 4632.92 / 4927.5 / 5273.53 | 5050.15 / 5262.63 / 5712.85 | 5050.15 / 5262.63 / 5712.85 |
| AFRM | 26.46 / 33.67 / 41.3 | 26.46 / 33.67 / 41.3 | 26.46 / 33.67 / 41.3 | 26.46 / 33.67 / 41.3 |
| BILI | 7.41 / 20.38 / 24.62 | 7.41 / 20.38 / 24.62 | 7.41 / 20.38 / 24.62 | 7.41 / 20.38 / 24.62 |
| BYND | Unrated (ind. -48.87) | Unrated (ind. -48.87) | Unrated (ind. -48.87) | Unrated (ind. -48.87) |
| CVNA | 29.59 / 33.32 / 39.06 | 29.59 / 33.32 / 39.06 | 22.59 / 22.59 / 34.96 | 22.59 / 22.59 / 34.96 |
| KC | Unrated (ind. -11.62) | Unrated (ind. -11.62) | 11.75 / 31.34 / 42.41 | 11.75 / 31.34 / 42.41 |
| LMND | 10.87 / 13.5 / 16.6 | 21.72 / 24.18 / 26.43 | 9.1 / 11.29 / 13.89 | 9.1 / 11.29 / 13.89 |
| LOGC | Unrated (ind. -15.76) | Unrated (ind. -15.76) | Unrated (ind. -15.76) | Unrated (ind. -15.76) |
| MRNA | 24.38 / 37.18 / 47.33 | 24.38 / 37.18 / 47.33 | 24.38 / 37.18 / 47.33 | 24.38 / 37.18 / 47.33 |
| OSCR | 34.91 / 38.06 / 42.31 | 34.91 / 38.06 / 42.31 | 38.84 / 49.04 / 61.12 | 38.84 / 49.04 / 61.12 |
| PLUG | Unrated (ind. -6.2) | Unrated (ind. -6.2) | Unrated (ind. -5.27) | Unrated (ind. -5.27) |
| QS | Unrated | Unrated | Unrated | Unrated |
| RGTI | Unrated (ind. 1.44) | Unrated (ind. 1.44) | Unrated (ind. 1.44) | Unrated (ind. 1.44) |
| S58_SI | 3.55 / 7.26 / 18.38 | 3.55 / 7.26 / 18.38 | 3.55 / 7.26 / 18.38 | 3.55 / 7.26 / 18.38 |
| SOFI | 8.21 / 10.79 / 13.44 | 8.24 / 10.79 / 13.43 | 8.21 / 10.79 / 13.44 | 8.21 / 10.79 / 13.44 |
| UBER | 42.01 / 60.88 / 72.31 | 42.01 / 60.88 / 72.31 | 42.01 / 60.88 / 72.31 | 42.01 / 60.88 / 72.31 |
| UPST | 8.56 / 11.19 / 13.91 | 8.56 / 11.19 / 13.91 | 8.56 / 11.19 / 13.91 | 8.56 / 11.19 / 13.91 |
| W | 34.4 / 43.58 / 50.93 | 34.4 / 43.58 / 50.93 | 42.27 / 52.01 / 60.17 | 42.27 / 52.01 / 60.17 |
| ZH | Unrated (ind. 5.63) | Unrated (ind. 24.57) | Unrated (ind. 24.44) | Unrated (ind. 24.44) |

Flag-off identity: the golden, lossmaker_real and lossmaker_review fixtures replay identically before and after
F1-F10 and D7 with the flag off (only `consensus_at_run.fetched_at` and the order of two forward flags differ; the
gap-9 / gap-13 leg flags were emitted in completion order and swapped between identical runs, now in leg-name order). Versus main, items 1, 2 (bug fixes) and 6 (gap 9) move flag-off values by design.

### 7E. CFA round 2, D7: ramp reinvestment and the target cohort (PROPOSED)

**(a) Reinvestment during the ramp.** The path's FCF margin was the NOPAT margin with no reinvestment. Now year t's
target is NOPAT less g_t / ((1+g_t) × S/C) of revenue, phased in with the ramp (× min(t, n)/n: the start margin is
already net of today's reinvestment). S/C is the company's own marginal sales-to-capital over the last 4 years:
revenue added / (capex − D&A + working capital absorbed); where working capital released cash the release is not
credited (then D&A, then gross capex). Never below the value-neutral RONIC / NOPAT margin (growth earning exactly its
cost of capital, the RONIC the value-driver TV uses); the value-neutral ratio when unmeasured. The terminal value rests
on the final year's NOPAT basis and prices its own perpetuity reinvestment, so nothing is charged twice. Kill switch
`LOSSMAKER_RAMP_REINVEST=off`.

**(b) Survivorship.** The target was the median of the basket's profitable members. Now it is the full basket: a
loss-making member counts at 0% (the break-even floor: the store keeps no negative multiple, so 0% is the lenient side
of its true margin). A member without an EV/EBIT reading is loss-making only on the same basket's evidence (ROIC ≤ 0,
or no positive EV/EBITDA or P/E); otherwise its margin is unreadable and it leaves the cohort, named (MU, PDD, PANW).
A full-basket median ≤ 0 means no target. The cohort is disclosed in the basis. Kill switch `LOSSMAKER_FULL_COHORT=off`.

Effect where the path runs (flag on): ANT 33.15 → 33.12 (S/C 241, asset-light), SNOW 47.84 → 47.75 (S/C 23.3),
RKLB 11.57 → 11.57 base (owner-set target; S/C 2.50 measured, 4.1% of revenue by year 5; bull 12.24 → 12.32 as the
80/20 TV rule now trips), Horizon Robotics 09660.HK target EBIT 6.5% → 0.8% (6 of 12 members loss-making; still
Unrated). The other test names have no path today (JOBY, IONQ, CRWV: own-profile basket; RIVN, LCID: sector basket;
XPeng, NIO, Kingsoft Cloud: F8; GMTL: pre-revenue; WOLF: "other"; Meituan: profitable_history), so D7 does not move
them. What the target would be on each recorded basket:

| name | basket | profitable only | full cohort | loss-making members | margin unreadable |
|---|---|---|---|---|---|
| 03690_HK | profile: China Internet Platform (HKSE) | 10.1% (n=7) | 10.1% (n=7) | - | - |
| 09866_HK | industry: Auto - Manufacturers (HKSE) | 4.1% (n=5) | 2.5% (n=8) | 9868.HK, 9927.HK, 2238.HK | - |
| 09868_HK | industry: Auto - Manufacturers (HKSE) | 4.1% (n=5) | 3.4% (n=7) | 9927.HK, 2238.HK | - |
| ANT | profile: Mature SaaS (US) | 28.0% (n=6) | 28.0% (n=6) | - | - |
| BA | industry: Aerospace & Defense (US) | 16.3% (n=8) | 13.5% (n=9) | SPCX | - |
| CRSP | industry: Biotechnology (US) | 23.8% (n=13) | 20.0% (n=17) | MRNA, INSM, BNTX, BBIO | - |
| CRWD | industry: Software - Infrastructure (US) | 36.4% (n=6) | 27.9% (n=8) | ANT, NET | PANW |
| CRWV | industry: Software - Infrastructure (US) | 30.3% (n=10) | 7.7% (n=16) | ANT, CRWD, NET, ZS, MDB, RBRK | PANW, IOT |
| DDOG | industry: Software - Application (US) | 28.1% (n=14) | 27.1% (n=15) | SNOW | TEAM |
| GRAB | profile: Mature SaaS (US) | 28.0% (n=6) | 28.0% (n=6) | - | - |
| INTC | industry: Semiconductors (US) | 40.4% (n=6) | 40.4% (n=6) | - | - |
| IONQ | profile: Mature Platform (US) | 22.3% (n=5) | 22.3% (n=5) | - | - |
| JOBY | industry: Airlines, Airports & Air Services (US) | 13.2% (n=14) | 9.7% (n=18) | ALK, ULCC, JBLU, VLRS | - |
| LCID | sector: Consumer Cyclical (US) | no target (EV/EBIT: the basket is a sector basket (Consumer Cyclical), not an industry or p) | | | |
| NBIS | industry: Software - Application (US) | 28.1% (n=14) | 27.1% (n=15) | SNOW | DDOG, TEAM |
| PTON | industry: Leisure (US) | 12.8% (n=13) | 12.6% (n=14) | FUN | OSW |
| RIVN | sector: Consumer Cyclical (US) | no target (EV/EBIT: the basket is a sector basket (Consumer Cyclical), not an industry or p) | | | |
| RKLB | industry: Aerospace & Defense (US) | 15.9% (n=16) | 13.5% (n=17) | SPCX | AXON, ARXS |
| SMMT | industry: Biotechnology (US) | 23.8% (n=13) | 20.0% (n=17) | MRNA, INSM, BNTX, BBIO | - |
| SNOW | industry: Software - Application (US) | 28.1% (n=8) | 28.1% (n=8) | - | - |
| WOLF | industry: Semiconductors (US) | 35.5% (n=16) | 35.5% (n=16) | - | SKHY, MU, INTC |
| 02390_HK | industry: Internet Content & Information (HKSE) | 14.4% (n=8) | 14.4% (n=8) | - | - |
| 03896_HK | industry: Software - Application (HKSE) | 6.5% (n=6) | 0.8% (n=12) | 0020.HK, 9660.HK, 2706.HK, 2026.HK, 0800.HK, 1511.HK | - |
| 09626_HK | industry: Internet Content & Information (HKSE) | 9.7% (n=5) | 9.7% (n=5) | - | - |
| 09660_HK | industry: Software - Application (HKSE) | 6.5% (n=6) | 0.8% (n=12) | 0020.HK, 3896.HK, 2706.HK, 2026.HK, 0800.HK, 1511.HK | - |
| 4755_T | industry: Specialty Retail (JPX) | 14.2% (n=8) | 14.2% (n=8) | - | 7419.T |
| AFRM | industry: Financial - Credit Services (US) | 21.6% (n=7) | 21.6% (n=7) | - | - |
| BILI | industry: Internet Content & Information (US) | 23.2% (n=10) | 12.4% (n=14) | SNAP, ZG, RUM, GENI | PPLI |
| BYND | industry: Packaged Foods (US) | 9.4% (n=18) | 8.7% (n=20) | KHC, CAG | - |
| CVNA | industry: Auto - Dealerships (US) | 4.6% (n=5) | 4.6% (n=5) | - | - |
| KC | industry: Software - Application (US) | 28.1% (n=14) | 27.1% (n=15) | SNOW | DDOG, TEAM |
| LMND | industry: Insurance - Property & Casualty (US) | 16.4% (n=19) | 16.4% (n=19) | - | HGTY |
| MRNA | industry: Biotechnology (US) | 31.9% (n=6) | 31.1% (n=7) | INSM | - |
| OSCR | industry: Medical - Healthcare Plans (US) | 3.4% (n=9) | 3.4% (n=9) | - | CLOV |
| PLUG | industry: Electrical Equipment & Parts (US) | 15.9% (n=15) | 15.1% (n=16) | FLNC | BE, VGNT, EROC |
| RGTI | industry: Computer Hardware (US) | 11.2% (n=11) | 10.8% (n=12) | INFQ | - |
| SOFI | industry: Financial - Credit Services (US) | 23.6% (n=16) | 23.6% (n=16) | - | - |
| UBER | industry: Software - Application (US) | 29.2% (n=7) | 28.1% (n=8) | SNOW | - |
| UPST | industry: Financial - Credit Services (US) | 23.1% (n=17) | 23.1% (n=17) | - | - |
| W | industry: Specialty Retail (US) | 11.3% (n=16) | 10.1% (n=17) | CPNG | PDD |
| ZH | industry: Internet Content & Information (US) | 23.2% (n=10) | 12.4% (n=14) | SNAP, ZG, RUM, GENI | DASH, PPLI |

### 7F. The MCP connector on loss-makers

`get_valuation` on flag-on payloads (`app/backend/services/mcp_server.py`, `loss_maker` section). Production holds no
loss-maker report for this account (RIVN, SNOW: "no report available"), so the check ran on the real flag-on replay
entries locally.

- A not-applicable leg reads "does not apply to a loss-making company: <denominator> is at or below zero", weight 0,
  no value, and where its weight went. It is never listed as a cross-check.
- A DCF with zero weight is not published (RIVN printed −69.86, CRWV −108.75, NIO 56.08 beside a zero weight); a
  `dcf_note` says why.
- Pre-revenue names state the method, the input's review state (PROPOSED / ACCEPTED / none on file) and the runway.
- The path: target margin, years, start, source, status, basis (now with the cohort), peers, phase-in weight below
  1, and (D7) the reinvestment line. A refused path gives its reason in plain words.
- Runway: "N months of cash at the current burn of X a year; under 24 months, so a raise of Y is priced in at Z a
  share (D% dilution)", "not assessed: no cash balance on file", or "no cash burn".
- Financials: "valued on its own profile's methods, with no path to a peer margin, no moved weight and no
  equity-raise runway".

## 8. Owner decisions, 2026-12-05

ACCEPTED: the method constants -- ramp (5pp a year, 3-10 years), bear/bull ramp multipliers (1.5 / 0.75, bear may run
to 1.5x the horizon), growth phase-in 5% -> 15%, gap phase-in to 10pp, profitable year = EBIT margin >= 3% (two such
years make a loss a reversal), TTM roll of a loss-making fiscal year (`STALE_BASE_GAP` 0), D7 full-basket target
cohort with loss-making members at 0%, and D7 ramp reinvestment on the company's own 4-year sales-to-capital.

Answered in the second round (8A). `LOSSMAKER_VALUATION` stays off.

### 8A. Second round, 2026-12-05 (owner: "yes to all 5 with the two changes")

1. **Harsher bear: ACCEPTED, with a net-cash floor (built).** A path DCF leg is floored at net cash per share when net
   cash is positive, in every scenario that runs the path; the bear is where it binds. Recorded in
   `lossmaker.path.net_cash_floor[scenario]` (`net_cash_per_share`, the `dcf_value` it replaced) with a forward flag. A
   net-debt name keeps its own path DCF, below zero if so (review F1). Synthetic SaaS at -50% FCF with 12bn cash:
   bear DCF -10.32 and base 39.71 both floor at 48.00 a share. A floored leg is not diluted by the runway raise (a
   company that stops burning makes no raise; diluting it at an issue price above its value made deeper burn raise the
   IV). Real names: the floor binds only on RKLB's bear DCF (7.25 -> net cash) and no published IV moves; the 26-name
   replay matches 7D's "on + D7" column.
2. **Financials keep the fiscal-year base (built).** The TTM roll skips a name whose FMP industry is a bank, insurer,
   lender or managed-care business (`lossmaker.financial_reason`). LMND and OSCR now value the same flag on and off.
3. **XPeng's basket: measured; owner chose to keep the label basket (below).**
4. **Gap 9 (consensus net of SBC): ACCEPTED, ships on its own.** `CONSENSUS_SBC_RESTATE` now defaults OFF, so this
   branch merges with no gap-9 move; a separate commit turns it on after the owner sees a before/after over the
   covered list.
5. **Pre-revenue names stay Unrated** with the method and the input's review state shown; each company's inputs are
   accepted one at a time against its filings. ACCEPTED: runway threshold 24 months, issue discount 10%, dilution
   priced whether IV is above or below the issue price, deep-tech and GPU-cloud routing and their basket members.
   Still PROPOSED: the low-gross-margin switch (25%) and the pre-revenue project / drug values.

**XPeng / NIO basket, measured on FMP 2026-12-05 (HK listings, TTM).**

| member | operating margin | EV / gross profit |
|---|---|---|
| BYD 1211.HK | 4.4% | 5.93 |
| Geely 0175.HK | 4.1% | 1.22 |
| Great Wall 2333.HK | 2.3% | 12.28 (FMP gross margin 4.5%, suspect) |
| Leapmotor 9863.HK | 0.5% | 2.26 |
| Chery 9973.HK (not in the proposed list) | 5.1% | 0.58 |
| Li Auto 2015.HK | -6.0% | loss |
| Seres 9927.HK | -2.3% | loss |
| GAC 2238.HK | -17.7% | loss |
| NIO 9866.HK | -1.1% | loss |

- The proposed list has 4 profitable members, under the 5-member floor; with Chery, 5.
- EV/Gross profit fails the accepted leave-one-out guard either way: with Chery the median is 2.26 and leave-one-out
  runs 1.74-4.10 (ratio 2.36 > 1.75). The spread is real (Chery 0.58 to Great Wall 12.28), so the guard refuses it and
  the leg is not priced.
- Target margin under the accepted D7 full cohort (loss-makers at 0%): 8 members ex-XPeng, median EBIT 0.25%, so the
  path's target falls from 3.1% to about 0.2% and XPeng's DCF to near nothing. Profitable members only: 4.1% EBIT,
  3.1% after 25% tax (unchanged).
- **Owner decision 2026-12-05: (b) keep the HKSE `Auto - Manufacturers` label basket (two-wheelers in) for now.**
  Revisit when more China EV makers are profitable (the curated basket needs five profitable members and a stable
  EV/Gross profit median).
