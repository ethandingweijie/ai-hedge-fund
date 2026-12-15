# A-share run review, 2026-12-15

## Scope and method

- **Runs:** 30 production runs from the covered-universe nightly builds on 12, 13 and 14 Dec 2026. All are China A-shares.
- **Reviews:** three independent agents worked on read-only copies of the run payloads:
  - valuation soundness;
  - the Excel workbooks, rebuilt and recalculated with `formulas`;
  - the PDFs, rendered with the same code path as `/analysis/runs/{id}/report.pdf`.
- **Changes:** none to code or production.

## Verdicts

| Review | Material | Minor | Clean |
|---|---|---|---|
| Valuation | 21 | 9 | 0 |
| Excel | 4 | 20 | 6 |
| PDF | 19 | 11 | 0 |

## What is right everywhere

- **Discount-rate inputs:** CGB rf 1.59%, CN ERP 5.82% and CRP 0 (owner 2026-12-10), so Ke at beta 1 is 7.41%. No run carries 1.5% CRP or 4.32% ERP.
- **Currency and scale:** CNY throughout (SMIC converted from USD at 6.6723). No 亿/万 scale errors.
- **Weights and grids:** leg weights sum to 1. The workbook sensitivity-grid centre equals the DCF IV in 90/90 grids.
- **Workbooks:** all 30 build, with no #REF!, #DIV/0! or #VALUE!. Three-statement checks 1-7 are zero wherever a model was built.
- **PDFs:** all 30 render. The research notice and disclosures are present, Chinese names render in the CJK font, and the discount-rate disclosure is correct.

## A. Valuation method

Items A1-A3 cover 14 of the 21 material verdicts.

### A1. CN names route on the global (US) FMP-industry map — material, 8 names

- **Equipment and fabless names routed as IDM/Foundry:**
  - NAURA (002371) and AMEC (688012) are equipment makers.
  - GigaDevice (603986) and Montage (688008) are fabless designers.
- **Routed as Mature Platform** (adds EPV and LBO legs): BOE (000725), WUS (002463), Luxshare (002475), Hygon (688041).
- **Cause:** `industry_profile_map.json` has `markets` blocks for HK and SG only, and `china.py` pins only SMIC among semis.

### A2. Peer baskets are the wrong business — material

- **HSR (601816):** railroad basket made of rolling-stock makers, EV/EBITDA 7x.
- **CSSC (600150):** aerospace basket at 31x.
- **FII (601138):** comms-equipment basket at 46x.
- **Hengrui (600276):** generics basket at 15x.
- **SMIC (688981), GigaDevice (603986):** semis basket mixing equipment and fabless.
- **Cause:** there are no CN `comps_industry_overrides`.

### A3. A-share brokers priced on US constants — material

- **CITIC (600030):** P/TBV 2.4x and P/E 15.3x come from the US investment-bank (GS/MS) calibration. At peer multiples IV is about 22.4, below spot 25.3, so the BUY does not survive.
- **GTJA (601211), East Money (300059):** P/E 18x from the US brokerage calibration.

### A4. EBITDA-conversion restatement fires against the wrong basket — material

- **SMIC:** EBITDA is restated from 63.8bn to 13.1bn. A foundry multiple would put IV about 77% higher.
- **BOE:** both EV legs come out at 0.
- **Status:** the rule is still marked PROPOSED.

### A5. "Normalised" P/E leg uses the trailing peer P/E on mid-cycle earnings — material

- **Wanhua (600309):** P/E (norm) leg 219 against spot 70.
- **AMEC (688012):** 75x trailing peer P/E.
- **GigaDevice (603986):** peak memory-cycle EPS is not normalised.

### A6. Growth fade has no cumulative bound — material

- **Eoptolink (300502):** revenue reaches 18x by year 6. DCF 1,125 against spot 180.

### A7. Banks — material for SPDB, minor elsewhere

| Bank | Issue |
|---|---|
| SPDB | Yield 14.7%, payout 99.8%, target about −11%, RI 0.97x book, IV about +27% too high |
| ABC | Yield 8.4% |
| CIB | RI 1.02x book |
| BoCom | RI 1.01x book |

- **DPS:** taken from the cash-flow financing line, which includes bond and perpetual interest.
- **Residual Income leg:** fades every EM bank to a 10.5% ROE, which is above the 9.75% CoE, while the GGM leg uses realised ROE.
- **CoE:** research overrides (9.5% / 10%) replace the owner's 9.75%, so one name can carry two CoEs.
- **Profile text:** still says "ROE 14%, CoE 13%".

### A7b. Brokers

- Their carry uses the 7.41% market Ke while their legs are priced at about a 10% CoE.

### A8. Cost of debt collapses to rf (`capm.py:371`) — minor-moderate, 10 of 13 levered names

- `max(kd − us_rf + rf, rf)` returns rf when the US bond yield used sits below US rf.
- Result: SMIC's Kd is 1.59% despite an A rating.

### A9. Discount rates and beta mapping — minor; owner to review

- **Very low Ke:** Wuliangye and Yili sit on the 4.59% floor. Wanhua, PetroChina and Gree are at 5.1-5.4%.
- **Liquor beta:** liquor maps to "Food Processing" beta 0.47 (`capm.py:98`) instead of "Beverage (Alcoholic)" 0.63.

### A10. Unanchored or missing inputs carry weight

- **Shenhua (601088):**
  - The Depleting-Asset DCF carries 25% weight on a default 3%/yr decline.
  - A 98.9bn acquisition is deducted from the value while its earnings are left out.
- **Hengrui (600276):** the flags contradict each other on whether the pipeline input exists, and the pipeline is valued at about 0.
- **BOE (000725):** IV rests entirely on P/E spill legs.

### A11. Ratings capped by the engine's own flags, but the target and headline still publish

- **Scale:** 16 runs are capped at Neutral by `valuation_unreconciled`.
- **Example:** 300502 shows Neutral alongside "PT RMB483 (+168%)".

### A12. Minor items

- EPV uses the 21% US tax rate.
- `forward_roic` taxes twice.
- Reverse DCF uses a blended A+H spot.
- Some scenarios are degenerate (bear = base).
- The legacy US CAPM block is still labelled "used".
- "$" appears in `pt_iv_gap_flag` (`scenario_agent.py:479`).

## B. PDF

### B1. Range-published reports print a single target in the title — material, 8 names

- **Affected:** 002463, 002475, 002594, 600150, 603986, 688012, 688041, 688981.
- **What shows:** the title, headline and rationale quote a point target, e.g. "PT RMB153".
- **Cause:** `pdf_report.py:3633` ignores `publication.mode == "range"`.

### B2. Expected-value upside is stale — material, 24/30

- **Example:** 300502 shows +334.8% against a true +300.7%.
- **Cause:** `pdf_report.py:2212` prints the stored `upside_pct`. The correct figure is in `reconciliation.upside_to_iv_pct`.

### B3. Page-1 scenario table shows LLM values, not engine IVs — material

- **Affected:** 601088, 601816, 000725, 300059, 688981.
- **Example:** 601088 shows scenarios 24/38.5/48.5 with EV 38.10 next to a blended IV of 28.01.
- **Cause:** `pdf_report.py:2196`.

### B4. DCF table "Base IV/share" prints the blended IV — material, 28/30

- **Example:** BYD's equity value implies 41.28 but the table prints 88.78.
- **Cause:** `pdf_report.py:1976`.

### B5. DCF sections print for names with no DCF leg — material, 14

- **Affected:** banks, brokers, 600309, 601816, 601857, 688981.
- **Bank sections show:**
  - a "WACC 10.77% = base + FRED HY credit overlay" line;
  - a reverse DCF of −20.7%/yr;
  - "consensus" revenue growth of −43%, caused by an FMP gross-revenue basis flip.

### B6. Wrong-company sources graded as primary "Company IR"

- **Examples:** Beyond Meat and Boyd Group on BYD; BofA, Lloyds and Coca-Cola on BoCom; Supermicro and Smucker on SMIC; NatWest on ICBC.
- **Cause:** `source_registry.py:195/274`.

### B7. Currency labels

- **ADV:** printed as "$" when the figure is CNY (`risk_metrics.py:317`), on all 30.
- **SMIC key financials:** in USD with no currency label.
- **Symbols:** "¥" and "$" used for RMB in LLM and value-trap text.

### B8. Profile description text contradicts the numbers used

- EM Bank text says "CoE 13%"; CITIC's says "CoE 11%".
- CSSC is described with "DoD programmes".
- AMEC is described alongside "MU, INTC, TSM".

### B9. Smaller PDF items

- LaTeX residue in the industry brief (Hengrui).
- Bank statement numbers wrap inside cells.
- "Earnings quality HIGH" while the value-trap checks show RED.
- Whole-RMB rounding: 601816's blend row reads "RMB 4" in every column.
- Bank DPS shows n/a.
- "[?]" citation markers left in.
- Internal instructions leak into client text ("use official cninfo figures").
- No company name when the FMP name lookup fails, on 13 tickers.
- Not monochrome: blue headings, green PT line, green/orange pass/miss, green/red/amber flags.

## C. Excel

### C1. Two weight rows share one cell (000725) — material

- **Cause:** two blend rows have the same `value_key` "P/E", so both point at one Assumptions cell (`valuation_workbook.py:1601`).
- **Effect:** weights sum to 1.10. Base IV shows 3.43 against the engine's 3.01; the target shows 4.04 against 3.87.

### C2. The engine's same-side-of-spot target guard is not modelled — material, 3 names

- **What the guard does:** when the probability-weighted target crosses spot, the engine cuts the carry (`target_guard.direction_guard`).
- **Effect:** Target!C9 shows 551 against a published 522 for 002371, and the same for 002475 and 688008.

### C3. Scenario ordering clamp

- The engine's clamp is counted as a tie-out FAIL and its value is hardcoded (5 names).

### C4. Probabilities rounded to 4 d.p.

- This trips the REVIEW flag (300502, 600030).

### C5. Share counts differ

- The IS/Model share count differs from the valuation count by −6% to +54% (8 names), with no reconciliation row.

### C6. Bank CoE

- The CoE is typed directly into the Banks and Equity-legs tabs, two different values within one bank.
- The WACC tab shows a US 6% rate.

### C7. Labels and units

- The ERP is labelled "Damodaran implied" when it is the owner-set CN ERP.
- Guidance consensus revenue is in raw CNY, not millions.
- The WACC memo names the US table.

### C8. Reported balance sheets don't balance

- On 5 names the FY2025 balance sheet doesn't balance, so no three-statement model is built. These are correctly flagged.

### Status of the known minority-interest row

- It did not reproduce: the reviewer filled it from the payload rather than FMP, so this is unconfirmed.

## Implication for the TOPIX batch (Japan, starting 2026-12-17)

- **A1-A3 and A4 are market-coverage gaps, not China-specific bugs.** Japan also has no `markets` block in the industry map, no comps overrides and no broker calibration, and has never had an end-to-end run.
- **Recommendation:** either fix routing and baskets first, or hold the TOPIX start.
