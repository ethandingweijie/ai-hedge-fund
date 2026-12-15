# A-share routing, peer baskets and broker multiples: before / after (2026-12-15)

This fixes items A1–A3 of [the A-share run review](2026-12-15_ashare_run_review.md). It is **not yet committed**; it needs owner sign-off.

## Method

- The engine was replayed (`run_dcf_agent`, no LLM) on the 30 archived production runs from Dec 12–14.
- Both runs used the same frozen research inputs and the same copy of the production comps store, taken on 2026-12-15.
- The only difference between "before" and "after" is the code.
- 16 names did not move.
- SMIC (688981) moved only by rounding (61.84 → 61.83).
- Figures are base-case intrinsic value (IV) and 12-month target, both in RMB.

## The change

1. **Routing pins (A1).**
   - 28 new A-share pins in `src/markets/china.py`, each with a one-line reason.
   - Equipment makers move to **Equipment / EDA**: NAURA, AMEC, Piotech.
   - Chip designers move to **Fabless**: GigaDevice, Montage, Cambricon, Hygon.
   - Panel makers move to **IDM / Foundry**: BOE, TCL Tech.
   - These names, previously on Mature Platform, move to **Networking & Communication Equipment**, which values them on forward P/E, EV/EBITDA and a DCF:
     - contract manufacturers: Luxshare, FII;
     - circuit-board and laminate makers: WUS, Dongshan, Shengyi.
   - CSSC moves to **Capital Goods**. Its old profile, Defense Primes, is built for US defence contractors.
   - GTJA moves to **Investment Bank**, the same as CITIC.
   - The 12 not-yet-run names are pinned the same way: Sany, Weichai, Inovance, Sungrow, COSCO, CMOC, Shaanxi Coal, Muyuan, WuXi AppTec, TFC, Eoptolink, Cambricon.
   - Hikvision and Dawning stay unpinned. No profile fits them.
2. **Peer baskets (A2).**
   - Nine curated A-share peer groups ("sub-cohorts") are added in `sector_profiles.SUBCOHORT_BASKETS`:
     - semiconductor equipment;
     - fabless;
     - display panels;
     - contract manufacturing;
     - circuit boards and laminates;
     - CRO and CDMO;
     - innovative pharma;
     - rail and toll roads;
     - shipbuilding.
   - Curated baskets now draw members from both Shanghai and Shenzhen (`regional_comps.POOLED_BASKET_EXCHANGES`). The data vendor's industry-label medians stay per exchange.
   - Shipbuilding is an approved thin basket with a minimum of 3 peers.
3. **Broker multiples (A3).**
   - For A-share listings only, the Investment Bank P/TBV and P/E come from the pooled Shanghai and Shenzhen "Financial - Capital Markets" members.
   - That cohort (33 names, 2026-12-12) has a median **P/B of 0.91x and P/E of 12.6x**.
   - They replace the Goldman Sachs / Morgan Stanley calibration of 2.4x and 15.3x.
   - ROE, cost of equity and fade are unchanged; they belong to the bank review.

## Before / after

| Ticker | Profile | Spot | Base IV | 12m target | Upside to target |
|---|---|---|---|---|---|
| 000725.SZ BOE | Mature Platform → IDM / Foundry | 4.36 | 3.74 → 4.48 (+20%) | 4.42 → 4.68 | +1% → +7% |
| 002371.SZ NAURA | IDM / Foundry → Equipment / EDA | 534.00 | 421.48 → 476.83 (+13%) | 539.81 → 562.99 | +1% → +5% |
| 002463.SZ WUS | Mature Platform → Networking & Comm. Equip. | 77.27 | 34.07 → 59.67 (+75%) | 60.77 → 76.16 | −21% → −1% |
| 002475.SZ Luxshare | Mature Platform → Networking & Comm. Equip. | 45.33 | 31.91 → 36.55 (+15%) | 44.31 → 45.12 | −2% → 0% |
| 600030.SS CITIC | Investment Bank (multiples only) | 25.28 | 28.59 → 22.26 (−22%) | 28.35 → 25.98 | +12% → +3% |
| 600150.SS CSSC | Defense Primes → Capital Goods | 36.13 | 40.94 → 51.57 (+26%) | 40.03 → 46.45 | +11% → +29% |
| 600276.SS Hengrui | Large Cap Pharma (peers only) | 48.65 | 22.95 → 31.45 (+37%) | 38.14 → 42.67 | −22% → −12% |
| 601138.SS FII | Networking & Comm. Equip. (peers only) | 36.61 | 53.79 → 37.66 (−30%) | 47.80 → 39.10 | +31% → +7% |
| 601211.SS GTJA | Brokerage → Investment Bank | 15.03 | 22.44 → 22.70 (+1%) | 19.53 → 20.06 | +30% → +33% |
| 601816.SS HSR | Rail / Logistics (peers only) | 5.41 | 4.01 → 4.67 (+16%) | 4.89 → 5.28 | −10% → −2% |
| 603986.SS GigaDevice | IDM / Foundry → Fabless | 217.60 | 569.92 → 475.77 (−17%) | 436.23 → 384.07 | +100% → +77% |
| 688008.SS Montage | IDM / Foundry → Fabless | 140.36 | 129.28 → 115.65 (−11%) | 150.04 → 144.79 | +7% → +3% |
| 688012.SS AMEC | IDM / Foundry → Equipment / EDA | 267.95 | 158.00 → 152.89 (−3%) | 230.69 → 227.25 | −14% → −15% |
| 688041.SS Hygon | Mature Platform → Fabless | 197.25 | 39.21 → 94.85 (+142%) | 127.73 → 157.40 | −35% → −20% |

## What drives the moves

- **FII (−30%):**
  - Its peers were optical-fibre and telecoms-equipment makers at 46x forward P/E and 23.6x EV/EBITDA.
  - Its contract-manufacturing peers trade at 13.9x and 7.5x.
- **CITIC (−22%):**
  - The P/TBV leg falls from 44.68 to 16.94 and the P/E (norm) leg from 26.1 to 21.5.
  - IV of 22.26 now sits below the 25.28 spot, matching the review's estimate of about 22.4.
  - The 12-month target falls from +12% to +3% upside.
- **Hengrui (+37%):** its peers change from generics makers (14.4x forward P/E) to innovative-drug makers (23.0x).
- **HSR (+16%):** its peers change from rolling-stock makers (7.0x EV/EBITDA) to rail operators and toll roads (9.8x).
- **Hygon (+142%), WUS (+75%):**
  - The Mature Platform profile put half or more of the weight on a DCF and added EPV and LBO legs.
  - Both names had low DCF values (Hygon 14.78, WUS 17.02).
  - The new profiles lead with forward P/E at sector multiples: fabless at 36.4x, circuit boards at 12.6x.
- **GigaDevice (−17%), Montage (−11%):**
  - Fabless profile weights and a forward P/E from chip designers (25.3x and 34.4x) replace the old mixed basket's trailing P/E (34.0x and 39.7x).
  - GigaDevice is still +77% to its target. Its peak memory-cycle earnings are review item A5, which this change does not fix.
- **CSSC (+26%):**
  - The Capital Goods profile prices CSSC on its shipbuilding peers: 47.0x P/E and 39.6x EV/EBIT.
  - These multiples are high, and the basket has only 3 peers once CSSC is excluded. Treat this one with care (see question 3).

## Not fixed here — still open

- **SMIC:**
  - There is no foundry basket for SMIC. Its only A-share foundry peer is Hua Hong.
  - A basket that included the chip packagers (JCET, Tongfu, Huatian) priced SMIC at 2.7x EV/revenue on trailing earnings, giving IV 24.38 (−61%). That basket was removed.
  - SMIC stays on its label basket. Review item A4 (the EBITDA restatement) still applies to it.
- **BOE:** its EV/EBITDA leg is still about zero (0.34) under item A4. The restatement rule is still marked PROPOSED.
- **GTJA:**
  - It now has the same bank-model legs as CITIC (GGM 24.81, Residual Income 24.12).
  - Those legs run on the profile's 13% target ROE and 9.5% cost of equity, so the target stays +33%.
  - That is the bank review (item 2 of the plan), not the multiples.
- **East Money:**
  - It stays on the Brokerage row (2.8x / 18x).
  - On its own trading it is a 2.8x-book platform. Pricing it on the 0.91x A-share broker median would be a 60%+ cut for a business that is not a traditional broker.

## Owner questions

1. Accept the 28 pins as listed in `src/markets/china.py`? The two judgement calls:
   - contract manufacturers and circuit-board makers on Networking & Communication Equipment, since there is no non-SG manufacturing profile;
   - CSSC on Capital Goods rather than Long-Cycle E&C. Long-Cycle E&C needs an accepted backlog input.
2. Accept pooling Shanghai and Shenzhen for curated baskets only, the same way Korea pools KOSPI and KOSDAQ?
3. Accept the shipbuilding basket at a minimum of 3 peers, or leave CSSC on the label basket?
4. Accept A-share Investment Bank multiples of 0.91x P/TBV and 12.6x P/E, with East Money unchanged?
