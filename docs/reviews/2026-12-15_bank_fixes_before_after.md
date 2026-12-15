# A-share banks and brokers: before/after (2026-12-15)

The 30 archived A-share runs (Dec 12–14) were replayed against a frozen comps snapshot, with `PIPELINE_MODEL=none`. All prices are in RMB. Base IV is shown, and the target is the 12-month target.

## What changed

1. **Dividends**
   - A-shares use the dividends declared in the last 12 months (FMP dividends feed).
   - The feed's own dividend per share for an A-share comes from the cash-flow line "dividends, profits **or interest** paid".
   - For SPDB that gave RMB 1.955 against RMB 0.42 actually declared, a 14.5% "yield", which cut the 12-month carry.
   - Rollback: `CN_DECLARED_DPS=off`.
2. **One cost of equity per name (CN, JP financials)**
   - Rate: the market's government 10y plus its owner-set ERP.
   - Legs: the GGM leg, the Residual Income leg and the carry all use it.
   - Research, analyst and broker CoEs no longer replace it. Before, ICBC carried 9.5% in GGM and 9.75% in RI, and SPDB 10% and 9.75%.
   - Rollback: `BANK_MARKET_COE=off`.
3. **Residual Income**
   - The leg now fades to the GGM's sustainable return on book.
   - It used to fade to the profile's 10.5% target, which was above the CoE, so a bank earning 6% (SPDB) was valued above book.
4. **East Money**
   - It is now priced on the A-share broker cohort: 0.91x book, 12.6x earnings (owner 4b).

## Results

| Name | Spot | IV before | IV, fixes 1+4 only | IV, market Ke β=1 (7.41%) | IV, own beta (floor 4.59%) | Target before → β=1 |
|---|---|---|---|---|---|---|
| East Money | 18.21 | 10.88 | 8.36 | 8.36 | 8.36 | 15.57 → 14.19 |
| SPDB | 10.38 | 20.88 | 20.91 | 24.91 | 24.91 | 14.94 → 18.22 |
| CITIC Sec | 25.27 | 22.26 | 22.22 | 26.23 | 30.31 | 25.97 → 26.78 |
| Bank of Shanghai | 13.50 | 16.83 | 16.84 | 20.64 | 20.64 | 15.64 → 17.62 |
| CIB | 19.37 | 36.19 | 36.19 | 43.93 | 67.13 | 29.05 → 32.23 |
| GTJA | 15.05 | 22.70 | 22.65 | 26.46 | 40.19 | 20.07 → 21.39 |
| ABC | 7.34 | 7.70 | 7.71 | 9.37 | 14.35 | 7.56 → 8.54 |
| BoCom | 8.43 | 11.32 | 11.33 | 13.83 | 21.15 | 10.11 → 11.29 |
| ICBC | 8.71 | 9.67 | 9.67 | 11.73 | 17.84 | 9.49 → 10.42 |

**Target upside at β=1:**

| Name | Before | At β=1 |
|---|---|---|
| ICBC | +9% | +20% |
| ABC | +3% | +16% |
| BoCom | +20% | +34% |
| SPDB | +44% | +76% |
| CIB | +50% | +66% |
| GTJA | +33% | +42% |
| East Money | −14% | −22% |

## Reading

- **Own beta is not usable.** A-share bank betas are so low that the rate hits the 4.59% floor, which puts CIB at 3.5x its price. Recommendation: **β = 1 (7.41%)**.
- **At 7.41% every large A-share bank shows upside.** The market prices these banks at 0.4–0.7x book, which implies a CoE near 12.8% (ICBC). That rate is recorded as `GATE_BANK_IMPLIED_COE` and is never applied. A 7.41% CoE says the market is wrong about every Chinese bank. That follows from the owner's own-market-rate and zero-CRP decisions, and the report will say so.
- **Open driver (proposed fix, not built): the sustainable ROE.**
  - With no model or research ROE, the GGM takes the midpoint of realised RoTE and the EM Bank row's 10.5% target. That gives SPDB 8.4% while it earns 6.1%.
  - The 10.5% row was built on ICBC 9.0%, ABC 10.4% and BoCom 8.6%, whose median is 9.0%.
  - Proposed: for A-share banks, take the sustainable ROE from the bank's own record (3-year median RoTE), not a midpoint with a cross-market target.
  - SPDB's IV would come down toward book, and the other banks would move little.

## Owner decision and final build (2026-12-15)

The owner decided:
- **β = 1.** CN CoE is 7.41% and JP CoE is 7.11%. It is deterministic, and the only inputs are the market constants.
- **Sustainable ROE.** For an A-share bank it is its own 3-year median RoTE. A model, research or broker ROE still takes precedence.

### Final values

| Name | Spot | IV before | IV after | Target before | Target after |
|---|---|---|---|---|---|
| East Money | 18.21 | 10.88 | 8.36 | 15.57 (−14%) | 14.18 (−22%) |
| SPDB | 10.38 | 20.88 | 20.21 | 14.94 (+44%) | 15.77 (+52%) |
| CITIC Sec | 25.27 | 22.26 | 19.41 | 25.97 (+3%) | 23.34 (−8%) |
| Bank of Shanghai | 13.50 | 16.83 | 20.86 | 15.64 (+16%) | 17.74 (+31%) |
| CIB | 19.37 | 36.19 | 41.26 | 29.05 (+50%) | 30.86 (+59%) |
| GTJA | 15.05 | 22.70 | 21.16 | 20.07 (+33%) | 18.65 (+24%) |
| ABC | 7.34 | 7.70 | 8.96 | 7.56 (+3%) | 8.25 (+12%) |
| BoCom | 8.43 | 11.32 | 12.65 | 10.11 (+20%) | 10.68 (+27%) |
| ICBC | 8.71 | 9.67 | 11.73 | 9.49 (+9%) | 10.42 (+20%) |

### What moved the numbers

- **SPDB.** The 3-year ROE takes back most of the lift from the lower CoE: IV goes 24.91 → 20.21 at β = 1. Its target still rises because the carry now uses the declared RMB 0.42 dividend.
- **CITIC Sec and GTJA.** Both fall. Their own RoTE record is below the midpoint they used to get.
- **ICBC.** Unchanged by the ROE fix: its ROE comes from research (9.3%), which takes precedence.
