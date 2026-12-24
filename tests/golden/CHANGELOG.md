# Golden valuation snapshots

Every entry is one `--update-snapshots` run. An entry
exists because a pinned end-to-end valuation moved, and
says why.

## 2026-09-16T14:01:25+00:00

- commit: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: initial baseline: end-to-end valuations pinned at 30b2670 (Phase 0, item 7)

## 2026-09-16T15:32:41+00:00

- commit: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Phase 1.1 (defect 1): CAGR-divergence gate + convergence fade (alpha=0.5). Expected movers, all investigated before regenerating. BN4_SI (Conglomerate / Industrial (SG)): gate fires on the analyst-band base +20.3% -> +5.0% (bands scaled x0.25; CAGR -2.5%, 22.7pp divergence), DCF leg dropped in every scenario (base iv_dcf 7.7124 -> None, bull 59.7998 -> None) so weight_dcf 0.25 -> 0.0, weight_multi 0.75 -> 1.0, methods_count 5 -> 4; base IV 5.83 -> 5.20, bull 20.29 -> 7.12, bear 7.37 unchanged; gate_metrics [] -> ['revenue_growth']. U96_SI (same profile): gate on the raw band base +39.3% -> +5.0% (bands scaled x0.13, 41.7pp); base IV 4.48 -> 5.73 (UP, because the old DCF leg 2.4759 sat BELOW the multiples blend 5.7269 at weight 0.3846 - removing a value-destructive leg raises IV), bull 12.88 -> 9.13, bear 2.33 unchanged. MU (Memory / DRAM-NAND): gate +100.0% -> +12.8% (bands x0.13; CAGR +7.8%, 92.2pp) then fade; iv_dcf base 51.7233 -> 34.8066 (-32.7%), bull 113.442 -> 49.2619 (-56.6%); blended base IV only 297.37 -> 293.14 (-1.4%). FCX (Mining (Major)): fade only, NO gate (consensus within 15pp of CAGR), g unchanged at 0.1405; DCF leg base 40.75 -> 16.93 (-58.5%), bear 15.07 -> 7.94, bull 156.31 -> 33.41 (-78.6%); blended IV unchanged at 25.58. iv_multi is byte-identical in all six BN4/U96 scenarios and Forward P/E + Forward EV/EBITDA do not move anywhere - they read forward_consensus (absolute analyst EPS), not the growth-derived yr1_eps_est - so the change is confined to the DCF/growth leg. 10 tickers unchanged: 02888_HK, 09988_HK, AAPL, BABA, C38U_SI, COST, D05_SI, MELI, SCHW, V. MELI staying quiet (42% CAGR, consensus near it) is the anchoring failure the plan warned against; the fade target is tgr_table, never historical CAGR. Cross-cutting observation for defect 3: MU's and FCX's blended IVs barely move despite 33-79% DCF-leg corrections - direct evidence of composite dilution, addressed in Phase 2.1.

## 2026-09-16T16:00:40+00:00

- commit: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Phase 0 remediation: replay now pins the wall clock to each fixture's captured_at. multiples_used.comp_age_days was computed as datetime.now() minus a FROZEN computed_at, so it advanced 1.0 per day of real time: the baseline written at 14:01 UTC carried 3.23 days and would have breached its own +/-5% tolerance (3.39) by roughly 18:00 the same day, failing 02888_HK, 09988_HK, C38U_SI and D05_SI with no code change at all - none of them a name Phase 1.1 touched. Only field expected to move is comp_age_days, from the generation-time age to the capture-time age (3.29 -> 3.20). No valuation moves: base_iv is unchanged for all fourteen names, and iv_multi is byte-identical. The freeze matters beyond cosmetics - shifting the frozen clock 100 days drops the comps past MAX_AGE_DAYS entirely and moves bull IV, the P/B and EV/EBITDA cohorts, peer counts and the 12m targets, so without it these fixtures would have silently degraded within weeks and been re-baselined as though a code change had caused it. Verified by tests/test_golden_clock.py, which shifts the frozen clock ten days and asserts comp_age_days moves by exactly ten and nothing else does.

## 2026-09-16T16:55:37+00:00

- regenerated at HEAD: `a740f0e`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Harness attribution fix, no engine change. _meta carried a single 'commit' field sourced from the replay results' meta.commit, which is the commit the FIXTURES were recorded at, while the golden failure message rendered it as 'baseline pinned <when> at <sha>' - reading as the engine that produced the pinned numbers. All three CHANGELOG entries therefore claimed 30b2670 while the second and third were actually written at c87d38c and a740f0e, so a golden failure pointed two commits early at an engine that provably did not produce the baseline. _meta now records both, separately and labelled: 'commit' (fixtures recorded at) and 'regenerated_at_commit' (HEAD at regeneration, i.e. the parent of the commit carrying the baseline). The changelog line '- commit:' is replaced by two labelled lines, and the failure message renders both plus an explicit fallback for baselines that predate the new field rather than silently naming the fixture commit again. Expected moves: _meta.regenerated_at_commit added; _meta.generated_at advanced. NO projection field moves on any of the fourteen names - this regeneration exists to add the field, and a diff against the previous baseline is asserted to be _meta-only. Pinned by tests/test_golden_snapshots.py.

## 2026-09-16T18:56:54+00:00

- regenerated at HEAD: `9eb2dc6`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Phase 1.2A: balance-sheet financials lose their EV, DCF and FCF legs. A bank's liabilities are its product, so enterprise value subtracts the thing being valued; 02888.HK published a forward EV/EBITDA of HK$730 per share on that basis and no test caught it. Two tiers - Tier 1 is the profile (16 names: every bank variant, insurance, brokerage, holdco), Tier 2 is a customer-balance-to-assets measurement above 0.30, applied only to the 7 fee-based profiles where a name routed there may still be float-funded in fact. Market Infrastructure and Market Infrastructure (SG) are exempt on measured matched pass-through collateral; Real Estate Asset Manager (SG) is in neither tier because its profile carries no EV/DCF/FCF leg to strip.

EXPECTED MOVES, and only these:
- SCHW (Brokerage, Tier 1): DCF, FCF Yield and Forward EV/EBIT legs stripped. Base IV 91.12 -> 75.41 (-17.24%), bear 59.64 -> 51.21 (-14.13%). methods_count 8 -> 6, methods_used [DCF, FCF Yield, P/BV, P/E (norm)] -> [P/BV, P/E (norm)], iv_dcf 131.6844 gone, iv_multi 80.9831 -> 75.4125, weight_dcf 0.2 -> 0.0, weight_multi 0.8 -> 1.0, effective weights renormalised 0.35/0.25 -> 0.5833/0.4167. gate_metrics gains ev_dcf_weight_share. Bull additionally loses the P/BV (asset floor) 0.04 leg and the 80/20 Rule flag, which was that leg's only consumer.
- 02888_HK and D05_SI: the three Forward EV/EBITDA shadow rows (base/bear/bull) are no longer computed. INTRINSIC VALUE UNCHANGED at 284.38 and 47.89 - Money Center Bank and Money Center Bank (SG) carry no EV/DCF/FCF leg, so no blend weight moved. gate_metrics gains forward_ev_ebitda_row and forward_flags gains the suppression note. This is the second record the gate emits: classification, not 'did the strip remove something', because keying the shadow skip off the strip left the HK$730 row in place for every bank profile. The golden baseline caught that; ~140 unit tests exercising the gate in isolation did not.
- V (428.47) and MU (293.14) MUST NOT MOVE and did not: Payment Networks and Memory / DRAM-NAND measure 0.2420 and 0.2034 against the 0.30 threshold.

Also in this commit, and the reason the numbers above are trustworthy: accounts_payable was being served from the CASH-FLOW statement's accountsPayables - a working-capital DELTA, one letter apart from the balance sheet's accountPayables stock. search_line_items merges the four statements flat before translating and the translation is first-wins, so the delta won on 36 of 36 names measured: AAPL 0.902bn instead of 69.86bn (77x understated), COST 49x, BABA 0 instead of 358.55bn, and HOOD/ICE/CME/BN4.SI/U96.SI/C38U.SI negative. Four consumers read that flow as a level. It moved no intrinsic value - dcf_agent reads the field only through the Tier-2 ratio - but it put S68.SI at 0.3135 against a 0.4738 truth, 0.0135 over the threshold the clearing-house exemption is justified against. Fixed in _BALANCE_MAP; pinned by tests/test_cashflow_delta_shadowing.py including a data-driven scan of every recorded golden payload, and reconciled against the frozen fixtures by test_the_frozen_sgx_dict_is_what_the_live_feed_produces. Nine tests fail when the mapping is put back.

BACKWARD TEST (scripts/backtest_valuation_fixes.py --item 1.2A, live FMP, as-of 2026-09-17): ACCEPT. 32 scored labels, 1 unmeasurable (BRK.B returns no FMP rows). TP=17 FP=0 TN=14 FN=1, precision 100.0% against a 50.0% bar, recall 94.4% against a 90.0% bar. The single false negative is HOOD: the plan lists it under Brokerage but live routing gives Crypto Exchange, a profile in neither tier - a routing gap, not a classifier miss, and its measured ratio is 0.9326 so the economics are a brokerage's. AAPL is the row that justifies the two-tier design: at 0.4593 it is well above 0.30 and correctly not stripped, because trade credit from a contract-manufacturing base is not customer money and the ratio cannot tell the two apart. Tier 2 is a conditional second tier for that reason and must never be promoted to a classifier.

## 2026-09-16T21:20:53+00:00

- regenerated at HEAD: `3c22f2e`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Phase 1.2B: cyclical peak consensus gets a mid-cycle cross-check, OBSERVATION-ONLY.

THE DEFECT. MU published a base intrinsic value of $293.14 built on a one-year consensus jump of +100.0% held flat for ten years. The forward EPS driving it is $156.08 against a five-year realised diluted EPS history of [5.14, 7.74, -5.34, 0.70, 7.59] - a max of $7.74, a mean of $3.17, a sigma of $5.54. The forward number is 20.2x the best year the company has ever had, 10.1x the 2x-max line ($15.48) and 11.0x mean-plus-two-sigma ($14.25). Nothing in the engine noticed, because nothing compared the forward consensus to the history that the same engine already had in hand.

WHAT SHIPPED. A trigger with two arms (forward EPS > 2.0x the highest EPS in the available history, or > mean + 2 sigma; sigma stands down below 4 observations, where a two-point stdev is noise with a decimal place) and a mid-cycle alternative (P/B-ROE, computed from normalised - not reported - earnings, with the two owner floors CoE - g >= 2.5% and justified P/B >= 0.20x, each recording a flag when it binds and no upper cap). Both are recorded per run as GATE_CYCLICAL_PEAK_CONSENSUS. Mid-cycle leg swaps (P/E -> P/E (norm), EV/EBITDA -> EV/EBITDA (norm)) are computed and recorded in the same entry, which also carries base_iv_path_a and base_iv_path_b so the row is scoreable from the ledger alone.

WHY `applied: False`. The plan's shipping rule requires a backward test clearing hit-rate >= 0.50, MAE no worse than legacy, and at least 10 scoreable firings before an item goes live. This item has ZERO scoreable firings: the plan's sample is MU FY2018 and FY2022, FCX 2021, NUE 2021, and the live feed caps history at five annual rows, so none of those dates exist yet - Phase 3's EDGAR back-fill is the prerequisite. Separately, historical CONSENSUS is not archived anywhere, so even with the history the trigger's input has to be proxied by realised next-year EPS, a perfect-foresight stand-in that FAVOURS path A and therefore makes the eventual test conservative rather than merely approximate. scripts/backtest_valuation_fixes.py --item 1.2B reports PENDING / observation-only and prints the discrimination table.

THE DEFERRED MOVE, DELIBERATELY NOT TAKEN. The plan's Verification section lists "MU forward legs routed to P/B-ROE" as an expected golden move. IT IS NOT IN THIS DIFF, and that is the point of shipping observation-only. Measured on the frozen fixture, the path-B leg is P/B-ROE (mid-cycle) = 58.9 against a published base IV of 293.14 - a factor of ~5. Promoting it would move MU's intrinsic value by roughly that much on zero completed backward test. When the forward or backward test clears the bar and the owner promotes the gate, that move lands in its own golden regeneration with its own CHANGELOG entry, attributable to one mechanism. Deferring it also keeps Phase 2.1's composite squash (MU 1.63 -> 1.29) from being entangled with it in a single baseline rewrite, which would make neither move reviewable.

EXPECTED MOVES, AND ONLY THESE. Both are IV-neutral by construction: the P/B-ROE leg is put into method_values by setdefault so it is visible in method_iv_table, but _blend_methods iterates the PROFILE's method list, so a key no profile names can never receive weight. Path B is blended into separate dicts and its flags into a scratch list.

- MU (Memory / DRAM-NAND): FOUR fields. gate_metrics ["fcf_margin","revenue_growth"] -> ["fcf_margin","midcycle_leg_weight_share","revenue_growth"]. scenarios.base.method_iv_table gains `P/B-ROE (mid-cycle)` = 58.9. scenarios.base.methods_count 7 -> 8. scenarios.base.forward_flags gains "Cyclical peak-consensus gate (observation-only, not applied): mid-cycle legs EV/EBITDA->EV/EBITDA (norm); peak trigger fired (multiple-of-max+mean-plus-sigma, fwd EPS 156.08 vs 15.48). IV unchanged; both paths recorded for the forward test." BASE IV UNCHANGED AT 293.14. Bear and bull are byte-identical: the trigger is evaluated on the base scenario only, and the flag is published on base only.
- FCX (Mining (Major)): ONE field. gate_metrics [] -> ["peak_trigger"], recorded because the trigger was evaluated and did NOT fire - forward EPS $2.95 sits 49.2% below the 2x-max line ($5.80) and 11.5% below mean-plus-two-sigma ($3.33). A non-firing is a scoreable observation and must be visible, or the forward test can only ever score names that fired. BASE IV UNCHANGED AT 25.58.
- The two gate_metrics names differ because the record's `metric` field is `midcycle_leg_weight_share` when there is a leg to swap (MU: EV/EBITDA -> EV/EBITDA (norm), 0.30 of profile weight) and `peak_trigger` when there is not (FCX: Mining (Major) already carries EV/EBITDA (norm) and P/BV, so the swap list is empty by design). The trigger's own arithmetic is inside the record either way.
- The other 12 tickers are byte-identical. V (428.47), SCHW (75.41), 02888_HK (284.38) and D05_SI (47.89) carry no cyclical profile, so the gate is not evaluated for them at all.

A BUG THE GOLDEN DIFF CAUGHT AND 42 UNIT TESTS DID NOT. The first version appended the observation flag to `ticker_forward_flags`. That list is snapshotted per scenario at `forward_flags = list(ticker_forward_flags)` EARLIER in the loop, so anything appended after that point is published on the NEXT scenario: base - the scenario the trigger was actually evaluated on - lost the flag, and bear and bull inherited an observation about a scenario they never ran. The pre-fix diff showed exactly that (scenarios.bear.forward_flags and scenarios.bull.forward_flags changed, scenarios.base.forward_flags did not). Fixed by appending to `forward_flags`, and pinned by test_the_observation_flag_lands_on_the_scenario_it_was_measured_on, which asserts the enclosing block appends to the right list and not to the wrong one. No unit test could have caught this: the flag plumbing is only observable end-to-end, which is what item 7 exists for.

A SECOND MISTAKE THE SAME DIFF CAUGHT, IN THE TESTS. The published flag says "vs 15.48". 15.48 is 2 x 7.7424, the DILUTED five-year max: the LineItem field `shares_outstanding` maps to FMP's `weightedAverageShsOutDil`, not `weightedAverageShsOut`, so `_historical_eps_series` divides net income by the diluted count. The test fixture had been built from basic-share EPS (FY22 7.81, FY25 7.65), whose max line is 15.62, and all 42 tests passed anyway - every assertion was written in terms of the fixture, so nothing in the file was anchored to anything the engine emits. The fixture now holds the diluted series and test_the_lines_are_the_ones_the_golden_baseline_publishes pins all four lines against the recorded flag string. Diluted is also the CORRECT side to compare against, since analyst consensus EPS is diluted too; had it been basic on one side and diluted on the other the trigger would have been measuring a share-count change.

DEVIATIONS FROM THE PLAN'S LITERAL WORDING, all recorded rather than silently taken.
- Normalised earnings use `_normalized_earnings`, an IQR-filtered MEAN over a five-year window, not the plan's "median over all available years". Reusing the engine's existing normaliser is deliberate: a second normaliser that disagreed with the one behind P/E (norm) would make the two mid-cycle legs incomparable, which is worse than either choice on its own.
- Cost of equity is proxied by the run's WACC. `_compute_ggm_pb` resolves CoE and g from the bank calibration, and the broker tables carry no entry for any cyclical profile, so there is no CoE to read. The engine's own `ROE vs CoE` leg already does the same thing. Consequence: the owner's CoE - g >= 2.5% floor is a NEW and tighter bound than the engine had, since dcf_agent already forces tgr = wacc - 0.005 whenever wacc <= tgr. Clamp-and-flag, no upper cap, per the owner's floors. It is also conservative for a cyclical, whose equity beta sits above the blended WACC it is charged.
- Upstream Oil & Gas is in _CYCLICAL_PROFILES but receives NO mid-cycle leg: its three legs are P/CF (anchor, 0.60), Depleting Asset DCF (0.30) and P/BV (0.10), and the swap map only covers P/E and EV/EBITDA. Its forward P/CF leg therefore still projects a peak cash-flow year flat. Reported to the owner as a hole in the item rather than papered over with an invented normalised-P/CF multiple.
- The plan's "suppress forward P/E and forward EV/EBITDA, route the weight to P/B-ROE" reads as a reweighting and is not one today: no cyclical profile carries a Forward P/E or Forward EV/EBITDA leg in its method list, so the weight the trigger frees is zero and the leg is recorded for the forward test rather than blended. Path B still removes them from its own value map, so the mechanism is in place for the day a profile does carry one.
- Mining (Major) and Digital Asset Mining produce no swaps either, but for the opposite reason: they already carry normalised legs. FCX is the measurement, and it is why the swap list skips a leg whose target is already present.
- EV/EBITDAR (Airlines) is deliberately untouched. Normalising lease-adjusted EBITDAR would mean normalising the lease adjustment, and the lease-normalisation gap is already tracked separately.

BACKWARD TEST (scripts/backtest_valuation_fixes.py --item 1.2B): PENDING, shipped observation-only. What was measured while pending is discrimination, not correctness, and the two are not interchangeable: MU fires both arms and FCX fires neither, and on the same 2x-max line MU's forward is 10.1x it while FCX's is 0.51x - separated by a factor of twenty, not by a threshold tuned to land between them. That says the trigger can tell a cycle top from an ordinary year. It says nothing about whether substituting the mid-cycle leg improves the estimate, which is the only question scoring can answer.

## 2026-09-17T03:17:52+00:00

- regenerated at HEAD: `d181f7f`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Phase 1.3a: framework KPIs that are arithmetic on filed statements stop being quoted out of research narrative.

THE DEFECT. The framework's KPI vectors were populated by an LLM extractor reading a deep research report, with FMP filling whatever came back empty ("Extractor wins where it has an explicit value - FMP only fills gaps"). For a KPI that is arithmetic on a filed statement that precedence is backwards, and it is not hypothetical. 2026-09-16, seven minutes apart: Alibaba's GAAP operating_margin_pct came back +10.0% for 09988.HK and -0.3% for BABA, and that one field moved the composite from 1.266 to 1.0363 and opened an 18.7% gap between two listings' blended IVs ($209.03 vs $176.05 per ADS) on a price that agreed to 0.6%. Keppel (BN4.SI), single-listed so there is no sibling to adopt from, returned roic_pct 1.09% on a conglomerate whose published accounts do not support it - and the SG Conglomerate profile marks roic_pct mandatory and scores a quality band off it. Neither run was wrong about the company; each was a different sample from the same distribution over sentences.

WHAT SHIPPED. src/data/deterministic_kpis.py computes the subset of framework KPIs that is pure arithmetic on the annual series the engine already fetches, on a LATEST ANNUAL basis (the series is what the DCF projects from, so composite and projection read the same fiscal year; it is also the only basis that exists for HK and SG, whose statement-growth endpoints return nothing - verified empty for 00700/01398/00005/00388/09988). apply_overrides lets the computed value win, and only for a key the profile already marks extractor_only: False, so the 464 extractor_only: True KPIs (CET1, NIM, occupancy, same-store sales, wafer starts) are untouched. Two rules inherited rather than invented: unavailable-not-invented (a KPI whose inputs are missing returns nothing rather than a substitute), and no new bounds (the only bound applied is the plan's owner-specified ROIC denominator floor, max(financing side, working capital + net PP&E), which exists because buyback-heavy and asset-light names report equity near or below zero and a capital of -$2bn is not a negative return). The result is NOT clamped: a small positive denominator still yields a large ROIC, the quality bands saturate, and capping it here would be a bound nobody chose. inventory and property_plant_equipment were added to the production request list - the ROIC floor's two inputs, and requesting a field and copying it into the row are separate acts that have silently produced None on every row four times now. GATE_DETERMINISTIC_KPI_PRECEDENCE records both halves of the pair (raw_input_path_a is the composite re-derived with the overridden keys reverted on the SAME post-overlay vector, so it is apples-to-apples) and emits ONLY when a computed value actually displaced an extracted one, so a run where the two agreed does not inflate the firing count the shipping rule is scored on.

EXPECTED MOVES, AND ONLY THESE. 4 of 14 fixtures move; ten are byte-identical (02888_HK, AAPL, C38U_SI, COST, D05_SI, FCX, MELI, MU, SCHW, V). NO BASE IV MOVES ANYWHERE - 09988_HK 160.84, BABA 193.13, BN4_SI 5.20, U96_SI 5.73 are identical before and after, and iv_multi, method_values, weights, the 12m targets and every scenario IV are unchanged. NO COMPOSITE MULTIPLIER MOVES EITHER: the gate record's raw_input_path_a equals its gated_output_path_b to six decimals on all four (1.036288, 1.036288, 0.881234, 1.000000). Each mover differs in exactly 4 leaves: gate_metrics gains composite_multiplier (the new gate record, which emits only when an override fired, so only these four show it), and the "Framework metrics (...)" string inside forward_flags changes on all three scenarios. Per name:
- 09988_HK and BABA (Hyperscaler / Tech Conglomerate, FY2026, one issuer served from the same FMP financials): revenue_growth_pct 0.09 -> 0.027423176865088106, capex_intensity_pct 0.124 -> 0.12400187560444284, fcf_margin_pct -0.05 -> -0.04955112487422705. The growth move is the substantive one and the backward test scores it as the strongest single observation in the row: extracted 0.0900, computed 0.0274, FMP reference 0.0274 - an exact match, delta -228.4%. The other two are the extractor's rounded quotation replaced by unrounded arithmetic on the same number.
- BN4_SI (Conglomerate / Industrial (SG), FY2025): roic_pct 0.0109 -> 0.05061769004842151, the KPI the defect was reported on.
- U96_SI (same profile, FY2025): roic_pct gap -> 0.0879905875641757 - a FILL, not a reversal; the extractor left the key empty and the flag string gains it. completeness stays 0.67.

WHY THE COMPOSITE DID NOT MOVE, MEASURED RATHER THAN ASSUMED. Three different mechanisms, each verified against the band thresholds and the bridge's quality_note, and each worth knowing because "the IV did not move" is NOT evidence the KPI was right:
- 09988_HK / BABA: quality is a min over the `megacap_q` correlation group, and the group floor is 0.85 on both paths - but the KPI EARNING IT CHANGED IDENTITY. Path A reads "[megacap_q] operating_margin_pct=-0.003 weak (0.85x)"; path B reads "[megacap_q] revenue_growth_pct=0.027423176865088106 decel (0.85x)". The computed growth crossed DOWN through the 0.07 threshold into the "decel" band, which happens to carry the same 0.85 as the band the extracted operating margin was sitting in. capex_intensity_pct stays "in-band" (1.00x) on both, and fcf_margin_pct is named in neither quality_tiers nor risk_adjustment for this profile, so it cannot reach the multiplier at all.
- BN4_SI: the fix moved ROIC 4.6x and crossed no threshold. The SG Conglomerate quality band is >=0.12 -> 1.1, >=0.07 -> 1.0, >=0.0 -> 0.9, so every ROIC between 0% and 7% scores identically at 0.90x ("weak" on both paths). The motivating defect - roic_pct 1.09% on a conglomerate whose published accounts do not support it, on a profile that marks the key mandatory - produced a wrong DISPLAYED number and a multiplier that was right by luck of band placement. What the fix corrects here is the record.
- U96_SI: numerically inert, epistemically not. Path A is quality_extracted 0/1 with quality_note "no quality KPIs supplied" and Q defaulting to 1.0; path B is 1/1 with "roic_pct=0.0879905875641757 in-band (1.00x)". Same multiplier, but the score moves from ASSUMED neutral because nothing was known to MEASURED neutral - a difference the bridge records and the frontend's low-confidence badge reads, and one that would have moved the multiplier had 0.088 landed in any band other than the one equal to the default.
Two consequences to carry forward. First, quality_z is None in every one of these bridges, so the peer-relative path did not fire and all four multipliers are band-driven - consistent with defect 3's dormant z-scores. Second, band coarseness of this kind means a materially wrong KPI can be valuation-invisible, so the golden baseline is a weak instrument for this class of defect and the backward test against the FMP reference is the one that caught it.

THE MOVE THAT IS NOT IN THIS DIFF, AND WHY THAT IS THE POINT. operating_margin_pct appears in NO override list, on any fixture, and the extractor's value survives untouched (09988_HK and BABA both keep -0.003). That absence is a fix, not an omission. This pass originally computed the operating margin as ebit / revenue, and FMP's ebit is NOT operating income: it is derived bottom-up as pre-tax income plus interest expense, so it carries the whole non-operating line, and for a company sitting on a large cash and investment portfolio that line is most of the profit. Measured 2026-09-17 against the filed statements: Alibaba FY2026 reports operatingIncome 59,665m against ebit 139,180m on 1,023,670m of revenue (5.83% vs 13.60%), and JD FY2025 reports 3,595m against 27,398m on 1,275,204m (0.28% vs 2.15%). Had that shipped, both Alibaba fixtures would have carried operating_margin_pct = 0.1360 in this baseline - 45x the extractor's -0.003 and 2.33x the filed 5.83% - feeding the quality composite and therefore the multiples leg of IV. The golden replay did not catch it and could not have: it compares against a baseline written by the same code, so a defect present on both sides is invisible. The backward test caught it, and caught it only once the harness was fixed - leg B flipped PENDING -> REJECT (12 pairs, MAE 121.1% -> 136.3%, three new operating_margin_pct FALSE_ALARMs) the moment it started requesting the line items production requests instead of gate_backtest._LINE_ITEMS' nine-item subset, which omits ebit, gross_profit, inventory and property_plant_equipment. FMP's own ratios-ttm.operatingProfitMarginTTM (0.0421 for 09988.HK, 0.0020 for 09618.HK) is computed from operatingIncome, which is what makes it the right reference and the ebit ratio a false alarm against it. operating_margin_pct now requires operating_income and omits the key when that is absent.

THE COST OF THAT CHOICE, STATED PLAINLY. operating_income is a recorded KNOWN GAP (tests/test_line_items_requested_are_read.py): the row builder copies it, the request list never asks for it, so it is None on every FMP row today. Omitting the key is therefore the inert choice, and it means THE DRIFT LEG A FOUND IS NOT FIXED BY THIS CHANGE. Leg A's only mover is operating_margin_pct (09988.HK, 0.1 -> -0.003 across two production runs 109.1 minutes apart on one filing), and the extractor keeps supplying that value, drift and all. Closing the gap means adding operating_income to the request list, which also activates the dormant Priority-1 branch of the bank EBIT path (operating_income + abs(provisions), dcf_agent.py:3272) and so moves every bank valuation - an owner decision with its own golden diff, not a field to slip into this change. The forward test must scope its zero-drift assertion to _deterministic_kpis.computed and not to the profile's eligible keys, or it will fail on a drift this change never claimed to fix.

ALSO IN THIS COMMIT, because it changes what a flag means. roic_pct flips extractor_only True -> False on two profiles (Pharma Distribution, Conglomerate / Industrial (SG)). The flag's sense shifts with it: it used to mean "supplied by _fmp_risk_kpis", and _fmp_risk_kpis does not supply roic_pct at all (roicTTM is null on this plan, even for 9988.HK). It now means "derivable from filed statements". eligible_kpi_keys consequently grants PERMISSION beyond compute_from_series' CAPABILITY - it returns every extractor_only: False key, while the pass derives seven families (operating margin, gross margin, FCF margin, capex intensity, R&D intensity under both spellings, revenue growth, ROIC). apply_overrides intersects the two so nothing wrong is written, but four declared-eligible keys across the seven backward-test candidates can never be: net_debt_to_ebitda (09988.HK, BABA, ICE), debt_to_ebitda (U96.SI) and equity_to_assets_pct (SCHW) are outside the seven families, and operating_margin_pct (all three HK names) is inside them and declined by design. The ROIC numerator stays ebit with operating_income as fallback, because that is the quantity the engine itself uses (nopat = ebit * (1 - _EFFECTIVE_TAX_RATE)) and a cross-check that silently measures something else stops being a cross-check. Recorded as an open owner question rather than decided here: ebit still carries income earned by the cash and short-term investments the capital denominator DEDUCTS, so the same money is counted in the numerator and removed from the denominator. basis["ebit_source"] records which field was used so that if the gap closes, a ROIC move is attributable to the numerator rather than to the company.

BACKWARD TEST (scripts/backtest_valuation_fixes.py --item 1.3, live FMP, as-of 2026-09-17): PENDING, shipped LIVE (applied=True). Leg B scores 9 (ticker, KPI) pairs across 3 tickers - HELPED=2, NEUTRAL=6, FALSE_ALARM=1, hit-rate 88.9% against a 50% bar, mean relative error 65.4% extracted -> 23.9% deterministic against a "no worse" bar. Both accuracy bars clear; only the >=10-pair count fails, and widening the window cannot fix that (the production archive holds 17 tickers in total). The sample is thinner than the pair count reads: 09988.HK and BABA are one issuer, so 9 pairs are about 6 independent observations across 2 issuers. The single FALSE_ALARM is the documented latest-annual-vs-TTM basis mismatch, verified against JD's FY2021-25 FCF margins (0.024943 / 0.034255 / 0.036422 / 0.038208 / 0.003770) rather than assumed - FY2025 genuinely is a trough at 0.377% while FMP's TTM spans Q4-2025..Q3-2026 and reads 2.43%; the deterministic value is arithmetically right for its own basis, and that basis is the one the DCF projects from. Observation-only was NOT chosen, and the reason has to carry its scope: for every key this pass writes, the "do nothing" arm is a number quoted out of a research report, and once the arithmetic is measurably closer to the reference there is no case for the quote - but leg A is a caveat on that, not support for it, since the key it caught drifting is the one this pass declines. The >=10-pair obligation stays open.

## 2026-09-17T04:42:35+00:00

- regenerated at HEAD: `30f2772`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Deprecate GGM book target dispatch for non-bank financials; eliminate synthetic positive tangible book fallback. Owner decisions 2a and 2b, 2026-09-17. EXPECTED MOVERS, BOTH INVESTIGATED BEFORE REGENERATING: V (12m_pt_method "GGM target P/B x book value per share" -> "convergence toward normalised-earnings intrinsic value (35% of the IV-spot gap)"; targets 9.63 / 12.84 / 16.06 -> 340.85 / 394.12 / 433.09; base IV UNCHANGED at 428.47) and SCHW (targets 29.68 / 39.57 / 49.47 -> 33.31 / 44.41 / 55.52, +12.23% on all three; GGM provenance ROE 20.8% -> 22.6% at target P/B 1.42x -> 1.59x; base IV UNCHANGED at 75.41). Twelve fixtures byte-identical (02888_HK, 09988_HK, AAPL, BABA, BN4_SI, C38U_SI, COST, D05_SI, FCX, MELI, MU, U96_SI); no base IV, scenario IV, iv_multi, method value, effective weight or gate record moves anywhere. Decision 2c (the two-sided 12m PT band) is deliberately NOT in this regeneration and ships as its own commit with its own diff.

THE DEFECT. The 12-month target dispatched on the SECTOR:

    _use_pe_only = (profile_name in _BANK_PROFILES or sector == "Financials")

so every Financials name was priced off a Gordon Growth target P/B applied to book value, including fee-driven franchises with no deposit base and no meaningful tangible book. When the method needed a tangible book per share and did not find a positive one, the engine supplied one. Visa, on the baseline being replaced: a 12m target of $12.84 against a base IV of $428.47 - 3.0% of its own valuation - published as "GGM target P/B x book value per share". ICE took the same path for the same reason.

WHAT SHIPPED.

2a. The dispatch now reads `_use_pe_only = _bsf_is_financial` - the classification `_gate_balance_sheet_financial` already made ~1900 lines earlier in the same loop body, when Phase 1.2A stripped the EV/DCF/FCF legs. Reusing that value rather than calling `_is_balance_sheet_financial` a second time is the substance of the change: the legs the IV is built from and the method the 12m target is built from now come from one answer, and cannot drift apart. Released: Market Infrastructure, Market Infrastructure (SG), Payment Networks, Real Estate Asset Manager (SG), plus any Tier-2 profile measuring below the customer-balance ratio. All 16 Tier-1 profiles unchanged, including Brokerage (owner decision 4).

2b, three parts. (i) The floor `max(_eq - _gw - _in, _eq * 0.70)` is deleted from `_bank_ggm_assumptions`, where that expression actually lives - see "A naming discrepancy in the instruction" below. The `if _teq > 0` guard immediately beneath it already handled a negative correctly by declining the midpoint and falling back to the profile's target ROE; the floor's only effect was to defeat that guard, turning "cannot measure realised RoTE" into "measured a RoTE on an invented book". (ii) `_compute_ggm_pb` gains a hard stop: a tangible book per share <= 0 returns None, computed independently as the reported FMP `tangible_book_value_per_share` when present (accepted even when NEGATIVE, which is precisely the value `_compute_bank_metrics` discards) and otherwise as (equity - goodwill - intangibles) / shares with no floor. `_compute_method_value` propagates None and `_blend_methods` renormalises over the survivors, so the weight is dropped rather than reallocated by hand. (iii) `_compute_ggm_pb`'s docstring records the new failure mode.

EXPECTED MOVES, AND ONLY THESE. 2 of 14 fixtures move; twelve are byte-identical (02888_HK, 09988_HK, AAPL, BABA, BN4_SI, C38U_SI, COST, D05_SI, FCX, MELI, MU, U96_SI). NO BASE IV MOVES ANYWHERE - V stays at 428.47 and SCHW at 75.41, and iv_multi, method_iv_table, effective_weights, every scenario IV and every gate record are unchanged on both. Both movers differ only in the 12m target and the flag strings that quote it.

V - 2a, and 2a alone. `12m_pt_method` goes from "GGM target P/B x book value per share" to "convergence toward normalised-earnings intrinsic value (35% of the IV-spot gap)", and the targets go 9.63 / 12.84 / 16.06 -> 340.85 / 394.12 / 433.09. The chain, all of it printed by the replay:

    [V] Profile: Payment Networks | Anchor: P/E (norm) | WACC=7.3%
    [convergence-cap] V: high_sbc=False reaccel=False max_capture=35% spot=$375.62
      bear: pt 314.29 -> $341   base: pt 425.97 -> $394   bull: pt 537.16 -> $433

Reclassified as a non-balance-sheet financial, V takes the standard forward waterfall, which on its own produced base $425.97 against a base IV of $428.47 - a 0.6% gap, i.e. a sane target. That is the whole fix. The convergence branch then fires on top of it, because V's anchor is "P/E (norm)" and its new label IS in `_FORWARD_CONSENSUS_PT_LABELS`, so `_norm_led` is now True and the same mechanism shipped for MU replaces the waterfall value with `_convergence_bound(scen_iv, spot, 0.35) = spot + 0.35 * (scen_iv - spot)`:

    base  375.62 + 0.35 * (428.47 - 375.62) = 394.12
    bear  375.62 + 0.35 * (276.28 - 375.62) = 340.85
    bull  375.62 + 0.35 * (539.81 - 375.62) = 433.09

All three reproduce to the cent, ordering is preserved, and every target now sits between its own scenario IV and spot. `_gate_balance_sheet_financial`'s docstring already anticipates this class of consequence as deliberate: a name re-anchored onto "P/E (norm)" that reaches a forward-consensus label "newly takes the normalised-earnings convergence path". It was a prediction; it is now a measurement.

Consequence for decision 2c: with base IV 428.47, the band [0.33x, 2.50x] is [141.4, 1071.2] and all three of V's new targets sit inside it. 2a resolves Visa unaided and 2c becomes a backstop for V rather than the fix. MELI is the only remaining baseline firing (bear 1241.83 against its own bear IV of 4588.16 = 0.271x), and MELI's own fixture flag says why - "Cash-conversion (observed, not applied): ... reported FCF is 2.0x what a repeatable basis supports" - i.e. the observation-only 1.2B gate the owner chose not to apply. That is an IV-side defect the PT band cannot distinguish from a PT-side one, and it belongs to 2c's diff, not this one.

SCHW - 2b(i), on a name predicted to be unchanged and therefore investigated rather than waved through. All three targets move by exactly +12.23% (29.68 / 39.57 / 49.47 -> 33.31 / 44.41 / 55.52) and the flag's own provenance string names the cause:

    - GGM (P/B): target P/B 1.42x -> $39.57/sh [ROE 20.8% (realised+target midpoint), CoE 10.0% (profile), g 3.5% (profile)]
    + GGM (P/B): target P/B 1.59x -> $44.41/sh [ROE 22.6% (realised+target midpoint), CoE 10.0% (profile), g 3.5% (profile)]

Same source, same CoE, same g - only the ROE moved, and it moved because the floor was binding. SCHW's 2026-06-30 balance sheet in the fixture: equity $49,884m, goodwill $12,298m, intangibles $7,300m, so true tangible equity is $30,286m = 0.607x equity. Goodwill and intangibles are 39.3% of equity, above the floor's 30% tolerance, so `max(_teq, 0.70 * equity)` substituted a book 15.3% larger than the one SCHW actually has, understating realised RoTE, understating the midpoint against Brokerage's 16% target ROE, and understating the target P/B. Uniform across the three scenarios because the GGM value is scenario-independent.

SCHW's base IV does not move, and that is the point worth pinning: its blend is P/E (norm) 0.5833 + P/BV 0.4167 with `weight_dcf = 0.0` and no GGM leg at all, so the GGM value reaches only the 12m target. Owner decision 4 is intact - 1.2A still strips the EV/DCF/FCF legs on Brokerage ("[SCHW] Balance sheet financial: EV/DCF/FCF legs removed (40% of profile weight)") and the DCF weight stays 0. This move is a book-value basis correction, not the re-admission of a cash flow method; the owner's direction for SCHW's undervaluation (normalised earnings and through-cycle NIM in the Forward P/E and Residual Income legs) is still open.

A corroboration that was already in the code. The card's RoTE divergence guard compares the ROE being valued against `_compute_bank_metrics["rote"]`, which is `net_income / tbv` where `tbv` is BACK-SOLVED from FMP's reported `tangibleBookValuePerShare` (17.4559 for SCHW at 2026-06-30) whenever that is positive - so it was never floored. It reported "29.2% realised in the filings", which is exactly the realised RoTE the unfloored midpoint now implies (2 x 22.6% - Brokerage's 16.0% target ROE = 29.2%), while the floored denominator had been implying 2 x 20.8% - 16.0% = 25.6%. Two halves of one card disagreed by ~360bps, and part of the divergence the guard was flagging for a human to investigate was created by the engine's own floor rather than by anything in the filings. After this change both read 29.2% and the guard's residual -655bps is the genuine mean-reversion haircut it exists to surface.

WHAT THE BASELINE DOES NOT EXERCISE, stated plainly. The `_compute_ggm_pb` hard stop never fires on any of the 14 fixtures. V no longer reaches the GGM path (that is 2a), and no other fixture has a non-positive tangible book. Its verification is the 30 unit tests in `tests/test_valuation_fixes_0917.py` - reported negative TBVPS, derived negative TBV, zero, a positive reported book, the JPM-shaped over-strip case, and a missing field - plus the assertion that `_compute_bank_metrics` still SYNTHESIZES a $5.60 book for the Visa-shaped row, which is the fabrication the hard stop bypasses rather than the floor having been quietly deleted where it still earns its keep. Same shape of gap as decision 1: the golden baseline is a weak instrument for a path no fixture takes, and closing it means recording a fixture from a production run of a released profile.

A NAMING DISCREPANCY IN THE INSTRUCTION, and how it was resolved. The instruction says "In `_compute_ggm_pb`, delete the artificial floor `max(_eq - _gw - _in, _eq * 0.70)`" - but that expression does not appear in `_compute_ggm_pb`. It lives in `_bank_ggm_assumptions`. The similarly-shaped floor in `_compute_bank_metrics` is `max(equity - (goodwill or 0) - (intang or 0), equity * 0.70)` and is DELIBERATELY LEFT IN PLACE: its comment records that JPM's blind-strip derivation over-strips by ~$15B against the issuer's own convention (which retains MSRs as tangible), producing $90.81/sh instead of the reported $106.85/sh, and that floor feeds P/TBV and Residual Income for every bank. Deleting it would have moved bank valuations well outside this decision's scope and regressed a real bank for a derivation artifact. So: the quoted expression is deleted where it exists, the hard stop goes in the named function, and `_compute_ggm_pb` keeps reading the floored metric for its `_return_on_book_basis` conversion so no genuine bank's multiple changes basis. Both halves are pinned by test.

ALSO IN THIS COMMIT. `tests/test_valuation_fixes_0917.py` (30 tests: the dispatch classification over all released and Tier-1 profiles, Brokerage kept per decision 4, the hard stop, the midpoint, and source pins on both floors). `tests/test_valuation_fixes_0916b.py` gains a class docstring on `TestNormalisedEarningsTargetConverges` carrying this reason string verbatim, as instructed; its assertion is unchanged, because `_FORWARD_CONSENSUS_PT_LABELS` is not edited - the GGM label was never a forward-consensus path, and 2a is what now keeps a non-bank from reaching it.

## 2026-09-17T05:32:25+00:00

- regenerated at HEAD: `d609c65`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Two-sided 12m PT band [0.33x, 2.50x] of each scenario IV - owner decision 2c, 2026-09-17. EXPECTED MOVER, INVESTIGATED BEFORE REGENERATING: MELI ONLY, 8 leaves - 12m_targets bear/base/bull 1241.83 / 1763.50 / 2273.31 -> 1554.60 / 3141.26 / 3334.71 (+25.19% / +78.13% / +46.69%); 12m_pt_method "EV/EBITDA or EV/Revenue forward multiple" -> "validation fallback: base IV / (1 + CoE 11.44%) x 0.75/1.00/1.25, bounded to [0.33x, 2.50x] of each scenario IV"; gate_metrics gains pt_over_scenario_iv; and all three scenarios.<s>.forward_flags gain one "VALIDATION ERROR: 12m PT band violated" line. BASE IV UNCHANGED at 5578.42 and NO scenario IV, iv_multi, method_iv_table value, effective weight, wacc or growth leaf moves anywhere. Thirteen fixtures byte-identical (02888_HK, 09988_HK, AAPL, BABA, BN4_SI, C38U_SI, COST, D05_SI, FCX, MU, SCHW, U96_SI, V) - V measures 0.886x / 0.920x / 0.802x of its own scenario IVs post-2a and does not fire, which is why 2c is a backstop for Visa rather than the fix.


## 2026-09-17T08:54:12+00:00

- regenerated at HEAD: NOT REGENERATED — the diff is empty, measured (17 passed in 42.58s) and explained below
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Reject non-positive FCF yields; drop the leg when the target yield is invalid — owner decision 5, 2026-09-17. ZERO EXPECTED MOVERS, and the reason is structural rather than lucky. A LATENT FUTURE MOVE IS RECORDED HERE BECAUSE THIS ENTRY IS THE ONLY PLACE IT WILL BE VISIBLE: `_clean` has exactly one call site (`compute_medians`, the weekly WRITE path) and `load_comps` returns stored rows without re-filtering them, so a replay reads medians computed under whichever band was live when that fixture's comps were last refreshed. After the next refresh the stored medians change, and a future re-record will therefore differ from today's for a reason that appears nowhere in that future diff.

THE DEFECT. `dcf_agent._compute_method_value`'s FCF-Yield leg read `target_yield = max(target_yield, 0.01)`. A non-positive peer median is not a cheap stock, it is the absence of a benchmark, and flooring it manufactured one: the leg then publishes `fcf_per_share / 0.01` = 100x free cash flow per share. SCHW's industry cohort `Financial - Capital Markets` measured -0.003152 on production in BOTH the `all` (18 peers) and `large` (10 peers) cohorts, so a $10.00 FCF/share name would have published $1,000.00 — a 100x capitalisation, inside a silent clamp, on the blend's own terms. Replaced with `if target_yield <= MIN_VALID_FCF_YIELD: return None`, which drops the leg and lets the blend renormalise over the survivors: the same answer decision 2b gives a non-positive tangible book, because unavailable is not invented.

WHICH HALF ACTUALLY DOES THE WORK, measured rather than assumed, because the two halves of this decision are not equally load-bearing and describing them as one mechanism would be wrong. IT IS THE BAND, NOT THE DROP. When a cohort's median becomes unstorable the leg does not necessarily disappear: `get_sector_peer_multiples` layers the static table UNDER the cohort per field (`merged = {**static}`, then `for field, row in regional.items(): merged[field] = row["value"]`), so a vanished cohort row reverts to the static value — `table.get(profile_name) or table.get(sector) or {}`. All 39 entries of the static table carry an `fcf_yield`, and every one is already inside the new band (range 0.02 to 0.075), so the leg survives on a static-sourced figure stamped `basis: "static"` in `_comp_basis`, which is the provenance mechanism that exists precisely so a fallback is never silent. For SCHW specifically that means its corrupt cohort reverts to the static Brokerage 0.055 rather than dropping — moot in practice, since 1.2A strips FCF Yield from Brokerage entirely and SCHW dispatches no FCF leg at all.

The leg drops only when the DIVIDED target yield is <= 0.005. The divisor `sm * growth_premium` reaches 1.25 x 1.80 = 2.25, so a stored cohort median can only drop if it is <= 0.005 x 2.25 = 0.01125, and then only in a high-divisor scenario. Full census of the 1040 live `fcf_yield` rows (read-only, newest computed_at 2026-09-13): 297 (28.6%) are <= 0, 50 (4.8%) sit in (0, 0.005], 4 (0.4%) exceed 0.25 — together 351 rows (33.8%) that the band makes unstorable at the next refresh; 59 (5.7%) sit in (0.005, 0.01125] and are the ONLY rows whose leg can ever drop; 630 (60.6%) sit above 0.01125 and always survive every scenario. Smallest positive value on production: 0.000116, which under the old floor became 0.01 — a 96x error. So the drop is a narrow, scenario-dependent backstop and the band is the fix; the 100x risk is eliminated because the corrupt median can no longer be stored, not because the leg refuses it.

The check is on the DIVIDED target yield, after `/(sm * growth_premium)`, which is where the deleted `max()` sat and is not the same test as checking the raw median. That divisor reaches 1.25 x 1.80 = 2.25, so a median that is valid as a reading can still produce an absurd required yield: 0.006 survives at sm=1.0/gp=1.0 and drops at 0.006/2.25 = 0.002667 in a bull scenario. A consequence worth stating plainly because it is not a bug: at the band's lower edge the three scenarios can carry different `methods_used` lists for a reason that has nothing to do with the company. `peer.get("fcf_yield", 0.05)` deliberately survives the check — a missing key is data absence, not an invalid reading, and 0.05 clears the floor.

WHAT THE BASELINE DOES NOT EXERCISE. Measured across all 12 FCF-leg calls the 14 fixtures make — AAPL peer +0.035 giving target yields 0.025437–0.046667, COST peer +0.020 giving 0.014710–0.026667, V peer +0.030 giving 0.020973–0.040000 — the old `max(target_yield, 0.01)` NEVER BOUND ONCE. SCHW makes no FCF-leg call at all (1.2A strips FCF Yield from Brokerage, so its methods are exactly `["P/BV", "P/E (norm)"]` in all three scenarios). The defect was production-only, so the golden baseline cannot see this fix; that is asserted rather than noted, by four pins in `tests/test_valuation_fixes_0917d.py` covering the call count, the yield ranges, a grid over the seven measured `growth_premium` values, and the unchanged published FCF-Yield values (AAPL 134.25466 / 191.00852 / 246.29898, COST 633.88736 / 903.05734 / 1149.11953, V 270.15654 / 410.29821 / 515.23788, to 5e-3). Verification is instead the 37 unit tests there plus a direct read of production Postgres: 1040 `fcf_yield` rows across seven exchanges, of which 297 (28.6%) are <= 0, 50 (4.8%) sit in (0, 0.005], and 4 (0.4%) exceed 0.25.

THE HIGH SIDE IS A SECOND EFFECT AND IS NAMED AS SUCH. Tightening to `(0.005, 0.25)` also drops four rows above 0.25 (SHH +0.345632 on 11 peers, SHH +0.338160 on 9, HKSE +0.338160 on 9, US +0.250729 on 6). Those are distress or a one-off cash flow, not a benchmark, so the drop is right — but it is 4 of 1040, and it is a consequence of the same decision rather than the decision itself.

AN EXISTING TEST ENDORSED THE DEFECT. `tests/test_regional_comps.py::TestClean::test_negative_fcf_yield_is_kept` asserted `rc._clean("fcf_yield", [-0.03, 0.05]) == [-0.03, 0.05]` under the docstring "Unlike P/E, a negative FCF yield is meaningful and in-band." This was not a coverage gap — it was coverage that argued for the bug, and the argument is not silly, so the inversion is recorded rather than quietly rewritten. The distinction it draws is the wrong one: a P/E is a MULTIPLE, where signedness is a data-quality judgement about what a loss-maker means; an FCF yield is a DENOMINATOR, where a divisor <= 0 means the arithmetic has no answer at all.

A HARNESS TRAP FOUND WHILE TESTING THIS, recorded because its failure message misdiagnoses the cause. Hoisting `from src.data.regional_comps import MIN_VALID_FCF_YIELD` to `dcf_agent`'s module scope failed 14 of 17 golden tests with `AssertionError: AAPL: 1 recorded call(s) never used — the fixture is stale.` Following that message would have regenerated 14 fixtures and baked in a replay that reaches for the network with a dummy API key. The real mechanism: `regional_comps` binds `_fmp_get` BY VALUE (`from src.tools.api import _fmp_get`), which an attribute patch on `src.tools.api` cannot retroactively fix, and `golden_replay.replay_fixture` imports `dcf_agent` at line 400 — outside the `with gc.pinned_env(), gc.Replayer(calls) as rp:` block that opens at line 409. Whether a module holds the recorder or the real function therefore depends on when it is first imported. The import is lazy inside the leg, following `sector_profiles`, which has zero module-level first-party imports and imports `regional_comps` lazily at L3203/L3206/L3257. Three tests now pin the constraint by name, including one that enumerates every first-party module binding `_fmp_get` by value and asserts none is reachable from `dcf_agent`'s module scope, so the next hoist fails with an explanation instead of a misdiagnosis.

## 2026-09-17T10:08:45+00:00

- regenerated at HEAD: `a4bce28`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Gate B's Y10 margin multiplied a one-shot absolute delta by 10; drop the surviving multiplier and publish the value under its real name (margin_delta_absolute)

THE DEFECT. Gate B read its Year-10 FCF margin as `_y10_fcf_margin = fcf_margin_base + md_abs * 10`. But `md_abs` is a ONE-SHOT absolute delta applied to EVERY year: a few lines later the same block hands it to `_project_dcf` as `margin_delta_absolute=md_abs` alongside `margin_delta_per_year=0.0`, with the inline comment "superseded by md_abs". `_project_dcf` branches on exactly that (`if margin_delta_absolute is not None: margin_t = max(fcf_margin_base + margin_delta_absolute, fcf_floor)`), so year 10 carries the delta once, not ten times. The `* 10` was left behind when an annual drift became a one-shot step — the multiplier survived the rename of the thing it multiplied, and the Tier 2a comment directly above it still described the old `fcf_margin_base x (1 + margin_delta_per_year x 10)` form, so the code read as consistent with its own documentation.

THE EXACT ERROR FACTOR, derived rather than observed. Since `md_abs = fcf_margin_base * (m - 1)` where `m = _MARGIN_DELTA_MULT[scenario]` (or the high-SBC variant), the published Y10 margin was `fmb * (10m - 9)` against a correct `fmb * m`. The projected ROIC is LINEAR in that margin — `_y10_ic = ic_val * _y10_rev_mult` and `_y10_rev = rev_base * _y10_rev_mult` carry the same multiplier, so it cancels — which makes the ROIC error exactly `(10m - 9)/m`:

    bear, m = 0.80 (standard):  -1.25x  ->  margin -fmb,      ROIC negative
    bear, m = 0.65 (high SBC):  -3.85x  ->  margin -2.5*fmb,  ROIC negative
    bull, m = 1.20 (standard):  +2.50x  ->  margin  3*fmb,    ROIC inflated
    bull, m = 1.15 (high SBC):  +2.17x  ->  margin  2.5*fmb,  ROIC inflated
    base, m = 1.00 (either):     1.00x  ->  unchanged

WHY NOTHING CAUGHT IT: the last row. In base `md_abs` is 0 — and additionally `guidance_margin_adj` is 0 for all 14 fixtures, measured — so `10 x 0 = 0` and base was arithmetically immune. ALL 14 `base_iv` VALUES ARE BIT-IDENTICAL BEFORE AND AFTER THIS FIX, and so are all 14 base `growth_premium` values (02888_HK 0.891, AAPL 1.067, COST 1.068, D05_SI 0.701, MELI 1.075, SCHW 1.104, V 1.139, the remaining seven 1.0). The defect hid behind an unmoved headline number for as long as it did because the headline number is computed in the one scenario the multiplier cannot reach. The only base leaves that moved at all moved from the new alias key plus FCX/MELI's 12m band flags.

TWO DOWNSTREAM READERS, NOT ONE, which is what makes the blast radius wider than Gate B. (a) Gate B's own threshold, `_gate_b_threshold = {"bear": wacc, "base": wacc*0.5, "bull": -inf}[scenario]`: a negative projected ROIC is below any positive WACC, so the gate fired and zeroed terminal growth. (b) The growth-premium quality gate, which reads the SAME `forward_roic` variable that Gate B's block overwrites (`forward_roic = _forward_roic_proj; roic_source = "Y10 projected"`), and computes `_quality = min(1.0, (forward_roic - wacc) / wacc)`. `_quality` SATURATES AT 1.0 for any ROIC >= 2x WACC, so a 2.5x inflation erases the distinction between a company earning twice its cost of capital and one earning ten times it — every true ROIC above 0.8x wacc was already being scored perfect. Symmetrically, in bear the forced-negative ROIC drove `_quality` to 0 and `_gp_raw` to exactly 1.0, shutting the premium off for names that had earned it. That saturation is how FCX's bull premium came to sit pinned on its 1.80 clamp ceiling.

NAMED MOVES — BEAR. Gate B DEACTIVATES on 5 fixtures, each gaining a terminal value, a real growth premium and a higher bear IV:

    02888_HK  tgr 0.0 -> 0.01   gp 1.0 -> 0.969   IV 236.57 -> 236.10   (-0.2%)
    AAPL      tgr 0.0 -> 0.02   gp 1.0 -> 1.038   IV 146.37 -> 156.17   (+6.7%)   iv_dcf 146.32 -> 168.96, tv_pct 0.5422 -> 0.6030
    COST      tgr 0.0 -> 0.01   gp 1.0 -> 1.028   IV 923.28 -> 956.33   (+3.6%)   iv_dcf 356.37 -> 390.04, tv_pct 0.5947 -> 0.6322
    MELI      tgr 0.0 -> 0.02   gp 1.0 -> 1.051   IV 4588.16 -> 4940.12 (+7.7%)   iv_dcf 3714.80 -> 4163.12, tv_pct 0.4004 -> 0.4522
    V         tgr 0.0 -> 0.01   gp 1.0 -> 1.129   IV 276.28 -> 310.93   (+12.5%)  iv_dcf 368.06 -> 409.36, tv_pct 0.6438 -> 0.6792

02888_HK IS THE ONE BEAR IV THAT FELL, and the fall is correct rather than anomalous: it is the only one of the five with no `iv_dcf` leaf in the bear column at all, i.e. its bear IV carries no DCF weight — `weight_dcf = 0.0` in all three scenarios and `methods_used = ["Excess Capital", "GGM (P/B)", "P/E (norm)", "P/TBV", "Residual Income"]`, the bank path, in which a DCF is not one of the legs. So the terminal value it gains adds nothing to the published number, while its premium moving off the forced 1.0 down to 0.969 shaves the two P/E legs that ARE in the blend (Forward P/E 142.70 -> 138.28, P/E (norm) 137.05 -> 132.80) — a net -0.2%. Naming the direction matters because "a fix that adds a terminal value must raise the IV" is the intuition a reader would otherwise apply.

BEAR SIGN FLIPS — 8 fixtures where the gate STILL FIRES, but on a positive ROIC that is genuinely below the bear threshold. Their bear IVs are BIT-IDENTICAL; the only diff in each is the flag text plus the new alias key (2 leaves apiece):

    09988_HK  -6.7% -> +5.4%  (threshold 14.4%)   IV 114.32
    BABA      -6.7% -> +5.4%  (threshold 13.1%)   IV 142.27
    BN4_SI    -2.3% -> +1.8%  (threshold 10.2%)   IV 7.37
    C38U_SI   -2.8% -> +2.2%  (threshold  5.7%)   IV 1.41
    FCX       -4.1% -> +3.2%  (threshold  7.3%)   IV 16.06
    MU        -2.0% -> +1.6%  (threshold 10.7%)   IV 222.82
    SCHW      -7.3% -> +5.9%  (threshold  6.2%)   IV 51.21
    U96_SI    -2.3% -> +1.9%  (threshold 10.4%)   IV 2.33

THESE EIGHT ARE A PROOF, NOT JUST A MEASUREMENT. Each post-fix ROIC equals -0.80x its pre-fix value to display precision, and -0.80 is exactly the correction factor `m/(10m - 9)` at `m = 0.80`. A second, unrelated defect in the same path would not leave the ratio pinned to the profile multiplier. MELI, the only high-SBC fixture in the set, obeys the OTHER factor instead — `0.65/(6.5 - 9) = -0.26` — taking -119.4% to +31.04%, which clears its 11.4% WACC and is why the largest printed error in the whole baseline is the one that DEACTIVATES the gate rather than re-signing it.

D05_SI IS THE ONE FIXTURE THE x10 NEVER REACHED. Bear IV 39.21, tgr 0.01, gp 0.65 — all three identical before and after. Its bear ROIC never tripped the gate in the first place, so its single differing leaf is the new alias key. Worth recording because it is the control: a fixture in the same baseline that the defect could have hit and did not.

THE WHOLE GOLDEN BEAR COLUMN HAD NO TERMINAL VALUE. 13 of 14 fixtures carried `tgr = 0.0` in bear before this fix; post-fix exactly the 8 legitimate failures remain at 0.0 and 6 carry a real terminal growth rate. A baseline in which a scenario-wide valuation component was uniformly absent is a baseline that could not have detected this class of error, and that is the finding to carry forward, not just the corrected numbers.

NAMED MOVES — BULL. The quality gate unbinds on SIX fixtures. **THIS CORRECTS THE FIGURE IN THE APPROVAL THAT AUTHORISED THIS WORK, WHICH SAID NINE.** The nine came from an earlier report of mine that string-matched `bull:` across the snapshot diff and counted hits inside multi-line `forward_flags` prose — flag text mentioning the bull scenario, not bull leaves. Measured from the snapshot pair, the true set is six, and `tests/test_valuation_fixes_0917e.py::test_bull_quality_gate_unbinds_on_exactly_six_not_nine` now asserts `len(_BULL_MOVED) == 6` against literal pre-fix values so the count cannot silently drift back:

    FCX       gp 1.800 -> 1.000   IV 72.62 -> 45.52    (-37.3%, the largest move in the baseline)
    SCHW      gp 1.654 -> 1.267   IV 141.18 -> 108.18  (-23.4%)
    09988_HK  gp 1.167 -> 1.000   IV 241.34 -> 213.42  (-11.6%)
    C38U_SI   gp 1.200 -> 1.000   IV 2.34 -> 2.27      (-3.0%)
    BABA      gp 1.019 -> 1.000   IV 251.56 -> 247.76  (-1.5%)
    02888_HK  gp 0.719 -> 0.815   IV 329.53 -> 331.93  (+0.7%)

Every one of those is a premium coming DOWN toward neutral, except 02888_HK, whose bull premium was a DISCOUNT (0.719) and so shrinks toward 1.0 from below — the only bull IV that rose. The other eight fixtures (AAPL 1.101, BN4_SI 1.0, COST 1.088, D05_SI 0.731, MELI 1.086, MU 1.0, U96_SI 1.0, V 1.144) are unmoved in bull and stay at their pre-fix values; their premiums were never on a clamp and their ROICs were already reading correctly or already saturating identically.

EVERY PREMIUM-SCALED LEG IN A MOVED SCENARIO MOVED WITH IT — 79 leg and blend leaves in total, and the size of that set is the finding, not a detail. `_compute_method_value` builds its multiple as `mult = <peer stat> * sm * growth_premium` in 14 of its 16 `mult` assignments, so for those legs a published value is LINEAR IN `growth_premium`; the FCF-Yield leg reaches the same place from the other side, putting the premium in the denominator of a denominator (`target_yield = peer_fcf_yield / (sm * growth_premium)`, value = `(fcf/shares) / target_yield`). THE TWO THAT OMIT IT ARE DELIBERATE AND DOCUMENTED AT THEIR OWN BRANCHES: NAV Discount (`_mnav * sm` — a market-observed mNAV already prices growth, so re-multiplying would double-count) and P/TBV (`cfg["p_tbv"] * sm` — a bank's book multiple is set by ROE vs CoE, not top-line growth, and the premium's revenue base for a bank is gross interest income). The bank legs computed outside that family (GGM P/B, Residual Income, Excess Capital) and the S-REIT DDM are premium-independent as well. A premium correction is therefore not a local edit — it re-prices every premium-scaled leg in the blend at once.

02888_HK SHOWS THE SPLIT CLEANLY, because it is the one fixture whose blend straddles both families. Its six bear legs divide exactly along the line above: Forward P/E 142.70 -> 138.28 and P/E (norm) 137.05 -> 132.80 moved, while Excess Capital 188.02, GGM (P/B) 252.98, P/TBV 170.72 and Residual Income 230.90 are BIT-IDENTICAL. The same split in bull, where the two P/E legs rise (135.22 -> 153.21, 164.23 -> 186.07) and the four bank legs again do not. Only P/E (norm) of the two is in this fixture's weighted `methods_used` — Forward P/E is recorded in the table but not blended — and nothing downstream of the blend contributed either: `iv_multi_post` is exactly 1.1 x `iv_multi` here both before and after (bear 215.0645 -> 214.6404 against 236.571 -> 236.1044, both -0.197%; bull 299.5749 -> 301.759 against 329.5323 -> 331.9349, both +0.729%), so the post-adjustment is a constant scale. That is the whole of its -0.2% bear and +0.7% bull move.

The 79 leaves are confined to EXACTLY the 11 (fixture, scenario) pairs whose premium moved: the 5 bear deactivations and the 6 bull unbindings. The 8 bear sign-flip fixtures show NO leg moves at all, their premium having stayed at the forced 1.0 — which is the independent confirmation that their bear IVs are bit-identical, arriving from a different direction than the IV comparison itself. Largest single leg moves: FCX bull `EV/EBITDA (norm)` 77.05 -> 37.22 and `SOTP (segments)` 84.54 -> 41.38, roughly halved because FCX's bull premium fell the full 1.80 -> 1.00; C38U_SI bull `Forward EV/EBITDA` 3.87 -> 3.00. On the blend side `iv_multi` and `iv_multi_post` moved on the same 11 pairs, while `iv_dcf` moved on only the FOUR bear deactivations that carry DCF weight (AAPL 146.32 -> 168.96, COST 356.37 -> 390.04, MELI 3714.80 -> 4163.12, V 368.06 -> 409.36) — 02888_HK has no `iv_dcf` leaf in its bear column at all, which is the precise mechanism behind its -0.2%.

ONE PRE-EXISTING TEST BROKE, AND IT IS THE ONLY ONE IN THE SUITE THAT DID. `tests/test_valuation_fixes_0917d.py::test_the_published_fcf_yield_values_are_unchanged` pinned nine FCF-Yield leg values in order to prove decision 5 moved none of them. Three of the nine were BEAR values on AAPL, COST and V — all three of them deactivations above — so the pin was correct when written and was broken by a later, named move rather than by a regression. It is re-struck, and re-struck as a RELATIONSHIP rather than as nine new literals: the bear value must equal its recorded pre-Gate-B figure times the premium the same fixture now publishes (`rel=1e-3`, which is the persisted premium's own 3dp rounding — the leg uses the unrounded value, so 1.03762 is stored as 1.038 and a literal-times-literal check would be loose by 4e-4), while base and bull must remain bit-identical to what decision 5 recorded. Renamed `..._match_the_current_baseline`, because "unchanged" is no longer what it asserts and a test whose name overstates its claim is how the original defect stayed hidden. The lesson generalises and is worth stating plainly: ANY pin on a premium-scaled leg value is implicitly a pin on `growth_premium`, so a premium fix will always look like a regression to it.

NAMED MOVES — 12m TARGETS. FCX's target band FIRES FOR THE FIRST TIME: its bear PT of $42.71 was 2.659x its own bear IV of $16.06, outside the `[0.33x, 2.50x]` band that decision 2c introduced. All three targets are replaced — base 38.37 -> 23.85, bear 24.09 -> 17.89, bull 70.50 -> 29.81 — `12m_pt_method` flips to "validation fallback: base IV / (1 + CoE 7.25%) x 0.75/1.00/1.25, bounded to [0.33x, 2.50x] of each scenario IV", `gate_metrics` gains `pt_over_scenario_iv` alongside `peak_trigger`, and a VALIDATION ERROR flag appears in all three scenarios. This is the band doing its job on a name whose bear IV fell by more than half: the old PT was struck against an inflated bear case and would otherwise have been published unchanged.

MELI's floor mechanics move as expected. Its bear ratio falls 0.271x -> 0.251x, so `12m_targets.bear` rises 1554.60 -> 1630.24 (base 3141.26 and bull 3334.71 unmoved), and that re-triggers the POLICY CONFLICT flag: "bear band floor 1,630.24 exceeds the high-SBC ceiling 1,554.60 — band floor kept" (the ceiling being spot $1,828.94 x `_HIGH_SBC_BEAR_CEILING_MULT` 0.85), present in all three scenarios. The floor wins because it is the owner-specified bound and the ceiling is a heuristic; the conflict is surfaced rather than resolved silently, which is the behaviour 2c was written for.

The remaining 12m moves are incidental consequences of the IV changes above and are named for completeness: 02888_HK bear 233.78 -> 233.55 and bull 280.26 -> 281.47; BABA bull 180.47 -> 178.57; C38U_SI bull 2.29 -> 2.26; COST bear 912.32 -> 928.84; V bear 340.85 -> 352.98. NO MOVE OUTSIDE THIS NAMED SET OCCURRED — the delta was computed by script from the two snapshot files (`scratchpad/golden_delta_gateB.py`, pre-fix baseline preserved at `scratchpad/snapshots_prefix.json`), not transcribed from a replay log, precisely so that claim is checkable.

THE LEDGER RENAME IS A PAYLOAD CONTRACT CHANGE, so both keys are written. `margin_delta_absolute` is authoritative; `margin_delta_per_year` remains as a permanent read-compatibility alias carrying the identical value, because archived `web_runs` rows and already-deployed frontend builds read the old name and would render a blank cell otherwise. Consumers updated: `golden_replay._SCENARIO_KEYS` now pins BOTH spellings, so a replay that ever lets them diverge fails the baseline instead of shipping the divergence; `pdf_report._margin_delta_abs` prefers the new key and falls back to the old; `DcfMethodologyPanel.tsx` reads `c.margin_delta_absolute ?? c.margin_delta_per_year` under a header now reading "Margin Δ (Y1–10)"; `reportTypes.ts` carries the new field plus a `@deprecated` JSDoc on the old one explaining it never was an annual drift. 42 new leaves enter the baseline (14 fixtures x 3 scenarios x 1 new key); alias equality violations across all 42 pairs: NONE. `web_run.json` in `tests/fixtures/golden/*/` is a replay INPUT but `build_state` does not read either key, so old fixtures are harmless and the replay recomputes `md_abs`. The 9 historical occurrences in `tests/audit/fixtures/{AAPL,DLR,NVO}__*.json` are left as-is — they are records of what was published, not inputs.

A SECOND MANIFESTATION IN `pdf_report`, WITH ITS MATERIALITY STATED NARROWER THAN FIRST REPORTED. Both sensitivity grids rebuilt the projection as `margin + delta * t`, drifting the margin over ten years when the engine steps once and holds flat. **An earlier report of mine claimed "every bear grid cell used a margin the engine never used." That was false and is corrected here: there ARE no bear grid cells.** Both grids read `dcf_ticker.get("base")`, so the delta they mis-scaled is the BASE delta — which is `guidance_margin_adj`, and is 0 for every one of the 14 fixtures and for any run where management guidance does not move the margin. `0 * t` is still 0, so for those runs the two formulas agree exactly and the misreading produced identical output. It was LATENT, NOT INERT. For a guided name with a non-zero base delta it was very live: on a synthetic base (rev 10e9, fmb 0.20, gr 0.10, wacc 0.09, tgr 0.02, floor -0.05, net_debt 1e9, shares 10e9), `md = -0.04` gave engine 4.1374 against the old grid's -0.7493 (118.1% divergence) and `md = +0.04` gave 6.2561 against 13.9285 (122.6%); at `md = 0`, 0.0%. Worse, the grid's own `_sens_warn` check would have fired blaming "revenue_base or shares_outstanding unit mismatch (check FX conversion)" — sending the reader to two fields that were perfectly fine. Separately, `_section_2f`'s traceability table had the ARITHMETIC right all along (`bear_yr1_fcf = (bear_fcf + bear_md)*100`, one step) and the LABEL wrong: `_pct_delta` printed `±X.XX%/yr` under a row headed "Margin delta / year". THAT MISLABEL WAS UNCONDITIONAL — it misdescribed every PDF ever produced. It now reads `±X.XXpp` under "Margin delta (one-shot, Y1–Y10)". All three docstrings (`_margin_delta_abs`, `_sensitivity_table` CHECK 3, and the test module) state the corrected scope, and `test_both_grids_read_the_base_scenario_so_the_delta_is_usually_zero` pins the base-only reading so a future edit that passes a bear or bull block into a grid re-checks the delta.

WHAT IS PINNED. `tests/test_valuation_fixes_0917e.py`, 63 tests, in six sections: (A) the arithmetic — the multiplier is gone from the assignment in six spacings including `md_abs * _PROJECTION_YEARS`, the delta is still handed to the projector as absolute, the buggy margin was an exact multiple of the right one across 2 profile families x 3 scenarios, the four ROIC error factors, the eight sign flips obey `-0.80x` to a tolerance of `0.80*0.05 + 0.05 = 0.09` (both sides are one-decimal printouts, so the two rounding half-widths compose; FCX's -4.1 -> +3.2 needs 0.08), MELI obeys the other factor, and `_project_dcf` holds a one-shot delta flat for ten years while still drifting on the legacy per-year branch; (B) the coupling — source order, the threshold block, a ROIC at or below WACC forcing the premium to exactly 1.0, saturation at 2x WACC, and the forced-shut premiums at their baseline values; (C) the ledger — both keys written, both pinned, alias equality across 14x3, base delta 0.0 x14, and `md_abs == round(fmb*(m-1), 4)` recomputed from each fixture's OWN profile with its sign checked; (D) the PDF — helper precedence and never-raises over 5 payloads, neither grid scaling by year (4 forbidden forms, the step hoisted above the `for t` loop and appearing exactly once), the `_section_2f` label, the base-only reading, the grid centre reproducing the engine IV to 0.005 with no divergence warning, the warning firing when the stored IV really is wrong, and the verbatim pre-fix closure transcribed as a control at the two measured divergences; (E) the named moves — every literal in this entry, including the six-not-nine bull count; (F) the leg-wide scaling — the 14-of-16 `mult` census with the two documented exceptions named by their exact source lines, the FCF-Yield leg's denominator form, 02888_HK's six legs and its constant 1.1 post-scale, and the absence of a DCF leg there (`weight_dcf = 0.0` and `iv_dcf` present-but-None in all three scenarios, a distinction an earlier draft of that test got wrong by using `.get()`).

AN OBSERVATION FOUND WHILE VERIFYING (F), recorded because it is a real inconsistency and this entry is the only place it will surface. `method_iv_table` and `methods_used` are NOT the same set. The table has at least one leg the weighted list lacks in ALL 42 (fixture, scenario) pairs — AAPL's table carries four such legs — and the weighted list names a leg with no table entry in exactly six pairs (BN4_SI bear `EV/EBITDA` and base `DCF`, MELI `Power Law Score` in all three, U96_SI base `DCF`). The natural reading is that the table records every leg COMPUTED while `methods_used` records the subset that carries weight, which would make the forward multiples and the SOTP legs informational; but that is inference, not something this fix establishes, and the six reverse cases do not fit it cleanly. `test_the_leg_table_is_a_superset_of_the_weighted_set` pins both directions as exact literals so the gap cannot widen silently, and settles nothing about whether it should be there.

CORRECTIONS TO EARLIER REPORTS, listed together because five separate claims of mine were wrong and only measurement caught any of them: (i) bull affected SIX fixtures, not nine — the nine came from matching `bull:` inside multi-line flag prose rather than reading bull leaves; (ii) the standard bull margin multiplier is 1.20, not 1.15 — 1.15 is `_MARGIN_DELTA_MULT_HIGH_SBC`, and the factor table above is now read from `_scenario_mults_for_profile` rather than hardcoded; (iii) bear `growth_premium` moves off the forced 1.0 for FIVE fixtures (exactly the five deactivations), not two; (iv) the `pdf_report` blast radius, corrected above — "every bear grid cell used a margin the engine never used" was false, because there are no bear grid cells; (v) a first draft of this very entry claimed every multiples leg is linear in the premium, which the source contradicts — 14 of 16, with NAV Discount and P/TBV deliberately exempt, and 02888_HK is the fixture that proves the exemption is real. Items (iii), (iv) and (v) were all caught by writing the number down and then going to look for it.

VERIFICATION. Regenerated at HEAD `a4bce28`, `_meta.generated_at` 2026-09-17T10:08:45+00:00, fixtures recorded at `30b26702d3c786e1835dd8e5cc629191e3d75c95`, 17 golden tests passed in 45.67s. Full suite after the fix, the re-baseline and the re-struck decision-5 pin: **4784 passed, 1 deselected, 0 failed in 251.15s** (the deselect being the pre-existing `tests/test_intl_provider.py::TestApiRouting::test_branches_are_guarded`). The secret gate was run over all 45 committed and fixture paths with 8 of 9 `SECRET_ENV_VARS` armed — `leaked: []`. It reports clean with only 3 armed if `.env` is loaded instead of `.env.local`, and FMP_API_KEY is among the 6 it then misses, so the armed count was checked and not assumed; that under-arming is filed separately. Frontend: `tsc --noEmit` and `eslint --max-warnings 0` both clean on the two changed files. The TSX change is NOT browser-verified — `app/frontend` has no test runner, and exercising the panel needs an archived run carrying `dcfRange` scenario data; the type-level fallback is what the two static checks cover.

## 2026-09-17T12:40:34+00:00

- regenerated at HEAD: `18688c6`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Item 3b: persist the audit fields that drove two gates (forward_roic, roic_source, sector_g_avg and its cohort, composite_bridge including bank_clamp, normalized_net_income). Verified ADDITIVE before regenerating: 14/14 fixtures replayed with removed={} changed={} and base_iv identical; 45 new leaves per fixture, 46 on the two banks that carry bank_clamp, 39 on U96_SI whose sector_g_avg_basis is None.

NO VALUATION MOVED. This entry is additive by construction and was proven additive before the baseline was regenerated, not after. All 14 fixtures were replayed against the previous snapshot and classified leaf by leaf (`scratchpad/drive_delta_additive.py`, one subprocess per fixture — replaying several in one interpreter contaminates module-level caches and produces a base_iv the harness never would): **0 removed leaves, 0 changed leaves, and all 14 `base_iv` values bit-identical**. Re-checked against the regenerated file: same result. 671 new leaves across the 14 fixtures, and nothing else. If a number below looks like a move, it is a number that was always there and could not previously be read.

WHAT WAS ADDED, and the cost that justified it. The baseline could see `growth_premium` and `tgr` — the OUTPUTS — but not `forward_roic`, `roic_source` or `_sector_g_avg`, the INPUTS that produce them; nor the composite's decomposition behind `composite_applied`; nor `normalized_net_income`, which several legs divide by and none recorded. The price was paid in full during the Gate B audit immediately above: to establish which fixtures had terminal growth zeroed and why, the ROIC had to be regex-ed back out of its own flag prose, `"Gate B (bear): Forward ROIC (-7.3% [Y10 projected]) < threshold (5.9%)"`, first across 49 archived production rows and then again across four live ones. That is offline blind-fitting, and blind-fitting is what let the `× 10` survive as long as it did — with the ROIC in the payload, `tgr == 0` sitting beside `forward_roic > wacc` is a contradiction a diff can see. Four fields are now persisted: `forward_roic` and `roic_source` per scenario, `sector_g_avg` and `sector_g_avg_basis` per scenario, and `composite_bridge` and `normalized_net_income` at top level (the bridge is computed once before the scenario loop, so triplicating it would have made a per-scenario divergence representable — and silently possible).

LEAF CENSUS, because the counts differ and the differences are findings. 45 new leaves on twelve fixtures; **46 on 02888_HK and D05_SI**, the extra one being `composite_bridge.bank_clamp`, which exists only where the clamp fires; **39 on U96_SI**, six fewer because `sector_g_avg_basis` is `None` there rather than a three-field dict, in all three scenarios.

THE NEW INVARIANT, which is the one that actually closes the loop. The Y10 ROIC is linear in the Y10 FCF margin — `_y10_ic` and `_y10_fcf` carry the same revenue multiplier, so it cancels — and that margin is `fcf_margin_base + margin_delta_absolute`. All three terms are now in the same document, so

    roic[s] / roic[base]  ==  (fmb + md[s]) / (fmb + md[base])

must hold, and since `md = fmb * (m - 1)` the `fmb` cancels too, reducing the right side to `_MARGIN_DELTA_MULT[s]`: **bear/base is 0.80 and bull/base is 1.20 on all thirteen fixtures that compute a ROIC, and 0.65 / 1.15 on MELI, the only high-SBC profile in the set.** Under the defect above, bear's margin was `fmb * (10m - 9)` instead of `fmb * m`, which puts the left side at −1.00 where the right side says 0.80. The Gate B `× 10` is now detectable from the payload alone, with no prose and no regex. Both tests carry a quantisation-derived tolerance rather than a flat one, because every input is published at four decimals and for a fixture like COST (`fmb` 0.0232, `md` −0.0046, itself −0.00464 rounded) a single rounding moves the expected ratio by 1.8e-3 — the whole of the observed gap. Tolerance lands under 1% against a 225% error, so the headroom is three orders of magnitude.

VERIFIED BY MUTATION, not by passing. `scratchpad/mutation_check_0917f.py` applies twenty mutations to an in-memory copy of the regenerated snapshot — each one a defect these fields exist to catch — and then runs **every test in the module** against it, not just the ones the table predicts. Three things are scored: a CONTROL pass requiring all 46 test functions to pass against the unmutated snapshot first, and refusing to score anything if one does not (without it, a test failing for an unrelated reason "catches" every mutation aimed at it and the count still reads 20/20); at least one test tripping per mutation; and every predicted catcher actually tripping, a prediction that does not come true being scored as a failure because it means the table asserts coverage the suite does not have. **Result: 20 of 20 caught, 0 survived, 0 unresolvable names, 0 wrong predictions.**

Three of the twenty are separate reconstructions of the `× 10`. SCHW's bear ROIC sign-flipped to −5.87% is caught by five tests: the two ratio tests, the survivors-are-positive census, the field-vs-flag-prose equality, and the test pinning that SCHW fires by six percent of WACC. V's bear ROIC set to `fmb*(10m-9)` — the defect's actual arithmetic, which re-signs it to −41.72% — is caught by six: the two ratio tests, the five-deactivations census, the quality-gate saturation set, and both tests that read the bear `tgr` column against the ROIC. AAPL's inflated tenfold with the sign kept is caught by three: the two ratio tests and monotonicity.

Monotonicity catches the third and NOT the second, and the difference is worth recording because it is the kind of thing a narrower sweep hides: `−0.4172 < 0.4172 < 0.5007` is still in ascending order, so a sign flip that preserves magnitude is invisible to a test that only compares the three scenarios against each other, while `4.423 > 0.5529` is not. Only the arithmetic relationship to `margin_delta_absolute` catches both. That relationship is what closes the real coverage gap — the five deactivated fixtures have no Gate B prose left to compare a mutated field against, so nothing else in the payload can see their ROIC move.

The other seventeen: the margin delta reverting to a per-year drift; the persisted ROIC disagreeing with the flag prose that used to be its only record; `roic_source` drifting from the bracket the flag prints; monotonicity broken in bear; D05_SI growing a ROIC it never had; the bank clamp ceasing to be applied; Decision 1 regressing so SCHW is clamped again; `was_capped` disappearing; a cohort flipping to `large` (which is item 3a landing, and the reason the basis leaf exists); a live cohort falling back to `static`; U96_SI gaining a measured average; `normalized_net_income` mis-scaled across the two Alibaba lines; the Normalized-NI prose diverging from the field; a sub-score note going silent; the weights ceasing to sum to one; a fixture silently starting to extract KPIs; and the z-score path switching on.

FINDINGS THE NEW LEAVES PRODUCED ON FIRST READING. These are the return on the change and none of them required a new run.

*D05_SI has no ROIC at all* — `forward_roic` is `None` with `roic_source` "n/a" in all three scenarios, the exhaustive chain's else branch, meaning neither the Y10 projection nor the trailing fallback produced a value. That is why Gate B never reached it, and it settles a question the previous entry could only answer by inference: pre-3b, "the gate did not fire" and "the gate had nothing to judge" were the same absence of a flag.

*The cohort census, which is item 3a measured from the baseline rather than re-derived.* All eight US fixtures resolve `growth_avg` as `{basis: static, cohort: US, peer_count: None}`, so `_peer_for_gp` omitting `market_cap` cannot change a US name's cohort — there is no live cohort to change. All five HK/SG fixtures that resolve at all resolve a LIVE cohort, and **every one of them is the whole-grouping `all` cohort, never the size-matched `large` one**: 02888_HK `industry/all` n=7, 09988_HK `industry/all` n=18, BN4_SI `sector/all` n=22, C38U_SI `industry/all` n=5, D05_SI `sector/all` n=9. The three legs inside `_compute_method_value` pass `(_market_cap or revenue_base * 10)` and get `large`. So the divergence is confined to exactly the HK/SG set, as predicted, and the baseline now says so without an audit script.

*02888_HK carries a sector growth average of +45.92%* from seven peers — the single largest exposure in item 3a. `_gp_raw_growth = 1 + 0.30*(g - avg)/avg` is INVERSELY proportional to that average, so a bank growing at a few percent against a 45.9% benchmark has its raw growth term pushed well below 1.0, and the quality gate then lifts it only part way back to the 0.891 its base premium shows. A production census of `regional_comps` found 436 groupings carrying both cohorts and **401 of the 436 disagreeing**; for 02888_HK's own grouping the whole-industry average is +17.11% against +4.88% for large-caps, a −12.24pp spread that moves the growth premium from 0.788 to 1.007 — roughly +28% — on a bank growing at 5%, and the premium scales 14 of the 16 leg multiples.

*U96_SI's sector growth average is fabricated.* No `_comp_basis` at all, so `_sector_g_avg` is the hardcoded 0.08 — with no provenance attached, which is precisely what `sector_g_avg_basis` was added to fix. The same-profile A/B proves 0.08 is a default and not a property of the sector: **BN4_SI has the identical profile, `Conglomerate / Industrial (SG)`, and measures 0.0643 from 22 peers.** A 28% difference in the denominator of the growth premium for two companies the taxonomy treats as the same kind of company. U96_SI escapes the consequence only by luck — its bear ROIC of 1.9% is below WACC either way, so the quality gate forces `_gp_raw` to exactly 1.0 and the fabricated average never reaches the published premium.

*C38U_SI sits exactly on `MIN_INDUSTRY_PEERS`* — five peers, and the constant is five. One fewer constituent and it drops silently to the static table: the same silent-fallback shape that let the 2026-09-13 comps outage run seventeen days undetected. The margin is now visible, so a drop becomes a named golden move instead of a quiet one.

*MELI is the only capped composite in the set*, and it is capped hard: `raw_composite` 2.174 against `cap_high` 1.85, `composite_score` 100, `was_capped` true. The decomposition behind it is two "elite" quality KPIs (take-rate expansion 150bp, Rule of 40 at 83.4) at a 0.70 quality weight, a `commodity_weight` of 0.0, and a risk sub-score of 0.92 (soft contribution margin) that cannot reach them. That is the machinery behind MELI's base IV of 5578.42 — the known live overstatement — and until now the baseline published only the resulting 1.85 with nothing to read it against.

*`final_multiplier` is the PRE-clamp value.* For the two money-center banks the bridge publishes 1.278 and 1.453 as `raw_composite` and again as `final_multiplier`, with `bank_clamp` recording the move as a string (`"1.278x → 1.100x (bank quality already priced in ROE)"`), while `composite_applied` carries the clamped 1.100 in all three scenarios and `iv_multi_post / iv_multi` equals it exactly on all 42 pairs. This is what makes Decision 1 auditable at last: the clamp's input, its output and the string that describes it are all checkable, and so is its negative case — **SCHW, profile `Brokerage`, has no `bank_clamp` leaf at all** and an applied multiplier of its own raw 1.0. Before this entry the baseline published `composite_applied` alone, where a clamp to 1.100 was indistinguishable from a profile that simply scored 1.1.

*Five fixtures run the composite on zero extracted KPIs* — AAPL, C38U_SI, FCX, SCHW and V, all with `quality_extracted == 0` and `risk_extracted == 0`. Each still emits a confident answer: `composite_score` 50, `final_multiplier` exactly 1.0, `tier_label` "in-band". Nothing in that output says "measured nothing". **Three of the five are names from the undervaluation investigation**, so their composite contributes precisely nothing to the verdict — not because they are average but because no KPI reached it. The notes name what was missing (`capex_intensity_pct not extracted`, `equity_to_assets_pct not extracted`, `rebates_and_incentives_pct_rev not extracted`, `leverage_ratio not extracted`, `net_debt_to_ebitda not extracted`).

*FCX gives 80% of its composite weight to a band it could not score.* `commodity_weight` is 0.8, the highest in the baseline, on a Mining (Major) in `_CYCLICAL_PROFILES`; the commodity sub-score is 1.0 with a note naming three absent price KPIs; `mandatory_missing` is empty; the tier still reads "in-band"; and `cap_high` is 1.7 rather than 1.85, so the cyclical ceiling is present even where the cyclical evidence is not. This is the general defect — a missing band scoring as in-band — at its highest weight.

*The z-score path fires on no fixture at all.* `quality_z`, `risk_z`, `quality_cohort`, `risk_cohort` and `risk_cap_gate_kpi` are `None` in all 14, so every sub-score in the baseline is a raw threshold band and none is cohort-normalised. That is the same absence Phase 2.1 looks for from the other direction (no `tanh`, no `0.175` in `zscore_engine.py`), now visible from the valuation side.

*`normalized_net_income` agrees with its own prose* on the four fixtures that carry the "Normalized NI: TTM … → 5y-cycle $X.XXB" flag — D05_SI S$12.75B, FCX $2.99B, MU $7.04B, U96_SI S$0.71B — and the other ten carry no such flag, so the field distinguishes "not normalized" from "normalized to this". U96_SI's `completeness_score` of 0.67 is now in the baseline too, which is where the stale-0.67 question can be settled rather than argued.

A SIBLING FIELD IS MISLABELLED, recorded here and deliberately NOT pinned. Persisting `normalized_net_income` immediately exposed that `revenue_base_usd` equals `revenue_base` bit-for-bit on **all 14 fixtures, including three whose `reported_currency` is not USD**: 02888_HK and 09988_HK (HKD) and BABA (CNY). For 09988_HK that publishes 1.195e12 as a USD figure. The two Alibaba lines show what `revenue_base` is actually in: their revenue and their net income differ by the same factor, exactly 7.8180×, and their net margins are identical to four decimals at 0.0947 — the same company at two scales, not two different measurements. 7.8180 is within 0.34% of the 7.84469 HKD/USD rate 02888_HK carries, which is the agreement to expect from two fixtures captured on different dates. So 09988_HK's `revenue_base` is HKD and BABA's is USD, and `revenue_base_usd` is an unconverted copy that happens to be right for one and 7.8× wrong for the other. The payload does not let a reader convert it either: 09988_HK's own `fx_rate` is 1.1677, which is neither HKD/USD (≈7.8) nor CNY/HKD (≈1.09). `normalized_net_income` inherits the same currency-relativity, which is why its test asserts the margin — a ratio of two same-currency figures, so currency-free — and never the level across fixtures. Not pinned, because a passing test would freeze the mislabel as intended behaviour; filed instead.

DELIBERATELY NOT DONE: item 3a. `_peer_for_gp` still passes no `market_cap`, and L10001 still resolves it as `(_market_cap or 0.0)`. Both are documented at the call site with the measured size of the divergence, and `sector_g_avg_basis.cohort` now makes the resulting cohort readable from the baseline. Aligning them is a valuation change that will re-price essentially every HK/SG fixture through `growth_premium` and all fourteen premium-scaled legs — plus, for BN4_SI, a discontinuity rather than a scaling, since `Conglomerates` sits at +2.20% on `all` against −0.56% on `large` and the guard `if _sector_g_avg > 0.005 else 1.0` flips the premium from computed to forced. Bundling that into an audit-field commit would make this entry's delta unattributable, which is the one thing the additive proof above exists to guarantee. It gets its own measured, named golden update.

VERIFICATION. **99 value tests** in `tests/test_valuation_fixes_0917f.py` (46 test functions, parametrised across the 14 fixtures) and **10 structural tests** in `tests/test_valuation_fixes_0917f_struct.py` — 109 collected in total, all passing; 17 golden tests passed in 42.44s during the regeneration. Snapshot 196,570 → 227,403 bytes. Regenerated at HEAD `18688c6`, `_meta.generated_at` 2026-09-17T12:40:34+00:00, fixtures recorded at `30b26702d3c786e1835dd8e5cc629191e3d75c95` — unchanged, since no fixture was re-captured and no recorded call was touched.


## 2026-09-17T13:42:40+00:00

- regenerated at HEAD: `9654f82`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Item 3a: align the market_cap resolution at _peer_for_gp and the 12m-target peer call with the three _compute_method_value legs, so the growth-premium benchmark comes from the same size-matched cohort as the multiples it scales. Measured across all 14 fixtures BEFORE regenerating: exactly 18 leaves move, on 2 fixtures only - 09988_HK sector_g_avg 0.0625 -> 0.1359 (industry/all n=18 -> industry/large n=9) and BN4_SI 0.0643 -> 0.0793 (sector/all n=22 -> sector/large n=11), each x3 scenarios, plus their basis cohort and peer_count. 0 added, 0 removed, base_iv identical on all 14, and not one growth_premium, leg multiple or 12m target moved: both names have forward_roic below WACC in every scenario, so the quality gate forces _gp_raw to 1.0 and the average never reaches the premium. The other four HK/SG fixtures cannot move - HKSE Banks - Diversified, SES REIT/Real Estate and SES Financial Services store no large rung at all.

THE CHANGE, which is three arguments. `_peer_for_gp` — the call that resolves the benchmark every leg multiple is scaled by — passed no `market_cap` at all, so it defaulted to `0.0`, which `get_regional_multiples` reads as falsy and which is what disables the size-matched `large` rungs. The 12m-target peer call resolved it as `(_market_cap or 0.0)` where the three `_compute_method_value` legs have always resolved it as `(_market_cap or revenue_base * 10)`. Both now pass the legs' expression, so all five sites read

    market_cap=(_market_cap or revenue_base * 10)

The fallback is copied rather than reinvented: when a quote carries no market cap the legs still resolve a size, and a different fallback here would reintroduce the divergence the change exists to close.

WHAT MOVED: eighteen leaves, two fixtures, and nothing else. Measured before the baseline was regenerated, across all fourteen fixtures, one subprocess each — first the six HK/SG names with AAPL and SCHW as controls, then the remaining six US ones. A US name can only move if the claim that `_regional_peer_multiples` returns `{}` for it is wrong, so the controls exist to falsify that claim rather than to confirm the change:

| fixture | leaf | before | after |
|---|---|---|---|
| 09988_HK | `scenarios.{bear,base,bull}.sector_g_avg` | 0.0625 | **0.1359** |
| 09988_HK | `…sector_g_avg_basis.cohort` | `all` | **`large`** |
| 09988_HK | `…sector_g_avg_basis.peer_count` | 18 | **9** |
| BN4_SI | `scenarios.{bear,base,bull}.sector_g_avg` | 0.0643 | **0.0793** |
| BN4_SI | `…sector_g_avg_basis.cohort` | `all` | **`large`** |
| BN4_SI | `…sector_g_avg_basis.peer_count` | 22 | **11** |

Three leaves × three scenarios × two fixtures = 18. **0 leaves added, 0 removed, and `base_iv` bit-identical on all fourteen.** The `basis` level is unchanged for both (`industry` for 09988_HK, `sector` for BN4_SI) — the alignment moves down a rung of the same ladder, not across to a different grouping.

WHY NOT ONE VALUATION MOVED, which is the finding and not a disappointment. `_gp_raw` is forced to exactly 1.0 whenever `forward_roic <= wacc`, and **both fixtures the alignment reached are below WACC in all three scenarios** — 09988_HK at 5.4 / 6.7 / 8.1% against a 14.4% WACC, BN4_SI at 1.8 / 2.3 / 2.8% against 10.2%. Their `sector_g_avg` is therefore an input to a term that is never used, and their `growth_premium` is 1.0 on both sides of the change. No `growth_premium`, no leg multiple, no scenario IV, no blend, no `12m_target` and no `tgr` moved anywhere in the set. The alignment is correct and, on this baseline, inert.

The corollary is why it is still worth shipping. The average DOES reach the premium for any name whose ROIC clears WACC, and **02888_HK is that name in this set** — base ROIC 10.44% against a 7.55% WACC, premium 0.891, computed rather than forced, and it scales fourteen of the sixteen leg multiples. It is also the one fixture the alignment cannot touch, for the reason below.

WHY THE OTHER FOUR HK/SG FIXTURES CANNOT MOVE. `get_regional_multiples` only accepts a `large` rung the store actually holds, with at least `MIN_INDUSTRY_PEERS` (5) or `MIN_SECTOR_PEERS` (8) constituents in it. `scratchpad/probe_3a_rungs.py` enumerated the local comps store for `field='growth_avg'` — 190 rows across 118 groupings — and read each fixture's grouping off it:

| fixture | grouping | `all` | `large` | can it size-match? |
|---|---|---|---|---|
| 02888_HK | HKSE industry Banks - Diversified | n=7 | **absent** | no |
| C38U_SI | an SES industry | n=5 | **absent** | no |
| D05_SI | SES sector Financial Services | n=9 | **absent** | no |
| U96_SI | no live rung at all → static 0.08 | — | — | not applicable |

For C38U_SI the grouping name is not recoverable — `_comp_basis` records `basis`, `cohort` and `peer_count` and not the key — but the conclusion does not depend on which one it is: **all seven SES industry groupings in the store hold no `large` row** (Hardware Equipment & Parts n=5, REIT - Diversified n=9, REIT - Industrial n=7, REIT - Retail n=5, Real Estate - Development n=9, Real Estate - Diversified n=5, Real Estate - Services n=5). No `market_cap` of any size can reach a rung that is not there.

THE RUNG LADDER PRE-EMPTS, and this is the structural finding. Rungs are built in the order industry/large, industry/all, sector/large, sector/all and resolved **per field, first-come** (`if field in resolved: continue`). So a thin WHOLE-INDUSTRY median pre-empts a size-matched SECTOR one. 02888_HK takes HKSE Banks - Diversified's 7-peer `all` average of **+45.92%** and never reaches HKSE Financial Services' **20-peer `large`** rung (`min_market_cap` 313.4B), which is stored and would size-match. That is the largest remaining exposure in the growth premium and the alignment cannot close it: passing a bigger `market_cap` changes nothing when the first rung that answers is not cohort-gated. Reordering the ladder — or requiring a cohort match before a whole-grouping fallback — is a valuation-policy decision, not a `market_cap` argument, and it belongs to the owner. Filed.

TWO PREDICTIONS IN THE PREVIOUS ENTRY WERE WRONG, and are corrected here rather than by rewriting an entry that is already pushed. That entry said the alignment "will re-price essentially every HK/SG fixture through `growth_premium` and all fourteen premium-scaled legs". It re-priced none: two fixtures changed an input, no fixture changed an output. The prediction counted fixtures that resolve a live cohort and assumed each would move, without checking either half of what actually gates the move — that a `large` rung exists for the grouping, and that the ROIC clears WACC so the premium is computed at all. Neither check was in the source; both are now, as tests.

The second was more specific and more wrong. It said BN4_SI would show "a discontinuity rather than a scaling, since `Conglomerates` sits at +2.20% on `all` against −0.56% on `large` and the guard `if _sector_g_avg > 0.005 else 1.0` flips the premium from computed to forced." BN4_SI is SES, not HKSE, and resolves SES **Industrials**: 0.0643 → 0.0793, both above the 0.005 guard, no flip, and a scaling rather than a discontinuity. The error was conflating a PROFILE name — BN4_SI's profile is `Conglomerate / Industrial (SG)` — with an FMP INDUSTRY grouping called `Conglomerates`, which is an HKSE row belonging to a different exchange and a different fixture set. The two words are not interchangeable and the previous entry treated them as if they were.

THE U96/BN4 GAP COLLAPSED, AND IT IS A COINCIDENCE. The previous entry recorded that U96_SI fabricates its `sector_g_avg` (hardcoded 0.08, no `_comp_basis`) while BN4_SI, same profile, measured 0.0643 from 22 peers — a 28% difference in the denominator of the growth premium for two companies the taxonomy treats as the same kind of company. BN4_SI now measures **0.0793** from 11 size-matched peers, which is within 1% of U96_SI's constant. That agreement must not be read as the constant being vindicated: one number is measured from a peer set that a comps refresh will move and the other is a literal that no input can change, and they arrived at the same place from unrelated directions. `test_u96_and_bn4_share_a_profile_but_not_a_sector_growth_average` is written to assert that they still DIFFER, so a future refresh that separates them again is not a failure and a future one that makes them equal is.

THE GOLDEN DELTA UNDERSTATES THE PRODUCTION EFFECT, and cannot do otherwise. The replay resolves comps from the LOCAL store — `load_comps` reads `_db.query`, not `_fmp_get`, so the golden Replayer does not intercept it and the fixtures encode whatever the local store held at capture time. That store has 190 `growth_avg` rows against production's **1057**, with 436 groupings carrying both cohorts and 401 of the 436 disagreeing. Production will therefore resolve `large` for groupings this baseline cannot see, including possibly the four above once the weekly refresh writes the missing rungs. The values pinned here — 0.1359 and 0.0793 — are pinned against the smaller store, and a local comps refresh will move them, which is a named golden move rather than a regression. Nothing in the fixture set can measure the production size of this change; saying so is the honest alternative to quoting the 401-of-436 census as though it were the result.

VERIFIED BY MUTATION. `scratchpad/mutation_check_0917f.py` now carries twenty-six mutations — the twenty from the previous entry with the two cohort ones renamed to the tests that replaced them, plus six for this one. All twenty-six are caught by at least one test, with a control pass requiring all 48 test functions to pass against the unmutated snapshot first, and **0 missed, 0 unresolvable names, 0 wrong predictions**. The six new ones are paired deliberately, because the two leaves this entry changed can come apart in either direction and an inconsistent pair is invisible in every IV in the baseline: reverting 09988_HK's cohort to `all` while leaving the average at its `large` value is caught by three tests, and reverting the average to 0.0625 while leaving the cohort at `large` is caught by exactly one — the test that pins the number the cohort resolved to. Two more attack the inertness itself: setting a mover's `growth_premium` to 1.05 trips only `test_the_alignment_changed_no_valuation_because_both_movers_are_gated`, and raising 09988_HK's bear ROIC above its WACC trips eight, which is the coupling that would make this entry's "no valuation moved" claim void.

VERIFICATION. **102 value tests** in `tests/test_valuation_fixes_0917f.py` (48 test functions, parametrised across the 14 fixtures) and **13 structural tests** in `tests/test_valuation_fixes_0917f_struct.py` — 115 collected in total, all passing; 32 golden tests passed in 42.58s during the regeneration. Snapshot 227,403 → 227,943 bytes. Regenerated at HEAD `9654f82`, `_meta.generated_at` 2026-09-17T13:42:40+00:00, fixtures recorded at `30b26702d3c786e1835dd8e5cc629191e3d75c95` — unchanged, since no fixture was re-captured and no recorded call was touched. The four structural tests added here — net three, since `test_the_divergence_is_documented_at_the_call_site` was replaced by the two that pin the aligned state — are source-shape guards rather than value guards, and that is deliberate: a divergence reintroduced at one of the five call sites would move production and leave this baseline almost entirely unchanged, so counting the identical expressions is the only check that survives the store-size gap above.

## 2026-09-17T15:00:48+00:00

- regenerated at HEAD: `c690850`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Items 2+3 of the owner's queued mechanical fixes. Item 2 binds the peer market_cap ONCE as resolved_mcap and passes it to all five call sites, with a falsy-revenue_base guard; expected to move nothing. Item 3 puts _y10_fcf_margin through the same clamp _project_dcf applies to every projected year. Named golden delta, measured before regenerating: exactly 3 leaves, all forward_roic, no base_iv move on any of the 14 -- COST bear 0.1603->0.1724 (Consumer floor +0.02 binds, raw bear margin 0.0186), V bull 0.5007->0.4417 and C38U_SI bull 0.0331->0.0296 (0.60 cap, raw 0.680 and 0.670).

### Item 2 — one market cap, five call sites

`c690850` aligned the five peer call sites by writing the legs' expression,
`(_market_cap or revenue_base * 10)`, at each of them. Five identical expressions
is still five chances to edit one, and nothing but a source-shape test would
notice. This binds it once as `resolved_mcap` and passes it by name, so the
divergence is structurally impossible rather than merely asserted-against.

Two things changed beyond the hoist, both deliberate:

- **The standardised fallback is the owner's, not the legs'.** It reads
  `_market_cap or (revenue_base * 10.0 if revenue_base else None)`. The guard is
  the part that was missing at all five sites: `revenue_base` is
  `most_recent["revenue"]` and can be `None`, so the bare expression raised
  `TypeError: unsupported operand type(s) for *: 'NoneType' and 'int'` on any
  name with no revenue line and no quote market cap. `None` is the honest answer
  there — with no size information the caller gets whole-grouping medians and
  `_comp_basis` says so, instead of a fabricated cap inventing a `large` rung
  that was never earned.
- **Placement is asserted, not assumed.** `revenue_base` is assigned TWICE inside
  `run_dcf_agent` — the anchor, and again inside the FX block after the whole
  series is multiplied by the rate. A binding hoisted above either would capture
  a stale value and produce a size in the wrong currency, silently, because the
  result is still a float. `test_resolved_mcap_is_bound_after_both_of_its_inputs_are_final`
  pins the line-index ordering: two `revenue_base` assignments, one `_market_cap`,
  one binding, below all three, above all five uses.

**Measured move: zero.** All 14 fixtures, all leaves, bit-identical. That is the
expected result and not a vacuous one — the fallback only fires when the quote
carries no market cap, which no fixture does, so this commit is bought entirely
by the structural guarantee and the `None`-revenue crash it closes.

**The blind spot this exposes, measured in production.** The golden replay
resolves comps from the LOCAL store (`load_comps` reads `_db.query`, not
`_fmp_get`, so the Replayer never intercepts it), and that store has **no US rows
at all**. Live SCHW resolves `industry/large n=10` at +28.22% with a growth
premium of 0.962/0.933, while its fixture records `static/US` at 0.05 with a
premium of 1.104. So `c690850` re-priced a US name in production and this
baseline reported "no valuation moved" — a true statement about the baseline and
a misleading one about the change. The comment at `_peer_for_gp` claimed "US names
are unaffected"; that claim is now corrected in the source, and
`test_the_alignment_comment_still_carries_the_measured_size` asserts the
correction is present, because a comment carrying a checkable number beside an
unchecked false scope reads as though both were checked. **No US fixture can ever
exercise a live cohort here.** Filed as a chip.

### Item 3 — the Y10 estimate clamps like the cash-flow engine

`_project_dcf` has always run `min(max(fcf_margin_base + margin_delta_absolute,
fcf_floor), 0.60)` on every projected year. `_y10_fcf_margin` — the terminal
state Gate B judges, and the input to the persisted `forward_roic` — ran the bare
sum. Gate B therefore decided whether terminal growth survives by comparing a
ROIC computed off a margin the valuation never uses against the WACC.

MSTR is the case that surfaced it and is **not in the fixture set**:
`fcf_margin_base = -21.0605`, so `md_abs` is POSITIVE at +4.2121 and the unfloored
Y10 margin is -16.85% against the -5.0% Tech floor the engine actually runs at — a
projected ROIC of -11.1% where the DCF is sitting on its floor. The guard for the
eleven fixtures where no clamp binds is therefore source-shape, not value-shape:
`test_the_y10_estimate_and_the_engine_read_the_same_clamp` reads `_project_dcf`,
`run_dcf_agent` and `pdf_report.py` and requires all three to carry the same
expression. `fcf_floor` is reused from its single binding in `run_dcf_agent`
rather than re-derived, and `0.60` is now `_FCF_MARGIN_CAP`, so the two cannot
drift.

**There is a THIRD copy of the clamp.** `src/utils/pdf_report.py:1394` already had
the right shape — written by `7ba9aa8` — and reads `fcf_floor` off the payload,
but hardcodes the 0.60 cap it cannot read. Before this commit the published
sensitivity grid clamped and the Gate B estimate beside it did not: the table and
the prose described different companies. The cap being a literal in one place and
a constant in another is filed as a chip.

**The floor is not uniformly negative, and my reasoning that it was inert was
wrong.** I had carried "all fixture `fcf_margin_base` are positive, so a bear
margin at 0.80 × fmb stays above a floor of −0.05." That is true of the DEFAULT
and false of the TABLE at `src/data/sector_profiles.py:656`: Consumer +0.02,
Industrials +0.02, Materials +0.01, Telco +0.05, REIT +0.05,
ProfessionalServices +0.05. COST is Consumer, its bear raw margin is
0.0232 − 0.0046 = 0.0186, and +0.02 binds. The cap half was predicted correctly;
the floor half was found by measuring before regenerating, which is what the
verification contract exists to force.

### The three leaves, and why no valuation moved

| fixture | leaf | before → after | half | arithmetic |
|---|---|---|---|---|
| V | `scenarios.bull.forward_roic` | 0.5007 → 0.4417 | cap | fmb 0.5667 × 1.20 = 0.680; 0.4417/0.5007 = 0.8822 ≈ 0.60/0.680 |
| C38U_SI | `scenarios.bull.forward_roic` | 0.0331 → 0.0296 | cap | fmb 0.5583 × 1.20 = 0.670; 0.0296/0.0331 = 0.894 ≈ 0.60/0.670 |
| COST | `scenarios.bear.forward_roic` | 0.1603 → 0.1724 | floor | Consumer +0.02 against a raw bear margin of 0.0186; 0.1603 × (0.02/0.0186) = 0.17237 |

`base_iv` is bit-identical on all 14 and no Gate B firing changed, for two
separate reasons:

- **The quality gate is saturated on both cap cases.** COST bear 0.1724 against
  WACC 0.0725 is 2.38×, V bull 0.4417 against 0.0725 is 6.09×, and
  `_quality = min(1.0, (forward_roic − wacc)/wacc)` is already at 1.0 either side
  of the move. C38U_SI bull 0.0296 against WACC 0.0573 is still below, so `_gp_raw`
  is forced to 1.0 as before.
- **Bull's Gate B threshold is `float("-inf")`**, so no bull ROIC can trip it, and
  COST's bear ROIC clears WACC on both sides of the floor.

### The invariant this bought, and the hole it opened

`test_the_three_scenario_roics_are_the_base_one_scaled_by_the_margin_delta` is now
stated against the CLAMPED margin on both sides:

    roic[s] / roic[base] == clamp(fmb + md[s]) / clamp(fmb + md[base])

Before this commit the identity divided bare sums and still passed on a payload
where the gate and the engine disagreed — it was comparing the estimate against
itself, not against the cash flows the valuation is built from. Stating it
against the clamp makes it a test of the parity.

**Clamping makes that map non-injective, and the first 32-mutation sweep found
the consequence.** Reverting COST's bear `margin_delta_absolute` to the
pre-`7ba9aa8` per-year form (−0.0046 → −0.046) SURVIVED all 51 tests: −0.0228 and
+0.0186 both clamp to the Consumer floor of +0.02, so `forward_roic` is
bit-identical under the mutation. It is not an equivalent mutation —
`margin_delta_absolute` drives all ten projected years inside `_project_dcf`, so
the IV moves — but no ROIC can see it. Closed by asserting the identity on the
INPUT for exactly the three pairs where a clamp binds
(`md = fmb × (m − 1)`, which the clamp cannot flatten), with
`assert clamped == 3` so a fourth binding forces the coverage question rather
than silently inheriting a skipped branch. Second sweep: **32 of 32 caught, 0
missed, 0 unresolvable names, 0 wrong predictions.**

The clamped set is DERIVED, not tabulated: `test_the_clamp_binds_on_exactly_three_scenario_margins`
recomputes `_binds(name, s)` across all 14 fixtures and compares to the named
three, so a future comps or profile change that pushes another fixture into the
clamp fails with a name on it.

### One pre-existing guard collided, and which side moved

The full suite came back **1 failed, 4927 passed**:
`tests/test_valuation_fixes_0917e.py::test_the_multiplier_is_gone_from_the_assignment`,
which asserted the literal string `_y10_fcf_margin = fcf_margin_base + md_abs` —
the exact post-`7ba9aa8` line that item 3 wrapped in the clamp. Two source-shape
guards, one line, and they contradicted each other directly: item 3's
`test_the_y10_estimate_and_the_engine_read_the_same_clamp` asserts that string is
ABSENT.

0917e is the stale side and it moved. Its purpose is that the `× 10` multiplier is
gone, and the bare-sum form was incidental to that purpose; the fossil sweep over
all six spacings is unchanged and still runs against the whole engine source. The
shape assertion is now the clamped pair, `_y10_fcf_margin = min(` plus
`max(fcf_margin_base + md_abs, fcf_floor), _FCF_MARGIN_CAP)`, and is deliberately
NOT loosened to a substring that both forms satisfy — such a substring would also
satisfy `md_abs * 10` reappearing inside the clamp.

This is recorded here rather than only in the commit message because it is the
shape of failure the golden suite exists to make attributable: a guard written for
one fix silently became a guard against the next one, and only running the whole
suite — not the four modules the change touched — surfaced it.

Re-run after the 0917e fix: **4933 passed, 0 failed, 1 deselected**. The three
leaves above are the whole of the golden delta and all three are in the named
set, so the snapshot was regenerated without investigating anything.



## 2026-09-17T17:54:37+00:00

- regenerated at HEAD: `6a76492`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: _normalized_earnings outlier floor made relative: max(iqr*2, abs(med)*0.30) replaces max(iqr*2, 0.05). Expected moves, all investigated: 09988_HK+BABA normalized_net_income -9.47% (FY2025 excluded; iqr*2 now binds at 0.0348 because the 0.05 floor is gone, relative term loses) and a new Normalized NI audit flag crossing its 15% threshold in all three scenarios, base IV unchanged because methods_used is plain P/E; FCX normalized_ebitda +4.66% / normalized_ebit +6.02% (FY2021 re-admitted, relative term 0.1135 beats iqr*2 0.0528) moving EV/EBITDA (norm) and base IV 25.58->26.69.

### What changed, and why two mechanisms run in opposite directions

`_normalized_earnings` drops a window year when `|margin − median|` exceeds a
threshold. That threshold was `max(iqr * 2, 0.05)` — an absolute five-point
floor — and is now `max(iqr * 2, abs(med) * 0.30)`, with the 0.30 named
`_NORMALIZED_OUTLIER_REL`. The defect being removed: a fixed 5pp is a fixed
fraction of nothing, so its strictness depends entirely on how thin the business
runs. At EL's 14.1% median a 5pp allowance is a 35% relative move; at a 5%
median it is a 100% relative move, so a 90% collapse is averaged straight in.
The rule was loosest exactly where consumer margins are thinnest, which is what a
trough looks like — precisely when normalization is load-bearing.

Removing the floor has **two** effects, in opposite directions, and only the
first was intended. Both are exercised by the moved fixtures:

- **(a) Tightening.** Wherever `iqr * 2 < 0.05`, the floor was propping the
  threshold up and its removal lets the dispersion bind — regardless of where the
  relative term lands. This is what moved 09988_HK and BABA.
- **(b) Loosening.** Wherever `abs(med) * 0.30 > iqr * 2`, the relative term
  overrides the series' own dispersion. On a rich-margin name 30% of the median
  is a large absolute allowance: at FCX's 37.8% median it is 11.3pp against a
  dispersion of 5.3pp. This is what moved FCX.

An earlier draft of the source comment claimed the change only ever loosens the
filter for thin-margin names. The diff below falsified that and the comment was
corrected before commit.

### The four moved fixtures, exactly

**09988_HK and BABA — `normalized_net_income` −9.47% on both, base IV unmoved.**
They share the identical net-income margin series (same company; the ratio is
currency-invariant, so the FX step cannot be what moved it):
`[0.07297, 0.08379, 0.08501, 0.13059, 0.10120]`, median 0.08501. `iqr * 2` =
0.03482, relative term 0.02550 — **the relative term loses**, and the threshold
falls 0.0500 → 0.03482 on the floor's removal alone. FY2025, at +53.6% above
the median, is newly excluded and the average drops from 0.094710 to 0.085741.

Base IV is bit-identical (160.84 and 193.13) because **nothing consumes the
number**: `methods_used` is `['DCF', 'EV/EBITDA', 'P/E']` — plain trailing P/E,
no normalized leg. `normalized_ebitda` is untouched in both (09988_HK's
dispersion is 0.05288, above the old floor, so `iqr * 2` bound before and after).
09988_HK's `normalized_ebit` also moved −7.11% and BABA's did not, because their
FY2025 EBITDA margins differ (0.20827 vs 0.18334) across fixture vintages.

**FCX — `normalized_ebitda` +4.66%, `normalized_ebit` +6.02%, base IV
25.58 → 26.69 (+4.34%), bear IV 16.06 → 16.90 (+5.23%).** EBITDA margins
`[0.45887, 0.39830, 0.37825, 0.37191, 0.34020]`, median 0.37825. `iqr * 2` =
0.05278, relative term 0.11348 — **the relative term wins**, FY2021 is read back
in, and the average rises from 0.372166 to 0.389507. FCX's anchor IS
`EV/EBITDA (norm)`, so unlike the two names above this reaches the valuation:
the leg moves +6.79% base / +8.03% bear / +6.23% bull. `normalized_net_income`
is unchanged (dispersion 0.13441 dominates both rules), and FCX's
`Normalized NI` flag was already firing before at +36% — its gate set is
unchanged and only the 12m-PT-band prose moved with the numbers.

The bear leg at **+5.23% is outside the harness's stated ±5% tolerance on
numeric leaves**, and is accepted deliberately; the reasoning is below.

**C38U_SI — `normalized_net_income` −3.06% (934589280.552267 →
906032487.846545), and nothing else.** Net-income margins
`[0.82992, 0.50173, 0.55295, 0.58858, 0.57324]`, median 0.57324. `iqr * 2` =
0.07126, relative term 0.17197 — mechanism **(b)** again, on a very
high-margin S-REIT where 30% of the median is 17.2pp. FY2022 is re-admitted and
the average falls 0.571592 → 0.554127.

The old rule excluded FY2022 by **0.00025**: its deviation is 0.07151 against a
threshold of 0.07126. That is a near-tie decided by the fourth decimal place, so
the pre-change behaviour was an artefact rather than a judgement. The old rule
also trimmed BOTH tails — 2021 at 0.82992 (a property-revaluation peak) and 2022
at 0.50173 (the trough) — leaving three middle years, which for a REIT whose net
margin swings on fair-value gains is exactly the wrong sample: a mid-cycle
average should span the swing, not delete both ends of it. The new rule excludes
the revaluation peak and keeps the trough, which is the symmetric answer.

Base IV does not move and no flag changes state, because — as with 09988_HK and
BABA — nothing in this profile's method set consumes `normalized_net_income`.

### Why this move was invisible until the snapshot was regenerated

The focused golden run before regeneration reported **3 failed**, and the
per-fixture diff built from those failures named three fixtures. C38U_SI moved
−3.06%, which is **inside the ±5% tolerance**, so its test passed and it never
appeared. The move was only found by comparing the regenerated
`snapshots.json` against `HEAD` field by field across all 14 fixtures — which
then showed exactly four changed and ten byte-identical.

That is a general trap, not a one-off: **a tolerance is a reporting threshold,
not a change detector.** Counting failures under-reports the blast radius of any
change whose effects are small but real, and a CHANGELOG written from the failure
list would have under-named this baseline's own moves. The snapshot-to-snapshot
comparison is the only complete method, and it is what the named set below was
built from.


### The FCX judgement call, stated rather than left implicit

FCX's five years are a **monotone decline**, not a spike around a central value.
There is no outlier here in any statistical sense, only the first point of a
trend. The function's own docstring prescribes Damodaran — "the mean of
(field / revenue) over the window" — with exclusion reserved for one-offs:
goodwill write-downs, COVID, a special dividend. A commodity peak is not a
one-off; it is the cycle the average exists to span.

The old rule also trimmed **asymmetrically**: it dropped 2021 at deviation
+0.0806 while keeping 2025 at deviation −0.0381, which biases a "mid-cycle"
margin low on any trending series. A genuine peak-strip would have to drop 2022
and 2023 as well; dropping only the single highest point was an artefact of
where a fixed threshold happened to fall. Under the new rule FCX's normalized
EBITDA margin equals its plain five-year mean, which is the documented method.

The available alternative — capping the relative term at the 0.05 it replaces,
`max(iqr * 2, min(abs(med) * REL, 0.05))` — is provably monotone-tightening
against the old rule, so it would fix (a) and leave FCX untouched entirely. **It
was not taken because it is a clamp, and clamps on estimates are the owner's
choice, not the engine's.** Recorded here so it can be chosen later with the
numbers in front of it.

### Two predictions that were falsified, and the lessons

**The substring pre-count.** Counting `'P/E (norm)'`, `'EV/EBITDA (norm)'` and
`'Normalized P/E'` occurrences per fixture blob predicted **7** moved fixtures
(02888_HK, D05_SI, FCX, MU, SCHW, U96_SI, V) and reported 09988_HK and BABA as
having no normalized leg at all. The actual delta is **4** fixtures
(09988_HK, BABA, C38U_SI, FCX): the count got FCX right, wrongly named six, and
missed three. It missed both mechanisms because it looked for the presence of a
leg rather than for where the threshold changed — and the leg's presence is not
what determines the move. 09988_HK and BABA moved a field no leg reads at all,
while MU, SCHW, V, D05_SI and U96_SI have legs whose dispersion already
dominated the threshold under both rules. **A substring count over a JSON blob is
not a predictor of golden blast radius.**

**The failure-count diff.** The focused run reported `3 failed`, and the
per-fixture diff built from those three named three fixtures. C38U_SI's −3.06% is
inside the ±5% tolerance so its test passed and it never appeared; only the
field-by-field snapshot-to-snapshot comparison across all 14 found it. **A
tolerance is a reporting threshold, not a change detector**, and a named set
written from a failure list under-names the baseline it is meant to describe.

The set below is built from the snapshot comparison, which is complete: 4
fixtures changed, 10 byte-identical.

### The named move set

| Fixture | Fields | Cause | Base IV |
| --- | --- | --- | --- |
| 09988_HK | `normalized_net_income` −9.47%; `forward_flags` ×3 | (a) FY2025 excluded | 160.84 unchanged |
| BABA | `normalized_net_income` −9.47%; `forward_flags` ×3 | (a) FY2025 excluded | 193.13 unchanged |
| C38U_SI | `normalized_net_income` −3.06% | (b) FY2022 re-admitted | unchanged |
| FCX | `normalized_ebitda` +4.66%, `normalized_ebit` +6.02%; `EV/EBITDA (norm)` ×3; bear `intrinsic_value`/`_pre_composite`/`iv_multi`/`iv_multi_post`; `forward_flags` ×3 | (b) FY2021 re-admitted | 25.58 → 26.69 (+4.34%) |

The `forward_flags` changes are the new `Normalized NI` audit flag on 09988_HK
and BABA (crossing 15% for the first time) and, on FCX, prose-only movement of
the existing 12m-PT-band violation (2.659x → 2.552x, still outside [0.33, 2.50],
so no behavioural flip). **No gate changed state on any fixture**: the gate-set
comparison was run separately from the prose comparison precisely so that a
cosmetic rewording could not be mistaken for a new firing, and vice versa.


### Two findings this investigation surfaced that were not in the brief

1. **The `Normalized NI` audit flag makes a promise the engine does not keep.**
   Its prose ends "— `P/E (norm)` will use normalized figure", and it is gated
   only on the value existing and `abs(delta) > 0.15`. It never checks whether
   the profile has such a leg, and **75 of the 99 profiles do not**. This became
   observable because the −9.47% move pushed 09988_HK and BABA past 15%
   (TTM RMB120.96B → 5y-cycle RMB102.49B, −15%) and the flag fired on both for
   the first time, in all three scenarios, while `methods_used` stayed plain
   `P/E` and base IV did not move. The disclosure is wrong today and becomes
   true only once margin-deviation routing exists. Pinned by
   `test_the_normalized_ni_flag_promises_a_leg_most_profiles_do_not_have`.
2. **The `else med` fallback in `_normalized_earnings` is unreachable.** `q1` is
   taken at index `n // 4` and `q3` at `3 * n // 4`, so for n = 5 the points at
   s[1] and s[3] each sit within one IQR of the median s[2] by construction, and
   `threshold ≥ 2 · iqr ≥ iqr`. At least three survivors are guaranteed for every
   input that reaches the branch, so `len(filtered) >= 2` can never be false.
   This matters because the relative-floor change was partly justified by that
   fallback handling degenerate near-breakeven series; it does not, and cannot.
   Pinned by `test_the_short_paths_are_unchanged_and_the_median_fallback_is_unreachable`.

Also counted while writing those tests: normalized leg names are **not
case-consistent** — `EV/EBITDA (norm)` on three profiles and `EV/EBITDA (Norm)`
on one. Any exact-string dispatch silently misses one. Not fixed (a rename with
its own blast radius), pinned by `test_the_normalized_leg_names_are_not_case_consistent`.

### Still open, deliberately

`_mean_fcf_margin` carries the **identical** `max(iqr * 2, 0.05)` line and
produces `fcf_margin_base` — the most load-bearing number in the DCF, feeding the
margin schedule, the ROIC projection and every scenario multiplier. The same
thin-margin blindness therefore applies with far greater consequence than it did
here. It was not changed: this edit was authorised for `_normalized_earnings`
only. The asymmetry is pinned by
`test_the_sibling_fcf_normalizer_still_carries_the_absolute_floor`, which strips
comments before matching — a naive substring search matches the historical note
inside `_normalized_earnings` that quotes the old expression verbatim, and
reported the defect as still present on its first run.

### Also in this commit: the four consumer archetype pins

`NKE`, `ONON`, `EL` and `02020.HK` are pinned in `TICKER_SECTOR_LOOKUP`. **None
of the four is a golden fixture**, so the pins have zero blast radius on this
baseline — asserted by
`test_the_pins_override_a_classification_that_would_otherwise_move`. Three of the
four are genuine policy overrides of what the ladder returns (ONON → Consumer
Growth, EL → Luxury Goods, 02020.HK → Apparel / Athletic Wear); NKE's pin agrees
with the classifier and is documentation. The brief's suggested
`Prestige Beauty & Personal Care` **does not exist in any sector**, and because
the D3 override guard falls back silently to the classified profile, pinning it
would have defeated itself with no error.

### Also in this commit: the prior re-baseline's guards had to be re-pinned

This is the same shape of failure the entry above documents for the `× 10` fix —
a guard written for one fix silently became a guard against the next one — and it
recurred within two re-baselines, which is worth recording as a rate rather than
as an accident. Five tests failed against the regenerated snapshot and every one
of them was in `0917e`/`0917f`, the modules whose declared purpose is to pin the
named move set. Each failure was legitimate, and each new value had been derived
independently during the investigation before the snapshot was regenerated:

| Test | Old | New |
| --- | --- | --- |
| `test_base_iv_is_unchanged_in_all_fourteen` | FCX 25.58 | **26.69** |
| `test_the_sign_flips_changed_only_their_flag_text` | FCX bear 16.06 | **16.90** |
| `test_fcx_bull_premium_came_off_its_clamp_ceiling` | 45.52 | **46.92** |
| `test_fcx_12m_band_fires_for_the_first_time` | (17.89, 23.85, 29.81) | **(18.66, 24.89, 31.11)** |
| `…alibaba_lines_agree_on_the_currency_invariant_margin` | 0.0947 | **0.0857** |

They were re-pinned rather than re-valued, because four of the five had a name or
a docstring that stopped being true and a constant swap would have hidden that:

- The first is now `test_base_iv_is_unchanged_in_thirteen_and_fcx_is_the_named_exception`.
  Its old name asserted a fact about all fourteen that is no longer a fact, and a
  test whose name overclaims is worse than one that fails, because it keeps being
  read as evidence for the stronger claim.
- `_BEAR_IV_UNMOVED["FCX"]` was **left at 16.06**. That table records the state
  the `× 10` fix left behind, and that fix genuinely did not move FCX's bear leg;
  overwriting the entry would have made the table claim otherwise. The test now
  asserts both halves — the historical 16.06 and the live 16.90 — so neither can
  be silently replaced by the other. `_FLOOR_MOVED` carries this re-baseline's
  values separately.
- The bull-premium test keeps `45.52` in its prose as the value the `× 10` fix
  produced, and adds the cumulative 35.4% cut from the pre-fix 72.62 as an
  explicit assertion so the two figures cannot drift apart unnoticed.

Two of the re-pins turned up defects in the guards themselves, independent of
this change:

- `_NORM_NI_RE` was `5y-cycle [S$]*\$?([\d.]+)B` — it handled `S$` and `$` and
  nothing else, so it could not match the RMB prefix on 09988_HK and BABA. When
  the −9.47% move made both fixtures fire the flag for the first time,
  `test_the_persisted_net_income_is_the_one_the_flag_announced` **kept passing on
  a list of four while six fired**. A guard that is green and wrong is worse than
  no guard, and this is the exact trap `0917f` warns about one section earlier
  ("String-matching a log is not counting a payload") — the file contained the
  warning and the instance of the thing it warned about. The regex is now
  currency-agnostic and the expected list is the thing that catches a re-narrowing.
- `gate_metrics` is a **list of gate ids with no values attached**. The ratio the
  PT band computed exists only in the flag prose, so there is no payload to assert
  on. The new assertion reads it out of the text and says so, then cross-checks
  the prose against the two numbers it was computed from (the PT and the bear IV,
  both pinned independently) so the string cannot drift from the payload without
  the ratio going with it.


## 2026-09-17T20:36:40+00:00

- regenerated at HEAD: `d0c2c84`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: GATE_GROWTH_REINVESTMENT added OBSERVATION-ONLY (applied: False on every run; no call site passes sales_to_capital, so _project_dcf is byte-identical to the previous baseline). Expected moves are exactly two field kinds and NO numeric leaf: (1) gate_metrics gains "reinvestment_margin_deduction" on all 14; (2) scenarios.{base,bear,bull}.forward_flags gains the disclosure line on 13 of 14 — D05_SI is excluded because its invested capital is unmeasurable, so S/C is None and the flag is correctly absent rather than silent. Every intrinsic_value, iv_dcf, forward_roic, tgr, method_iv_table, weight and target is unchanged; verified by grepping the update run for out_of_tolerance and finding zero. The mechanism was built, wired live and measured first, and the measurement is recorded at the gate's site: base IV moved on 9 of 14 over -9.45% to +17.40% with the sign INVERTED on 09988_HK (+17.40%) and BABA (+15.60%), because the deduction exceeded the base margin, the floor absorbed it, iv_dcf went to None, and the blend renormalised that leg's weight onto higher multiples (weight_dcf 0.2778 -> 0.0, weight_multi -> 1.0, methods_used loses DCF). Those live numbers are NOT in this baseline; they are recorded so the charge is not re-wired on the strength of its algebra alone.


### What moved, and how it was checked

Two field kinds and nothing else, confirmed by a snapshot-to-snapshot diff of
every leaf rather than by counting test failures — a ±5% tolerance is a
reporting threshold, and a move small enough to hide inside it is still a move
nobody named.

- `projection.gate_metrics` on **14 of 14**: gains
  `reinvestment_margin_deduction`.
- `projection.scenarios.{base,bear,bull}.forward_flags` on **13 of 14**: gains
  the disclosure line. D05_SI is absent because its invested capital is
  unmeasurable, so `_sales_to_capital` returns None and there is no ratio to
  disclose. That asymmetry is expected and is the one place where "no flag"
  means "no data" rather than "no charge" — the gate record still fires on
  D05_SI, with its `basis` naming the absence.
- **Numeric leaf moves: 0.** Verified twice, by the diff above and by grepping
  the pre-regeneration run for `out_of_tolerance` and finding none.

### Why this is observation-only, and what the live run measured

The charge was built, wired live at all four `_project_dcf` call sites plus the
`_y10_fcf_margin` parity site, and measured before anything was regenerated. The
measurement is the reason it ships observed. Per fixture, each replayed in its
own subprocess: base IV moved on **9 of 14** over a range of **−9.45% to
+17.40%**, and the sign **inverted** on the two hyper-growth names the charge
exists for.

| fixture | base IV | the mechanism, from the payload |
|---|---|---|
| 09988_HK | 160.84 → 188.82 **+17.40%** | `iv_dcf` 88.09 → None, `weight_dcf` 0.2778 → 0.0, `weight_multi` → 1.0, `methods_count` 5 → 4, `methods_used` loses `DCF`, `tv_pct` 0.3714 → 0.0 |
| BABA | 193.13 → 223.25 **+15.60%** | same, and `12m_targets` base 151.25 → 166.31 (+9.96%), bear +10.37%, bull +8.50%; `tgr` 0.03 → 0.0 |
| SCHW | 75.41 → 68.28 −9.45% | `forward_roic` 0.0734 → 0.0, `tgr` 0.02 → 0.0, bull −21.09% |
| MELI | 5578.42 → 5098.45 −8.60% | `iv_dcf` −22.23%; the leg survives, so the charge does what it says |
| V | 428.47 → 399.20 −6.83% | `iv_dcf` −24.41% |
| AAPL | 219.80 → 208.15 −5.30% | `iv_dcf` −18.40% |
| MU | 293.14 → 287.44 −1.94% | `iv_dcf` **−65.43%** (34.81 → 12.03) and base IV barely moves — that leg carries almost no weight |
| COST | 1324.57 → 1302.82 −1.64% | `iv_dcf` −13.30% |
| 02888_HK | 284.38 → 285.68 +0.46% | `forward_roic` −16.38%; `bear.tgr` 0.01 → 0.0 |
| BN4_SI, C38U_SI, FCX, U96_SI, D05_SI | unchanged | `iv_dcf` was **already** None on four of these, so there was no leg to break; D05_SI was never charged |

Three findings, none of them about the formula.

**A dropped leg renormalises onto the survivors.** Where the DCF is the LOW leg
— which is exactly where it is doing its job — removing it RAISES the blended
IV. So "a more conservative input" produced "a less conservative output" on two
names, and the price target followed on one. This is a property of the blend,
not of this charge: anything that can drive a DCF leg non-positive has it.

**`revenue / invested_capital` is not sales-to-capital for every profile.** The
measured ratio spans 0.063 (C38U_SI, an S-REIT whose invested capital is ~16×
its revenue) to 10.912 (COST), a factor of 173. On the REIT it levies +98.04pp
against a 55.83pp margin. On the four fixtures where the ratio is least
meaningful the IV did not move at all, because their DCF leg was already gone —
"the ratio is meaningless" and "the ratio is harmless" are different claims and
only a clean measurement separates them.

**The deduction exceeded the base margin on seven names.** 09988_HK 9.51% −
10.72pp, BABA 9.51% − 10.96pp, SCHW 11.53% − 16.19pp, FCX 5.39% − 12.94pp,
C38U_SI 55.83% − 98.04pp, BN4_SI 9.79% − 16.00pp, U96_SI 7.16% − 11.61pp.
Nothing in the engine decides what should happen then; the sector floor absorbs
it, and the floor is a solvency guard, not a capital-rationing rule.

The post-mortem's own worked example is right for its own population: ONON at
g = 28% and S/C = 1.85 deducts 11.8pp, and an apparel grower's
revenue/invested-capital ratio IS capital turnover. What is missing is a scope —
which profiles may be charged at all — and a rule for a deduction larger than
the margin it comes out of. Neither is a calibration constant, so neither is
chosen here, and no bound is added: a bound would be a clamp nobody asked for,
and no single bound is simultaneously tight on a retailer and loose on a REIT.

### A measurement error, found and corrected

The first blast-radius table reported 09988_HK at **+44.49%** and BN4_SI at
**+26.54%**, and base IV moving on 14 of 14. Both were wrong, and the numbers
were quoted into source comments and an xfail reason before the error was
caught. The cause: that probe replayed all 14 fixtures in **one process**.
`tests/test_golden_valuations.py::test_golden_replay_is_deterministic` exists
precisely because the valuation path has ~ten process-lifetime caches and a leak
between tickers once moved BN4.SI's baseline 15% depending on test order. Here
it moved BN4_SI 26% **with the change under test switched off**, which is the
only reason the artifact was visible at all.

Every figure above was re-measured one subprocess per fixture and then
re-confirmed against the golden harness, which isolates the same way. The
contaminated probe was rewritten to shell out rather than deleted, so the trap
is harder to fall into a second time.

### What is kept and what is switched off

Kept, because deleting a built and tested mechanism is how the next attempt
reimplements it slightly differently:

- `_sales_to_capital(row)` and `_reinvestment_margin_deduction(g, s_to_c)`, the
  latter split out so the loop, `_y10_fcf_margin` and the `pdf_report.py`
  sensitivity grid cannot each grow their own copy of the identity;
- `_project_dcf`'s 15th parameter, defaulting to None, which reproduces the
  legacy flat-margin projection byte-for-byte (pinned at 1e-12 against the
  algebraic form computed inline in the test, not against the engine agreeing
  with itself);
- `reinvest_margin_deduction` on each annual row, PRE-floor — the live run
  floored five fixtures and the pre-floor figure is the only thing that shows it;
- `GATE_GROWTH_REINVESTMENT`, `applied: False`, with `basis` distinguishing
  "unmeasurable" from "not acted on".

Switched off: all four call sites pass no ratio; `_y10_fcf_margin` does not
deduct; the `_DEPLETING_DCF` path is out of scope permanently, on two grounds
recorded at the call site.

The gate count in `tests/test_consumer_discretionary_gates.py` moves seven →
eight, and its `not any("INVENT" in g ...)` assert still guards what it says it
guards — `"REINVESTMENT"` does not contain `"INVENT"` — which is now pinned as a
fact rather than left for the reader to check.

## 2026-09-18T02:01:29+00:00

- regenerated at HEAD: `1f79eb5`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- **expected moves, named**: 5 changed projection keys out of 3186 compared, all
  of them `forward_flags` on `BN4_SI` (base, bear) and `U96_SI` (base, bear,
  bull). **ZERO numeric leaves moved** — verified by snapshot-to-snapshot
  comparison with `scratchpad/diff_golden_snapshots.py`, not by counting test
  failures, because a tolerance is a reporting threshold and not a change
  detector: "0 failures at ±5%" would also pass if every IV in the book had
  drifted 4.9%. The other 3 changed keys are `_meta` bookkeeping
  (`generated_at`, `reason`, `regenerated_at_commit`).
- reason: Blend dropped-leg disclosure (chip lxv). ZERO numeric moves: all 42 scenario
intrinsic values across all 14 fixtures are unchanged to the digit, and the only
differing field kind in the update run is list_changed on forward_flags -- 5
paths, 0 out_of_tolerance. Expected moves are exactly five new prose lines on two
fixtures. BN4_SI base gains "Non-positive leg dropped: DCF = -1.3180 (25% of
intended weight renormalised onto the survivors)". BN4_SI bear gains that same
line for "EV/EBITDA = 0.0000 (40%)" PLUS "Single-method blend: only SOTP
(published) ... 35% of the profile's intended weight survived". U96_SI base gains
"Non-positive leg dropped: DCF = -5.0166 (25%)" PLUS "Single-method blend: only
EV/EBITDA ... 40%"; U96_SI bear and bull each gain the EV/EBITDA single-method
line. The other 12 fixtures gain nothing. MU gains nothing despite carrying a
non-positive DCF, because that leg is in the T-1 backward-gate call whose flags go
to the separate forward_flags_t1 list and are never published. The 18 legs that
drop as uncomputable also gain nothing, by design: flagging all 24 drops would be
prose no reader reaches the end of, which is the opposite failure from silence.

The defect this discloses. _blend_methods dropped a leg whose value computed
non-positive with the same bare `continue` as a leg that could not be computed at
all, so the weight of the most bearish opinion in the set was handed to the more
optimistic survivors and nothing downstream recorded that it happened. This is not
hypothetical: measured on the shipped baseline it fires on 6 legs across 3 of 14
fixtures (BN4_SI x3, MU x1, U96_SI x2), every one of them DCF except a single
EV/EBITDA at exactly 0.0. And 6 of 57 blend calls resolve to a SINGLE surviving
method -- U96_SI on all four of its calls, where the published base IV of 5.7269
is literally its EV/EBITDA leg value to four decimals, while the payload reported
weight_multi: 1.0 as though a blend had occurred.

The arithmetic is UNCHANGED. Zero-filling a computed non-positive leg at 0.0 and
keeping its weight was built, measured by source transformation of the real
function, and REJECTED: it moves 2 of 14, both down -- BN4_SI base 5.20 to 3.90
(-25.000%) and U96_SI base 5.73 to 3.52 (-38.569%) -- and each move is exactly
the dropped leg's profile weight, because a zero at weight w pulls a weighted
mean down by w. So the magnitude comes from the weight table and not from
anything the method computed: a DCF of -1.318 and one of -15.630 receive
identical treatment, and the information in the value is discarded by saturation
just as completely as by omission. On U96_SI it would convert one surviving leg of
5.7269 into "60% EV/EBITDA plus 40% fabricated zero", where neither input is a
view about Sembcorp. Both names are also in _LOOKTHROUGH_PROMOTE, added
2026-09-15 because they are valued by the street as a sum of parts and their
templates previewed at +10% to price inside Maybank's ranges, so a negative
CONSOLIDATED DCF on a conglomerate whose value sits in listed stakes is a
statement about the model's reach, not about the equity. Limited liability makes 0
a FLOOR on true value, not an estimate of it. Hence disclosure, not zero-filling:
the drop stands, the silence goes.

Two further things are newly disclosed and were previously silent. weight_surviving
is the share of the profile's intended weight that actually voted; it reads below
1.0 both when a leg is dropped and when Forward Gate A de-weights a DCF into a
P/BV asset floor that turns out to be unavailable, in which case the share goes
nowhere at all -- the one place in this function where weight is destroyed rather
than moved. And the degenerate return used to be an empty dict, which published
legs_dropped: None and therefore read as "nothing was dropped" on exactly the
profile that dropped every leg; it now carries the record.

NOT fixed here, reported separately. BN4_SI is the only non-monotonic fixture of
14 and it is pinned in this baseline: bear 7.37 exceeds both base 5.20 and bull
7.12. The cause is now visible in the payload rather than inferred -- in bear,
EV/EBITDA computes exactly 0.0 and is discarded, leaving a scenario-INSENSITIVE
published analyst SOTP carrying 100% of the surviving weight, while base blended
in a low EV/EBITDA of 1.3016 that dragged it to 5.20. So a leg collapsing to zero
in the bear case RAISED the bear value above the bull case. Fixing it means either
making the leg set consistent across scenarios or adding a monotonicity clamp, and
a clamp is an owner decision, not an engineering one.

## 2026-09-18T02:46:13+00:00

- regenerated at HEAD: `967a3c5`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- **expected moves, named**: 36 changed projection keys out of 3186 compared, all
  of them `forward_flags` on 12 fixtures × 3 scenarios (`02888_HK`, `09988_HK`,
  `AAPL`, `BABA`, `BN4_SI`, `C38U_SI`, `COST`, `FCX`, `MU`, `SCHW`, `U96_SI`,
  `V`). **ZERO numeric leaves moved** — verified by snapshot-to-snapshot
  comparison with `scratchpad/diff_golden_snapshots.py`, not by counting test
  failures, because a tolerance is a reporting threshold and not a change
  detector: "0 failures at ±5%" would also pass if every IV in the book had
  drifted 4.9%. The same reason applies to the pre-update run's failure count:
  `grep -oE` over that log reported 48 `list_changed`, 24 `numeric` and 12
  `out_of_tolerance`, and every one of the `numeric` and `out_of_tolerance` hits
  is an echo of the *previous* baseline's own `_meta.reason` text quoted into each
  failure message plus the header line "tolerance ±5% on numeric leaves" — a
  second instance of that tally trap. The other 3 changed keys are `_meta`
  bookkeeping (`generated_at`, `reason`, `regenerated_at_commit`), which is why
  the diff tool reports 39 in total. `MELI` and `D05_SI` appear ZERO times in the
  diff, exactly as predicted: MELI is the only fixture in the new allowlist and
  neither of its two conditional clauses evaluates true, so its paragraph is
  byte-identical, and D05_SI has no measurable invested capital at all.
- reason: Growth-reinvestment charge SCOPED and CAPPED (Step 4 of the owner's summary
checklist, actions two and three; action one, the blend's silent leg-dropping,
shipped in 967a3c5). The charge STAYS applied: False. ZERO numeric moves: all 42
scenario intrinsic values across all 14 fixtures are unchanged to the digit, and
the only differing projection key kind in the update run is list_changed on
forward_flags -- 36 paths (12 fixtures x 3 scenarios), 0 out_of_tolerance.

EXPECTED MOVES, NAMED. Twelve fixtures -- 02888_HK, 09988_HK, AAPL, BABA, BN4_SI,
C38U_SI, COST, FCX, MU, SCHW, U96_SI and V -- replace the long "Growth
reinvestment NOT charged (observation only): at S/C ..." paragraph in all three
scenarios with one short sentence: "Growth reinvestment NOT leviable on this
profile: '<profile>' is not a capital-turnover profile, so revenue / invested
capital (<S/C>) is not a sales-to-capital ratio here and no deduction is
computed. Measured for reference only." TWO fixtures change nothing at all: MELI
and D05_SI. MELI is the ONLY fixture inside the owner's allowlist (Hyper-Growth
Platform, S/C 1.9968, raw +6.53% against a +30.28% base margin) and its cap does
not bind and its deduction does not exceed its base margin, so both of the
conditional clauses in its paragraph evaluate false and the text is byte-identical
-- which is the point of keeping it long there. D05_SI has no measurable invested
capital at all, so neither branch fired before and neither fires now.

WHY THE TWELVE GET ONE SENTENCE AND NOT A PARAGRAPH. Thirteen of fourteen
fixtures land on the out-of-scope branch and a paragraph on each is prose no
reader reaches the end of -- the opposite failure from the silence the blend's
dropped-leg disclosure was written to remove. The gate record carries the full
basis string and the reference ratio either way, so shortening the flag hides
nothing that is not still published in the same payload.

THE TWO RULES, both owner-specified verbatim 2026-09-18. (1) SCOPE: "Revenue /
Invested Capital is economic nonsense for balance-sheet financial intermediaries
(SCHW), regulated utilities/IPPs (U96.SI), and real estate asset bases (C38U.SI,
where capital turnover is ~0.06). Restrict _reinvestment_margin_deduction
strictly to Apparel / Athletic Wear, Consumer Growth, Hyper-Growth Platform, and
Capital Goods / Hardware." Implemented as a positive allowlist,
CAPITAL_TURNOVER_PROFILES in sector_profiles.py, checked INSIDE the helper so a
new caller cannot get the algebra without it, and failing closed: profile=None
returns zero rather than charging unscoped, because the failure mode that matters
is someone threading a ratio into _project_dcf later and getting an unscoped
charge on a bank. A positive allowlist and not an exclusion of the existing
BALANCE_SHEET_FINANCIAL_PROFILES, because that set names the profiles whose
liabilities are their product -- it covers SCHW's Brokerage but NOT U96_SI's
Conglomerate / Industrial (SG) and NOT C38U_SI's S-REIT, and C38U_SI carries the
worst ratio in the basket at S/C 0.0625 producing a raw charge of +98.04% against
a +55.83% base margin. Excluding only the financials set would have left the
single worst case in scope. No numeric band on S/C was added: a band is a clamp
and clamps are the owner's to choose, and the owner chose a profile list instead.

(2) CAP: "deduction = min(g / ((1 + g) x (S/C)), max(fcf_margin_base -
fcf_floor, 0.0)). A growth reinvestment deduction must not consume cash beyond
the operating baseline into negative territory." The bound is base margin LESS
THE SECTOR FLOOR, not the base margin, and the difference is reachable rather
than theoretical: MELI's floor is -5.00%, so its headroom (+35.28%) exceeds its
base margin (+30.28%), and capping at the base margin would have been a tighter
bound than the one specified. The cap binds only on the positive side --
min(negative, non-negative) is the negative -- so a shrinking year that releases
working capital still raises the margin; capping a credit at zero would have
silently deleted the two-sidedness the raw helper documents.

ONE OWNER-SPECIFIED NAME DOES NOT EXIST, AND THE READING TAKEN. "Capital Goods /
Hardware" is not a profile name. INDUSTRY_VALUATION_PROFILES has 98 distinct
names, checked programmatically, and that string is not one of them; the other
three are, verbatim. Two existing names are what it decomposes into -- "Capital
Goods" and "Consumer Electronics / Hardware Ecosystem" -- so both are listed, the
reasoning is written into the constant's comment, and a test pins the absence so
the reading cannot be quietly forgotten. The taxonomy uses "/" INSIDE single
profile names ("Apparel / Athletic Wear", "Conglomerate / Industrial (SG)", "Tech
Manufacturing / EMS (SG)"), so the slash in the owner's string is not by itself
evidence of one name or two. Neither candidate is a golden fixture profile, so
the choice has zero effect on this baseline and striking either line is the whole
change if the narrower reading was meant.

WHAT THE MEASUREMENT SAYS, one subprocess per fixture at 967a3c5
(scratchpad/probe_sc_ratio.py, log scratchpad/sc_ratio_table.log; a shared
process leaks ~ten process-lifetime caches and once reported BN4_SI at +26.54%
where the true figure is +0.00%). S/C spans 175x across the basket -- 0.0625 for
C38U_SI to 10.9116 for COST -- and the span is not dispersion around one quantity
but fourteen different quantities wearing one name, which is the argument for
scoping by profile rather than banding the ratio. TWO FINDINGS THAT WERE NOT
EXPECTED, recorded rather than smoothed over. First, once scoping lands the cap
binds on ZERO of the 14 fixtures, because all seven names where it binds
(C38U_SI, BN4_SI, U96_SI, MU, SCHW, FCX, COST) are out of scope; the cap is
correct and stays and will bind on out-of-basket names, but on this basket it is
inert and saying otherwise would overstate what shipped. Second, COST has the
HIGHEST and most interpretable S/C in the set -- 10.91, a membership retailer
that genuinely does turn capital over -- and is EXCLUDED, because Membership /
Subscription Retail is not one of the four names given; that is conservative and
costs a small well-behaved charge, but it is a consequence of the list and not of
the economics.

THE PERVERSE OUTCOME IS NO LONGER REACHABLE THROUGH THIS CHARGE. Wiring the
charge live inverted the sign of the answer on 09988_HK (+17.40%) and BABA
(+15.60%) -- a MORE conservative cash-flow assumption producing a HIGHER
valuation -- because the deduction exceeded the base margin, the floor absorbed
it, the DCF leg resolved non-positive, and the blend dropped it and renormalised
its weight onto the surviving multiples. Both names are Hyperscaler / Tech
Conglomerate, which is not in the allowlist, so neither is in scope now. Every
name the owner cited as economic nonsense is likewise outside it: SCHW (Brokerage,
S/C 0.8058), U96_SI (Conglomerate / Industrial (SG), 0.4102), C38U_SI (S-REIT,
0.0625).

A TRAP THIS CREATES, PINNED RATHER THAN LEFT IN A COMMENT. _project_dcf's
internal call passes no profile and no headroom, so the projector is scope-inert
BY CONSTRUCTION and would charge nothing even if every call site handed it a
ratio. Threading sales_to_capital through alone now looks like it should work and
does nothing, so making the charge live is a three-part change -- add both to the
projector's signature (which a test pins as an exact ordered parameter list),
pass them at the call, and move _y10_fcf_margin in the same commit because Gate B
judges the terminal margin -- and test_the_projectors_reinvestment_call_is_
scope_inert turns the omission into a red test instead of a valuation that
quietly failed to move. One existing assertion had to be inverted for this:
test_the_projector_still_reproduces_the_flat_margin_projection used to prove the
mechanism fires when handed the post-mortem's own 1.85 worked example, producing
an 11.82% deduction; it now proves the projector charges zero for that ratio and
for every other, and proves the mechanism is still built one level down where the
scope and the headroom can be supplied.

The gate record gains five keys -- in_scope, deduction_uncapped,
deduction_leviable, margin_headroom, cap_binds -- so both gates' verdicts are
published rather than described, and its basis string now names which of three
states it is in (unmeasurable, out of scope with the ratio recorded for
reference, or in scope with the cap's effect stated when it binds). None of the
five is in golden_replay's captured key list, which records gate_metrics (the
sorted metric NAMES) and not gate_evaluations, so publishing them moves nothing
here; the metric name is unchanged, so gate_metrics is unchanged too.

Tests: 57 new in tests/test_reinvestment_scope_and_cap.py. The load-bearing ones
are test_the_cap_binds_on_zero_of_the_fourteen_once_scoping_lands, which asserts
the inert-on-this-basket finding as a checkable fact rather than leaving it in
prose, and test_no_profile_means_no_charge_even_with_a_measurable_ratio, which
pins the fail-closed direction the whole scoping design depends on.

## 2026-09-18T06:16:21+00:00

- regenerated at HEAD: `9bf9610`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- **expected moves, named**: 12 changed projection keys out of 3192 compared, all
  12 of them on `BN4_SI` and on no other fixture. Thirteen fixtures replay
  byte-identical. **TWO numeric leaves moved**, and both are the bear case this
  entry exists to correct: `scenarios.bear.intrinsic_value` 7.37 -> 5.20
  (-29.44%) and `12m_targets.bear` 9.23 -> 8.15 (-11.70%). **BASE IV IS
  UNCHANGED at 5.20** — verified by snapshot-to-snapshot comparison with
  `scratchpad/diff_golden_snapshots.py` against
  `scratchpad/snapshots_BEFORE_lxix.json`, not by counting test failures,
  because a tolerance is a reporting threshold and not a change detector. The
  other ten are: one new numeric leaf `scenarios.bear.intrinsic_value_unclamped`
  = 7.37, which is what keeps a clamped 5.20 distinguishable from a computed
  one; five new `scenarios.bear.ordering_composition` leaves (`legs_voted`
  = ["SOTP (published)"], `n_legs` = 1, `single_method` = true,
  `legs_lost_vs_base` = ["EV/EBITDA"], `weight_lost_vs_base` = 0.533333) that
  freeze the owner's step-1 diagnostic as data; `gate_metrics` gaining
  `scenario_iv_ordering`; and `forward_flags` gaining the one
  `INVARIANT_VIOLATION_SCENARIO_INVERSION` line in all THREE scenarios, base and
  bull included, because the flag describes the triple and a reader who lands
  on base alone should still see it. `12m_targets.base` (8.15) and
  `12m_targets.bull` (9.11) did NOT move. NOTHING WAS REMOVED from any
  `forward_flags` list — measured, not assumed: all three lists gain exactly
  one line and lose zero. The pre-existing `[12m-pt] ordering violated`
  diagnostic never appeared in any payload at all, because it appends to
  `ticker_forward_flags`, a list documented 60 lines above its own call site as
  snapshotted per scenario inside the loop and never read again after it ends.
  That is why this inversion was invisible in the golden record for however
  many runs it was live, and it is why the new flag writes to
  `scenario_results[...]["forward_flags"]` for all three scenarios instead of
  joining the dead list. The diagnostic's `print` still fires on the way to
  nowhere; post-clamp the targets are ordered (8.15 / 8.15 / 9.11) so it does
  not fire on BN4.SI any more, but that is stdout, not the archive. `_meta`
  bookkeeping (3 keys) accounts for the diff tool's 15 total.
- reason: Clamp inverted Bear IV on BN4.SI caused by legacy method-dropout composition gain.

Owner instruction, verbatim: "The engine must assert that scenario ordering is an
axiomatic property of risk: Bear IV <= Base IV <= Bull IV." Enforced as an
engine-level invariant (_enforce_scenario_ordering, called once after the
scenario loop and before anything downstream reads a scenario IV), not as an
ad-hoc clamp at the point of publication, so the clamp reaches the _unanimous
same-side-of-spot test, the convergence bound that builds _12m_targets, the
two-sided PT band, the HK per-share note and base_iv itself. A new gate,
GATE_SCENARIO_ORDERING / metric scenario_iv_ordering, records it with applied:
True. Base is the PIVOT and is never moved: bear is pulled down onto base and
bull up onto it, which is the owner's min(Bear IV, Base IV) generalised by
symmetry. The blend's own arithmetic is left intact beside the clamp --
iv_multi, iv_multi_post and intrinsic_value_pre_composite keep their unclamped
values and the scenario that moved gains intrinsic_value_unclamped -- because an
invariant that erases the evidence of its own violation cannot be audited, and
without that key a clamped 5.20 and a computed 5.20 are the same golden leaf.

THE ROOT CAUSE, MEASURED AND NOT ASSUMED. The narrative that authorised this fix
said the bear cash-flow model broke down (negative DCF / severe debt burden),
that the DCF weight zeroed out completely, and that base kept a low or
zero-floored DCF leg that diluted its multiples. The perverse-outcome mechanism
is exactly right and is now quantified at +3.93, but three specifics are wrong
and are recorded here because the shipped gate record contradicts them. BN4.SI
has NO DCF LEG IN ANY SCENARIO -- weight_dcf 0.0 and iv_dcf None throughout --
so nothing "zeroed out". The leg that drops is EV/EBITDA, the profile's ANCHOR,
and it drops inside the MULTI bucket, where the blend renormalises 2 legs to 1.
And base's dilution is EV/EBITDA = 1.30 at 0.533333 weight, not a DCF leg. What
actually happens: _ev_to_equity_ps computes EV SGD 9.021bn against net debt SGD
9.325bn plus minority interest SGD 0.322bn, i.e. equity SGD -0.626bn, and
returns max(equity/shares, 0.0) -- a literal 0.0 where it means "not computable"
(chip lxxi). The blend drops that zero as a non-positive leg and renormalises
onto the single survivor, which is the HIGHEST of the three legs bear computed
(SOTP 8.37 against Forward P/E 4.21 and Forward EV/EBITDA 0.07), so bear
published 7.37 above base 5.20 on a name trading at S$11.10. Retaining the zero
at its intended 0.533333 weight gives 0.0 x 0.5333 + 8.37 x 0.4667 = 3.906, or
3.44 after the 0.8812 composite: below base, correctly ordered. The dropout is
worth +3.93 to the bear IV.

WHY THE CLAMP AND NOT THE BRIDGE. Flooring a non-positive leg at zero and keeping
its weight was built, measured and rejected by the owner -- "base IV for BN4 and
u96 drop too much. not intuitive" -- and 967a3c5 shipped the dropout as a
DISCLOSURE instead (legs_dropped, weight_surviving, weight_intended,
methods_surviving, single_method). So the leg still drops; this stops a dropped
leg from inverting the scenario set, and the gate record names the composition
change that caused it rather than leaving the clamp to look like an unexplained
edit to a published number. composition is published per scenario with legs_voted,
n_legs, single_method, legs_lost_vs_base and weight_lost_vs_base, which answers
the owner's step 1 ("check if the inversion is driven by method dropouts /
composition gain") with data: a dropout-driven inversion shows weight_lost_vs_base
near the surviving leg's weight beside single_method true, and an inversion from
genuinely disordered inputs shows zero. _voted_legs reads effective_weights and
NOT methods_used, because methods_used is built from raw profile rows and on this
fixture names 'DCF' in base and 'EV/EBITDA' in bear while neither carried any
weight at all -- reading it would report n_legs 3 and legs_lost_vs_base [] on the
exact fixture the invariant was written for.

BLAST RADIUS, MEASURED ONE SUBPROCESS PER FIXTURE ACROSS ALL 14 (a shared process
leaks ~ten process-lifetime caches and has previously reported BN4_SI at +26.54%
where the true figure is +0.00%). EXACTLY ONE VIOLATION: BN4_SI, bear > base. NO
base > bull ANYWHERE, so the bull half of the invariant ships implemented but
unexercised against a real run; its only coverage is synthetic and
TestTheBullHalf says so rather than letting a green suite imply otherwise.
Thirteen fixtures replay byte-identical.

## 2026-09-18T14:19:27+00:00

- regenerated at HEAD: `4ad14a7`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Phase 1.4 telemetry: quarterly balance-sheet overlay now records the size of the move it made (BALANCE_SHEET_QUARTERLY_STEP_CHANGE, applied: False, 25% owner-set threshold). Disclosure only -- no valuation moved.

## 2026-09-18T14:40:47+00:00

- regenerated at HEAD: `4ad14a7`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Phase 1.4 telemetry, applied: False. The quarterly balance-sheet overlay now records the size of the move it made, as GATE_BALANCE_SHEET_QUARTERLY_STEP_CHANGE / metric balance_sheet_quarterly_step_change, carrying the owner's six keys verbatim (flag, annual_net_cash, quarterly_net_cash, delta_ratio rounded to 4dp, source=quarterly_overlay_refresh, action=applied_quarterly_override) plus one addition that is mine and is disclosed as such in the source comment: currency_basis=source_currency_pre_fx, because both operands are computed before the downstream FX loop and a reader comparing them against a reported-currency disclosure would otherwise be off by the FX rate with nothing on the payload to say so. Threshold 0.25, owner-set 2026-09-18 replacing the plan's 15%; denominator max(abs(annual_net_cash), 1.0), the annual figure only, floored at one currency unit; comparison strictly greater than. This entry SUPERSEDES the terse 14:19:27 entry above it, which named no move set; the projections in it and in this one are identical. EXPECTED MOVES, NAMED BEFORE REGENERATING AND CONFIRMED BY AN INDEPENDENT NUMERIC DIFF OF THE WHOLE SNAPSHOT DOCUMENT: NUMERIC LEAVES THAT MOVED = 0. All fourteen base intrinsic values are byte-identical (02888_HK, 09988_HK 160.84, AAPL 219.8, BABA 193.13, BN4_SI, C38U_SI, COST 1324.57, D05_SI, FCX, MELI 5578.42, MU 293.14, SCHW, U96_SI 5.73, V 428.47) and no weight, method leg, wacc, fx_rate, net_debt, shares_outstanding or 12m target moved anywhere. NON-NUMERIC FIELDS CHANGED = 35, on EIGHT fixtures only (09988_HK, AAPL, BABA, COST, MELI, MU, U96_SI, V), four fields each: gate_metrics gains 'balance_sheet_quarterly_step_change', and scenarios.bear.forward_flags / scenarios.base.forward_flags / scenarios.bull.forward_flags each gain one prose line. The three scenario lists move together because the lift appends to ticker_forward_flags, which the scenario loop copies per scenario -- that is the same channel the existing balance-sheet overlay prose already travels on, so the flag inherits an established path rather than opening one. The remaining six fixtures (02888_HK, BN4_SI, C38U_SI, D05_SI, FCX, SCHW) are quiet because their replayed annual and quarterly net cash differ by less than 25% or the overlay did not substitute a period. WHY A PURE applied:False FLAG STILL MOVES THE BASELINE: golden_replay.py:419-426 projects gate_evaluations down to sorted METRIC NAMES (gate_metrics) rather than snapshotting payloads, so any new gate -- including one that changes no number -- adds a name to the projection. That is a known property of the projection, not evidence of a valuation move, and the numeric diff above is what rules the latter out. CALIBRATION FINDING, RECORDED HERE RATHER THAN TUNED AROUND: the flag fires on 8 of 14 fixtures (57%) with delta_ratio min/median/max 0.4620 / 0.6416 / 4.9521. A dedicated probe (scratchpad/probe_stepchange_golden.py, one subprocess per fixture, PROBE_RC=0) was written because the golden diff cannot answer whether those are real moves -- the projection carries a gate's NAME and never its MAGNITUDE. It found 0 of 8 firings had a zero annual base, so none is a trivial firing off the max(abs(annual), 1.0) denominator floor; every one is a genuine >25% net-cash move. The reason the rate is nonetheless high is that the comparison is NOT quarter-over-quarter: it spans annual-year-end to latest-quarter, which is up to NINE MONTHS (AAPL 2025-09-27 to 2026-06-27, MU 2025-08-28 to 2026-05-28, V 2025-09-30 to 2026-06-30, COST 2025-08-31 to 2026-05-10) against six months for MELI and U96_SI and three for 09988_HK and BABA. The owner's stated rationale for 25% was to clear standard quarterly working-capital drift, which is a one-quarter concept. Left as the owner set it: the threshold is theirs, the record carries delta_ratio so the size of every move is visible, and a disclosure-only flag that fires on most runs still delivers exactly what it was asked for. Whether 57% is the intent, or whether the ratio should be normalised per elapsed quarter, is an owner decision and is not made here. ALSO IN THIS BASELINE, PRODUCING ZERO MOVES BY CONSTRUCTION: the Phase 1.4 provider half -- HK short_term_investments aggregated from four EastMoney labels, SG short_term_investments by corrected precedence with a coherence guard, the cash/cash_and_equivalents alias, and net_debt derivation where yfinance reports nothing. Golden fixtures record at the FMP HTTP layer only (raw/calls.json carries no AKShare and no yfinance targets), so during replay try_fmp succeeds and the HK/SG fallbacks never execute. Verified by measurement, not by argument: the overlay itself DOES run in replay because search_line_items(period='quarterly') resolves through the recorded _fmp_get. No Phase 1.4 provider figure is pinned by this baseline; tests/test_phase14_balance_sheet_fallbacks_0918.py (55 tests) pins them structurally and against the measured live tables instead.

## 2026-09-18T19:01:31+00:00

- regenerated at HEAD: `15d4e08`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner ruling 2026-09-19 on the step-change telemetry, verbatim: "Adjust the step-change flag threshold from 0.25 to 0.50 (50%) when period_delta_days > 180 (or leave it at 0.50 globally for the annual-to-quarterly comparison). Keep it strictly as telemetry-only (applied: False) as designed." The CONDITIONAL shipped rather than the parenthetical global alternative, and that choice is mine and is recorded as mine in the source comment: a genuine 91-day year-end-to-Q1 comparison keeps the tighter 0.25 and stays sensitive, while the multi-quarter case is the one that needs the wider band. 180 itself is not "> 180", so a 180-day gap stays strict; both operators are pinned by test.

WHY THE RULING WAS MADE, MEASURED NOT ARGUED. At a flat 0.25 the flag fired on 8 of the 8 golden fixtures whose quarterly overlay applied -- a 100% firing rate, so the flag carried no information. The cause was neither structural moves nor the max(abs(annual_net_cash), 1.0) denominator floor (zero-base firings: 0 of 8, so reading (b) from the earlier audit is refuted). It is temporal: this overlay does not compare one quarter against the previous one, it compares the ANNUAL year end against the latest reported quarter, and across those fixtures the two are 91 to 273 days apart (AAPL 2025-09-27 -> 2026-06-27 = 273, MU and V also 273, COST 252, MELI and U96_SI 181, 09988_HK and BABA 91). Three quarters of balance-sheet drift is not a step change, it is a baseline the annual figure simply predates.

EXPECTED MOVES, NAMED BEFORE REGENERATING AND CONFIRMED AFTERWARD BY AN INDEPENDENT KEY-BY-KEY DIFF OF THE WHOLE SNAPSHOT DOCUMENT (scratchpad/diff_golden_snapshots.py, 14 fixtures and 3192 projection keys compared): NUMERIC LEAVES THAT MOVED = 0, and total changed keys = 7, of which 3 are _meta bookkeeping (generated_at, reason, regenerated_at_commit, which move on every regeneration by construction) and 4 are the MELI leaves named below. The other 13 fixtures are byte-identical, which also confirms that the industry-map change shipped alongside this one is golden-neutral: none of the names it re-routes is a golden fixture. All fourteen base intrinsic values are byte-identical and no weight, method leg, wacc, fx_rate, net_debt, shares_outstanding, gate metric on any other fixture, or 12m target moved anywhere. This is a disclosure-only flag: applied stays False, neither threshold aborts the overlay or reverts to stale annual data, and the denominator stays exactly max(abs(a_net_cash), 1.0) -- the annual figure alone, floored at one currency unit, with no second materiality floor added.

NON-NUMERIC LEAVES CHANGED = 4, ON ONE FIXTURE ONLY: MELI. (1) projection.gate_metrics LOSES 'balance_sheet_quarterly_step_change'; (2) projection.scenarios.base.forward_flags, (3) .bear.forward_flags and (4) .bull.forward_flags each LOSE the single step-change prose line. The three scenario lists move together because the lift appends to ticker_forward_flags, which the scenario loop copies per scenario -- the same channel the balance-sheet overlay prose already travels on.

WHY MELI AND ONLY MELI, from the measured ratio of every applied overlay rather than from a guess: MELI's net cash moves from -5.093bn at the 2025-12-31 year end to -7.446bn at 2026-06-30 -- the position got worse by 2.353bn, it did not improve -- a ratio of 0.4620 over a 181-day gap. It is the ONLY one of the eight that sits between the two thresholds, so it is the only one the ruling silences. Those two figures are corroborated by two independent sources that agree: the probe reconstructs them by calling _net_debt_net_of_investments itself (annual_net_cash -5093000000.0, quarterly_net_cash -7446000000.0), and the engine independently formatted "net cash -5.1bn at the 2025-12-31 year end -> -7.4bn at 2026-06-30 (+46%)" into MELI's forward_flags in the snapshot this regeneration replaces. That agreement matters more than it looks, because MELI is the one row where the probe's self-check against the engine's own record CANNOT run -- the engine writes no record when the flag does not fire -- so the reconstruction of a quiet overlay's ratio is otherwise unverified. The other seven clear 0.50 and still fire: 09988_HK 0.6401 (91-day gap, so it is measured against the STRICT 0.25 and the ruling never touched it), AAPL 0.6202 (273), BABA 0.6416 (91, strict, untouched), COST 1.3235 (252), MU 4.9521 (273), U96_SI 0.6309 (181), V 1.2920 (273). The remaining six fixtures (02888_HK, BN4_SI, C38U_SI, D05_SI, FCX, SCHW) are quiet because their overlay did not substitute a period.

THE INSTRUMENT, AND WHY ITS QUIET-ROW NUMBER IS TRUSTWORTHY. scratchpad/probe_stepchange_golden.py replays each fixture in its own subprocess (a shared process leaks ~ten process-lifetime caches and has previously reported BN4_SI at +26.54% where the truth is +0.00%). It was extended for this ruling to reconstruct delta_ratio for overlays that did NOT fire, which is the case whose ratio is otherwise invisible -- "MELI dropped out" is not a verified claim unless the number that dropped out is measured. The reconstruction calls the same _net_debt_net_of_investments the engine does, on the row before and after the field copy, and then checks itself against the engine's own published record on every fixture that fired: recon_matches_engine=True on 7 of 7. It also asserts the engine's fired set equals the resolved-threshold prediction (both ['09988.HK','AAPL','BABA','COST','MU','U96.SI','V']) and fails if the ruling GAINED any firing, which a strictly looser threshold cannot do. Result: would fire at a flat 0.25 = 8, fires at the resolved threshold = 7, dropped = [MELI], gained = [], zero-base firings = 0, all eight replays rc=0, PROBE_RC=0.

WHAT DELIBERATELY DID NOT MOVE, AND WHY THAT IS A DECISION RATHER THAN AN OMISSION. The ticker_forward_flags prose line the lift appends was left BYTE-IDENTICAL. It never named a threshold -- it reports the two net-cash figures, the ratio, "source ccy pre-FX", and "quarterly override APPLIED, disclosure only, no gate fired" -- so there was no stale number in it to correct, and the only reason to touch it would have been to add the resolved threshold. That was measured and rejected: golden_replay.py projects scenarios through _SCENARIO_KEYS, which INCLUDES 'forward_flags', so editing that sentence would have moved golden leaves on all seven surviving fixtures instead of one and blown past this named move set, for a number that is already carried where a reader of the audit payload can see it. For MELI the line now disappears entirely rather than changing wording, because the append sits inside the `if _bs_step:` branch and no record is written when the ratio does not clear the resolved threshold -- which is exactly the move named above.

WHAT THE GATE PAYLOAD GAINED AT ZERO BASELINE COST. The record gained two keys, period_delta_days and threshold_used, and its basis prose now interpolates the RESOLVED threshold ("above the {_th_used:.0%} structural step-change threshold") instead of hardcoding 25%, which under the conditional would have become an outright false statement in a published payload the first time a wide gap applied. golden_replay.py projects gate_evaluations down to sorted metric NAMES, so basis, raw_input_path_a, gated_output_path_b and both new keys are golden-invisible: the payload became self-describing without moving this baseline. period_delta_days and threshold_used are MY additions, not among the owner's six keys, and are disclosed as such in the source comment and in the tests: without threshold_used a reader sees delta_ratio 0.4620 and cannot tell whether it fired against 0.25 or was measured against 0.50 and dropped, and period_delta_days is the input that chose it, so the choice is auditable from the record rather than inferred from source. currency_basis remains the earlier disclosed seventh key; the owner's six keep their exact names and values. On an unparseable period the helper returns None and the caller falls back to the STRICTER 0.25 -- also mine, and the safe direction for a disclosure-only flag, since over-reporting ordinary drift is recoverable and silently dropping a structural move is not. That fallback is pinned by test, including that the overlay still applied, so the test cannot pass vacuously against the staleness guard.

This entry supersedes nothing: the 2026-09-18T14:40:47 entry above records the flag's introduction at a flat 0.25 and remains the correct history of that change. tests/golden/CHANGELOG.md is append-only.

## 2026-09-19T05:18:57+00:00

- regenerated at HEAD: `84ffe2a`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: T-1 backward gate dated to the financials it values, pinned as structured data; projecting DCF legs bucketed as DCF. (1) _run_backward_gate took its benchmark price from run date minus 365 days while valuing series[-2], the previous fiscal year - up to ~18 months apart (LULU: FY2025 ended 2025-02-02 at 414.20, benchmark read 169.62 on 2025-09-19, published as a 170% calibration error; across 61 scored prod runs 16 verdicts were mis-stated, 2 false alarms and 14 masked). The benchmark is now the last close on or before the T-1 fiscal period end, fetched in ONE window that also covers the close 365 days later for a new forward score (T-1 model vs T-1 market price, each against the later close; observation only, the flag does not read it). Fixture change: the old 15-day price window call is replaced in all 14 calls.json by the new window (historical closes, fetched live, every row dated before the fixture end_date). Projection change: calibration_record added to _DICT_KEYS, so every fixture gains calibration_record.* leaves. On the new benchmark: fired 02888_HK 09988_HK AAPL BABA FCX MELI MU U96_SI V; passed BN4_SI C38U_SI COST D05_SI SCHW. (3) DCF (5-yr), DCF (LTG), Rev DCF (GMV), Rev DCF moved into _DCF_FAMILY_NAMES so the blend stops applying the sentiment composite to them; no basket profile carries these legs, so NO projection field outside calibration_record moves on any of the 14 names (diffed before regenerating: zero non-calibration moves).

## 2026-09-19T06:28:24+00:00

- regenerated at HEAD: `4f2062f`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Two-tier valuation (owner decision 2026-09-19). Tier 1: fundamental IV = DCF + peer-median multiples, the quality x risk x commodity composite no longer multiplies the IV (composite_applied -> 1.0 everywhere). Tier 2: one 12m target rule for every name = spot + capture x (IV_premium - spot), capture unchanged (20-35%, +15pp unanimous), IV_premium = IV with the composite applied to the multiples leg only as a premium bounded by the peer interquartile range of the anchor multiple (fixtures carry no quartiles, so premium = 1.0x here). Forward-multiple / SOTP / normalised convergence / bank P/B / REIT P/FFO targets are kept as pt_bridge.cross_checks; the divergence guard and IV band are skipped under the unified rule. Unweighted legs published as cross_check_methods. Named moves (base IV; base 12m): COST 1324.57->816.88 (composite 1.78); MELI 5578.42->4007.19 (1.85); MU 293.14->182.97 (1.63); 02888_HK 284.38->258.53 (1.10); D05_SI 47.89->43.53 (1.10); 09988_HK 160.84->156.06, BABA 193.13->187.48 (1.036); BN4_SI 5.20->5.90 (0.88 discount removed). IV unchanged where composite was 1.0: AAPL C38U_SI FCX SCHW U96_SI V. Targets now lie between spot and IV on every name: FCX 24.89->48.02 (was below its own IV 26.69), SCHW 44.41->96.46 (IV 75.41), AAPL 257.66->275.57, C38U_SI 1.93->2.10, D05_SI 53.55->59.59, MU 439.71->555.29, 09988_HK 108.49->131.13, COST 1112.96->871.79, MELI 3141.26->2591.33, 02888_HK 257.69->240.64, BABA 151.25->148.43, BN4_SI 8.15->8.50; U96_SI and V unchanged.

## 2026-09-19T07:17:08+00:00

- regenerated at HEAD: `fdac4db`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Peer-bounded 12m premium applies leg by leg to peer-multiple legs only (EV/EBITDA, P/E, EV/Revenue, P/B families and their forward variants), never to DCF or SOTP legs. A sum-of-the-parts already prices each segment at its own multiple: on 09618.HK (prod 2026-09-19 07:07) SOTP (analyst) is 77% of the blend and a 0.825x consolidated EV/EBITDA discount on it pulled the base target from HK$151 to HK$135. Fixtures carry no peer quartiles (premium 1.0x), so the only projection move is the 12m_pt_method label ('multiples leg' -> 'peer-multiple legs') on all 14 names; no numeric leaf moves.

## 2026-09-19T08:07:19+00:00

- regenerated at HEAD: `a2bbf35`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Composite retired (owner decision 2026-09-19): the quality x risk x commodity composite, its KPI bands, the z-score engine, the composite audit bridge and the 12m peer-bounded premium are removed from backend and frontend. No numeric valuation leaf moves on any of the 14 names: the IV already carried no composite (two-tier), and fixtures carry no peer quartiles so the premium was 1.0x. Projection changes, all structural: removed composite_bridge.* (380 leaves), scenarios.*.intrinsic_value_pre_composite / composite_applied / iv_multi_post (42 each); added pt_bridge.* (spot, capture, per-scenario IV and target, cross-check recipes) and scenarios.*.cross_check_methods; 12m_pt_method label drops the premium clause on all 14; gate_metrics loses composite_multiplier on 09988_HK, BABA, BN4_SI, U96_SI (GATE_DETERMINISTIC_KPI_PRECEDENCE recorded the composite as its decision variable and was retired with it; the deterministic KPI overrides themselves are unchanged).

## 2026-09-19T10:31:17+00:00

- regenerated at HEAD: `1dcbe42`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: DCF-family parity (owner-approved 2026-09-19). (a) Every DCF-family leg (DCF (FCF+), NRR-adj DCF, DCF (LTG), DCF (5-yr), ...) now projects with the core DCF's context -- growth fade/decay schedule, staged WACC, scenario margin delta -- instead of growth_base flat for ten years. Only live mover in the basket: MELI (Hyper-Growth Platform, 15%/yr decay), DCF (FCF+) leg in all three scenarios; IV bear/base/bull 3531.09/4007.19/4427.40 -> 2375.97/3109.89/3601.18, base 12m target 2591.33 -> 2277.27. Every other name's IV and target is unchanged (no other weighted DCF-family leg outside the core DCF). (b) The T-1 methodology backtest now uses the live margin basis (owner earnings when SBC is disclosed in >=3 years, outlier-filtered mean, OE<=0 fallback) and the live growth schedule, recorded as calibration_record.fcf_margin_basis / fcf_margin_t1 / growth_t1 / growth_schedule. T-1 IV moves: MELI 9890.4 -> 4127.4 (still fired), MU 153.8 -> 86.7, U96_SI 8.84 -> 5.60 (now passes against 5.52), AAPL 152.8 -> 151.9, COST 680.9 -> 669.5, FCX 21.9 -> 21.4, V 378.9 -> 382.8; other names unchanged. The cash-conversion gate stays observation-only: on payment-float hybrids it went 1 helped / 3 false alarms in 5 firings.

## 2026-09-19T11:12:18+00:00

- regenerated at HEAD: `7e2dbec`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Excel export instrumentation, no valuation move. multiples_used.fields.* gains 'key' and 'exchange' (the comps basket each live peer multiple came from, so the workbook can list its named members) on the six fixtures whose peers resolve from live HK/SG comps: 02888_HK, 09988_HK, BN4_SI, C38U_SI, D05_SI (and none on static/dynamic US tables). No existing leaf changes on any of the 14 names; IVs, targets, legs and weights are byte-identical. New per-run fields (leg_inputs, financials_used, wacc_build incl. base_breakdown) are not in the projection.

## 2026-09-19T17:16:41+00:00

- regenerated at HEAD: `de1c900`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 1 oil, gas & coal (owner-approved 2026-09-20): new Integrated Oil & Gas, Midstream / Pipelines, Refining & Marketing (mid-cycle anchor + 0.20 forward leg), Oilfield Services & Drilling and Coal profiles; Upstream re-anchored on EV/OCF; EV/OCF comps field; scoped industry routing for the seven oil, gas & coal industries. No fixture is in scope (FCX is Copper, U96.SI Diversified Utilities): only param_version, the hash of the profile constants, changes. Also: replay now serves each fixture's regional comps from tests/fixtures/golden/<name>/comps.json (frozen from this baseline's multiples_used) instead of the local regional_comps table, which moved every fixture's peer multiples when the local store was refreshed.

## 2026-09-20T02:23:19+00:00

- regenerated at HEAD: `a686085`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Methodology backtest judged by its outcome (owner, 2026-09-20): where a 12-month outcome has matured it decides the status -- model closer or level = passed, market closer = fired -- and the T-1 gap is still reported. The gate already computed the outcome and ignored it: on the Wave 1 sample label and outcome disagreed 4 times in 7 (PetroChina 59% gap but model closer 15% vs 27%; Valero 61% but level; SLB passed at 24% having been wrong at 24% vs 0%). Only calibration_record.status moves, on 5 fixtures; no valuation leaf changes. Also adds Offshore Marine & Resources (SG) to the growth-convergence fade (Seatrium's T-1 backtest projected a 70.5% one-year consensus rate flat for ten years: S$64.56 against a S$2.07 price, now S$4.27); no fixture carries that profile.

## 2026-09-20T03:36:18+00:00

- regenerated at HEAD: `0953e22`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: multiples_used now carries no_peer_multiples, which states that a valuation had no comparable set at all rather than leaving all_static:false to be misread over an empty field set. Values unchanged; the key is additive.

## 2026-09-20T14:09:41+00:00

- regenerated at HEAD: `a2e6db4`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Refiner audit (owner, 2026-09-20), four changes: (1) valuations divide by the CURRENT share count scaled by the filing's diluted/basic ratio, not the trailing weighted-average diluted count -- Valero was dividing by 309.0mn against 287.9mn outstanding; (2) the FCF Yield leg on a cyclical profile uses the same 5y normalisation as the EV/EBITDA and P/E legs instead of raw TTM; (3) segment SOTP identifies the business and prices it on owner-set through-cycle EV/EBITDA bands, with segment EBITDA reconciled to the company's normalised EBITDA -- it previously multiplied segment REVENUE by a multiple keyed off the segment's NAME, valuing Marathon's refining arm as ADVERTISING at 6.5x revenue; (4) accounting lines such as 'Consolidation, Eliminations' are no longer valued as businesses. Share count moves every per-share leg, so every fixture moves.

## 2026-09-21T14:36:31+00:00

- regenerated at HEAD: `714b36c`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 2: owner-confirmed method tables for Regulated Utility, Merchant Power and IPP plus the new Clean Tech / Power Equipment OEM profile change the profile-weights digest in param_version; no valuation leaf moved on any fixture

## 2026-09-21T16:29:55+00:00

- regenerated at HEAD: `c9f0499`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Backlog-Gated Long Cycle profile added (owner 2026-09-22): the profile-weights digest in param_version changes on every fixture; no valuation leaf moved

## 2026-09-22T15:36:42+00:00

- regenerated at HEAD: `871feb8`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 3 (owner framework 2026-09-22): Aerospace & Defense split into seven profiles and the SG aerospace table rebuilt; the profile-weights digest in param_version changes on every fixture; no valuation leaf moved

## 2026-09-22T15:52:03+00:00

- regenerated at HEAD: `871feb8`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 3 (owner framework 2026-09-22): Aerospace & Defense split into seven profiles, the SG aerospace table rebuilt with DCF as anchor; the profile-weights digest in param_version changes on every fixture; no valuation leaf moved

## 2026-09-22T23:31:04+00:00

- regenerated at HEAD: `24f6456`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner rules 1-3 (2026-09-23): Defense Tech & Space's projection leg renamed Rev DCF (Target Margin); the profile-weights digest in param_version changes on every fixture; no valuation leaf moved

## 2026-09-26T06:51:15+00:00

- regenerated at HEAD: `af9f1e1`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner change set 2026-09-26: SOTP (analyst) is a profile method read from owner-accepted inputs only; the 3.0 promotion, snapshot attach and segment-note promotion retired; China Internet Platform profile (DCF .30 anchor, SOTP .35, EV/EBITDA (norm) .20, P/E (norm) .15) takes BABA/09988.HK, both fixtures re-recorded; the profile-weights digest in param_version moves on every other fixture with no valuation leaf moved

## 2026-09-26T13:02:23+00:00

- regenerated at HEAD: `a217a82`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 4 (owner, 2026-09-26): COST pinned to Membership / Subscription Retail, shipped with the Discount Stores row it shares with WMT; fixture re-recorded on the pin against a review-cleared archive; 819.32 -> 525.00; no other fixture moved

## 2026-09-26T13:53:21+00:00

- regenerated at HEAD: `5306d5b`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner remediation 2026-09-26: one equity bridge (minority interest and preferred deducted on the DCF family and the analyst SOTP as on the EV legs); DDM at cost of equity with a dividend coverage cap; country premium is the owner's TOTAL, zero for China and Hong Kong (the HK table's embedded 150bps removed); EV/EBITDAR renamed EV/EBITDA so airlines join the mid-cycle swap; trading vs statement currency in the payload. Delta report docs/delta_report_2026-09-26.md

## 2026-09-26T14:01:56+00:00

- regenerated at HEAD: `5306d5b`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner remediation 2026-09-26 (continued): COST fixture re-recorded because the Membership / Subscription Retail method list changed with the EV/EBITDAR rename; same engine as the rest of this regeneration

## 2026-09-26T14:45:07+00:00

- regenerated at HEAD: `8ab17de`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 5 (owner spec, 2026-09-26): Commercial Biotech profile added (Biopharma), health labels into routing scope with two new rows, pins for the devices, CDMO, pharma and provider names; the profile-weights digest in param_version moves on every fixture, no valuation leaf moves (no health name in the golden basket)

## 2026-09-26T15:32:53+00:00

- regenerated at HEAD: `a8b778c`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 5 refinements (owner, 2026-09-26): Surgical Robotics / Capital Systems profile (PROPOSED) added, Commercial Biotech declares forward_pe_sanity, Managed Care declares structural_flags, Medical - Distribution row in scope; the constants/profile digest in param_version moves on every fixture, no valuation leaf moves (no health name in the golden basket)

## 2026-09-27T00:22:42+00:00

- regenerated at HEAD: `dab81e1`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 6 financials (owner decisions, 2026-09-27): bank calibration re-derived from the 2026-09-26 cohorts and accepted as PROPOSED constants -- Money Center Bank p_tbv 1.4->2.2, pe 12->14.2, CoE 10.0%->9.3% moves 02888.HK 256.74->287.71; Money Center Bank (SG) p_tbv 2.0->1.9, pe 13->12.3 moves D05.SI 43.53->43.21; every other fixture moves only on the profile digest (three new Financials profiles, life/alt/holdco re-specified, eleven labels into scope)

## 2026-09-27T06:13:15+00:00

- regenerated at HEAD: `a37f8c0`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 7 technology and communications (owner decisions 2026-09-27; decision 2 = alternative): the static tech multiple table is a fallback behind the live cohort (AAPL EV/EBITDA leg 208.36->170.59 on the live Consumer Electronics cohort, IV 224.55->209.44); the growth premium is an absolute spread 1 + 2.5x(g - cohort g) capped 0.85-1.30 for every profile (02888.HK 287.71->288.95 and D05.SI 43.21->44.44 lift off the 0.65-0.79 ratio penalty to the 0.85 floor; SCHW 76.50->72.28 and COST 525.00->514.36 lose part of a ratio premium); NTM forward multiples on by default; the peak-consensus trigger is the Cyclical_Peak_Consensus regime flag (MU trace only, IV 182.26 unchanged); the ratio ladder compares revenue in USD; fourteen labels into routing scope with four new profiles -- every other fixture moves only on the constants digest

## 2026-09-27T06:38:03+00:00

- regenerated at HEAD: `a37f8c0b`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 7 technology and communications (owner decisions 2026-09-27; decision 2 = alternative): the static tech multiple table is a fallback behind the live cohort, and for Hyperscaler, Mature SaaS and Mature Platform the live cohort is the curated basket the table was re-derived from (AAPL EV/EBITDA leg on the six-name hyperscaler basket, IV 224.55->203.56); the growth premium is an absolute spread 1 + 2.5x(g - cohort g) capped 0.85-1.30 for every profile (02888.HK 287.71->288.95 and D05.SI 43.21->44.44 lift off the 0.65-0.79 ratio penalty to the 0.85 floor; SCHW 76.50->72.28 and COST 525.00->514.36 lose part of a ratio premium; V 451.18->444.53); NTM forward multiples on by default; the peak-consensus trigger is the Cyclical_Peak_Consensus regime flag (MU trace only, IV 182.26 unchanged); the ratio ladder compares revenue in USD; fourteen labels into routing scope with four new profiles -- every other fixture moves only on the constants digest

## 2026-09-27T08:25:58+00:00

- regenerated at HEAD: `ea69fede`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 8 real estate (owner decisions 2026-09-27, all seven; decision 3 = live cap rate and nav kind): the REIT NAV leg reads the live cohort's implied cap rate ahead of the sub-type table (C38U.SI S-REIT NAV leg on the SES REIT - Retail cohort 5.45% against the 6.5% default, IV 1.81->1.74); the sub-type table re-derived (healthcare 5.1%, retail 6.9%, office 6.5%, residential 6.4%, hospitality 9.1%, tower 5.1%); sub-type by label and pin; twelve labels into routing scope with four new property profiles and the owner's equity directory as pins; GATE_DISTRESSED_DEVELOPER; nav input kind -- every other fixture moves only on the constants digest

## 2026-09-27T09:30:19+00:00

- regenerated at HEAD: `35af44b2`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 8 amendment (owner, 2026-09-27, Option A): Real Estate Asset Manager (SG) reads the review-gated sotp input through SOTP (analyst) in place of the hand-typed published table the ticker never had, with the weight rolling into P/E (norm) until accepted; no fixture is on the profile, every fixture moves only on the constants digest

## 2026-09-27T10:36:10+00:00

- regenerated at HEAD: `3da3c337`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 8b step 1 (owner decision B, 2026-09-27): clean cash NOI = revenue - cost of revenue on the REIT and landlord NAV legs, EBITDA only as the fallback where cost of revenue is missing; C38U.SI's S-REIT NAV leg moves on the cleaner NOI (IV 1.74 -> 1.76); every other fixture moves only on the constants digest

## 2026-09-27T11:09:51+00:00

- regenerated at HEAD: `5a005ccd`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 8b step 3 (owner decision A, 2026-09-27): passive REIT profile at NAV .60 / P/FFO .40, the REIT (Specialty / OpCo) profile for the eight operating and infrastructure REITs on the live eight-name P/FFO basket, the p_ffo comps field; no fixture is on either profile, every fixture moves only on the constants digest

## 2026-09-27T11:59:24+00:00

- regenerated at HEAD: `1c288cf7`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 8c (owner verdicts, 2026-09-27): NOI rule V2 -- clean NOI only where EBITDA is not positive or under half of clean NOI, EBITDA otherwise (C38U.SI's S-REIT NAV leg returns to the EBITDA basis, IV 1.76 -> 1.74); the P/NAV read off the curated HK landlord basket and the sector rung for thin cohorts; a computed NAV inside the band stands over a published one; the REIT quality gate on FFO over invested capital with the REIT_Multiple_Outlier flag; developers on the solvent-peer P/B cluster around their own multiple -- every other fixture moves only on the constants digest

## 2026-09-27T13:15:03+00:00

- regenerated at HEAD: `c5a7dbd6`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 9 industrials, materials, metals, transport (owner, 2026-09-27): FCX re-pinned Mining (Major) -> Base Metals (EV/EBITDA (norm) .50, reserve NAV .30 rolling into the normalised leg until accepted, EV/OCF .20) and BN4.SI re-pinned Conglomerate / Industrial (SG) -> Asian Holding Company (Look-Through) (SOTP (analyst) .60 rolling into P/B until accepted, P/B .25, DDM .15); both fixtures re-recorded at their 2026-09-16 end date because their recorded calls were keyed on the old profiles (FCX 24.31 -> 68.06, BN4.SI 5.90 -> 10.40); note the replay prices FCX's normalised leg on the plain Copper cohort (12.5x) where a live run reads the dynamic through-cycle multiple (7.4x, live IV 39.27) -- a pre-existing harness gap on every normalised leg; every other fixture moves only on the constants digest

## 2026-09-27T15:11:03+00:00

- regenerated at HEAD: `19468819`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: 14 unrouted profiles removed (owner, 2026-09-27): EM Bank (Premium), Neo/Challenger, EPC Contractor, Animal Health, Medical Devices, the Biopharma copy of Managed Care, Payment Processors, OSAT / Packaging, Pre-Revenue Tech, Early Platform, High-Growth Tech / AI, Levered Subscription, Stable Growth and Backlog-Gated Long Cycle with its gate and constants block; no fixture sits on any of them, so only the constants digest in param_version moves

## 2026-09-27T16:03:28+00:00

- regenerated at HEAD: `a064e86a`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Wave 10 (owner, 2026-09-27, decisions 1-7): seventeen out-of-scope labels enter routing_scope with ten new profiles, Traditional Retail re-specified, pins ahead of scope (MELI, SE, Li Ning, Ferrari, GPC, Haleon, JD Health, three biotechs, the Travel & Dining re-pins, the cruise lines, Hengrui, Zoetis) and five-name baskets; no fixture's valuation moves -- the constants/profile digest in param_version moves on every fixture, BABA and 09988.HK record the Specialty Retail row firing before their China Internet Platform pin wins, and MELI's winner is now its pin (same Hyper-Growth Platform profile)

## 2026-09-27T16:24:26+00:00

- regenerated at HEAD: `d442a7c1`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: China Internet Platform prices its relative legs on a curated China internet basket instead of FMP's Specialty Retail label (owner, 2026-09-28: Alibaba is not specialty retail). BABA base IV 166.74 -> 134.23 (the US label cohort had priced its normalised legs at 20.8x P/E / 14.1x EV/EBITDA against the peers' 15.6x / 10.4x; 12m target 138.24 -> 118.31); 09988.HK 129.26 -> 132.14 (P/E (norm) leg 92.25 -> 79.53 on the HK basket, the other relative legs re-priced on the same peers). Every other fixture unchanged.

## 2026-10-03T09:45:39+00:00

- regenerated at HEAD: `395350f4`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner, 2026-10-03 (SBUX review, A2): the DCF cash flow is unlevered owner-earnings FCF = EBIT x (1 - tax) + D&A - capex + change in working capital - SBC cost, averaged as before. The levered FCF (after interest) discounted at WACC less net debt counted the debt twice; the move is the after-tax interest add-back plus the working-capital and capex re-statement per fixture. Names whose statements lack EBIT, D&A or capex for three years keep the levered basis.

## 2026-10-03T09:48:59+00:00

- regenerated at HEAD: `395350f4`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner, 2026-10-03 (SBUX review, A2): the DCF cash flow is unlevered owner-earnings FCF = owner-earnings FCF + after-tax interest (the effective rate on pre-tax profit, bounded 10-35%, else 21%). The levered FCF (after interest) discounted at WACC less net debt counted the debt twice. Balance-sheet intermediaries (Banks, Insurance, Fee financials) keep the levered basis: their interest is cost of goods. The move per fixture is the after-tax interest add-back on the margin base.

## 2026-10-03T09:55:15+00:00

- regenerated at HEAD: `395350f4`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner, 2026-10-03 (SBUX review, A2): the DCF cash flow is unlevered owner-earnings FCF = owner-earnings FCF + after-tax interest (the effective rate on pre-tax profit, bounded 10-35%, else 21%). The levered FCF (after interest) discounted at WACC less net debt counted the debt twice. Balance-sheet intermediaries (Banks, Insurance, Fee financials) keep the levered basis: their interest is cost of goods. The move per fixture is the after-tax interest add-back on the margin base.

## 2026-10-03T09:58:46+00:00

- regenerated at HEAD: `395350f4`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner, 2026-10-03 (SBUX review, A2): the DCF cash flow is unlevered owner-earnings FCF = owner-earnings FCF + after-tax interest (effective rate on pre-tax profit, bounded 10-35%, else 21%). The levered FCF (after interest) discounted at WACC less net debt counted the debt twice. Balance-sheet intermediaries (Banks, Insurance, Fee financials) and the property family (NAV / P/B / AFFO legs) keep the levered basis. The move per fixture is the after-tax interest add-back on the margin base.

## 2026-10-03T10:14:36+00:00

- regenerated at HEAD: `395350f4`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner, 2026-10-03 (SBUX review, A2): flag wording only - the unlevered-basis flag now states the actual formula (owner-earnings FCF + after-tax interest); no value moves

## 2026-10-03T13:35:04+00:00

- regenerated at HEAD: `95547ab7`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner, 2026-10-03 (steps two and three): flag text only - every bank run now carries the earnings-and-capital model's flag (a cross-check beside the research ROE where no family guidance exists); no value moves (02888_HK, D05_SI, SCHW)

## 2026-10-03T13:37:58+00:00

- regenerated at HEAD: `50579381`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner, 2026-10-03 (steps two and three): flag text only - the bank model's cross-check flag; the model prices the legs only when management's family guidance built it, so no fixture value moves

## 2026-10-03T16:06:53+00:00

- regenerated at HEAD: `f07febf8`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: self-learning loop 6 (2026-10-04): the OE<=0 cascade writes a GATE_OE_CASCADE record; BN4.SI gains the metric name fcf_margin_base in gate_metrics, zero numeric leaves moved

## 2026-10-03T16:31:16+00:00

- regenerated at HEAD: `d32af66c`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: self-learning loops 3-4 (2026-10-04): pt_bridge gains capture_source ('rule' until a pt calibration is promoted); one new leaf on every fixture, zero numeric leaves moved

## 2026-10-04T05:41:11+00:00

- regenerated at HEAD: `6130d6e2`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: valuation fix plan Phase 1 (2026-10-04, owner D1-D8): dated mid-year DCF with flows after the balance-sheet date; one net-debt basis (US GAAP leases out, biotech treasury netted); interest income out of UFCF; core earnings strip non-operating gains; normalised NI at today's interest burden; latest-year trough never dropped from the base margin; scenario margin spread = sigma bounded by own history, WACC +/-50bp; market-leverage premium + CAPM band; subject excluded from its own peer medians; failed anchor -> DCF; capture_reason. Largest: BABA 145.08->125.44, 09988.HK 136.95->125.00 (FY26 investment-year trough now in the base margin)

## 2026-10-04T06:22:01+00:00

- regenerated at HEAD: `1d547d5c`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Phase 1 follow-up (2026-10-04, first production re-runs): operating_income is requested so core earnings can fire in production; only the ABNORMAL non-operating gap (vs the name's own prior-year median) is stripped, so recurring associate/investment income stays (U96.SI unchanged); a failed guidance-forecast cash-conversion check now caps UFCF at 1.20x net income. BABA 125.44->124.57, 09988.HK 125.00->123.68

## 2026-10-04T08:28:20+00:00

- regenerated at HEAD: `284888b5`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Phase 1b (2026-10-04, MOH / JD / D05 / 9988 reviews): two-stage growth (year-1 rate 5 years, straight line to terminal by year 10) for profiles with no schedule; recovery-discounted normalisation; guided-EPS-consistent margin when the margin endpoint conflicts; capex-cycle margin fade; SOTP holdco discount on segments and associates only; anchor fallback by family; peers frozen and zero-market-cap peers out; banks: Excess Capital rolled into the operating legs, GGM scenarios move ROE and CoE; managed care: regulated cash out, Forward P/E anchor, no DCF weight. D05.SI 44.44->46.75, BABA 124.57->104.84, 09988.HK 123.68->104.97, AAPL 195.20->180.62, V 446.95->415.22, COST 512.93->494.24

## 2026-10-04T08:41:30+00:00

- regenerated at HEAD: `284888b5`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Phase 1b follow-up (2026-10-04): the analyst SOTP keeps the broker convention (holdco discount on the whole NAV; Meituan reproduces GS HK$123), plan EN5 reverted; methods_unavailable no longer lists an add-on rolled out on purpose (Excess Capital). No value moved.

## 2026-10-04T09:11:50+00:00

- regenerated at HEAD: `340e8326`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner-accepted DBS payout (2026-10-04): the bank model's cross-check flag cites the accepted 80.1% total payout; no value moved

## 2026-10-04T14:00:40+00:00

- regenerated at HEAD: `31572727`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Visa/Vertex reviews (2026-10-04): forward legs on NTM (EV6), symmetric CAPM band holds risk-off/insider overlays within 1pp of CAPM (EV2; MELI 11.25->10.47%, U96 9.67->8.17%), immaterial insider selling ignored, payment networks unlevered (IV1)

## 2026-10-04T15:55:02+00:00

- regenerated at HEAD: `fd9cdf38`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner 2026-10-04: D8 scenario WACC shift removed (bear/bull one WACC; Vertex review: double counting); Payment Networks priced on the toll-road basket MA/AXP/SPGI/MCO/ICE/CME/MSCI (V base 417.90->327.31)

## 2026-10-05T00:54:49+00:00

- regenerated at HEAD: `a645151b`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner accepted Visa bridge_adjustments (2026-10-05): 1,880m as-converted shares (preferred inside the count), $363m uncovered litigation debt-like, FY2025 U.S. covered provision $2,210m added back (V base 327.31->336.94)

## 2026-10-06T14:46:44+00:00

- regenerated at HEAD: `aaeca05b`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner 2026-10-06 biopharma method selection: two new Biopharma profiles + Pre-approval Biotech legs (rNPV only); no golden fixture is a drug company -- param_version only, no value moved

## 2026-10-06T15:53:57+00:00

- regenerated at HEAD: `95692214`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Plan E23/E28 (owner, 2026-10-06): forward legs on forward peer multiples (EV/NTM revenue carried forward), the forward growth gap over peers (owner band 0.85-1.30) replaces the flat premium, EV/Revenue scaled by relative NTM EBITDA margin outside Tech, trailing EV/EBITDA priced on NTM when consensus allows; adjusted (non-GAAP) guided EPS no longer sets the GAAP margin or the share count. AAPL +1.3%, COST +0.7%, MELI +3.6%, V +1.2%

## 2026-10-06T16:12:05+00:00

- regenerated at HEAD: `e8b82edc`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner 2026-10-06: E1 windfall years out of normalised earnings (non-cyclicals), E25 consensus sets DCF years 1-2 above the revenue-scale tier for non-cyclicals (FY+1/FY0, FY+2/FY+1; CAGR-divergence rule applies), DDM rolls to DCF below a 2% yield. 09988_HK +1.4%, BABA +1.4%, MELI +17.6% (+44%/+28% consensus years)

## 2026-10-06T16:48:08+00:00

- regenerated at HEAD: `6b183b16`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Plan E32 (2026-10-06): pt_bridge carries the trailing dividend yield and each scenario's total return (price + yield); no value moved

## 2026-10-07T04:39:45+00:00

- regenerated at HEAD: `82422cb1`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: REGN review 3: curated baskets record named members_used (provenance only, IVs unchanged)

## 2026-10-07T14:47:47+00:00

- regenerated at HEAD: `9e8d9ce2`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Plan I2: Big Pharma profile prices the rNPV add-on (constants hash only, IVs unchanged)

## 2026-10-07T16:07:00+00:00

- regenerated at HEAD: `de03cdb8`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Local comps store refreshed 2026-10-07 23:30 by another process (data drift: AAPL, V, BABA, 09988 peer baskets; confirmed identical on pushed code de03cdb8) + additive batch-3 fields (reverse_dcf, leg_dispersion, guidance scope checks); no batch-3 IV change

## 2026-10-10T14:50:25+00:00

- regenerated at HEAD: `434eccf0`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: cross-sector audit batch A (2026-10-10): E6 forward legs with no forward peer multiple relabelled trailing (shadow Forward P/E / Fwd EV/EBIT rows on 02888.HK, D05.SI, SCHW, MELI, MU, C38U.SI, U96.SI; no weighted leg moved); golden replay now freezes every comps-store reader (curated / explicit baskets recorded into comps.json store_calls on 2026-10-10) and the local credit_ratings table, so a local store refresh no longer moves goldens -- AAPL 182.97->179.36, V 340.84->336.13 on the recorded curated baskets; V gains 715994a3's E8 unvalued-acquisition flag (never rebased)

## 2026-10-10T15:29:02+00:00

- regenerated at HEAD: `5d8680fc`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: cross-sector audit batch B (2026-10-10): E18 non-financial long-term investments count as cash unless a SOTP / NAV leg prices them (AAPL net debt 21.9bn -> -62.2bn, MU -20.9bn -> -25.0bn) and customer-fund investments are not spare cash (MELI net debt 4.9bn -> 7.0bn); E13 / E15 FCF Yield on the peers' basis -- reported FCF, all capex, no subject-only SBC deduction (AAPL FCF Yield +5.1%); E13 SBC multiple haircuts retired; E3 capex split on the historical median D&A / capex above 1.0x with acquired-intangible evidence (no golden in amortisation mode)

## 2026-10-10T16:06:34+00:00

- regenerated at HEAD: `dc5dee71`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: batch F (owner, 2026-10-10): AAPL re-profiled from Hyperscaler / Tech Conglomerate to the new Consumer Technology Ecosystem profile (Hardware + Services SOTP 40% anchor, DCF 35%, Shareholder Yield 25%, NTM P/FCF fallback; cross-market basket MSFT GOOGL RMS.PA MC.PA 005930.KS SONY; WACC 8.25%, TGR 2.5-3.0%); AAPL fixture re-recorded at its original end date 2026-09-16 (its profile-keyed calls changed); every other fixture moves only param_version (the profile table is in the constants hash)

## 2026-10-10T16:55:06+00:00

- regenerated at HEAD: `7b413746`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: cross-sector audit batch D (2026-10-10): E10 SOTP segments with no type match are unpriced, so the generic-multiple SOTP (segments) and SOTP 12m cross-check rows are refused by the 85% priced-revenue gate on BABA, COST, FCX and V (methods_count -2, unweighted; no IV moved)

## 2026-10-10T17:24:30+00:00

- regenerated at HEAD: `9447f5a1`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: cross-sector audit batch E (2026-10-10): valuation_constants gains the owner registries 'concessions' and 'reserves' (PROPOSED, no accepted entries), so every fixture moves only param_version; I3-I5 profile changes touch no golden's weighted legs

## 2026-10-10T23:45:17+00:00

- regenerated at HEAD: `928aae67`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-10-10: Consumer Growth drops its 20% trailing P/E for Forward EV/EBITDA; no golden is on the profile, every fixture moves only param_version

## 2026-11-12T07:42:48+00:00

- regenerated at HEAD: `e7f39135`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-12: cycle measure adds its cycle-position flag on cyclical profiles (MU, FCX); IV unchanged in replay (CYCLE_LONG_HISTORY pinned off)

## 2026-11-24T15:51:06+00:00

- regenerated at HEAD: `c2894123`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-24: the observation-only peak-consensus line no longer prints on a cyclical the cycle measure acts on (MU); IV unchanged

## 2026-11-24T16:47:21+00:00

- regenerated at HEAD: `2e1d8491`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-25 (CFA audit decisions): firm CAPM (Damodaran Jan-2026 unlevered industry betas relevered at firm D/E, rf 4.94%, ERP 4.41%; regime/research/insider overlays out), value-driver terminal value (RONIC = WACC; peer exit clamp now a check; g capped at rf), full SBC expense. Attribution AAPL 195.07->145.70 (CAPM -24.7, TV -8.7, SBC -3.8); V 336.77->304.05; BABA 99.49->72.65; COST 503.62->457.65; MELI 4596->3961; 09988.HK 104.76->80.73; banks/REITs unchanged

## 2026-11-24T17:16:23+00:00

- regenerated at HEAD: `9639be15`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-25 (CFA audit, relative valuation): no growth premium on through-cycle (norm / mid-cycle) legs or on cyclical profiles (02888.HK 294.91->298.15 and D05.SI 46.75->47.98: the 0.85 discount came off P/E (norm); SCHW 71.80->70.03); peers' growth read forward (NTM) not trailing (V 304.05->311.08: peer growth 7.1% vs 11.7%); AAPL / FCX / BABA / 09988.HK base unchanged

## 2026-11-24T18:00:56+00:00

- regenerated at HEAD: `fe9a2b06`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-25: CAPM beta = average of the relevered Damodaran industry beta and the company's own Blume-adjusted beta (09988.HK 80.73->88.98, BABA 72.65->81.48, AAPL 145.70->151.15, MELI 3961->4136; COST/V/MU/FCX small); the moat RONIC rule is off in replay (MOAT_HISTORY pinned off)

## 2026-11-25T04:21:56+00:00

- regenerated at HEAD: `f5ee5ca1`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: HK/SG audit 2026-11-25: bank P/E (norm) on own 5y mean ROE x book (not net margin x gross-interest revenue); S-REIT DDM capitalises D1 not D2

## 2026-11-25T04:39:07+00:00

- regenerated at HEAD: `f5ee5ca1`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: HK/SG audit 2026-11-25: with long-term investments netted as cash, EV legs price operating EBITDA/EBIT (MU -1.5% EBITDA, new flag)

## 2026-11-25T04:59:10+00:00

- regenerated at HEAD: `f5ee5ca1`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: HK/SG audit 2026-11-25: DDM dividend cover = earnings OR free cash flow (max), and firm-CAPM Ke before WACC+spread (BN4 DDM +6%)

## 2026-11-25T06:29:45+00:00

- regenerated at HEAD: `2c6373fa`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: HK/SG audit 2026-11-25 owner decisions: SG risk-free = SGS 10y 2.29% (SGD cash flows; U96 WACC 7.67->6.51%, C38U 6.24->4.57%); bank RI terminal = CFA persistence fade w=0.8 (D05 RI 36.81->39.70)

## 2026-11-25T09:08:58+00:00

- regenerated at HEAD: `4512a1a7`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: HK/SG open items 2026-11-25: book value per share restated on shareholders' equity (FMP's bookValuePerShare is total equity incl. minorities; FCX P/B-ROE -38.6%); flag text from the routed-profile write-back

## 2026-11-25T10:47:19+00:00

- regenerated at HEAD: `7732a3ee`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: CFA review item 5 (2026-11-25): input reconciliation notes appended to the base forward flags (values unchanged)

## 2026-11-25T11:45:45+00:00

- regenerated at HEAD: `a6250490`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: 2026-11-25 workbook audit: cost of debt rebased onto the SGS curve with its spread (U96 WACC 6.51->5.42%, C38U 4.57->3.90%); U96's thin-residual DCF (EV ~15bn vs 13.8bn net debt) turns positive and enters at 0.50 -- the 11x leg dispersion caps its rating at Neutral; the PPA project-finance DCF is the structural fix

## 2026-11-25T12:24:56+00:00

- regenerated at HEAD: `9b98f6fb`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-25: SG Ke/WACC floored at SGS + 3.0pp (C38U WACC 3.90->5.29%); bank GGM growth capped at the market risk-free rate (D05 g 3.3->2.29%, IV 47.47->45.08)

## 2026-11-26T02:47:33+00:00

- regenerated at HEAD: `7596d718`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-26: Telco / Infrastructure (SG) SOTP slot renamed SOTP (published) -> SOTP / NAV (look-through); param_version hash only, no value moved

## 2026-11-27T03:50:26+00:00

- regenerated at HEAD: `6c40f0d5`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-27 (D3): a positive sector FCF-margin floor binds the terminal year only; earlier years below it are projected as modelled and flagged (leg_inputs.DCF.fcf_floor_breach_years + a forward flag). Moves: COST bear IV 343.39 -> 338.23 (DCF leg 271.44 -> 254.22, years 1-9 below the 2% floor), bear target 633.08 -> 630.50; BN4_SI DCF leg tv_pct / reverse-DCF text and flags only (years 1-3 below the floor; IV unchanged); every other fixture and every base IV unchanged

## 2026-11-27T03:55:24+00:00

- regenerated at HEAD: `0fd1fa95`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-27 (D4): the bank residual-income leg moves its drivers with the scenario like the GGM leg (ROE current/target x (1 +/- 10%), CoE -/+ 0.5pp). Moves: D05_SI RI bear/base/bull 39.67/39.67/39.67 -> 34.79/39.67/45.02, scenario IV bear 38.86 -> 37.20, bull 52.08 -> 53.90; 02888_HK RI 263.92 flat -> 235.35/263.92/294.73, IV bear 254.67 -> 245.59, bull 354.26 -> 364.04; base IVs unchanged

## 2026-11-27T04:15:01+00:00

- regenerated at HEAD: `714180c4`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-27 (D1): the 12-month target carries the full price path, target = [spot + capture x (IV - spot)] x (1 + Ke - dividend yield) per scenario (Ke = firm CAPM cost of equity; banks the GGM CoE; else the market cost of equity), recorded in pt_bridge.carry with each scenario's target_before_carry. Every fixture's 12m targets move by its carry and no IV moves: 02888_HK x1.0908 (GGM CoE 10.5%), 09988_HK x1.0799, AAPL x1.0986, BABA x1.0794, BN4_SI x1.0364 (market Ke 6.70%), C38U_SI x1.0082, COST x1.0805, D05_SI x1.0480 (GGM CoE 8.6%), FCX x1.0922, MELI x1.1132, MU x1.1221, SCHW x1.0813 (market Ke 9.35%), U96_SI x1.0560, V x1.0785. The rating hurdle (portfolio manager, not in this snapshot) moves to the market cost of equity on the same CAPM inputs.

## 2026-11-27T05:47:07+00:00

- regenerated at HEAD: `0a877d39`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-27: the BVPS x shares input check compares the statement BVPS with its own period share count (basic, then diluted), not the current valuation count; BABA's spurious 'Input check failed -- book value per share' forward flag (7.0% apart on the current count) is gone. Flags only; no value moves

## 2026-11-27T06:38:14+00:00

- regenerated at HEAD: `a02c5be7`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-27: the 12-month target's unanimity capture step is replaced by the V1 nearest-scenario ramp with a 10% band. capture = min(50%, base + 15pt x clamp(d / 10%, 0, 1)), d = distance beyond spot of the scenario NEAREST spot (fraction of spot) when bear, base and bull are all on one side, else 0. The old step added the full 15 points the moment the last scenario crossed spot (U11.SI: bear 34.62 on a 35.44 spot cost 15 points); the ramp is continuous across spot, monotone in every IV and symmetric. Expected moves, and only these: 02888.HK capture 0.500 -> 0.445 (nearest 6.3% above), target 291.59 -> 287.21; C38U.SI 0.500 -> 0.403 (nearest 3.5% below), target 2.02 -> 2.07; V 0.500 -> 0.426, target 368.21 -> 373.70. No intrinsic value moves on any name and no rating changes. Every other unanimous name (AAPL, COST, D05.SI, MU, SCHW: nearest >=10% beyond spot) keeps exactly 50%; MELI keeps 35% (high-SBC 20% base + full 15). capture_reason text changes on every unanimous name to state the nearest distance and the points added; capture is stored unrounded and displayed to one decimal when fractional.

## 2026-11-27T14:27:44+00:00

- regenerated at HEAD: `c9f41103`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: 2026-11-27 terminal-growth flag fix: the cap at the risk-free rate appended to forward_flags before the scenario's list existed (UnboundLocalError on the first scenario, Q0F.SI) and filed it in the previous scenario's list otherwise. The flag is now held and added to its own scenario. Expected moves, and only these: C38U_SI and U96_SI scenarios.bear/bull.forward_flags gain the 'Terminal growth ... capped at the risk-free rate' line. No value moves on any name.

## 2026-11-27T14:28:33+00:00

- regenerated at HEAD: `c9f41103`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: 2026-11-27 terminal-growth flag fix: the cap at the risk-free rate appended to forward_flags before the scenario's list existed (UnboundLocalError on the first scenario, Q0F.SI) and filed it in the previous scenario's list otherwise. The flag is now held and added to its own scenario. Expected moves, and only these: C38U_SI and U96_SI scenarios.bear/bull.forward_flags gain the 'Terminal growth ... capped at the risk-free rate' line. No value moves on any name.

## 2026-11-27T15:30:58+00:00

- regenerated at HEAD: `b17cfb09`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-11-27 (MELI trace, 4A): GATE_CASH_CONVERSION is APPLIED for customer-fund holders (_CUSTOMER_FUND_HOLDERS: MELI, SE, PYPL, NU ...), whose reported FCF carries the growth of a credit book or payments float -- the financials-like population the backtest validated (Beta 0.85); it stays observed elsewhere (marketplaces Beta 0.29). Expected moves, and only on MELI: the DCF (FCF+) leg's FCF margin is capped at the repeatable basis (base 30.3% -> ~15.9% on the live run), so iv_dcf and the blended IV fall in every scenario; the gate record reads applied=true and the flag text changes. No other fixture is a customer-fund holder.

## 2026-11-28T08:29:54+00:00

- regenerated at HEAD: `75bdaa0f`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: D4(d) owner 2026-11-28: Shareholder Yield leg grows at the terminal growth rate, not the buyback shrink rate (FCF yield + buyback growth counted the distribution twice)

## 2026-11-28T11:17:46+00:00

- regenerated at HEAD: `57696aac`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Japan owner decisions 2026-11-28: valuation_constants gains the accepted JP risk-free row and the JPY country premium; no golden ticker is Japanese, so only param_version moves
## 2026-11-28T11:33:08+00:00

- regenerated at HEAD: `4a105a48`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Korea owner decisions 2026-11-28: risk_free_by_market KR (KTB 3.78%) and KRW CRP 0.50% change the constants hash only; no golden name is Korean, every value unchanged

## 2026-11-28T12:21:12+00:00

- regenerated at HEAD: `d7602607`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: merge CN/JP/KR markets (constants + profile map v27)

## 2026-12-01T13:53:33+00:00

- regenerated at HEAD: `bd6ff18a`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: D-new-5 memory through-cycle P/E: MU replay adds the flag that its fixture records no through-cycle basket (unrecorded store call -> {}), so P/E (norm) stays on the trailing basis; no value moves

## 2026-12-02T03:57:58+00:00

- regenerated at HEAD: `9f346c07`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: 2026-12-02 Japan recs 1-4: new Trading House (Sogo Shosha) profile moves the profile-weights digest (param_version only; no valuation figure changes)

## 2026-12-04T15:25:41+00:00

- regenerated at HEAD: `4ca2010d`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Connector sweep 2026-12-04 issue 2: the regime WACC overlay is retired with the firm CAPM (owner CFA decision 2026-11-25; FIRM_CAPM=off restores it). Valuation moves only where the table rate is the rate (capm.FINANCIAL_PROFILES): BN4_SI (holdco, fixture regime risk-on) WACC 5.75% -> 6.25%, DDM leg base 6.61 -> 6.04 (bear 5.50 -> 5.09, bull 8.25 -> 7.38), IV bear/base/bull 7.91/10.44/13.05 -> 7.85/10.36/12.92, 12m targets 10.35/11.26/12.21 -> 10.32/11.24/12.16; D05_SI (risk-on) WACC 5.75% -> 6.25%, IV unchanged 45.08 (bank legs price on the bank cost of equity); 02888_HK (risk-off, overlay capped at the +1.0pt bank leverage cap) WACC 6.05% -> 5.05% and tv_pct +9%, IV unchanged 302.43. Disclosure-only on firm-CAPM names (the replaced table rate's flag text loses the overlay; WACC and every value unchanged): 09988_HK, BABA, COST (+0.5pt in the text), MU, MELI, U96_SI (-1.5pt in the text). Issues 1 and 3 move no golden: the frozen comps carry neither the XMKT hardware basket nor the new NCI / operating-earnings member shares.

## 2026-12-04T16:03:05+00:00

- regenerated at HEAD: `bb428cab`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Connector sweep owner decisions 2026-12-04. 2a: insider and research-risk WACC loadings retired on the financial profiles (one lever with the regime overlay, FIRM_CAPM=off restores all): BN4_SI WACC 6.25% -> 6.00%, DDM 6.04 -> 6.31, IV 7.85/10.36/12.92 -> 7.88/10.40/12.98, targets 10.32/11.24/12.16 -> 10.34/11.25/12.19; D05_SI WACC 6.25% -> 6.00%, IV unchanged; SCHW WACC 6.25% -> 6.00%, DCF 78.63 -> 82.01, P/BV 57.93 -> 58.60, Forward P/E 79.07 -> 79.98, SOTP 89.90 -> 90.89, IV base 67.34 -> 67.62, target base 94.68 -> 94.84; 02888_HK WACC 5.05% -> 4.90% (insider -10bp and research +25bp removed), IV unchanged. 3b: impairments and write-offs (goodwill fall capped at operating other expenses) excluded from the normalised EBITDA / EBIT, outlier years picked on the reported margins: 09988_HK EV/EBITDA (norm) 114.26 -> 116.53, IV 71.75/88.98/169.67 -> 72.72/89.68/170.54; BABA EV/EBITDA (norm) 82.40 -> 84.06, IV 57.26/81.48/159.27 -> 57.97/81.99/159.91. Flag text only: MU, MELI, SCHW. 1a/1b/3a move no golden (frozen comps).

## 2026-12-05T04:26:49+00:00

- regenerated at HEAD: `5e28d49c`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: CFA review 2026-12 (I13): pt_bridge records capture_base (the rule's base before the unanimity bonus) so the workbook rebuilds capture; recording only, no value moves

## 2026-12-05T03:52:44+00:00

- regenerated at HEAD: `0d0ca6e2`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: CFA round 2 (owner 2026-12-05): D1 direction guard, D3 scenario-metric legs, D4 mid-year TV, D5 no scenario Ke flex

## 2026-12-05T06:16:43+00:00

- regenerated at HEAD: `c620c638`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Merge of CFA round 2 (adb457e3) with Excel CFA rounds 1+2 (c620c638): the merge kept round 2's baseline, which predates the Excel branch's pt_bridge.capture_base recording field. Regenerated on the merged engine; expected move is the added capture_base field only, no numeric leaf from round 2's baseline moves.

## 2026-12-05T16:25:25+00:00

- regenerated at HEAD: `2e27c7df`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: SG hotel owner-operators (owner 2026-12-05/06): new Property / Hotel Owner-Operator (SG) profile, SES hotel basket + floor, normalised-ROE justified P/B. Only param_version (constants hash) moves; no golden routes to the profile, no numeric leaf moves.

## 2026-12-08T02:01:15+00:00

- regenerated at HEAD: `2096e68a`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Cap audit 2026-12-08 (owner sign-off): FCF-margin cap and sector floors removed; a negative terminal margin declines the DCF; no fallback onto a refused DCF

## 2026-12-09T02:11:34+00:00

- regenerated at HEAD: `ce65b8c2`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: 2026-12-09 owner: trailing P/E legs price on the forward basis when 3+ analysts cover EPS (77274cc7); COST base IV 456.44 -> 462.06, bear P/E leg 370.46 -> 411.94

## 2026-12-09T06:35:39+00:00

- regenerated at HEAD: `124f91be`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: Owner-approved 2026-12-09 DCF-leg dedupe: cross_check_methods no longer repeats a weighted leg under another name (display only; every bear/base/bull value unchanged)

## 2026-12-09T09:29:11+00:00

- regenerated at HEAD: `e070ab0c`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: owner 2026-12-09: AAPL Shareholder Yield leg discounts at the firm CAPM cost of equity (10.17%) instead of the WACC (10.14%); base IV 152.99 -> 152.89

## 2026-12-24T15:03:54+00:00

- regenerated at HEAD: `2ba41f03`
- fixtures recorded at: `30b26702d3c786e1835dd8e5cc629191e3d75c95`
- tickers: 14
- tolerance: ±5% on numeric leaves
- reason: New Parking Operator profile (3496.T) changes the parameter stamp; the bank model cost-ratio and loan-growth fix moves its cross-check line on D05.SI (steady RoTE 18.7% to 18.9%) and SCHW (FY+1 EPS 5.13 to 5.20). No fair value moves.

