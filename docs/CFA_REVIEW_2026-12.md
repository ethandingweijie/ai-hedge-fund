# CFA standards review: valuation, PDF note, Excel model (2026-12-05)

Independent review against the CFA Institute Standards of Professional Conduct (I(C), III(B), V(A), V(B)), the CFA
Institute Research Objectivity Standards, normal sell-side note conventions, and the FAST standard / ICAEW Financial
Modelling Code. Branch `review/cfa-standards` from `f5a305ad`.

**Evidence base.** Seven prod runs from 2026-12-01 to 2026-12-03, read read-only from `web_runs`:
- AAPL
- 09988.HK (China internet)
- U11.SI (bank)
- 02318.HK (insurer)
- 8031.T (trading house / holdco)
- 09868.HK (loss-maker, unrated)
- Z74.SI (telco with associates)

**How they were rendered.** Each payload went through the same read-side attachments as `get_run_result`, without the
DB-only steps (statement hydration, overrides, filing watcher). The PDF was built by `build_run_pdf` and the workbook
by `build_workbook` (no FMP statements loaded). No live or paid runs were made.

**What is deliberately out of scope.** The owner's settled decisions are not re-raised as errors: full SBC, firm CAPM
with no overlays, two-tier IV and target, value-driver TV, no display-only figures, peer multiples on the subject's
basis, reference-only bands and monochrome styling. Where a standard requires one of them to be *disclosed* more
clearly, that is said.

Before and after samples, not committed: `review_samples/before/` and `review_samples/after/` hold each PDF, its
`.txt` extraction and the `.xlsx`.

---

## 1. Ranked findings

### Critical

| # | Where | Standard | Evidence | Fix |
|---|---|---|---|---|
| C1 | PDF p1 bullets, scenario narratives (LLM text: `src/agents/pm/*`, `src/agents/analysis/scenario_agent.py:130,190-197`) | I(C) misrepresentation; V(A) reasonable basis | **U11:** "+8.7% TSR … *trails* the benchmark by about 2 percentage points", but the benchmark is 6.7%, so it *beats* it by 200 bp. **AAPL:** "we sit *below* this range at +9.5%" against guidance of 7–10% (it is inside the range). "DCF base assumes a +10.3% growth rate" (10.3% is the WACC; base Y1 is 9.5%). Bull "~35x forward EPS" vs bull IV $198 ≈ 20.5x; bear "<25x" vs ≈14x. Base "Revenue grows ~5-7%" vs base Y1 9.5%. | Pass each scenario's implied P/E, EV/EBITDA, growth and margin into the prompt. Add a post-generation check of direction words (beats/trails, above/below/within) and of every multiple and growth figure against the payload. Drop the sentence on any mismatch. The numeric-leak guard checks values, not direction. |
| C2 | Valuation discount rates, several in one report: `specialist.py:1016`, `dcf_agent.py:17487,17701,17748`, `pdf_report.py` universal indicators | I(C); V(B) (one investment process, consistently described) | **AAPL:** ROIC vs **WACC 9.5%** (indicators); "WACC 9.75% = base + credit overlay" (flag); "**WACC 10.29%** (firm CAPM)"; legacy `wacc_build.capm` Ke 8.81% marked "used". **02318:** WACC 6.95%, DDM Ke 8.45%, carry Ke 9.47%, CAPM 6.38%. The Excel "WACC used" differs from the PDF's figure on 5 of 7 names. | Publish one discount-rate build per run (rf with its source and date, beta, ERP, CRP, Ke, Kd, D/V). Delete the superseded table-WACC flag and the legacy `capm` block from the payload. Have the ROIC indicator read the engine WACC. |
| C3 | Cash-flow currency vs discount-rate currency: `src/data/capm.py:180-206`, `dcf_agent.py:17616-17630,17694` | Valuation consistency (CFA curriculum: the discount rate must match the cash-flow currency and inflation) | 09988, 02318 and 09868 report in CNY and are converted to HKD at spot, then discounted at US rf 5.06% + US ERP. A CNY curve (CGB 1.59%) exists but only `.SS`/`.SZ` names use it. CRP is set by listing venue, not domicile, so 02318.HK and 601318.SS get different Ke on identical cash flows. Alibaba's TGR of 3% (bull 4%) is above CNY rf. | Key rf, ERP and CRP to the statement currency and domicile. Alternatively, convert projected flows at IRP forwards before discounting in HKD. |
| C4 | Banks, insurers and holdcos have no coherent Ke: `capm.py:241` excludes the financial profiles; `dcf_agent.py:7890-7908,8796` | V(A); FCFE must be discounted at a Ke from the same framework | **U11:** GGM Ke 9.75% "(research)" vs SG market Ke 6.70%, which implies β≈1.69. Ke is flexed ±50 bp by scenario with no disclosure (Excel Banks!C6/C18/C30). **02318:** three rates (above). | Add `firm_ke()` for the financial profiles: Damodaran bank, insurance and broker betas blended with own beta, same rf/ERP/CRP. Show broker Ke as a cross-check only. Disclose any scenario flex of Ke. |
| C5 | PDF Section 3, "Methodology Backtest" and "Forward flags" (`pdf_report.py:1491-1498`, before this branch) | V(B) (fact vs opinion, readable process); I(C) | Per report, 500–900 words of engine log in one table cell: "audit E18", "R3 Assumption Steward", "C_macro = -0.300" (a retired modifier printed as if live), and a backtest note cut at 120 characters mid-bracket ("(70%"). | **Built on this branch.** Notes moved to an appendix, the macro row removed, the backtest note printed whole. |
| C6 | Rating/trade fields under a "Not investment advice" footer (`_decision_section`) | V(B); III(C) suitability; I(C) | A SELL action with "Position weight 3.9%", "Entry range $282–$345" and "Stop loss $379" is a trade instruction. The footer says "For research purposes only. Not investment advice." The two cannot both stand. Entry range and stop loss for a SELL are also undefined. | Decide which it is. If it is research, drop position weight, entry range and stop loss from the PDF and keep the rating plus a 12m target. If it is a model portfolio, label it as such and define the fields. Owner decision. |
| C7 | Weighted legs pasted into Excel with no rebuild (`valuation_workbook.py:2569-2577,4146-4152`) | FAST / ICAEW: traceability; no hard-coded outputs | AAPL SOTP leg (40% weight) is the constant Multiples!P5/P8/P11. U11 Residual Income (34%) and 02318 DDM (5%) are also pasted. None of them has a Check cell. | Rebuild these legs with formulas, or mark the weight as "engine value, not rebuilt" on Blend and Checks. |
| C8 | Bank and insurer Model tab (`valuation_workbook.py:3902-3990`) | FAST: calculations as formulas; checks must be able to fail | U11 Model has 195 numbers and 0 formulas. Its reconciliation suite is the typed string "OK", which Checks row 37 reads, so it cannot fail. A3 claims "assumptions drive IS → schedules → CF → BS". 02318's Model tab is empty. | Write the bank model as formulas and link the Banks inputs to it. Move static suite rows to "Information". |

### Important

| # | Where | Standard | Evidence | Fix |
|---|---|---|---|---|
| I1 | Several spot prices in one report (PDF and Excel) | I(C); internal consistency | AAPL 344.82 (header), 344.63 (target bridge), 343.26 (reverse DCF / "At US$343"). The same pattern appears on 09988, U11, 8031 and Z74. | Take one timestamped quote per run for every figure. |
| I2 | "Expected value (probability-weighted IV) (x%)" on PDF p1 (`scenario_agent.py:320`, printed from stored `upside_pct`) | I(C) | AAPL −52.4% vs 168.42/344.82 = −51.2%. U11 −4.4% vs −2.9%. 02318 +19.6% vs +23.3%. The method table on the same report says −51.2%. | Recompute `upside_pct` whenever `expected_value` is replaced, or compute it at render time. Not built here because it changes a printed number. |
| I3 | rf source mislabelled (`report_disclosures.py:399`, `capm.py:20,386`) | V(B) disclose sources; I(C) | Data sources say "Damodaran (January 2026): risk-free rate…". The rf actually used is live FRED DGS10 5.06% (US/HK) or an owner-set curve (SGS, JGB). CRP comes from the owner table, not Damodaran. | Generate the line from `rf_source`, `erp_source` and the CRP source fields, with dates. |
| I4 | Terminal value deducts reinvestment twice off the guidance path (`dcf_agent.py:6527-6530`) | Value-driver TV: (1−g/RONIC) applies to NOPAT, not to FCF | When `terminal_nopat_ratio` is None (09868, U11 DCF leg), `_base_T` is already FCF after capex and working capital, and is then multiplied again by (1−g/RONIC). That is about −28% TV at RONIC=WACC=9%, g=2.5%. | Build terminal NOPAT on every path, or apply Gordon to FCF without the factor. |
| I5 | Non-operating assets counted twice (`dcf_agent.py:1826`, `:2430`) | EV bridge consistency | **8031:** ¥9.0tn long-term investments (largely equity-method) netted as cash at book: net debt goes from +¥4.79tn to −¥4.20tn, while operating cash flow likely contains associate dividends. **AAPL:** interest income on $137bn of cash stays in FCF and the cash is also in the bridge. | Treat equity-method stakes as associates at market or P/E. Strip the yield on bridged assets from FCF. |
| I6 | Scenarios are not company-specific | V(A); scenario construction | Weights are 20/55/25 in all 6 rated runs (the template). Some legs are flat across scenarios: Singtel EV/EBITDA and SOTP (75% of weight), the UOB excess-capital leg, and AAPL SOTP bear = base. | Flex every driver per scenario. Justify the weights or default to symmetric, and disclose how they were derived. |
| I7 | AAPL Shareholder Yield leg (25%) (`dcf_agent.py:10783-10793`) | Owner's full-SBC rule; double counting | Uses pre-SBC FCF $128.5bn (owner earnings $122.3bn). Discounts at WACC but is labelled cost of equity. Capitalises the same FCF the DCF does, so 60% of the blend is FCF capitalisation. | Use owner earnings and Ke, or drop the leg as duplicative. |
| I8 | Peer basis (`regional_comps.py:435-436`) | Comparable basis | AAPL's whole-company basket still holds Hermès, LVMH and Samsung. The TV check compares an exit multiple at 2.8% g ("9.3x vs peer median 12.0x") with NTM peer multiples at ~17% growth, while the PDF peer table shows peers at 15–25x. | Replace the basket. Check TV against a justified multiple, (1−g/RONIC)/(WACC−g). |
| I9 | Retired macro modifier still live on one path (`dcf_agent.py:20799`) | Owner rule (no overlays); V(B) | `final_iv = iv_dcf * (1 + c_macro)` on the no-profile fallback, with c_macro −0.2 to −0.3. The legacy risk-off band (`17792-17802`) still runs for financials (02318: 7.56% → 6.95%). | Delete both. |
| I10 | Ping An P/B legs (I7 in methodology notes) | IFRS 9/17 insurer valuation | P/BV 1.29x incl. AOCI (45% weight) and P/B ex-AOCI 0.83x on two cohorts 56% apart. | One cohort, book ex-AOCI. |
| I11 | Missing sell-side disclosures (Section 5) | Research Objectivity Standards; FINRA 2241-style conventions; III(B)/VI(A) | Section 5 has no: (a) conflicts-of-interest statement (firm or author holdings, compensation); (b) distribution of ratings across coverage; (c) rating and price-target history; (d) a statement that the target is time-bound and what would invalidate it (only partly covered by Risks to rating); (e) a sensitivity of IV to WACC/g (it exists only in Excel). | Add a fixed conflicts paragraph (owner to supply facts), a rating-distribution line from `web_runs`, a PT history row, and a 3×3 WACC × g table. |
| I12 | Truncated sentences that pass the truncation validator | I(C); V(B) | "…mix shift to high-m)" (Risks to rating); "bull assumes foldable sup" (guidance rationale); the backtest "(70%". `_validate_no_truncation` checks only "...". | Risks text: **built** (no hard cut, `reader_text.py`). Guidance rationale: cut upstream in the extractor, so cap it there at a sentence boundary. Validator: also flag a line ending mid-word. |
| I13 | Excel carry and capture pasted (`valuation_workbook.py:1307-1321`) | FAST traceability | AAPL Assumptions!C83 = 1.100069 typed, while WACC!C24 computes Ke live. For 02318, Ke 9.47% and yield 6.77% exist nowhere in the workbook. | Add a dividend-yield input and set carry = 1 + Ke − yield from WACC/Banks. Recompute capture by rule. |
| I14 | Excel FCF-margin path is pasted (`_mark_reference_inputs`, `valuation_workbook.py:701-730`) | FAST | The base margin, scenario delta, floor and cap are labelled "no formula reads it". Flexing them does nothing. | Build the path in a calculation block. |
| I15 | Excel has no probability-weighted IV cell; probabilities unchecked | ICAEW: every output traceable; checks | The PDF headline "Fair value (IV)" (AAPL 168.42) has no Excel cell; Summary!B6 shows base IV 166.61. Target!C9 divides by SUM(F5:F7), so a mis-summed set is silently normalised. | Add SUMPRODUCT(IV, p) on Target and Summary, plus a Checks row for Σp = 1. |

### Minor

- **M1.** "Why 50%: 50%: …" appeared in the PDF valuation summary because the reason already starts with "50%:". **Built:** the reason now prints once, under Target methodology.
- **M2.** Section 4 printed "vs S&P; 500" and Risk Assessment printed "&gt;" and "-&gt;": double escaping. **Built.**
- **M3.** "Source: AI Hedge Fund Phase 3 Industry Specialist" printed an internal project name. **Built:** now "Equitable Research industry analysis".
- **M4.** "Gap to price $-208.36" in the Valuation Summary. Sign convention: print −$208.36.
- **M5.** "EBIT margin 33.3% → 31.2% (guided), then a 4-year fade to 2.8%". The 2.8% is terminal *growth*, not a margin (`dcf_agent.py:19264`).
- **M6.** "Earnings Quality Agent reports…", "conviction_sell=True" and "variant driver" are internal names inside the value-trap text. Map them to plain words.
- **M7.** U11 "Dividends / share n/a" in Key financials, while TSR uses a 6.2% yield.
- **M8.** Universal indicators print "Forward P/E: N/A — no forward consensus EPS" while consensus EPS 9.43 is shown two pages later, and "FCF Margin: N/A" while FCF margin 27.8% is on page 1.
- **M9.** The silent TV fix: WACC ≤ g sets WACC = g + 0.5% (`dcf_agent.py:6520`). Flag it rather than fix it silently.
- **M10.** The gap flag fires at 2% while the comment says 5% (`scenario_agent.py:442`).
- **M11.** Excel net-debt row: "Less: net debt" shows +56,824 for AAPL net *cash*. Label it "Net debt (−) / net cash (+)".
- **M12.** Excel engine outputs are styled blue (the input colour). The legend says purple.
- **M13.** Excel comps "In band" is typed yes/no text, and the band limits are absent.
- **M14.** Tie-out harness: 02318 Comps!F119 and 09868 Comps!F30 fail, because the engine's `members_used` does not reproduce its own median. That flips the master flag to FAIL. 09868 Model!D120:E120 gross-margin band fails.
- **M15.** The amber MISS colour on the backtest is the only coloured text in Section 3. Under the monochrome rule, bold black is enough.

### Owner decisions that a standard says to disclose more clearly

- **Two-tier target.** The target can sit far from IV: AAPL target $282 vs probability-weighted IV $168. V(B) requires the reader to see why. Page 2's *Target methodology* paragraph does this. Keep it on page 1, next to the headline.
- **Full SBC as a cost.** No disclosure is printed. Add one line to Target methodology or Disclosures: "Share-based pay is treated as a cash cost; no add-back."
- **Firm CAPM, no overlays.** Disclose it once, with rf/ERP sources and dates (see I3). The bank and insurer exception (C4) must be stated.

---

## 2. PDF wordiness

Word counts are from the AAPL sample unless stated (U11 / 09988 in brackets).

| Section | Now | Proposed | Status |
|---|---|---|---|
| Sec. 3 "Valuation Analysis" header (forward flags, macro, backtest) | 563 (885 / 920) | 50 (70 / 73) | **Built**: flags moved to Appendix "Model notes" |
| Guidance forecast block (9-step trace + checks) | 516 (– / 597) | 144 (– / 179) | **Built** |
| Valuation Summary paragraph | 80 (55 / 55) | 35 | **Built** |
| Section 4 Decision (repeated TSR callout, rating definition, mapping) | 134 (136 / 138) | 41 | **Built** |
| Risk Assessment (GREEN checks' working) | 291 (203 / 168) | 193 | **Built** (GREEN → first sentence) |
| Target methodology (page 2) | 140 | ~90 | **Built** for new runs (stored runs keep their stored text) |
| Industry brief (Section 2) | 728 (1,775 / 492) | ≤400 | Proposed (LLM prompt) |
| Page-1 PM bullets | ~330 | ~150 | Proposed (LLM prompt) |
| Scenario narratives (bear/base/bull) | ~300 | ~120 | Proposed (LLM prompt) |
| Balance sheet & risk explanations | 230 | ~120 | Proposed |
| Power Law Analysis | ~110 | 0–40 | Proposed |

**Whole-report body before SOURCES:**

| | AAPL | 09988 | U11 | 02318 | 8031 | Z74 | 09868 |
|---|---|---|---|---|---|---|---|
| Before | 5,943 | 5,868 | 6,206 | 5,582 | 6,730 | 5,928 | 5,391 |
| After | 4,792 | 4,444 | 5,230 | 4,206 | 5,376 | 4,408 | 4,080 |
| Change | −19% | −24% | −16% | −25% | −20% | −26% | −24% |

The engine notes are moved to the appendix, not deleted.

### Rewrites

**1. Section 3 header (built).**

Now:
> Macro modifier C_macro = -0.300 | Methodology Backtest MISS Calibration Error: T-1 blended IV $103.81 vs price $255.46 on 2025-09-26 = 59% gap; 12m later the market was closer (70% | Forward flags | Flags: Product segments … (520 words)

Problems:
- The engine log sits in a client table.
- It shows a retired modifier.
- The note is cut mid-bracket.

Rewrite:
> Methodology Backtest — MISS Prior-year blended IV $103.81 vs price $255.46 on 2025-09-26 = 59% gap; 12m later the market was closer (70% vs 25%). Model notes — 20 engine notes on inputs and adjustments: see Appendix (Model notes) and the workbook.

**2. Valuation Summary (built).**

Now:
> 12-month target = [price + capture × (intrinsic value − price)] × (1 + cost of equity − dividend yield). Price $344.63; capture 50% of the gap to fair value over 12 months. Why 50%: 50%: bear, base and bull all sit below spot, the nearest 42.5% beyond it, so the rule adds 15.0 of up to 15 points (full at 10%; cap 50%). Carried one year at × 1.1001 (cost of equity 10.32% less dividend yield 0.31%).

Problems:
- It is the third statement of the rule.
- "50%: 50%" is a duplication bug.

Rewrite:
> Target = [price + capture × (IV − price)] × (1 + cost of equity − dividend yield): price $344.63, capture 50%. Carry × 1.1001 (cost of equity 10.32% less dividend yield 0.31%).

**3. Guidance forecast (built).**

Now: nine numbered steps, for example "3. Back-solve the target year: Horizon 2 years; target-year revenue 561.03bn, implied EBIT 175.02bn …". Below them come the table, a "Target year back-solved: …" line and five "Check n …" lines.

Problem: the steps restate the table and the two lines under it, so each number is printed twice.

Rewrite:
- Keep the table, the back-solve line and the terminal line.
- Replace the checks with: "Checks: Operating jaws n/a; Cash-conversion bounds PASS; Share-count integrity PASS; Terminal multiple bounds PASS; No engine residue n/a." Detail is printed only on a FAIL.
- The steps stay on the workbook's Guidance tab.

**4. Section 4 Decision (built).**

Now: below the decision table, it repeats:
- "Rating is based on 12-month total shareholder return: capital −18.2% + …" (already on page 1);
- the 70-word rating definition and the regulatory mapping (both printed again in Section 5).

Rewrite: the decision table only. The definition and mapping print once, in Section 5. A run whose Section 5 lacks them keeps the old lines.

**5. Risk Assessment (built).**

Now:
> GREEN — Earnings Quality Agent reports a HIGH verdict (10.0/10). Cash conversion ratio is 1.224 (FCF &gt; Net Income), indicating … Receivables grew from $39.78B … No divergence between NI and FCF trends observed.

Problems:
- A passed check prints its full working.
- Escaping is broken.

Rewrite:
> GREEN — Earnings quality HIGH (10.0/10).

The text is the first sentence; AMBER and RED keep their full evidence.

**6. Target methodology, page 2 (built for new runs).**

Now:
> … Carried forward one year at the cost of equity less the dividend yield (× 1.1001: …). Intrinsic value by scenario (probability): bear US$136 (20%), base US$167 (55%), bull US$198 (25%). 12-month target by scenario: bear US$265, base US$281, bull US$299.

Problem: the last two sentences restate the scenario table directly above.

Rewrite: end after the carry sentence.

Further proposed:
> The share is 50% because all three scenarios sit below the price (the nearest 42.5% below), which lifts capture from 35% to the 50% cap.

This replaces "the nearest 42.5% beyond it, so the rule adds 15.0 of up to 15 percentage points (full at 10%; cap 50%)", which is engine-internal phrasing. The source is `dcf_agent.py:21482`, not built.

**7. Industry brief (proposed).** U11 runs to 1,775 words. Cap it at 6 bullets of no more than 2 sentences each, lead each with the conclusion, and remove the trailing "UNIVERSAL INDICATORS" block. That block contradicts page 1 (Forward P/E "N/A" while consensus EPS is shown; FCF margin "N/A" while 27.8% is shown).

**8. Page-1 bullets (proposed).** Use three bullets of no more than 40 words: (1) rating and target in one sentence, (2) the one driver, (3) the one risk.

Example (AAPL):
> We rate AAPL Underweight with a US$282 target (−18%): at US$345 the price needs 17.8% revenue growth a year for ten years against our 4.7%. Memory costs take hardware gross margin to 45–46% from 47.9%. Upside risk: a benign DOJ outcome and Siri-driven upgrades.

The current bullets contain the factual errors in C1.

**9. Scenario narratives (proposed).** No more than 60 words each. Quote only the scenario's own computed figures: IV, implied P/E, Y1 growth and margin.

**10. Balance sheet & risk (proposed).** Keep each threshold, drop the definition ("Years of operating profit needed to repay net debt; above 3x is stretched." → "stretched >3x"), and put the definitions in one footnote.

**11. Power Law Analysis (proposed).** It is not a recognised valuation framework, and its score is not used in the rating. Drop it from the PDF, or reduce it to one line ("Moat: switching costs 9/10, scale 8/10").

---

## 3. Changes on this branch (copy and template only, no valuation logic)

**`src/utils/pdf_report.py`**
- Section 3 header:
  - the macro modifier row is removed;
  - the backtest note is printed whole, with plain wording;
  - the forward flags are replaced by a one-line pointer;
  - a new **APPENDIX — MODEL NOTES** after SOURCES lists every note.
- Valuation Summary is one line.
- Section 4 no longer repeats the TSR callout, rating definition or mapping when Section 5 carries them.
- Risk Assessment: double escaping is fixed, and GREEN checks print their first sentence only.
- The benchmark name is escaped ("S&P;" bug).
- The source label no longer names the internal project.
- The guidance forecast's nine-step trace is dropped (it stays in the workbook). The invariants print on one line.

**`src/agents/pm/reader_text.py`**
- Risks to rating: no hard 160- or 200-character cut. A clause that does not fit is omitted. Affects new runs.

**`src/utils/report_disclosures.py`**
- Target methodology no longer restates the scenario table. Affects new runs, and old runs without stored disclosures.

**Tests updated deliberately**
- `tests/test_cfa_report_audit.py::test_the_disclosures_payload_carries_every_item`: asserts that the scenario values are *not* restated in the text and are still in `scenarios`.
- `tests/test_estimate_overrides.py`: the PDF block asserts that "1. Read the guidance" is *absent*. The workbook assertion is unchanged.
- `tests/test_pdf_report_structure.py::test_target_bridge_is_the_capture_rule`: asserts the one-line summary ("capture 50%." and "Target = [price + capture × (IV − price)]") instead of "capture 50% of the gap to fair value".

Full suite (`tests`): 8,263 passed, 80 skipped, 4 xfailed. The one failure was the assertion above, which was then updated; the three changed test files re-run green (61 passed).

## 4. Recommended, not built (owner decides)

**Methodology**
1. Use one discount-rate build per run, with sourced and dated rf/ERP/CRP. Delete the legacy `capm` block and the table-WACC flag (C2, I3).
2. Use a currency-consistent rf/ERP/CRP for CNY reporters listed in HK (C3).
3. Add `firm_ke()` for banks, insurers, brokers and holdcos, and disclose any scenario flex of Ke (C4).
4. Build terminal NOPAT on every path, with no double reinvestment (I4).
5. Value associates at market or P/E rather than netting them as cash, and strip yield on bridged assets (I5).
6. Use company-specific scenario weights and flex every leg (I6).
7. Fix AAPL Shareholder Yield, or drop it (I7). Replace the AAPL whole-company basket and TV check (I8).
8. Delete the c_macro fallback and the legacy risk-off band (I9).
9. Use one ex-AOCI P/B cohort for insurers (I10).
10. Use one timestamped spot price per run, and recompute `upside_pct` with the final EV (I1, I2).

**PDF**
11. Validate direction words and multiples in LLM text against the payload (C1).
12. Resolve research vs trade instruction (position weight, entry, stop) (C6).
13. Add conflicts of interest, rating distribution, PT history and an IV sensitivity table (I11).
14. Cap the guidance rationale at a sentence boundary upstream, and make the truncation validator catch mid-word endings (I12).
15. Apply the LLM length caps for the brief, bullets and scenarios (wordiness rewrites 7–9).

**Excel**
16. Rebuild the pasted weighted legs (AAPL SOTP, U11 RI, 02318 DDM) (C7).
17. Write the bank model as formulas, with live checks (C8).
18. Link the carry and capture to inputs (I13).
19. Calculate the FCF-margin path (I14).
20. Add a probability-weighted IV cell and a Σp check (I15).
21. Link the duplicated inputs: net debt, shares, Ke, revenue growth on Model vs Assumptions.
22. Move the hard-codes on calculation sheets (Blend weights, scenario bands 0.75/1/1.25, holdco discount, literals such as `=(8.3+11.3)/2`) to Assumptions, or correct the A2 claim "Every hardcoded driver lives here".
23. Fix the members_used/median provenance so the two comps tie-out failures clear (M14).
