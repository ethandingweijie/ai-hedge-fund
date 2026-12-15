# Routing lessons and the routing learning loop (2026-12-15)

On 2026-12-15 the A-shares were fixed by hand:

- 28 profile pins;
- nine curated peer baskets ("sub-cohorts");
- one market calibration row for A-share brokers.

See [the run review](reviews/2026-12-15_ashare_run_review.md) and [the before/after](reviews/2026-12-15_ashare_routing_before_after.md). This document records what that work taught and how the system now applies it automatically to every stock a user values.

## The seven lessons

| # | Lesson | What went wrong | Signal the loop checks |
|---|---|---|---|
| L1 | One FMP label covers several businesses | "Semiconductors" held a foundry, its equipment suppliers and chip designers. "Railroads" held rolling-stock makers. "Aerospace & Defense" held a shipbuilder. | Routed by the industry map on a label in `mixed_labels` |
| L2 | Another market's industry map | A-shares routed on the US map. Equipment makers came out as IDM / Foundry; panel and PCB makers as Mature Platform. | Routed by the industry map from an exchange that is not US, HKSE or SES |
| L3 | The profile's anchor leg cannot value the business | Mature Platform put ≥50% weight on a DCF worth a fifth of the price (Hygon, WUS). | DCF-family legs carry ≥45% of the weight and sit below half the multiples legs' median |
| L4 | The basket prices another business | SMIC on chip packagers came out at 2.7x revenue. FII on telecom-equipment makers came out at 46x forward P/E. | A peer-multiple leg is under ⅓ or over 3× the price |
| L5 | Basket without forward estimates | A thin basket moves the name onto trailing earnings at a peak or trough. | A leg was "relabelled trailing — no forward peer multiple" |
| L6 | A calibration constant from another market | A-share brokers were priced on the GS/MS row (2.4x TBV, 15.3x P/E). The local cohort is at 0.91x / 12.6x. | A bank-calibration multiple prices a listing outside the row's home markets |
| L7 | One exchange's slice of a market | NAURA (Shenzhen) had no Shanghai equipment peers. | Fixed in code: curated baskets pool SHH + SHZ (`POOLED_BASKET_EXCHANGES`) |

Three further rules came out of the same work:

- **A sub-cohort needs real peers.** SMIC's only A-share foundry peer is Hua Hong. A basket padded with packagers was worse than the label basket, so SMIC has no sub-cohort.
- **Before/after replay is the gate.** Every routing change was replayed on the archived runs against a frozen comps snapshot before the owner decided.
- **A route is a company fact, not an industry rule.** It is decided once per name, and it wins over the map.

## The loop

```
user values an unpinned stock ──► nightly steward pass (src/monitoring/steward.py)
                                     │
                    routing_review.run (src/monitoring/routing_review.py)
                                     │
       1 detect   lessons L1–L6 against the report itself ──── none fire ──► nothing
                                     │ fire
       2 suggest  SEMANTIC first: a language model reads the description against the lessons, the profile catalogue
                  (with each profile's methods), the market's sub-cohorts (with members) and the owner's decisions as
                  precedent: accepted routes, rejections with the owner's reason, the 2026-12-15 seed
                  (src/data/routing_precedent.json). Used only if the profile/basket exist in code and confidence ≥ 55%.
                  Fallback (model down, unsure, ROUTING_SEMANTIC=off): owner exemplars by description words, then
                  keyword rules (src/data/routing_lessons.json)
                                     │
       3 propose  routing_update in the Owner Console: signals, route now vs suggested, why
                  (no suggestion → still an open "routing_suspect" issue in the ledger)
                                     │
       4 learn    Accept ──► routing_overlay_versions (src/data/routing_overlay_store.py)
                             · get_wacc_profile_for_ticker + the sub-cohort lookup read it (code pins still win)
                             · the description words are kept: the next similar name is suggested this route
                  Reject ──► remembered; the same suggestion is never raised again
                                     │
       5 promote  accepted > 30 days ──► listed in the digest to write into code (CN_PROFILE_PINS, SUBCOHORT_BASKETS)
```

**Guarantees:**

- Nothing moves a valuation until the owner accepts.
- A code pin always beats an overlay.
- The overlay can be rolled back.
- `ROUTING_OVERLAY=off` routes on code only. It is pinned off in tests and golden replay.
- `STEWARD_ROUTING_REVIEW=off` stops the review.
- A pass raises at most 15 proposals.

**Back-test:**

- On the 30 Dec 12–14 A-share reports as they stood before the fixes, the detector fires on 26.
- That includes every name the manual review changed.
- The four quiet names are Wuliangye, Yili, Hengrui and CITIC:
  - Hengrui's problem was its basket's business (generics vs innovative), which the price-gap test cannot see.
  - CITIC's problem was a calibration row, which L6 now covers.

**Semantic vs keyword suggestion**, scored on the 33 routing decisions of 2026-12-15:

| Suggester | Profile right | Basket right |
|---|---|---|
| Keyword rules | 21 | 22 |
| Semantic, no precedent | 21 | 31 |
| Semantic with owner precedent (live) | 28 | 31 |

Detection (L1-L6) stays deterministic: it reads numbers and must give the same answer every night. Meaning decides
the route; every rejection's reason is fed back as precedent, so the suggester learns what not to do.

## Adding a lesson

- **To teach a rule:** add a keyword rule to `src/data/routing_lessons.json`. Its profile must resolve, and its sub-cohort must exist; a test enforces both.
- **To flag a heterogeneous label:** add it to `mixed_labels`.
- **When a new market gets its own industry-map block:** add the market to `map_markets`.
