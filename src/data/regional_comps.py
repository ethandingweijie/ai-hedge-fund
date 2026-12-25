"""
src/data/regional_comps.py
==========================
Live industry- and sector-level valuation comps, one universe per market.

Why this exists
---------------
get_sector_peer_multiples() early-returned a hardcoded 16-entry table for
`is_hk` and never reached the dynamic peer-median path, and SECTOR_PEER_BASKETS
had no HK or SG entries at all. So an HKEX stock was valued against static
sector numbers calibrated once in 2026-04, and an SGX stock got the US table.
Neither market had any industry-level granularity.

FMP global coverage makes real comps possible (verified 2026-08-27):

    company-screener?exchange=HKSE   1,817 names >$300M across 139 industries,
                                     97 of them with >=5 peers
    company-screener?exchange=SES      155 names across  69 industries, only
                                     7 of them with >=5 peers

That asymmetry drives the design: HK genuinely supports industry-level
medians, SGX mostly does not, so both markets resolve through the same
ladder and SG simply degrades to sector sooner. The ladder is market-agnostic,
which is what let JPX, KSC, SHH and SHZ join as registry entries rather than
as new code paths. Every value carries the
basis it was computed at and its peer count, so a caller can never mistake a
2-peer reading for a real comp set.

Resolution ladder
-----------------
    1. industry median   requires >= MIN_INDUSTRY_PEERS (5)
    2. sector   median   requires >= MIN_SECTOR_PEERS   (8)
    3. caller's static table

Applied field by field — a field with enough industry peers uses the
industry median even when a neighbouring field falls back to sector. This
matches the existing merge contract in sector_profiles.get_sector_peer_multiples:
never blend a stale-static and a live value for the SAME field.

Universe hygiene
----------------
The raw screener output is not clean, and the contamination is material:

  * HKEX lists 22 RMB dual-counters (80700.HK is the same security as
    0700.HK, same ISIN) which would double-weight their companies.
  * HKEX carries dormant foreign mirrors — 4338.HK is "Microsoft
    Corporation" with a US ISIN. isActivelyTrading=false already excludes
    these, and the ISIN check is a second line of defence.
  * SGX lists HK depositary receipts. HBND.SI (Bank of China) is the single
    largest "SGX" name by market cap and HPAD.SI (Ping An) the third; left
    in, they drag Singapore bank comps toward mainland Chinese multiples,
    which is precisely the cross-contamination this module must avoid.

Filters below remove what is safely identifiable. Beyond that the defence is
statistical rather than rule-based: medians (not means) over a peer floor,
with implausible multiples dropped first, so one surviving receipt cannot
move a sector reading.

Refresh cadence: weekly. Cost ~3 calls per basket name, ~1,100 names for
HKSE (~5 min at the 11.5 rps token bucket in api.py) and ~150 for SES.
"""
from __future__ import annotations

import contextvars
import json
import logging
import math
import os
import re
import statistics
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from src.data import db as _db
from src.tools.api import _STABLE, _fmp_get, _safe_float

logger = logging.getLogger(__name__)

# Storage key -> the FMP exchange codes that feed it.
#
# US pools NASDAQ, NYSE and AMEX into one universe: where a company chose to
# list is not an economic distinction, and pooling gives industry baskets
# deep enough to clear the peer floor. HK and SG each stand alone because
# their risk pricing genuinely differs — the whole point of keeping SGX
# comps free of HK depositary receipts.
# One entry per catchment. Adding a market is a line here plus a screener
# sweep — no call-site changes, and no market inherits another's multiples.
# Verified against FMP's screener (>=$300M, actively trading):
#
#   JPX  1,000 names / 117 industries      SHH  1,000 / 109
#   KSC  1,000 names / 104 industries      SHZ  1,000 / 106
#   HKSE 1,000 names / 125 industries      SES    156 /  69
#
# Korea is not speculative: Memory / DRAM-NAND already routes SK Hynix, which
# until now was valued against US semiconductor comps for want of a KSC set.
MARKETS: dict[str, tuple[str, ...]] = {
    "HKSE": ("HKSE",),
    "SES": ("SES",),
    "US": ("NASDAQ", "NYSE", "AMEX"),
    "JPX": ("JPX",),
    # Korea pools KOSPI (KSC) and KOSDAQ (KOE), as US pools NASDAQ/NYSE/AMEX: one market, one currency, one risk
    # pricing (owner, 2026-11-28). The effect on the KSC medians is measured in docs/markets/KOREA.md.
    "KSC": ("KSC", "KOE"),
    "SHH": ("SHH",),
    "SHZ": ("SHZ",),
}

EXCHANGES = tuple(MARKETS)

#: A-share run review 2026-12-15: a curated basket (named members) reads Shanghai and Shenzhen together -- one market,
#: one currency, the same names on either board (NAURA is SHZ, its equipment peers AMEC and Piotech SHH). The label
#: medians stay per exchange.
POOLED_BASKET_EXCHANGES: dict[str, tuple[str, ...]] = {"SHH": ("SHH", "SHZ"), "SHZ": ("SHH", "SHZ")}

#: Exchanges READ under another market's key without being part of its refresh universe. Empty since KOSDAQ (KOE)
#: joined the KSC universe (owner, 2026-11-28); kept so a future read-only alias has one place to go.
LOOKUP_ALIASES: dict[str, str] = {}

# FMP exchangeShortName -> storage key.
_EXCHANGE_TO_MARKET: dict[str, str] = {
    **LOOKUP_ALIASES,
    **{code: market for market, codes in MARKETS.items() for code in codes},
}


def market_for_exchange(exchange: Optional[str]) -> Optional[str]:
    """Storage key for an FMP exchangeShortName ("NASDAQ" -> "US")."""
    return _EXCHANGE_TO_MARKET.get((exchange or "").strip().upper())

# Market-cap floor for the universe: below this, listed multiples are too
# illiquid to be meaningful comps. US DOLLARS: the screener reports market cap in the listing currency, so the comps
# refresh converts the floor into it (market_cap_floor) -- owner, 2026-11-28. Applied raw, the floor was US$300m in
# the US but KRW 300m (~US$0.2m), JPY 300m (~US$2m) and CNY 300m (~US$41m) elsewhere, so whether a peer was in the
# universe depended on the currency unit. The screener's own universe (screener_service) still passes the raw figure.
MIN_MARKET_CAP = 300_000_000

#: Listing currency of each comps market's screener market cap.
MARKET_LISTING_CCY: dict[str, str] = {"US": "USD", "HKSE": "HKD", "SES": "SGD", "JPX": "JPY", "KSC": "KRW",
                                      "SHH": "CNY", "SHZ": "CNY"}


def market_cap_floor(market: str, fx=None) -> tuple[float, str]:
    """(floor in the market's listing currency, basis) for MIN_MARKET_CAP US dollars. ``fx(from, to)`` defaults to
    src.tools.api.get_fx_rate (live, then its fallback table). No rate -> the raw figure, and the basis says so."""
    ccy = MARKET_LISTING_CCY.get(market, "USD")
    if ccy == "USD":
        return float(MIN_MARKET_CAP), "US$300m"
    # Rollback lever: COMPS_FLOOR_USD=off restores the raw listing-currency figure (the pre-2026-11-28 universe).
    if os.environ.get("COMPS_FLOOR_USD", "on").strip().lower() in ("0", "false", "no", "off"):
        return float(MIN_MARKET_CAP), f"raw {MIN_MARKET_CAP:,} {ccy} (COMPS_FLOOR_USD=off)"
    try:
        if fx is None:
            from src.tools.api import get_fx_rate as fx
        rate = fx("USD", ccy)
    except Exception:                                      # noqa: BLE001
        rate = None
    if not isinstance(rate, (int, float)) or rate <= 0:
        logger.warning("regional_comps: no USD->%s rate; %s floor left at the raw %s", ccy, market, MIN_MARKET_CAP)
        return float(MIN_MARKET_CAP), f"raw {MIN_MARKET_CAP:,} {ccy} (no USD->{ccy} rate)"
    return float(MIN_MARKET_CAP) * float(rate), f"US$300m at USD/{ccy} {float(rate):,.4f}"

# Peer floors for each rung of the ladder. Industry is the tighter grouping
# so it needs fewer names; sector is broader and noisier, so it needs more.
MIN_INDUSTRY_PEERS = 5
MIN_SECTOR_PEERS = 8

# Basket sizes — the largest names by market cap in each grouping. Capping
# keeps the weekly refresh affordable and keeps micro-caps from dominating a
# median through sheer count.
INDUSTRY_BASKET_SIZE = 20
SECTOR_BASKET_SIZE = 40

# Size cohorts.
#
# An equal-weighted median over a whole industry is a bad comp for a large
# company, and on HKEX it is badly wrong rather than merely imprecise. The
# "Internet Content & Information" basket runs from Tencent (HK$4.1tn) down
# to Inkeverse (HK$1.7bn) — a 2,400x span — so its median lands on de-rated
# micro-caps at ~8x earnings. Valuing Tencent off that number would roughly
# halve its intrinsic value against a peer set it has nothing in common with.
#
# So every grouping is stored twice: "all" (the full basket) and "large"
# (the upper half by market cap). A caller that knows the target's own
# market cap gets the cohort it actually belongs to. This is ordinary comp
# practice — large caps and small caps trade at different multiples — and it
# keeps the peer floors intact rather than lowering them.
COHORTS = ("large", "all")

# Staleness window for reads. Refresh is weekly; 14 days leaves room for one
# missed run before callers fall back to static.
MAX_AGE_DAYS = 14

# ── FCF yield validity band (owner decision 5, 2026-09-17) ─────────────────
#
# An FCF yield is the denominator of a capitalisation: value = FCF / yield.
# That makes it the one band in this table whose low end is not a data-quality
# question but an arithmetic one, and the two ends fail in opposite directions.
#
# At or below zero the reading is not a cheap stock, it is a company whose free
# cash flow is negative — and dividing by it does not produce a low value, it
# produces a NEGATIVE one, or an enormous one as the divisor approaches zero.
# SCHW's US peer median measured -0.003152 in BOTH cohorts, and the valuation
# leg that consumed it silently floored the quotient to 0.01: a 3.2x error
# manufactured inside a `max()`, invisible on the card, worth 100x FCF.
#
# The high end is tightened for a different reason. Above a 25% yield the
# reading is a distressed name or a one-off cash flow (an asset sale, a
# working-capital release), not a comparable. The band was ±50% before, so
# readings in (0.25, 0.50] — a 2x-to-4x capitalisation — were admitted into the
# median and dragged it up. Narrowing this side changes which peers reach the
# median, so it is a second effect of the same decision and is named as such in
# the changelog.
#
# These two numbers are PUBLIC and single-sourced on purpose. `_clean` below is
# one reader; `dcf_agent._compute_method_value`'s FCF-Yield leg is the other,
# and it refuses to publish a value from a target yield at or below the floor
# rather than flooring it. Two readers of one threshold must not be able to
# drift onto different numbers, which is the same discipline the CAGR gate's
# `_CAGR_DIVERGENCE_THRESHOLD` / `_CAGR_DIVERGENCE_HEADROOM` pair follows.
MIN_VALID_FCF_YIELD = 0.005
MAX_VALID_FCF_YIELD = 0.25

# Field -> (min, max) plausibility band. Values outside are dropped before
# the median, not clipped into it: a negative P/E is not a cheap stock, it
# is a loss-maker that does not belong in a P/E comp set at all.
_BANDS: dict[str, tuple[float, float]] = {
    "ev_ebitda":  (0.5, 100.0),
    "pe":         (1.0, 200.0),
    "ev_revenue": (0.05, 60.0),
    "pb":         (0.05, 30.0),
    "fcf_yield":  (MIN_VALID_FCF_YIELD, MAX_VALID_FCF_YIELD),
    "growth_avg": (-0.60, 2.00),
    # EV / operating cash flow -- the cash-flow multiple oil producers are
    # priced on (EV/DACF's reportable cousin). Same key-metrics-ttm call as
    # EV/EBITDA, so it costs no extra request.
    "ev_ocf":     (0.5, 60.0),
    # Return on invested capital, the second factor of the dynamic multiples
    # engine (a basket re-rates when its returns move against their own
    # history). Same key-metrics-ttm call, no extra request. The band drops the
    # readings that are an artefact of a near-zero or negative capital base.
    "roic":       (-0.50, 1.00),
    # EV over the member's mean EBITDA across the history window -- the
    # through-cycle multiple. Backfill-only for now (the weekly refresh sees
    # one year of EBITDA and cannot form it); same band as ev_ebitda.
    "ev_ebitda_norm": (0.5, 100.0),
    # Cross-sector audit E14 (2026-10-10): EV over mean EBIT margin x the year's revenue -- the through-cycle EV/EBIT
    # the EV/EBIT (norm) legs price on (they used the TRAILING ev_ebit). Backfill-only, like ev_ebitda_norm.
    "ev_ebit_norm": (0.5, 120.0),
    # Market cap over the member's mean net income: the through-cycle P/E, for
    # industries that anchor on earnings rather than EBITDA. Backfill-only.
    "pe_norm":    (1.0, 200.0),
    # Forward (next-twelve-months) multiples, on analyst consensus -- owner rule
    # 2026-09-21: "default to NTM EV/EBITDA or FY1/FY2 blended P/E rather than
    # trailing LTM figures to remove non-recurring restructuring or impairment
    # noise". They exist so a FORWARD leg can be priced on a forward multiple:
    # consensus NTM EPS x a trailing peer P/E pairs next year's earnings with
    # last year's multiple, and overstates every growing basket. Same bands as
    # their trailing counterparts. One extra FMP call per name (see `ntm_blend`).
    "pe_ntm":        (1.0, 200.0),
    "ev_ebitda_ntm": (0.5, 100.0),
    # Owner, 2026-10-06 (plan E23): the forward revenue multiple, so EV / NTM revenue legs pair next year's
    # revenue with a forward multiple (ALNY / REGN multiplied NTM revenue by a TRAILING peer EV/Revenue).
    "ev_revenue_ntm": (0.05, 60.0),
    # EV / EBIT, for the EV/EBIT legs (Wave 3: Boeing on a normalised EV/EBIT).
    # Those legs used to multiply EBIT by the peer EV/EBITDA -- a lower
    # multiple on a smaller base, understating every EV/EBIT leg. Derived from
    # fields the two TTM calls already return, so it costs no request:
    #     ev_ebit = evToEBITDATTM x ebitdaMarginTTM / ebitMarginTTM
    # None when the EBIT margin is not positive (a loss-maker has no EV/EBIT).
    "ev_ebit":       (0.5, 120.0),
    # Wave 8b step 3 (owner decision A, 2026-09-27): trailing synthetic FFO multiple, price / (net income +
    # D&A), the Nareit definition on the latest annual statements. Read for REIT-labelled members only (one
    # cash-flow call each), so the REIT profiles price their FFO leg on the live cohort instead of the
    # April table. FMP publishes no FFO line and no forward FFO; the forward escalator is the growth premium.
    "p_ffo":         (3.0, 120.0),
    # Owner, 2026-12-05 (loss-maker path, Q7): EV / gross profit, for a low-gross-margin loss-maker (automakers,
    # hardware) whose not-applicable earnings weight moves to it. Each member's EV/Revenue over its TTM gross margin
    # (ratios-ttm grossProfitMarginTTM, the call already made: no extra request); None when the gross margin is not
    # positive. Read only under LOSSMAKER_VALUATION; the band drops a near-zero gross margin's artefact.
    "ev_gross_profit": (0.1, 200.0),
}

#: A consensus figure resting on fewer analysts than this is one broker's model,
#: not a consensus. The basket median dampens it, but thin HK/SG coverage would
#: otherwise let a single estimate stand for a company.
MIN_NTM_ANALYSTS = 2

#: With no second fiscal year estimated, the first stands in for the next twelve
#: months only when it covers at least this much of them.
_NTM_FY1_ALONE_MIN_WEIGHT = 0.75

#: Same-market pools for industries whose individual baskets are too thin.
#: Hong Kong carries 4 integrated oil names, 2 E&P and 1 midstream; Singapore
#: about one per industry, so each fell to its whole Energy sector basket --
#: coal, solar and utilities included. A family pools only these industries,
#: on the same exchange (no market borrows another's multiples), and ranks
#: after the target's own industry and before its sector.
INDUSTRY_FAMILIES: dict[str, frozenset] = {
    "Oil, Gas & Coal (family)": frozenset({
        "Oil & Gas Integrated", "Oil & Gas Exploration & Production",
        "Oil & Gas Midstream", "Oil & Gas Refining & Marketing",
        "Oil & Gas Equipment & Services", "Oil & Gas Drilling", "Coal",
    }),
    # Wave 4 (owner, 2026-09-26). Wineries (3 US members) and Confectioners (3)
    # cannot stand alone in any market; HKSE has no Discount, Grocery or Food
    # Distribution members at all. The family is the fallback when the label's
    # own basket is below the floor, never a replacement for it.
    "Food & Beverage (family)": frozenset({
        "Beverages - Non-Alcoholic", "Beverages - Alcoholic",
        "Beverages - Wineries & Distilleries", "Food Confectioners", "Packaged Foods",
    }),
    "Grocery & Distribution (family)": frozenset({
        "Discount Stores", "Grocery Stores", "Food Distribution",
    }),
}


#: Profile-scoped peer baskets (Wave 3, owner 2026-09-22). One FMP label,
#: `Aerospace & Defense`, covers three businesses whose clusters trade at 15x,
#: 27x and unpriceable EV/EBITDA against a 23x basket median that describes
#: none of them. A profile basket is the SAME market's members filtered to a
#: named list -- curation, not automation, the house rule for peer sets --
#: with the same bands, the same median and the same floor of
#: MIN_INDUSTRY_PEERS, ranking ABOVE the industry rung for every field it
#: resolves. A name not in the members store simply does not count, and a
#: field under the floor falls to the industry rung and says so.
#:
#: Membership, with the reason each name is in (2026-09-22):
#:   Defense Primes: defence revenue share > ~70%, DoD/allied programme
#:     backlogs. LHX (defence electronics) and ESLT (Israeli defence
#:     electronics, ADR) are in; TXT (Bell/Cessna/industrial) is out; HII is
#:     out only because it is below the store's top-20 cap.
#:   Niche Aerospace Components: proprietary aftermarket parts with pricing
#:     power (TDG, HEI), forgings/structures (HWM), actuation and controls
#:     (CW, WWD). Exactly at the floor: one out-of-band reading and that field
#:     falls to the industry rung.
#: Commercial Aerospace & Engines (BA, GE) has no basket of its own: two names
#: is not a peer set, and both take the industry rung.
#: Wave 7 (owner decision 2, alternative, 2026-09-27): the three tech profiles whose static
#: table the wave demoted to a fallback take the baskets the table was re-derived from
#: (`docs/wave7_stage3_remap_proposal.md` section 3). Without them the "live cohort" for a
#: hyperscaler is whatever FMP industry the name carries -- Consumer Electronics for Apple,
#: Software - Infrastructure for Microsoft and Oracle (30.3x EV/EBITDA, six names), Internet
#: Content for Alphabet and Meta -- three cohorts for one profile, and the Stage 4 measurement
#: put MSFT at +51% and ORCL at +143% against spot on the second of them.
PROFILE_PEER_BASKETS: dict[str, dict[str, tuple[str, ...]]] = {
    "Defense Primes":              {"US": ("LMT", "RTX", "NOC", "GD", "LHX", "ESLT")},
    "Niche Aerospace Components":  {"US": ("TDG", "HEI", "HWM", "CW", "WWD")},
    # AAPL left 2026-10-10 (owner: not a hyperscaler; Consumer Technology Ecosystem, cross-market basket below).
    "Hyperscaler / Tech Conglomerate": {"US": ("MSFT", "GOOG", "META", "AMZN", "ORCL")},
    "Mature SaaS":                 {"US": ("CRM", "ADBE", "NOW", "INTU", "WDAY", "ADSK")},
    "Mature Platform":             {"US": ("GOOG", "META", "BKNG", "UBER", "EBAY", "SPOT")},
    "REIT (Specialty / OpCo)":     {"US": ("WELL", "VTR", "IRM", "EQIX", "DLR", "AMT", "CCI", "SBAC")},   # Wave 8b step 3
    # Wave 10 (owner, 2026-09-27): decisions 1, 3 and 4 (online travel and cruise populated to five or more)
    "Lodging (Asset-Light)":       {"US": ("MAR", "HLT", "IHG", "H", "WH", "CHH")},
    "Online Travel":               {"US": ("BKNG", "EXPE", "ABNB", "TCOM", "MMYT", "TRIP")},
    "Cruise Lines":                {"US": ("RCL", "CCL", "NCLH", "VIK", "LIND")},
    "City Gas Distribution (HK / China)": {"HKSE": ("0003.HK", "2688.HK", "0392.HK", "1193.HK", "0384.HK")},
    "Specialty & Generic Pharma":  {"US": ("TEVA", "ZTS", "VTRS", "ELAN", "ANIP")},
    # Plan IN1 (2026-10-04, MOH review): managed care prices on managed-care insurers, not on FMP's
    # "Healthcare Plans" label (Progyny; CVS and Cigna, whose earnings are pharmacy and PBM). Centene is
    # in the basket; a negative multiple falls out of the in-band median by itself.
    "Managed Care":                {"US": ("UNH", "ELV", "CNC", "HUM", "MOH", "OSCR", "ALHC")},
    # Owner, 2026-10-04 (Visa review, plan IV1): payment networks price on asset-light, high-ROIC toll
    # roads -- the networks plus exchange and ratings franchises -- not FMP's "Credit Services" label
    # (lenders: COF, SYF, SOFI, AFRM) nor processors (PYPL, FI, FIS: an 8.8x EV/EBITDA median ex-V,
    # the defect). Live 2026-10-04 ex-V: EV/EBITDA 17.9x, P/E 23.5x. The subject is excluded.
    "Payment Networks":            {"US": ("V", "MA", "AXP", "SPGI", "MCO", "ICE", "CME", "MSCI")},
    # Owner, 2026-10-06 (Pfizer, archetype consolidated_dcf): forward P/E, EV/EBITDA and dividend against
    # the big-pharma peers the owner named (Merck, Bristol Myers Squibb, Eli Lilly, AbbVie) and Pfizer.
    "Big Pharma (Consolidated DCF)": {"US": ("PFE", "MRK", "BMY", "LLY", "ABBV")},
    # Owner, 2026-10-07 (plan I9; REGN / ALNY reviews): commercial biotech prices on profitable large-cap
    # biopharma, not FMP's "Biotechnology" label (NTM EV/EBITDA 11.3x, P/E 15.7x on 2026-10-07).
    "Commercial Biotech":          {"US": ("AMGN", "GILD", "VRTX", "BIIB", "REGN", "ALNY", "INCY", "BMRN", "UTHR", "NBIX")},
    # Owner, 2026-10-07 (plan I10; BlackRock review): traditional and alternative managers apart -- BLK's
    # label basket held Brookfield notes and preferreds (NTM EV/EBITDA 7.4x vs 15.3x on 2026-10-07).
    "Asset Manager":               {"US": ("TROW", "BEN", "IVZ", "AMG", "JHG", "SEIC", "BLK")},
    "Alt Asset Manager":           {"US": ("BX", "KKR", "APO", "ARES", "CG", "OWL")},
    # Owner, 2026-09-28: Alibaba is not specialty retail. China Internet Platform prices its relative
    # legs on China internet peers (the owner's pins plus the store's internet, gaming and travel
    # platforms) instead of FMP's Specialty Retail label (Amazon, O'Reilly; Meituan, MINISO).
    "China Internet Platform":     {"HKSE": ("9988.HK", "0700.HK", "3690.HK", "9618.HK", "9999.HK", "9888.HK", "1024.HK", "9961.HK"),
                                    "US": ("BABA", "PDD", "JD", "BIDU", "NTES", "TCOM")},
    # Wave 8c (owner verdict C1): the Tier-1 landlords' own median carries their P/B and so the P/NAV read
    # on a published NAV; the broad HKSE diversified label sat at 0.30x with small-cap illiquidity in it.
    # Owner, 2026-12-05: SG hotel owner-operators (Hotel Grand Central, Bonvests, Stamford Land, Far East Orchard).
    "Hotel Owner-Operator (SG)": {"SES": ("H18.SI", "B28.SI", "H07.SI", "O10.SI")},
    "Landlord / Investment Property (HK)": {"HKSE": ("00016.HK", "01113.HK", "01997.HK", "01972.HK", "00012.HK", "00101.HK", "00014.HK", "00017.HK")},
    # Owner, 2026-11-25 (premium-franchise review, option A): a membership warehouse club prices on the
    # membership / scale grocers, not FMP's "Discount Stores" label (TGT, DG, DLTR, OLLI: 18.4x P/E against
    # COST at 52.5x). Live 2026-11-25 ex-COST: P/E 32.3x, NTM EV/EBITDA 13.4x, FCF yield 1.8%. Three names
    # is the whole like-for-like set, so the basket carries its own floor (BASKET_FLOORS).
    "Membership / Subscription Retail": {"US": ("COST", "WMT", "PSMT", "BJ")},
    # Owner, 2026-11-28 (Korea decision 5): Korea has two listed car makers worth the name (Hyundai, Kia; KG Mobility
    # is loss-making at KRW 0.4tn), below the KSC "Auto - Manufacturers" floor, so Hyundai priced on the engine's
    # 18x / 2.0x / 12x literals. A Korean autos basket from the KSC store instead: the OEMs plus the large tier-1
    # suppliers that sell into them (Mobis, Hanon, HL Mando, Hyundai Wia, Hankook Tire). Measured on the KSC+KOE
    # refresh of 2026-11-28 ex-Hyundai: P/E 9.13x (n=5), EV/EBITDA 4.67x (n=7), P/B 0.59x (n=7), NTM P/E 7.38x,
    # NTM EV/EBITDA 3.64x (n=6). Korea only: other markets keep their own label baskets.
    "Automotive (OEM)":            {"KSC": ("000270.KS", "003620.KS", "012330.KS", "018880.KS", "204320.KS",
                                            "011210.KS", "161390.KS")},
}

#: Owner-approved thin baskets: the peer floor a named basket clears instead of MIN_INDUSTRY_PEERS. A
#: like-for-like set this small is a decision, so it is listed here rather than lowered for every basket.
BASKET_FLOORS: dict[str, int] = {
    "Parking Operator": 3,                          # Park24, Nippon Parking, Paraca (owner, 2026-12-24)
    "CN server makers": 3,                          # Dawning's own five peers (owner, 2026-12-23)
    "Money Center Bank (EU)": 4,                    # StanChart, BNP, Barclays, Citi, DBS (owner, 2026-11-27)
    "Payment Networks: Global": 3,                  # display only (owner, 2026-11-27)
    "Hyper-Growth Platform": 4,                     # MELI's marketplace basket, six names (owner, 2026-11-27)
    "Membership / Subscription Retail": 3,          # WMT, PSMT, BJ once COST is out (owner, 2026-11-25)
    "Consumer Technology Ecosystem: Hardware": 3,   # SONY, Xiaomi, Logitech, Garmin, Nintendo (owner, 2026-12-04)
    "Consumer Technology Ecosystem: Services": 4,   # MSFT, GOOGL, META, V, MA, SPGI (owner, 2026-11-25)
    "Memory / DRAM-NAND": 3,                        # MU, Kioxia, Nanya + the other Korean maker (owner, 2026-11-28)
    "Korean Tech Hardware": 4,
    "Hotel Owner-Operator (SG)": 3,
    "CN SHIPBUILDING": 3,                           # CSSC's peers are three listed yards / engine makers (2026-12-15)                 # H18, B28, H07, O10 -- the SG hotel owners (owner, 2026-12-05)                      # Samsung's non-memory peers (owner, 2026-11-28)
}


#: Owner, 2026-10-07 (plan I10): a company whose revenue spans two curated baskets prices on their
#: blend, weighted by revenue mix (BlackRock: ~75% traditional / iShares, ~25% private markets and Aladdin).
TICKER_BASKET_BLENDS: dict[str, tuple[tuple[str, float], ...]] = {
    "BLK": (("Asset Manager", 0.75), ("Alt Asset Manager", 0.25)),
    # Owner, 2026-11-28 (Korea recommendations 2 and 3): Samsung Electronics' group legs price on its memory peers
    # and its Korean non-memory peers, weighted by revenue mix. Weight derived from the cited FY2026E segment
    # revenue in the Samsung `sotp` pre-fill (Mirae Asset, pending acceptance): DS KRW 509.8tn of 754.3tn = 67.6% ->
    # 0.68 (DS includes foundry / System LSI, so it slightly overstates memory); DX + SDC + Harman 32.4% -> 0.32.
    "005930.KS": (("Memory / DRAM-NAND", 0.68), ("Korean Tech Hardware", 0.32)),
    "005935.KS": (("Memory / DRAM-NAND", 0.68), ("Korean Tech Hardware", 0.32)),
}

#: Owner, 2026-10-07 (plan I11; Sheng Siong review): a curated basket whose members trade on markets the
#: comps store does not cover. An owner-named exception to "no market borrows another's multiples": SGX
#: has too few grocers. Members are refreshed weekly into the store under CROSS_MARKET_EXCHANGE.
CROSS_MARKET_EXCHANGE = "XMKT"
CROSS_MARKET_BASKETS: dict[str, dict] = {
    "Grocery & Discount Retail": {"markets": ("SES",),
                                  "symbols": ("D01.SI", "CPALL.BK", "CPAXT.BK", "BJC.BK", "PGOLD.PS", "8267.T",
                                              "WOW.AX", "COL.AX", "OV8.SI")},
    # Owner, 2026-10-10 (AAPL spec): ecosystem monetisation (MSFT, GOOGL) and the hardware floor (Samsung, Sony) --
    # a blended basket no single market or label holds. Owner, 2026-12-09 (analyst review): the luxury houses
    # (RMS.PA, MC.PA) are replaced by the 2026-12-04 branded consumer-device OEMs, so the peer table and the
    # P/FCF fallback sit on the same premise as the SOTP hardware basket. Rollback: restore RMS.PA, MC.PA.
    "Consumer Technology Ecosystem": {"markets": ("US",),
                                      "symbols": ("MSFT", "GOOGL", "005930.KS", "SONY", "1810.HK", "LOGI", "GRMN",
                                                  "7974.T")},
    # Owner, 2026-11-25 (premium-franchise review): the AAPL hardware + services SOTP prices each segment on
    # live forward P/E medians instead of the 2026-10-10 fixed 16.5x / 29x. Hardware: premium consumer hardware
    # and luxury annuity brands; services: asset-light platform and network franchises. Not profile baskets
    # (no `markets`): read only by the SOTP leg, refreshed weekly with the rest of this exchange.
    # Owner, 2026-12-04 (connector sweep 1a, docs/CONNECTOR_SWEEP_FIXES.md): the 2026-11-25 hardware set (SONY,
    # RMS.PA, MC.PA, RACE) priced iPhone/Mac/iPad on two luxury houses and a sports-car maker (23.56x NTM in prod
    # 2026-12-03). Replaced by the branded consumer-device OEMs (candidate 1, approved). The owner's 15-18x
    # premium-OEM band is REFERENCE only (1b): it does not cap the live median. Live NTM P/E, FMP analyst-estimates blend, 2026-12-04: SONY 19.71x,
    # Xiaomi 19.26x, Logitech 17.16x, Garmin 25.71x, Nintendo 24.30x -> median 19.71x (no MAD trim). Candidate 2 adds
    # the PC / handset assemblers (HPQ 9.85x, DELL 10.45x, Lenovo 6.88x, ASUS 9.15x) -> 13.80x. Samsung (2.54x NTM at
    # the memory peak) is trimmed as an outlier and left out. Rollback: restore the four symbols above.
    "Consumer Technology Ecosystem: Hardware": {"markets": (),
                                                "symbols": ("SONY", "1810.HK", "LOGI", "GRMN", "7974.T")},
    "Consumer Technology Ecosystem: Services": {"markets": (),
                                                "symbols": ("MSFT", "GOOGL", "META", "V", "MA", "SPGI")},
    # Owner, 2026-11-25 (HK/SG audit): SGX has one airline, one exchange and four planters, so these legs priced on
    # the engine's literal 12x / 18x / 2.0x. Full-service network carriers (not the loss-making Chinese state
    # carriers); listed exchanges and clearing houses (not the ratings and data firms of the US label SGX was
    # borrowing); Asian planters and global agri-processors for Wilmar.
    "Airlines": {"markets": ("SES",),
                 "symbols": ("0293.HK", "QAN.AX", "9201.T", "9202.T", "003490.KS", "DAL", "UAL")},
    "Market Infrastructure (SG)": {"markets": ("SES",),
                                   "symbols": ("0388.HK", "ASX.AX", "8697.T", "CME", "ICE", "NDAQ", "CBOE")},
    "Agribusiness & Food (SG)": {"markets": ("SES",),
                                 "symbols": ("E5H.SI", "EB5.SI", "P8Z.SI", "VC2.SI", "ADM", "BG")},
    # Owner, 2026-11-27: SGX lists three banks, so each SG bank's peer set was the other two. ASEAN universal banks
    # beside them (Maybank, CIMB, BCA, Kasikorn, Bangkok Bank). The bank P/E prices on the bank calibration; these
    # feed the peer cross-check and the peer table.
    "Money Center Bank (SG)": {"markets": ("SES",),
                               "symbols": ("D05.SI", "O39.SI", "U11.SI", "1155.KL", "1023.KL", "BBCA.JK",
                                           "KBANK.BK", "BBL.BK")},
    # Owner, 2026-11-28: the three Japanese megabanks are each other's peer set (FMP labels Mizuho "Banks - Regional",
    # so the label cohort split them).
    "Money Center Bank (JP)": {"markets": ("JPX",), "symbols": ("8306.T", "8316.T", "8411.T")},
    # Owner, 2026-11-27: HSBC's HKSE label peers were the Chinese state banks; a global universal-bank set instead.
    "Money Center Bank (EU)": {"markets": ("HKSE",),
                               "symbols": ("2888.HK", "BNP.PA", "BARC.L", "C", "D05.SI")},
    # Owner, 2026-11-28 (option A): SGX lists Singtel, StarHub and Keppel Infrastructure Trust, so once Singtel is out
    # the label set is one telco and a trust -- under the peer floor, and Singtel's 40% EV/EBITDA leg priced on the
    # static 12x (first prod health report). StarHub beside Telstra (Optus's market), Spark, HKT, Maxis, CelcomDigi
    # and AIS: 8.9x TTM / 8.2x NTM EV/EBITDA at derivation. Left out: Telkom Indonesia and XL (Telkomsel is a Singtel
    # associate; Indonesian discount, 3-4x), Chorus (fibre wholesale), China Unicom (state carrier), NTT. Singtel's
    # own 14.4x carries its associates in EV but not EBITDA; the stakes are bridged at market separately.
    "Telco / Infrastructure (SG)": {"markets": ("SES",),
                                    "symbols": ("CC3.SI", "TLS.AX", "SPK.NZ", "6823.HK", "6012.KL", "6947.KL",
                                                "ADVANC.BK")},
    # Owner, 2026-11-27: no card network lists outside the US; FMP's "Credit Services" label abroad is leasing
    # and consumer credit (ORIX, Samsung Card). Profitable payment processors, read by the peer table only.
    "Payment Networks: Global": {"markets": (),
                                 "symbols": ("ADYEN.AS", "3769.T", "300773.SZ", "377300.KS")},
}

#: Owner, 2026-11-28 (Korea recommendation 2): memory makers price on the listed memory makers, not on FMP's
#: "Semiconductors" label -- once KOSDAQ joined the KSC universe that label was 18 names at 25.4x P/E, mostly HBM
#: equipment and materials suppliers, and SK hynix's IV doubled on it. Micron, Kioxia and Nanya plus the two Korean
#: makers (each excluded when it is the subject; Samsung's preferred line excludes its common). KSC only: Micron
#: keeps its own US label basket. Samsung is in because its earnings are memory-led this cycle (its group legs blend
#: this basket with Korean Tech Hardware, TICKER_BASKET_BLENDS).
CROSS_MARKET_BASKETS["Memory / DRAM-NAND"] = {"markets": ("KSC", "JPX"),   # JPX: Kioxia (owner, 2026-12-01)
                                             "symbols": ("MU", "285A.T", "2408.TW", "000660.KS", "005930.KS")}
#: Owner, 2026-12-24 (Azoom): the listed Japanese parking operators. Held here because the Tokyo refresh keeps names above
#: the size floor (Paraca is 19bn yen) and FMP files the three under different labels. `reconcile_ebit`: a member whose
#: quarters do not add up to its reported year is corrected (Park24 FY10/2026: 51.7bn against 41.7bn reported).
CROSS_MARKET_BASKETS["Parking Operator"] = {"markets": ("JPX",), "symbols": ("4666.T", "2353.T", "4809.T"),
                                            "reconcile_ebit": True}
#: Owner, 2026-11-28 (Korea recommendation 3): Samsung's non-memory businesses -- TVs / appliances (LG Electronics),
#: display (LG Display), handset camera modules and components (LG Innotek, Samsung Electro-Mechanics) and foundry
#: (DB HiTek) -- on Korean peers. Read only through the Samsung blend (no `markets`).
CROSS_MARKET_BASKETS["Korean Tech Hardware"] = {"markets": (),
                                               "symbols": ("066570.KS", "034220.KS", "011070.KS", "009150.KS",
                                                           "000990.KS")}

#: Owner, 2026-11-27 (MELI 4B): MELI -- the only name on the profile -- prices its EV/NTM revenue and EV/EBITDA legs
#: on listed marketplaces instead of the generic US Tech cohort (4.67x EV/Rev) or the static 55x sub-type row.
CROSS_MARKET_BASKETS["Hyper-Growth Platform"] = {"markets": ("US",),
                                                "symbols": ("EBAY", "ETSY", "AMZN", "BABA", "PDD", "SE")}

#: Loss-maker gaps item 3 (2026-12-05, gap 7; members ACCEPTED by the owner 2026-12-05, read only under LOSSMAKER_VALUATION): the deep-tech and
#: GPU-cloud profiles' own baskets. All members are US listings (`home`), held under XMKT because the US refresh keeps
#: the 20 largest names of each FMP label and these sit under labels they are not (airlines, aerospace primes, capital
#: markets, software). `markets` is empty, so nothing reads them except profile_basket_multiples under the flag
#: (LOSSMAKER_PROFILE_BASKETS). EMPTY IN PROD UNTIL FETCHED: the steward's XMKT hygiene fetches a basket with a member
#: missing from the store (steward._xmkt_missing_baskets), and the weekly XMKT refresh keeps them. Live readings at
#: derivation (FMP, 2026-12-05) are in docs/LOSSMAKER_VALUATION.md section 7.
CROSS_MARKET_BASKETS["AI Infrastructure: GPU Cloud & AI Hosting (US)"] = {
    "markets": (), "home": "US", "flag": "LOSSMAKER_VALUATION",
    "symbols": ("CRWV", "NBIS", "IREN", "APLD", "WULF", "CIFR", "CORZ", "HUT")}
CROSS_MARKET_BASKETS["Quantum Computing (US)"] = {
    "markets": (), "home": "US", "flag": "LOSSMAKER_VALUATION",
    "symbols": ("IONQ", "RGTI", "QBTS", "QUBT")}
CROSS_MARKET_BASKETS["eVTOL / Advanced Air Mobility (US)"] = {
    "markets": (), "home": "US", "flag": "LOSSMAKER_VALUATION",
    "symbols": ("JOBY", "ACHR", "EH", "EVEX", "EVTL", "BETA")}
#: profile -> its loss-maker basket (above). profile_basket_multiples reads it only with LOSSMAKER_VALUATION on, and
#: only for a subject listed in the basket's home market; off, these profiles keep every reading they had.
LOSSMAKER_PROFILE_BASKETS: dict[str, str] = {
    "AI Infrastructure / Neocloud": "AI Infrastructure: GPU Cloud & AI Hosting (US)",
    "Quantum Computing / Pre-revenue Hardware": "Quantum Computing (US)",
    "Pre-revenue Aerospace / eVTOL": "eVTOL / Advanced Air Mobility (US)",
}

#: Owner, 2026-12-02 (Japan segment SOTP; baskets, mapping and floor ACCEPTED 2026-12-02): the peer sets the profit-based segment
#: SOTP cross-check (src/agents/analysis/segment_earnings_sotp.py) reads, one per segment type. Japanese listings
#: where Japan has the business (games, IT services, steel, chemicals, utilities, real estate, trading), global ones
#: where it does not (recorded music, film studios, image sensors, grid equipment, rail, two-wheelers, miners).
#: No `markets`: read only by the cross-check, refreshed weekly with the rest of this exchange. EV/EBIT baskets
#: price operating-profit segments (Sony, Hitachi, Toyota, Honda); P/E baskets price the trading houses' segment net
#: income. The valued company is always excluded from its own basket.
SEGMENT_BASKETS: dict[str, tuple[str, ...]] = {
    # EV/EBIT -- operating-profit filers
    "Segment: Video Games": ("7974.T", "9697.T", "9684.T", "7832.T", "9766.T", "3635.T", "6460.T"),
    "Segment: Recorded Music": ("UMG.AS", "WMG", "352820.KS", "035900.KQ", "041510.KQ", "122870.KQ", "7860.T"),
    "Segment: Film & TV Content": ("9602.T", "9605.T", "9468.T", "9601.T", "DIS", "WBD"),
    "Segment: Image Sensors & Semiconductors": ("6723.T", "6963.T", "ON", "STM", "NXPI", "603501.SS"),
    "Segment: Consumer Electronics": ("6752.T", "7751.T", "6724.T", "6753.T", "6632.T", "066570.KS"),
    "Segment: IT Services": ("6702.T", "6701.T", "4307.T", "9719.T", "3626.T", "4739.T"),
    "Segment: Power & Grid Equipment": ("6504.T", "6508.T", "ENR.DE", "GEV", "ABBN.SW", "SU.PA"),
    "Segment: Rail & Mobility Systems": ("ALO.PA", "WAB", "CAF.MC", "KBX.DE", "7012.T", "TLGO.MC"),
    "Segment: Industrial & Building Systems": ("6503.T", "6367.T", "6954.T", "6506.T", "6273.T", "OTIS"),
    # Hyundai and Kia join the Japanese makers: ex-Toyota, Honda (loss) and Nissan (loss) the Japan-only set was four
    # names and fell below its floor after the screen on the 2026-12-02 refresh.
    "Segment: Automakers": ("7203.T", "7267.T", "7269.T", "7270.T", "7261.T", "7211.T", "7201.T", "7202.T",
                            "005380.KS", "000270.KS"),
    "Segment: Motorcycles & Power Products": ("7272.T", "HOG", "EICHERMOT.NS", "BAJAJ-AUTO.NS", "HEROMOTOCO.NS",
                                              "TVSMOTOR.NS"),
    # P/E -- the trading houses' segment net income
    "Segment: Metals & Mining": ("BHP", "RIO", "VALE", "GLEN.L", "5713.T", "5711.T"),
    "Segment: Energy & Resources": ("1605.T", "1662.T", "5020.T", "5019.T", "SHEL", "WDS.AX"),
    "Segment: Chemicals": ("4005.T", "4188.T", "4183.T", "3407.T", "4043.T", "4021.T"),
    "Segment: Food & Agri": ("2802.T", "2282.T", "2269.T", "2897.T", "ADM", "BG"),
    "Segment: Machinery & Mobility": ("6301.T", "6326.T", "7011.T", "7012.T", "8015.T", "7211.T"),
    "Segment: Steel": ("5401.T", "5411.T", "5406.T", "5444.T", "5463.T", "5471.T"),
    "Segment: Consumer & Retail": ("3382.T", "8267.T", "3402.T", "8233.T", "3086.T", "9983.T"),
    "Segment: Telecom, Media & IT": ("9432.T", "9433.T", "9434.T", "4739.T", "4307.T", "9719.T"),
    "Segment: Real Estate & Leasing": ("8801.T", "8802.T", "8830.T", "3289.T", "8591.T", "8593.T"),
    "Segment: Power & Infrastructure": ("9502.T", "9503.T", "9513.T", "9519.T", "9506.T", "9531.T"),
}
for _seg_basket, _seg_syms in SEGMENT_BASKETS.items():
    CROSS_MARKET_BASKETS[_seg_basket] = {"markets": (), "symbols": _seg_syms}
    BASKET_FLOORS[_seg_basket] = 4          # accepted (owner, 2026-12-02): four must survive the screen (3x-capped)

#: Owner, 2026-12-02 (Japan recommendation 4; members PROPOSED): the five sogo shosha plus Toyota Tsusho and Sojitz
#: price each other's P/E and P/B -- FMP's JPX "Conglomerates" label also holds Hitachi, Toshiba-era industrials
#: and holdcos. The valued house is excluded from its own median.
PROFILE_PEER_BASKETS["Trading House (Sogo Shosha)"] = {"JPX": ("8058.T", "8001.T", "8031.T", "8053.T", "8002.T",
                                                               "8015.T", "2768.T")}

#: Owner, 2026-11-27: the peer table's global columns for a profile whose label is a different business
#: abroad. Display only; the valuation keeps its own basket.
GLOBAL_PEER_TABLE_BASKETS: dict[str, str] = {"Payment Networks": "Payment Networks: Global"}


def reconcile_ttm_to_reported_year(symbol: str, mm: dict, annual: Optional[list] = None,
                                   quarters: Optional[list] = None) -> dict:
    """The multiples with EV/EBIT and EV/EBITDA restated when the last reported year's quarters do not add up to it.

    The trailing figure is the sum of four quarters; when the last year's own four miss its reported figure by more than
    5%, the gap sits in its closing quarter (the year less nine months is how it is derived). While that quarter is inside the trailing window the
    gap is taken out: multiple x (sum of quarters) / (sum - gap). Unchanged when the statements are missing or agree."""
    if annual is None:
        annual = _fmp_get(f"{_STABLE}/income-statement", {"symbol": symbol, "period": "annual", "limit": 1}, api_key=None)
    if quarters is None:
        quarters = _fmp_get(f"{_STABLE}/income-statement", {"symbol": symbol, "period": "quarter", "limit": 8}, api_key=None,
                            uncap=True)                         # _fmp_get stops at 5 rows otherwise; i + 4 needs up to 7
    if not (isinstance(annual, list) and annual and isinstance(quarters, list) and len(quarters) >= 4):
        return mm
    qs = sorted((q for q in quarters if q.get("date")), key=lambda q: str(q["date"]), reverse=True)
    i = next((k for k, q in enumerate(qs) if str(q["date"]) == str(annual[0].get("date"))), None)
    if i is None or i > 3 or len(qs) < i + 4:
        return mm
    out, notes = dict(mm), {}
    for field, item in (("ev_ebit", "ebit"), ("ev_ebitda", "ebitda")):
        fy = _safe_float(annual[0].get(item))
        year = [_safe_float(q.get(item)) for q in qs[i:i + 4]]
        ttm = [_safe_float(q.get(item)) for q in qs[:4]]
        if not (fy and fy > 0) or None in year or None in ttm or not out.get(field):
            continue
        gap = sum(year) - fy
        if abs(gap) <= 0.05 * fy or sum(ttm) <= 0 or sum(ttm) - gap <= 0:
            continue
        out[field] = out[field] * sum(ttm) / (sum(ttm) - gap)
        notes[field] = {"quarters": sum(year), "reported_year": fy, "before": mm[field], "after": out[field]}
    if notes:
        out["ttm_reconciled"] = notes
        logger.info("regional_comps: %s trailing profit restated to its reported year: %s", symbol, notes)
    return out


def refresh_cross_market_baskets(fetch=None, tc_fetch=None) -> int:
    """Fetch every cross-market basket member's multiples and store them as members of
    CROSS_MARKET_EXCHANGE (same row format as a market's members). Returns rows written.

    Owner, 2026-12-01 (D-new-5): a member of a through-cycle basket (through_cycle_pe.BASKETS) also stores its
    through-cycle P/E -- price over its ten-year average EPS -- with every input (as_of, price, the EPS by year), so
    the memory `P/E (norm)` leg prices normalised EPS on a multiple of the same basis. `tc_fetch(symbol, as_of)`
    defaults to the live reader only when `fetch` does too (a test's injected fetch never reaches FMP)."""
    from src.data import through_cycle_pe as _tc
    if tc_fetch is None and fetch is None:
        tc_fetch = _tc.fetch_peer_reading
    fetch = fetch or fetch_name_multiples
    as_of = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _tc_syms = {s.upper() for b in _tc.BASKETS for s in ((CROSS_MARKET_BASKETS.get(b) or {}).get("symbols") or ())}
    _tc_seen: dict[str, dict] = {}
    rows: list[dict] = []
    _seen: dict[str, dict] = {}                 # a name in two baskets is fetched once
    for profile, spec in CROSS_MARKET_BASKETS.items():
        for sym in spec.get("symbols") or ():
            if sym not in _seen:
                try:
                    _seen[sym] = fetch(sym) or {}
                    if spec.get("reconcile_ebit") and _seen[sym] and fetch is fetch_name_multiples:
                        _seen[sym] = reconcile_ttm_to_reported_year(sym, _seen[sym])
                except Exception:                              # noqa: BLE001
                    _seen[sym] = {}
            mm = _seen[sym]
            if not mm:
                continue
            vals = {}
            for field in FIELDS:
                v = mm.get(field)
                try:
                    f = float(v) if v is not None else None
                except (TypeError, ValueError):
                    f = None
                lo, hi = _BANDS[field]
                vals[field] = {"value": f, "in_band": f is not None and not math.isnan(f) and lo <= f <= hi}
            try:
                _cls = get_fmp_classification(sym) or {}
            except Exception:                                  # noqa: BLE001
                _cls = {}
            _store_investment_shares(vals, sym, _cls.get("sector"), _cls.get("industry"), mm)
            if _multiples_mcap(mm):
                vals["_mcap_multiples"] = {"value": _multiples_mcap(mm), "in_band": False}
            if tc_fetch is not None and sym.upper() in _tc_syms:
                if sym.upper() not in _tc_seen:
                    try:
                        _tc_seen[sym.upper()] = tc_fetch(sym, as_of) or {}
                    except Exception:                          # noqa: BLE001
                        _tc_seen[sym.upper()] = {}
                if _tc_seen[sym.upper()]:
                    vals[_tc.FIELD] = dict(_tc_seen[sym.upper()])
            rows.append({"level": "profile", "key": profile, "cohort": "all", "symbol": sym.upper(),
                         "name": mm.get("name") or _cls.get("name") or sym, "market_cap": mm.get("market_cap"),
                         "metrics": vals})
    return save_members(CROSS_MARKET_EXCHANGE, rows, as_of)


def profile_basket_multiples(exchange: str, profile: Optional[str],
                             max_age_days: float = MAX_AGE_DAYS, exclude: Optional[str] = None) -> dict[str, dict]:
    """{field: {value, basis: "profile", cohort, peer_count, key, exchange, members}}
    for a profile with a curated basket in this market, else {}. `exclude` (owner, 2026-10-04,
    plan 1F.3): the valued company, which is not its own peer."""
    _blend = TICKER_BASKET_BLENDS.get(str(exclude or "").upper())
    # A Korean preferred line's issuer is its common line: neither is the other's peer (005935.KS excludes 005930.KS).
    try:
        from src.markets.korea import common_of as _kr_common
        exclude = _kr_common(exclude) or exclude
    except Exception:                                      # noqa: BLE001
        pass

    def _part(p):
        # A blend part is a curated basket of this market, or a cross-market basket read from the XMKT store.
        _xp = CROSS_MARKET_BASKETS.get(p)
        if _xp is not None:
            return basket_multiples(CROSS_MARKET_EXCHANGE, tuple(_xp.get("symbols") or ()), p,
                                    max_age_days=max_age_days, exclude=exclude)
        return basket_multiples(exchange, tuple((PROFILE_PEER_BASKETS.get(p) or {}).get(exchange) or ()), p,
                                max_age_days=max_age_days, exclude=exclude)

    if _blend:
        parts = [(_part(p), w) for p, w in _blend]
        out: dict[str, dict] = {}
        for field in FIELDS:
            cells = [(m.get(field), w) for m, w in parts]
            if all(c is not None and isinstance(c.get("value"), (int, float)) for c, _ in cells):
                out[field] = {"value": round(sum(c["value"] * w for c, w in cells), 6), "basis": "profile", "cohort": "all",
                              "peer_count": sum(int(c.get("peer_count") or 0) for c, _ in cells),
                              "key": " + ".join(f"{p} {w:.0%}" for p, w in _blend), "exchange": exchange,
                              "members": [s for c, _ in cells for s in (c.get("members") or [])],
                              # cross-sector audit E16 (2026-10-10): the blend names its peers like every basket
                              "members_used": [m for c, _ in cells for m in (c.get("members_used") or [])],
                              "subject_excluded": any(c.get("subject_excluded") for c, _ in cells)}
        if out:
            return out
    _xm = CROSS_MARKET_BASKETS.get(profile or "")
    if _xm and exchange in (_xm.get("markets") or ()):
        return basket_multiples(CROSS_MARKET_EXCHANGE, tuple(_xm.get("symbols") or ()), profile or "",
                                max_age_days=max_age_days, exclude=exclude)
    syms = (PROFILE_PEER_BASKETS.get(profile or "") or {}).get(exchange)
    if not syms:
        return {}
    return basket_multiples(exchange, tuple(syms), profile or "", max_age_days=max_age_days, exclude=exclude)


def lossmaker_profile_basket(exchange: str, profile: Optional[str], exclude: Optional[str] = None,
                             max_age_days: float = MAX_AGE_DAYS) -> dict[str, dict]:
    """The loss-maker profile basket's multiples (LOSSMAKER_PROFILE_BASKETS, gap 7) for a subject listed in the
    basket's home market, or {}. The caller reads it only with LOSSMAKER_VALUATION on."""
    name = LOSSMAKER_PROFILE_BASKETS.get(profile or "")
    spec = CROSS_MARKET_BASKETS.get(name or "") or {}
    if not name or exchange != spec.get("home"):
        return {}
    return basket_multiples(CROSS_MARKET_EXCHANGE, tuple(spec.get("symbols") or ()), name,
                            max_age_days=max_age_days, exclude=exclude)


def through_cycle_pe_basket(profile: Optional[str], exclude: Optional[str] = None,
                            max_age_days: float = MAX_AGE_DAYS, _part: bool = False) -> dict:
    """The through-cycle P/E a memory `P/E (norm)` leg prices on (owner, 2026-12-01, D-new-5), or {}.

    Median of the stored per-member through-cycle P/Es (price / ten-year average EPS, written by the XMKT refresh)
    over the profile's cross-market basket, the valued company excluded (a Korean preferred line's common too). A
    ticker with a basket blend (Samsung: 68% memory / 32% Korean Tech Hardware) takes the same weighted blend of the
    parts' through-cycle medians; any part without one leaves the blend unpriced ({}). The basket's own floor
    applies (BASKET_FLOORS). Read for any listing market: the memory makers' through-cycle P/E has no US-label
    equivalent, so MU and the US storage pins price this one leg on it.

    Returns {value, basis, cohort, peer_count, key, exchange, members_used: [{symbol, name, value, price, currency,
    eps, years, fy_first, fy_last, n}], excluded: [{symbol, reason}], window, min_years, as_of, blend?}."""
    from src.data import through_cycle_pe as _tc
    if not profile:
        return {}
    _blend = None if _part else TICKER_BASKET_BLENDS.get(str(exclude or "").upper())
    try:
        from src.markets.korea import common_of as _kr_common
        exclude = _kr_common(exclude) or exclude
    except Exception:                                      # noqa: BLE001
        pass
    if _blend:
        parts = [(p, w, through_cycle_pe_basket(p, exclude=exclude, max_age_days=max_age_days, _part=True))
                 for p, w in _blend]
        if not all(b.get("value") for _, _, b in parts):
            return {}
        return {"value": round(sum(float(b["value"]) * w for _, w, b in parts), 4), "basis": "profile", "cohort": "all",
                "peer_count": sum(int(b.get("peer_count") or 0) for _, _, b in parts),
                "key": " + ".join(f"{p} {w:.0%}" for p, w, _ in parts), "exchange": CROSS_MARKET_EXCHANGE,
                "members_used": [{**m, "part": p, "part_weight": w} for p, w, b in parts for m in b["members_used"]],
                "excluded": [{**x, "part": p} for p, _, b in parts for x in (b.get("excluded") or [])],
                "blend": [{"part": p, "weight": w, "value": b["value"],
                           "members": [m["symbol"] for m in b["members_used"]]} for p, w, b in parts],
                "window": parts[0][2].get("window"), "min_years": parts[0][2].get("min_years"),
                "as_of": min(str(b.get("as_of") or "") for _, _, b in parts),
                **({"subject_excluded": True} if any(b.get("subject_excluded") for _, _, b in parts) else {})}
    spec = CROSS_MARKET_BASKETS.get(profile) or {}
    syms = [str(s).upper() for s in (spec.get("symbols") or ())]
    if not syms:
        return {}
    _self = str(exclude or "").upper()
    _self_removed = _self in syms
    syms = [s for s in syms if s != _self]
    if not syms:
        return {}
    _ensure_table()
    try:
        marks = ",".join("?" for _ in syms)
        rows = _db.query(f"SELECT symbol, name, metrics_json, computed_at FROM regional_comps_members "
                         f"WHERE exchange = ? AND symbol IN ({marks})", [CROSS_MARKET_EXCHANGE, *syms]) or []
    except Exception as exc:                               # noqa: BLE001
        logger.warning("regional_comps through-cycle basket %r failed: %s", profile, exc)
        return {}
    cells: dict[str, tuple] = {}
    for r in rows:
        r = dict(r)
        age = _age_days(r.get("computed_at") or "")
        if r["symbol"] in cells or (age is not None and age > max_age_days):
            continue
        try:
            cell = (json.loads(r["metrics_json"] or "{}") or {}).get(_tc.FIELD)
        except (TypeError, ValueError):
            continue
        if isinstance(cell, dict):
            cells[r["symbol"]] = (cell, r.get("name") or r["symbol"], r.get("computed_at"))
    used, excluded = [], []
    for s in syms:
        if s not in cells:
            excluded.append({"symbol": s, "reason": "no through-cycle reading in the store"})
            continue
        cell, name, _at = cells[s]
        v = cell.get("value")
        if cell.get("in_band") and isinstance(v, (int, float)) and v > 0:
            used.append({"symbol": s, "name": name, "value": float(v), "pe": float(v), "price": cell.get("price"),
                         "currency": cell.get("currency"), "eps": cell.get("eps"), "years": cell.get("years"),
                         "fy_first": cell.get("fy_first"), "fy_last": cell.get("fy_last"), "n": cell.get("n"),
                         "as_of": cell.get("as_of") or _at})
        else:
            excluded.append({"symbol": s, "reason": cell.get("excluded") or "no positive through-cycle P/E",
                             "eps": cell.get("eps"), "n": cell.get("n")})
    floor = BASKET_FLOORS.get(profile, 3)
    if len(used) < floor:
        return {}
    return {"value": round(statistics.median(m["value"] for m in used), 4), "basis": "profile", "cohort": "all",
            "peer_count": len(used), "key": profile, "exchange": CROSS_MARKET_EXCHANGE, "members_used": used,
            "excluded": excluded, "window": _tc.WINDOW_YEARS, "min_years": _tc.MIN_YEARS,
            "as_of": min(str(m.get("as_of") or "") for m in used),
            **({"subject_excluded": True} if _self_removed else {})}


#: Wave 8c (owner verdict D): the developer cluster's basket and band.
DEVELOPER_CLUSTER_LABELS = ("Real Estate - Development", "Real Estate - Diversified")
DEVELOPER_CLUSTER_BAND = 0.15        # +/- trailing book multiple around the name's own
DEVELOPER_CLUSTER_MIN = 3


def developer_cluster_multiples(exchange: str, ticker: str, *, band: float = DEVELOPER_CLUSTER_BAND,
                                labels: tuple = DEVELOPER_CLUSTER_LABELS, max_age_days: float = MAX_AGE_DAYS) -> dict:
    """Medians over the solvent developers whose P/B sits within `band` of the name's own.

    Ownership is not the axis the market prices on (China Overseas Land at 0.28x sat with China Resources
    Land at 0.70x in one state-owned sub-cohort); asset quality, tier exposure and balance-sheet liquidity
    are, and the name's own book multiple is where the market has already priced them. Returns {} when the
    name has no stored P/B or fewer than DEVELOPER_CLUSTER_MIN peers sit in the band (the label cohort
    then applies), and {"_withheld": {...}} when the basket has no solvent member at all: no multiple is
    synthesised and the P/B leg stands down (the contagion invariant)."""
    _ensure_table()
    def _store_symbol(sym: str) -> str:
        s_ = str(sym).upper()
        if s_.endswith(".HK"):
            digits = s_.split(".")[0].lstrip("0") or "0"
            return digits.zfill(4) + ".HK"
        return s_
    def _canon(sym: str) -> str:
        s_ = str(sym).upper()
        if s_.endswith(".HK"):
            return s_.split(".")[0].zfill(5) + ".HK"
        return s_
    try:
        marks = ",".join("?" for _ in labels)
        rows = _db.query(
            f"SELECT symbol, metrics_json, computed_at FROM regional_comps_members "
            f"WHERE exchange = ? AND level = 'industry' AND cohort = 'all' AND key IN ({marks})", [exchange, *labels]) or []
    except Exception:                                      # noqa: BLE001
        return {}
    members: dict[str, dict] = {}
    for r in rows:
        r = dict(r)
        age = _age_days(r.get("computed_at") or "")
        if r["symbol"] in members or (age is not None and age > max_age_days):
            continue
        try:
            members[r["symbol"]] = json.loads(r["metrics_json"] or "{}")
        except (TypeError, ValueError):
            continue
    own_row = members.get(_store_symbol(ticker))
    own_pb = ((own_row or {}).get("pb") or {}).get("value")
    def _solvent(m: dict) -> bool:
        pe = (m.get("pe") or {})
        return bool(pe.get("in_band")) and isinstance(pe.get("value"), (int, float)) and pe["value"] > 0
    solvent = {s: m for s, m in members.items() if _solvent(m)}
    if not solvent:
        return {"_withheld": {"reason": "no solvent name in the developer basket", "basket": list(labels), "members": len(members)}}
    if not isinstance(own_pb, (int, float)) or own_pb <= 0:
        return {}
    cluster = {s: m for s, m in solvent.items()
               if isinstance((m.get("pb") or {}).get("value"), (int, float)) and abs(m["pb"]["value"] - own_pb) <= band
               and s != _store_symbol(ticker)}
    # Cross-sector audit E16 (2026-10-10): the valued name is located by its own P/B but is not in its own median
    # (plan 1F.3: the valued company is never its own peer); it used to sit in the cluster.
    if len(cluster) < DEVELOPER_CLUSTER_MIN:
        return {}
    key = f"DEV_CLUSTER (P/B within +/-{band:.2f}x of own {own_pb:.2f}x)"
    out: dict = {}
    for field in FIELDS:
        vals, used, named = [], [], []
        for s, m in cluster.items():
            cell = (m.get(field) or {})
            if cell.get("in_band") and isinstance(cell.get("value"), (int, float)):
                vals.append(float(cell["value"])); used.append(_canon(s))
                named.append({"symbol": _canon(s), "value": float(cell["value"])})
        kept, trimmed = robust_trim(field, list(zip(used, vals)))       # owner, 2026-11-25: every median screened
        if len(kept) < DEVELOPER_CLUSTER_MIN:
            continue
        _kept_syms = {s_ for s_, _ in kept}
        used = [s_ for s_ in used if s_ in _kept_syms]
        named = [n_ for n_ in named if n_["symbol"] in _kept_syms]
        vals = [v_ for _, v_ in kept]
        out[field] = {"value": round(statistics.median(vals), 6), "basis": "profile", "cohort": "all", "peer_count": len(vals),
                      "key": key, "exchange": exchange, "members": used, "members_used": named, "subject_excluded": True,
                      "excluded_loss_makers": sorted(_canon(s) for s in members if s not in solvent),
                      **({"members_trimmed": [{"symbol": s_, "value": v_} for s_, v_ in trimmed]} if trimmed else {})}
    return out


def label_member_symbols(exchange: str, label: str) -> list[str]:
    """The store's member symbols of one industry label (cohort all), store form."""
    _ensure_table()
    try:
        rows = _db.query("SELECT DISTINCT symbol FROM regional_comps_members WHERE exchange = ? AND level = 'industry' "
                         "AND key = ? AND cohort = 'all'", [exchange, label]) or []
    except Exception:                                      # noqa: BLE001
        return []
    return [dict(r)["symbol"] for r in rows]


def label_multiples_ruled(exchange: str, label: str, rule: dict, max_age_days: float = MAX_AGE_DAYS,
                          exclude: Optional[str] = None) -> dict[str, dict]:
    """Wave 9 (owner, 2026-09-27): a label's medians recomputed from its members with `rule["exclude"]`
    carved out and, when `rule["trim_field"]` is set, every member above median + trim_sigma x sigma on that
    field dropped. Basis "profile", key names the rule so the trace says which cohort priced the name."""
    def _store(sym: str) -> str:
        s_ = str(sym).upper()
        return (s_.split(".")[0].lstrip("0") or "0").zfill(4) + ".HK" if s_.endswith(".HK") else s_
    members = label_member_symbols(exchange, label)
    excl = {_store(x) for x in (rule.get("exclude") or [])}
    keep = [s for s in members if s not in excl]
    trimmed: list[str] = []
    tf, ts = rule.get("trim_field"), rule.get("trim_sigma")
    if tf and ts and keep:
        vals = {s: v for s, v in zip(keep, [basket_field_values(exchange, (s,), tf, max_age_days) for s in keep]) if v}
        xs = sorted(v[0] for v in vals.values())
        if len(xs) >= 4:
            med = xs[len(xs) // 2] if len(xs) % 2 else (xs[len(xs) // 2 - 1] + xs[len(xs) // 2]) / 2.0
            mean = sum(xs) / len(xs)
            sd = (sum((x - mean) ** 2 for x in xs) / (len(xs) - 1)) ** 0.5
            trimmed = [s for s, v in vals.items() if sd > 0 and v[0] > med + ts * sd]
            keep = [s for s in keep if s not in trimmed]
    if not excl and not trimmed:
        return {}
    tag = []
    if excl: tag.append("ex " + ", ".join(sorted(excl)))
    if trimmed: tag.append(f"trimmed >{ts:g} sigma on {tf}: " + ", ".join(sorted(trimmed)))
    return basket_multiples(exchange, tuple(keep), f"{label} ({'; '.join(tag)})", max_age_days=max_age_days,
                            exclude=exclude)                      # audit E16: never the valued company


def basket_field_values(exchange: str, syms: tuple, field: str, max_age_days: float = MAX_AGE_DAYS) -> list[float]:
    """The in-band values of one field across a basket's members (for a dispersion read), canonical or
    store symbol forms accepted."""
    if not syms:
        return []
    _ensure_table()
    def _store_symbol(sym: str) -> str:
        s_ = str(sym).upper()
        if s_.endswith(".HK"):
            digits = s_.split(".")[0].lstrip("0") or "0"
            return digits.zfill(4) + ".HK"
        return s_
    store = tuple({_store_symbol(x) for x in syms})
    try:
        marks = ",".join("?" for _ in store)
        rows = _db.query(f"SELECT symbol, metrics_json, computed_at FROM regional_comps_members WHERE exchange = ? AND symbol IN ({marks})",
                         [exchange, *store]) or []
    except Exception:                                      # noqa: BLE001
        return []
    seen, out = set(), []
    for r in rows:
        r = dict(r)
        if r["symbol"] in seen:
            continue
        age = _age_days(r.get("computed_at") or "")
        if age is not None and age > max_age_days:
            continue
        seen.add(r["symbol"])
        try:
            cell = (on_subject_ev_basis(json.loads(r["metrics_json"] or "{}")).get(field) or {})
        except (TypeError, ValueError):
            continue
        if cell.get("in_band") and isinstance(cell.get("value"), (int, float)):
            out.append(float(cell["value"]))
    return out


def basket_multiples(exchange: str, syms: tuple, key: str, *, max_age_days: float = MAX_AGE_DAYS,
                     exclude_loss_makers: bool = False, exclude: Optional[str] = None) -> dict[str, dict]:
    """Medians over an explicit member list (basis "profile", key as given).

    Wave 8b step 4 (owner decision D): with `exclude_loss_makers`, a member whose stored P/E is out of
    band or missing (net income not positive on the day the store was built) is dropped before every
    median and named in `excluded`, so an insolvent outlier cannot pull a sub-cohort's book multiple to
    liquidation levels. The distress gate itself runs on the valued name; this is its cohort-level proxy."""
    if not syms:
        return {}
    _ensure_table()
    # the store keeps FMP's symbol form (four-digit Hong Kong codes: 0688.HK); baskets are written in the
    # engine's canonical form (00688.HK); query on the store's form and report on the canonical one
    def _store_symbol(sym: str) -> str:
        s_ = str(sym).upper()
        if s_.endswith(".HK"):
            digits = s_.split(".")[0].lstrip("0") or "0"
            return digits.zfill(4) + ".HK"
        return s_
    _canon = {_store_symbol(x): str(x).upper() for x in syms}
    _self_removed = False
    if exclude:
        _self_removed = _canon.pop(_store_symbol(exclude), None) is not None   # plan 1F.3: never the valued company
        if not _canon:
            return {}
    syms = tuple(_canon)
    try:
        marks = ",".join("?" for _ in syms)
        _exs = POOLED_BASKET_EXCHANGES.get(exchange, (exchange,))
        rows = _db.query(
            f"SELECT symbol, name, market_cap, metrics_json, computed_at FROM regional_comps_members "
            f"WHERE exchange IN ({','.join('?' for _ in _exs)}) AND symbol IN ({marks})", [*_exs, *syms]) or []
    except Exception as exc:                                   # noqa: BLE001
        logger.warning("regional_comps profile basket %r failed: %s", key, exc)   # was `profile`: a NameError
        return {}
    metrics: dict[str, dict] = {}
    ident: dict[str, dict] = {}
    for r in rows:
        r = dict(r)
        age = _age_days(r.get("computed_at") or "")
        if _canon.get(r["symbol"], r["symbol"]) in metrics or (age is not None and age > max_age_days):
            continue
        try:
            metrics[_canon.get(r["symbol"], r["symbol"])] = on_subject_ev_basis(json.loads(r["metrics_json"] or "{}"))
            ident[_canon.get(r["symbol"], r["symbol"])] = {"name": r.get("name"), "market_cap": r.get("market_cap")}
        except (TypeError, ValueError):
            continue
    excluded: list[str] = []
    if exclude_loss_makers:
        for sym in list(metrics):
            pe_cell = (metrics[sym].get("pe") or {})
            if not (pe_cell.get("in_band") and isinstance(pe_cell.get("value"), (int, float)) and pe_cell["value"] > 0):
                excluded.append(sym); metrics.pop(sym)
    out: dict[str, dict] = {}
    # a sub-cohort is small by construction: three names is the floor, not the industry's five
    floor = 3 if exclude_loss_makers else MIN_INDUSTRY_PEERS
    # A curated basket is sized with its subject in it; taking the subject out costs it one seat, not
    # the basket (BABA's six-name China-internet basket fell to four P/E readings and the leg went to
    # FMP's "Specialty Retail" label at 24.4x).
    if _self_removed:
        floor = max(3, floor - 1)
    if key in BASKET_FLOORS:                # an owner-approved thin basket sets its own floor
        floor = BASKET_FLOORS[key]
    for field in FIELDS:
        cand = []
        for sym, m in metrics.items():
            cell = (m.get(field) or {})
            v = cell.get("value")
            if cell.get("in_band") and isinstance(v, (int, float)):
                cand.append(sym)
        if len(cand) < floor:
            continue
        # Owner, 2026-11-25: the curated basket is screened exactly like a label (market-cap sanity, MAD trim)
        # and must still clear its floor after the screen.
        sm = screened_median(field, cand, floor, value_of=lambda s_: metrics[s_][field]["value"],
                             symbol_of=lambda s_: s_, mcap_of=lambda s_: (ident.get(s_) or {}).get("market_cap"),
                             metrics_of=lambda s_: metrics.get(s_),
                             max_ratio=SEGMENT_TRIM_MAX_RATIO if key in SEGMENT_BASKETS else None)
        if "value" not in sm:
            continue
        used = [s_ for s_, _ in sm["kept"]]
        vals = [v_ for _, v_ in sm["kept"]]
        out[field] = {"value": round(sm["value"], 6), "basis": "profile", "cohort": "all",
                      "peer_count": len(vals), "key": key, "exchange": exchange, "members": used,
                      # REGN review (2026-10-07): the named members and values the median was taken over, so a
                      # curated basket is as auditable as an industry one ("no named peers" on every multiple).
                      "members_used": [{"symbol": sym, "name": (ident.get(sym) or {}).get("name") or sym,
                                        "market_cap": (ident.get(sym) or {}).get("market_cap"), "value": v_}
                                       for sym, v_ in zip(used, vals)],
                      **({"subject_excluded": True} if _self_removed else {}),
                      **_ev_basis_note(field, [metrics[s_] for s_ in used]),
                      **({"excluded_loss_makers": excluded} if exclude_loss_makers else {}),
                      **({"members_trimmed": [{"symbol": s_, "value": v_} for s_, v_ in sm["trimmed"]]}
                         if sm["trimmed"] else {}),
                      **({"excluded_mcap_mismatch": list(sm["mcap_mismatch"])} if sm["mcap_mismatch"] else {})}
    return out


def _ev_basis_note(field: str, member_metrics: list) -> dict:
    """Provenance for an EV field taken over members: the bridge basis, and any member left on the feed's basis."""
    basis = PEER_EV_BASIS.get()
    if field not in _EV_FIELDS or not basis:
        return {}
    restated = [m for m in member_metrics if ((m or {}).get(field) or {}).get("ev_basis")]
    out = {"ev_basis": EV_BASIS_LABEL.get(basis, basis) if restated else "cash only (feed)"}
    left = len(member_metrics) - len(restated)
    if restated and left:
        out["ev_basis_unrestated"] = left
    return out


def family_of(industry: Optional[str]) -> Optional[str]:
    """The pooled family an FMP industry belongs to, or None."""
    ind = (industry or "").strip()
    return next((f for f, members in INDUSTRY_FAMILIES.items() if ind in members), None)

FIELDS = tuple(_BANDS.keys())


# ── Universe ────────────────────────────────────────────────────────────────

# Depositary receipts name themselves. HPAD.SI is
#   "Ping An Insurance (Group) Company of China Ltd. Shs UnSp Singapore
#    Depositary Receipt Repr 1/2 Sh"
# — the #2 name by market cap on SGX and a wrapper over an HK-primary
# company. Cross-referencing company names against the other exchange
# catches HBND.SI (whose name is plain "Bank of China Limited") but misses
# this one, because the receipt suffix makes the names differ. The wrapper
# says what it is, so read that directly.
_RECEIPT_RE = re.compile(
    r"depositary receipt|depository receipt"
    r"|(?:un)?sponsored\s+adr"
    r"|(?<![A-Za-z])(?:ADR|GDR|SDR)(?![A-Za-z])",
    re.IGNORECASE,
)


# Owner, 2026-10-06 (BlackRock review, plan E30): the screener lists preferreds, baby bonds and
# subordinated notes as "companies" -- BLK's peers held Brookfield Finance notes (BNH, BNJ), an Apollo
# junior subordinated note (APOS) and a Strive perpetual preferred (SATA). Their "multiples" are a coupon
# over a par price, not a valuation.
_NON_COMMON_RE = re.compile(
    r"\bpreferred\b|\bpfd\b|\bpref\b|\bnotes?\b|\bdebentures?\b|\bsubordinated\b|\bperpetual\b"
    r"|\bfixed[- ]to[- ]floating\b|\bfixed[- ]rate\b|\bresettable\b|\bbaby bond\b|\bdepositary shares\b"
    r"|\d+(?:\.\d+)?\s*%|\bseries [a-z]\b.*\b(?:share|stock)s?\b",
    re.IGNORECASE,
)


def is_non_common_security(name: Optional[str], symbol: Optional[str] = None) -> bool:
    """True for preferreds, notes, debentures and other fixed-income lines listed as equities."""
    if _NON_COMMON_RE.search(name or ""):
        return True
    sym = str(symbol or "")
    return bool(re.search(r"(-P[A-Z]?|\^|\.PR[A-Z]?|-PR[A-Z]?)$", sym))


def is_depositary_receipt(name: Optional[str]) -> bool:
    """True when a listing is a receipt over a security listed elsewhere."""
    return bool(_RECEIPT_RE.search(name or ""))


_NAME_NOISE = re.compile(
    r"\b(limited|ltd|holdings|holding|group|company|co|inc|corporation|corp|"
    r"plc|the|public|berhad|sa|nv|se|ag)\b"
)


def normalize_name(name: Optional[str]) -> str:
    """Company name reduced to a comparable core, for de-duplication."""
    n = re.sub(r"[^a-z0-9 ]", " ", (name or "").lower())
    n = _NAME_NOISE.sub(" ", n)
    return re.sub(r"\s+", " ", n).strip()


def fetch_universe(market: str, min_market_cap: Optional[float] = None) -> list[dict]:
    """Actively-traded operating companies in `market`.

    `market` is a MARKETS key, so the US pass unions its three exchanges.
    Returns [{symbol, name, sector, industry, market_cap, price, beta}, ...]
    sorted by market cap descending. ``min_market_cap`` is in the listing currency; None keeps the raw
    MIN_MARKET_CAP figure (the screener's universe). The comps refresh passes market_cap_floor(market).
    """
    _floor = float(MIN_MARKET_CAP if min_market_cap is None else min_market_cap)
    rows: list = []
    for code in MARKETS.get(market, (market,)):
        page = _fmp_get(
            f"{_STABLE}/company-screener",
            {
                "exchange": code,
                "limit": 5000,
                "marketCapMoreThan": int(_floor),
                "isActivelyTrading": "true",
            },
            api_key=None,
            uncap=True,
        )
        if isinstance(page, list):
            rows.extend(page)
    if not rows:
        return []

    out: list[dict] = []
    for r in rows:
        if not isinstance(r, dict) or not r.get("symbol"):
            continue
        if r.get("isEtf") or r.get("isFund"):
            continue
        if is_depositary_receipt(r.get("companyName")):
            continue
        if is_non_common_security(r.get("companyName"), r.get("symbol")):
            continue
        mcap = _safe_float(r.get("marketCap")) or 0.0
        if mcap < _floor:
            continue
        out.append({
            "symbol": r["symbol"],
            "name": (r.get("companyName") or "").strip(),
            "sector": (r.get("sector") or "").strip(),
            "industry": (r.get("industry") or "").strip(),
            "market_cap": mcap,
            # The screener response already carries these; the comps path
            # ignores them, but the screener path needs price (a candidate
            # with no price is dropped downstream) and beta (risk tier).
            # Free — no extra call.
            "price": _safe_float(r.get("price")),
            "beta": _safe_float(r.get("beta")),
        })
    out.sort(key=lambda r: -r["market_cap"])
    return out


_RMB_COUNTER = re.compile(r"^8(\d{4})\.HK$")


def dedupe_universe(rows: list[dict], exclude_names: Optional[set] = None) -> list[dict]:
    """Drop duplicate securities and known cross-listings.

    Keeps the largest listing of each company (rows arrive sorted by market
    cap), which for HK's dual-counter pairs is the main HKD line rather than
    the thinner RMB counter.

    `exclude_names` carries normalised names from the other exchange, so an
    SGX depositary receipt over a company that is primary-listed in Hong Kong
    is dropped from the Singapore comp set.
    """
    seen_names: set[str] = set()
    excluded = exclude_names or set()
    # HK RMB counters are 8 + the HKD line's four-digit code (82020.HK is
    # ANTA's 2020.HK). The name match misses them when FMP names the counter
    # differently -- "ANTA Sports-r", "BYD Company Limited Class H" -- and
    # both counters then vote in every median (2026-09-19: ANTA twice in its
    # own HKSE Leisure basket). An RMB-only listing with no HKD line
    # (87001.HK, Hui Xian REIT) has no base code present and is kept.
    symbols = {r.get("symbol") for r in rows}
    out: list[dict] = []
    for r in rows:
        key = normalize_name(r["name"])
        if not key:
            continue
        m = _RMB_COUNTER.match(str(r.get("symbol") or ""))
        if m and f"{m.group(1)}.HK" in symbols:
            continue
        if key in seen_names or key in excluded:
            continue
        seen_names.add(key)
        out.append(r)
    return out


def build_baskets(rows: list[dict]) -> tuple[dict, dict, list[str]]:
    """Group the universe into industry and sector baskets.

    Returns (industry_baskets, sector_baskets, symbols_to_fetch) where the
    symbol list is the union of both, so each name is fetched once.
    """
    by_industry: dict[str, list[dict]] = {}
    by_sector: dict[str, list[dict]] = {}
    for r in rows:
        if r["industry"]:
            by_industry.setdefault(r["industry"], []).append(r)
        if r["sector"]:
            by_sector.setdefault(r["sector"], []).append(r)

    # Family pools, largest names first (rows arrive sorted by market cap).
    for fam, members in INDUSTRY_FAMILIES.items():
        pooled = [r for r in rows if r["industry"] in members]
        if pooled:
            by_industry.setdefault(fam, pooled)
    ind = {k: v[:INDUSTRY_BASKET_SIZE] for k, v in by_industry.items()}
    sec = {k: v[:SECTOR_BASKET_SIZE] for k, v in by_sector.items()}

    symbols = {r["symbol"] for group in ind.values() for r in group}
    symbols |= {r["symbol"] for group in sec.values() for r in group}
    return ind, sec, sorted(symbols)


# ── Per-name metrics ────────────────────────────────────────────────────────

def ntm_blend(estimates: list[dict], key: str, today: Optional[date] = None,
              analysts_key: Optional[str] = None) -> Optional[float]:
    """Next-twelve-months consensus for one line, time-weighted across FY1 and FY2.

    `estimates` are FMP annual analyst-estimate rows ({date, epsAvg, ebitdaAvg,
    numAnalystsEps, ...}). FY1 is the first fiscal year ending AFTER today; a
    year that has ended is history whether or not it has been reported, and FMP
    keeps serving its row (D05.SI still carried FY2025 in September 2026).

        w   = days from today to the FY1 year end / 365, capped at 1
        NTM = w x FY1 + (1 - w) x FY2

    None when the line is missing or not positive in a year that is needed, or
    rests on fewer than MIN_NTM_ANALYSTS: a multiple of a non-positive forward
    figure is not a cheap stock, and the name simply leaves that median.
    """
    today = today or datetime.now(timezone.utc).date()
    future = []
    for r in estimates or []:
        try:
            d = date.fromisoformat(str(r.get("date"))[:10])
        except (TypeError, ValueError):
            continue
        if d > today:
            future.append((d, r))
    future.sort(key=lambda x: x[0])
    if not future:
        return None

    def _val(row: dict) -> Optional[float]:
        v = _safe_float(row.get(key))
        if v is None or v <= 0:
            return None
        if analysts_key is not None:
            n = _safe_float(row.get(analysts_key))
            if n is None or n < MIN_NTM_ANALYSTS:
                return None
        return v

    (d1, r1) = future[0]
    w = min(max((d1 - today).days / 365.0, 0.0), 1.0)
    v1 = _val(r1)
    if v1 is None:
        return None
    v2 = _val(future[1][1]) if len(future) > 1 else None
    if v2 is None:
        return v1 if w >= _NTM_FY1_ALONE_MIN_WEIGHT else None
    return w * v1 + (1.0 - w) * v2


def ntm_multiples(km: dict, rt: dict, estimates: list[dict],
                  today: Optional[date] = None) -> dict:
    """{pe_ntm, ev_ebitda_ntm} for one name, each present only when it can be formed.

    No FX step, by measurement and not by assumption (2026-09-21): FMP states
    its TTM key metrics in the REPORTING currency, the same one the estimates
    are in. Tencent's key-metrics `marketCap` is CNY 3.30tn against an HKD
    3.87tn quote, and its `priceToEarningsRatioTTM` x `netIncomePerShareTTM`
    returns the CNY price. So:

        price (reporting ccy) = P/E (TTM) x EPS (TTM)      -- both from ratios-ttm
        P/E (NTM)             = price / NTM EPS
        EV/EBITDA (NTM)       = enterpriseValueTTM / NTM EBITDA

    Pairing a listing-currency quote with reporting-currency estimates instead
    would have inflated every CNY reporter in Hong Kong by the HKD/CNY rate.
    """
    out: dict = {}
    eps = ntm_blend(estimates, "epsAvg", today, analysts_key="numAnalystsEps")
    pe_ttm = _safe_float((rt or {}).get("priceToEarningsRatioTTM"))
    eps_ttm = _safe_float((rt or {}).get("netIncomePerShareTTM"))
    price = pe_ttm * eps_ttm if (pe_ttm is not None and eps_ttm is not None) else None
    if eps and price and price > 0:
        out["pe_ntm"] = price / eps
    elif eps:
        # A loss-making trailing year gives FMP no usable P/E; the market cap
        # over NTM net income is the same ratio reached from the other side.
        mcap = _safe_float((km or {}).get("marketCap"))
        ni = ntm_blend(estimates, "netIncomeAvg", today, analysts_key="numAnalystsEps")
        if mcap and mcap > 0 and ni:
            out["pe_ntm"] = mcap / ni
    ev = _safe_float((km or {}).get("enterpriseValueTTM"))
    ebitda = ntm_blend(estimates, "ebitdaAvg", today, analysts_key="numAnalystsEps")
    if ev and ev > 0 and ebitda:
        out["ev_ebitda_ntm"] = ev / ebitda
    revenue = ntm_blend(estimates, "revenueAvg", today, analysts_key="numAnalystsRevenue")
    if ev and ev > 0 and revenue and revenue > 0:
        out["ev_revenue_ntm"] = ev / revenue
    return out


def ev_ebit_from_ttm(km: dict, rt: dict) -> Optional[float]:
    """EV/EBIT = EV/EBITDA x (EBITDA margin / EBIT margin); None without a positive EBIT margin."""
    ev_ebitda = _safe_float((km or {}).get("evToEBITDATTM"))
    m_ebitda = _safe_float((rt or {}).get("ebitdaMarginTTM"))
    m_ebit = _safe_float((rt or {}).get("ebitMarginTTM"))
    if not (ev_ebitda and ev_ebitda > 0 and m_ebitda and m_ebitda > 0 and m_ebit and m_ebit > 0):
        return None
    return ev_ebitda * m_ebitda / m_ebit


def non_operating_earnings_ratios(rt: dict) -> dict:
    """{ebitda_op_x, ebit_op_x}: FMP's TTM EBITDA and EBIT over their OPERATING counterparts, from ratios-ttm margins.

    Connector sweep 2026-12-04: FMP builds EBITDA as pretax + interest expense + D&A, so it carries interest income,
    investment gains and the associates' share of profit (JD 25.0bn against 17.5bn operating, Baidu 19.3 vs 15.3).
    Owner, 2026-12-04 (3a): a restated member's multiple prices operating earnings on every restated basis
    (on_subject_ev_basis). Operating EBITDA = operating income
    + D&A, D&A = EBITDA - EBIT (FMP's own split). 0 = no positive operating figure to price."""
    em = _safe_float((rt or {}).get("ebitdaMarginTTM"))
    bm = _safe_float((rt or {}).get("ebitMarginTTM"))
    om = _safe_float((rt or {}).get("operatingProfitMarginTTM"))
    out: dict = {}
    if em is None or bm is None or om is None:
        return out
    op_ebitda = om + (em - bm)
    if em > 0:
        out["ebitda_op_x"] = (em / op_ebitda) if op_ebitda > 0 else 0.0
    if bm > 0:
        out["ebit_op_x"] = (bm / om) if om > 0 else 0.0
    return out


def ntm_enabled() -> bool:
    """COMPS_NTM_DISABLED=true drops the fourth call per name (about 6,000 FMP
    calls a week across US, HKSE and SES) and the two NTM fields with it."""
    return os.environ.get("COMPS_NTM_DISABLED", "").strip().lower() not in ("1", "true", "yes", "on")


#: Wave 8b step 3: the members whose trailing P/FFO the refresh reads (filled per refresh from the
#: REIT-labelled baskets; `p_ffo_for_all` forces the extra call for every symbol, for a targeted backfill).
_FFO_SYMBOLS: set[str] = set()
_FFO_LABEL_PREFIXES = ("REIT",)


def fetch_p_ffo(symbol: str, market_cap: Optional[float]) -> Optional[float]:
    """price / (net income + D&A) on the latest annual cash-flow statement, or None."""
    if not market_cap or market_cap <= 0:
        return None
    cf = _fmp_get(f"{_STABLE}/cash-flow-statement", {"symbol": symbol, "period": "annual", "limit": 1}, api_key=None)
    if not (isinstance(cf, list) and cf):
        return None
    ni, da = _safe_float(cf[0].get("netIncome")), _safe_float(cf[0].get("depreciationAndAmortization"))
    if ni is None or da is None:
        return None
    ffo = ni + abs(da)
    return (float(market_cap) / ffo) if ffo > 0 else None


#: Owner, 2026-10-10 (cross-sector audit E1): FMP's enterprise value is market cap + totalDebt - cash, and its
#: totalDebt carries the lease liabilities (SBUX 126.9bn = 107.9 + 22.4 - 3.4, of which 9.2bn leases). The subject's
#: net debt leaves leases out for a US GAAP filer, whose EBITDA is already after rent (plan 1C.2), so a peer multiple
#: on lease-inclusive EV overstated every US EV leg (SBUX +7.8%, DAL +9.4%, WMT +2.6%). A US GAAP member's EV
#: multiples are rescaled to EV ex leases here; an IFRS 16 member keeps its leases, as the subject does.
_EV_KM_FIELDS = ("enterpriseValueTTM", "evToEBITDATTM", "evToSalesTTM", "evToOperatingCashFlowTTM")


def _us_gaap_candidate(symbol: str) -> bool:
    from src.data.filing_basis import US_GAAP_NON_USD_REPORTERS
    s = str(symbol or "").upper()
    return ("." not in s) or s in US_GAAP_NON_USD_REPORTERS


def lease_ev_factor(symbol: str, enterprise_value: Optional[float], bs_row: Optional[dict]) -> Optional[float]:
    """(EV - lease liabilities) / EV for a US GAAP filer whose feed debt includes its leases; None otherwise."""
    from src.data.filing_basis import reports_us_gaap
    if not (bs_row and enterprise_value and enterprise_value > 0):
        return None
    if not reports_us_gaap(symbol, bs_row.get("reportedCurrency")):
        return None
    lease, td = _safe_float(bs_row.get("capitalLeaseObligations")), _safe_float(bs_row.get("totalDebt"))
    if not (lease and lease > 0 and td is not None and td >= lease and enterprise_value > lease):
        return None
    return (enterprise_value - lease) / enterprise_value


def lease_free_key_metrics(symbol: str, km_row: dict, bs_row: Optional[dict] = None) -> dict:
    """The key-metrics-ttm row with its EV fields on a lease-free basis (audit E1); unchanged for IFRS filers."""
    if not km_row or not _us_gaap_candidate(symbol):
        return km_row
    if bs_row is None:
        bs = _fmp_get(f"{_STABLE}/balance-sheet-statement", {"symbol": symbol, "period": "quarter", "limit": 1},
                      api_key=None)
        bs_row = bs[0] if isinstance(bs, list) and bs else None
    f = lease_ev_factor(symbol, _safe_float(km_row.get("enterpriseValueTTM")), bs_row)
    if f is None:
        return km_row
    out = dict(km_row)
    for k in _EV_KM_FIELDS:
        v = _safe_float(out.get(k))
        if v is not None:
            out[k] = v * f
    out["_lease_ev_factor"] = f
    return out


def mcap_in_listing_currency(symbol: str, mcap: Optional[float], reported_ccy: Optional[str]) -> Optional[float]:
    """A reporting-currency market cap restated in the symbol's venue currency; None when that cannot be done."""
    from src.tools.api import _KNOWN_USD_QUOTED, _VENUE_CCY, get_fx_rate
    s = str(symbol or "").upper()
    venue = "USD" if s in _KNOWN_USD_QUOTED else next((c for suf, c in _VENUE_CCY.items() if s.endswith(suf)),
                                                       "USD" if "." not in s else None)
    rep = str(reported_ccy or "").strip().upper()
    if not mcap or not venue:
        return None
    if not rep:
        return mcap if venue == "USD" else None
    if rep == venue:
        return mcap
    if not (len(venue) == 3 and venue.isupper() and len(rep) == 3):
        return None
    fx = get_fx_rate(rep, venue)
    if not isinstance(fx, (int, float)) or fx <= 0 or fx == 1.0:    # 1.0 = unknown pair
        return None
    return float(mcap) * float(fx)


def ev_gross_profit_from_ttm(ev_revenue: Optional[float], ratios_row: dict) -> dict:
    """{gross_margin, operating_margin, ev_gross_profit} for one member: its TTM gross margin (ratios-ttm
    grossProfitMarginTTM) and EV/Revenue over it (one EV, so the ratio is EV / gross profit). Empty when the gross
    margin is missing; no EV/GP when the gross margin is not positive or the member is not profitable at the operating
    line (operatingProfitMarginTTM missing or <= 0) (owner, 2026-12-05: the loss-maker path's EV/Gross profit leg)."""
    gm = _safe_float((ratios_row or {}).get("grossProfitMarginTTM"))
    om = _safe_float((ratios_row or {}).get("operatingProfitMarginTTM"))
    out: dict = {}
    if gm is None:
        return out
    out["gross_margin"] = gm
    if om is not None:
        out["operating_margin"] = om
    # Owner, 2026-12-05 (EV/GP guard): only a member with a positive TTM operating margin prices gross profit. A
    # loss-making peer's EV/GP is its own loss-maker story (NIO 0.27x, XPeng 4.15x): left in, the HK auto median was
    # 1.73x for XPeng and 3.85x for NIO from the same basket, depending on which of the two sat in it.
    if gm > 0 and (om is not None and om > 0) and isinstance(ev_revenue, (int, float)) and ev_revenue > 0:
        out["ev_gross_profit"] = float(ev_revenue) / gm
    return out


def fetch_name_multiples(symbol: str) -> Optional[dict]:
    """TTM multiples, mean revenue growth and NTM multiples for one name.

    Four calls: key-metrics-ttm (EV multiples, FCF yield), ratios-ttm (P/E,
    P/B), financial-growth (revenue growth, averaged over the available years)
    and analyst-estimates (the NTM multiples; skipped under COMPS_NTM_DISABLED).
    Returns None only when every field came back empty.
    """
    out: dict = {"symbol": symbol}
    _km_row: dict = {}
    _rt_row: dict = {}

    km = _fmp_get(f"{_STABLE}/key-metrics-ttm", {"symbol": symbol}, api_key=None)
    if isinstance(km, list) and km:
        _bs = _fmp_get(f"{_STABLE}/balance-sheet-statement", {"symbol": symbol, "period": "quarter", "limit": 1},
                       api_key=None)
        _bs_row = _bs[0] if isinstance(_bs, list) and _bs and isinstance(_bs[0], dict) else None
        row = _km_row = lease_free_key_metrics(symbol, km[0], bs_row=_bs_row)
        # Owner, 2026-11-27 (option A): FMP's EV nets cash and equivalents only. The member's short- and
        # long-term investments as a share of that EV, so a run can restate the EV multiples onto the valued
        # company's own bridge (PEER_EV_BASIS). Same currency: key metrics and the balance sheet both report.
        # Owner, 2026-11-27 (E31, 1A): an IFRS 16 filer's FMP free cash flow pays no lease principal (it sits in
        # financing); a US GAAP filer's operating cash flow already pays the rent. The proxy -- lease liability over
        # LEASE_PRINCIPAL_TERM_YEARS -- as a share of the cap the FCF yield was computed on.
        _km_cap = _safe_float(row.get("marketCap"))
        if _bs_row and _km_cap and _km_cap > 0:
            out["fcf_lease_x"] = lease_principal_proxy(symbol, _bs_row) / _km_cap
        _ev_km = _safe_float(row.get("enterpriseValueTTM"))
        if _bs_row and _ev_km and _ev_km > 0:
            out["ev_x_sti"] = max(_safe_float(_bs_row.get("shortTermInvestments")) or 0.0, 0.0) / _ev_km
            out["ev_x_lti"] = max(_safe_float(_bs_row.get("longTermInvestments")) or 0.0, 0.0) / _ev_km
            # Connector sweep 2026-12-04: FMP's EV leaves out the minority interest the valued company's bridge
            # deducts (dcf_agent._ev_to_equity_ps), so a restated peer EV carries it back in (on_subject_ev_basis).
            out["ev_x_nci"] = max(_safe_float(_bs_row.get("minorityInterest")) or 0.0, 0.0) / _ev_km
        out["ev_ebitda"] = _safe_float(row.get("evToEBITDATTM"))
        out["ev_revenue"] = _safe_float(row.get("evToSalesTTM"))
        out["fcf_yield"] = _safe_float(row.get("freeCashFlowYieldTTM"))
        out["ev_ocf"] = _safe_float(row.get("evToOperatingCashFlowTTM"))
        out["roic"] = _safe_float(row.get("returnOnInvestedCapitalTTM"))
        # the cap the EV and price multiples were computed on (owner, 2026-11-25: market-cap sanity check)
        out["mcap_multiples"] = _safe_float(row.get("marketCap"))

    rt = _fmp_get(f"{_STABLE}/ratios-ttm", {"symbol": symbol}, api_key=None)
    if isinstance(rt, list) and rt:
        row = _rt_row = rt[0]
        out["pe"] = _safe_float(row.get("priceToEarningsRatioTTM"))
        out["pb"] = _safe_float(row.get("priceToBookRatioTTM"))
        out["ev_ebit"] = ev_ebit_from_ttm(_km_row, row)
        out.update(non_operating_earnings_ratios(row))
        out.update(ev_gross_profit_from_ttm(out.get("ev_revenue"), row))

    gr = _fmp_get(f"{_STABLE}/financial-growth",
                  {"symbol": symbol, "period": "annual", "limit": 3}, api_key=None)
    if isinstance(gr, list) and gr:
        vals = [v for v in (_safe_float(r.get("revenueGrowth")) for r in gr)
                if v is not None]
        if vals:
            out["growth_avg"] = sum(vals) / len(vals)

    # The sanity check compares this cap with the screener cap, which is in the LISTING currency, while key-metrics
    # states it in the REPORTING currency (HSBC: USD 278bn against HKD 2.2tn). Put it in the listing currency, or
    # drop it when either currency is unknown -- an unconvertible cap would read every USD reporter in Hong Kong
    # (HSBC, AIA, StanChart, Prudential) as a feed error and strip it from its basket.
    if out.get("mcap_multiples"):
        _rep = (gr[0].get("reportedCurrency") if isinstance(gr, list) and gr and isinstance(gr[0], dict) else None)
        _km_mcap_rep = out["mcap_multiples"]
        out["mcap_multiples"] = mcap_in_listing_currency(symbol, out["mcap_multiples"], _rep)
        _ev_rep = _safe_float((_km_row or {}).get("enterpriseValueTTM"))
        if out["mcap_multiples"] and _ev_rep and _km_mcap_rep:
            out["ev_multiples"] = _ev_rep * out["mcap_multiples"] / _km_mcap_rep      # same FX as the cap

    if symbol in _FFO_SYMBOLS and _km_row:
        out["p_ffo"] = fetch_p_ffo(symbol, _safe_float(_km_row.get("marketCap")))

    if ntm_enabled() and (_km_row or _rt_row):
        est = _fmp_get(f"{_STABLE}/analyst-estimates",
                       {"symbol": symbol, "period": "annual", "limit": 6}, api_key=None)
        if isinstance(est, list) and est:
            out.update(ntm_multiples(_km_row, _rt_row, est))

    if not any(out.get(f) is not None for f in FIELDS):
        return None
    return out


def _fetch_all(symbols: list[str], max_workers: int = 8) -> dict[str, dict]:
    got: dict[str, dict] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(fetch_name_multiples, s): s for s in symbols}
        for fut in as_completed(futures):
            sym = futures[fut]
            try:
                row = fut.result()
            except Exception as exc:
                logger.warning("regional_comps fetch failed for %s: %s", sym, exc)
                continue
            if row:
                got[sym] = row
    return got


# ── Medians ─────────────────────────────────────────────────────────────────

def _clean(field: str, values: list[Optional[float]]) -> list[float]:
    """Drop None, NaN/inf and out-of-band readings before taking a median."""
    lo, hi = _BANDS[field]
    out: list[float] = []
    for v in values:
        if v is None:
            continue
        try:
            f = float(v)
        except (TypeError, ValueError):
            continue
        if math.isnan(f) or math.isinf(f):
            continue
        if lo <= f <= hi:
            out.append(f)
    return out


# ── Robust outlier screen (owner, 2026-11-25: CFA-grade relative valuation) ──
#
# The plausibility bands above admit a P/E to 200x and an EV/EBITDA to 100x, so
# they only remove readings that are not multiples at all. Inside the band a
# single member can still sit an order of magnitude off its peers -- Stellantis'
# 156.5x P/E in a five-name auto basket, Texas Pacific Land's 21.7x EV/EBITDA
# among E&Ps at 5x -- and with five to nine members one such reading moves the
# median by a whole seat. Every basket median is therefore screened before it is
# taken: median +/- TRIM_MAD_K scaled MADs, on the log of the multiple (a 3x
# premium and a 3x discount are the same distance from the median) and on the
# raw value for the fields that can be negative (growth, ROIC). A basket under
# TRIM_MIN_N is not screened (a MAD over four points describes the four points),
# and a basket whose MAD is zero is left alone. The fence has a floor -- a member
# within 2x of the median (10pp for growth / ROIC) is never trimmed -- because the
# MAD of a tight five-name basket is small enough to trim ordinary dispersion, and
# a trim that costs a seat sends the field down the ladder to a worse basket.
# Trimmed members are named on the row.
TRIM_MIN_N = 5
TRIM_MAD_K = 3.0
_MAD_SCALE = 1.4826                      # MAD -> sigma under normality
_TRIM_MIN_FENCE_LOG = math.log(2.0)      # never trim within 2x of the median
_TRIM_MIN_FENCE_ABS = 0.10               # growth / ROIC: never trim within 10pp of the median
_LINEAR_FIELDS = frozenset({"growth_avg", "roic"})

#: A member whose multiples were computed on a market cap more than this far from
#: its screener market cap (price x shares) is a data error, not a peer: FMP's
#: TTM ratios for Stellantis read P/B 0.15x and EV/Revenue 0.24x against a book
#: and revenue the screener cap does not support.
MCAP_SANITY_RATIO = 3.0

#: Owner, 2026-12-02 (Japan segment SOTP, baskets accepted with outlier trimming): the "Segment: ..." baskets run the
#: same MAD screen with its fence capped at 3x the median. Those baskets mix listings across markets and their
#: dispersion is wide enough that 3 scaled MADs reached past 20x: on Sony's EV basis Recorded Music read HYBE 109.2x
#: and Avex 1.3x around a 16.1x median, MAD fence 21x, and neither was trimmed. With the cap both are; the 2x floor
#: still holds (a member within 2x of the median is never trimmed). Log fields only.
SEGMENT_TRIM_MAX_RATIO = 3.0


def robust_trim(field: str, pairs: list, max_ratio: Optional[float] = None) -> tuple[list, list]:
    """(kept, trimmed) for [(member, value), ...] under the MAD screen above. `max_ratio` caps the log fence at that
    multiple of the median (never below the 2x floor); None leaves the screen as every other basket runs it."""
    pairs = list(pairs)
    if len(pairs) < TRIM_MIN_N:
        return pairs, []
    vals = [float(v) for _, v in pairs]
    use_log = field not in _LINEAR_FIELDS and all(v > 0 for v in vals)
    xs = [math.log(v) for v in vals] if use_log else vals
    med = statistics.median(xs)
    mad = statistics.median(abs(x - med) for x in xs)
    if mad <= 0:
        return pairs, []
    fence = TRIM_MAD_K * _MAD_SCALE * mad
    fence = max(fence, _TRIM_MIN_FENCE_LOG if use_log else _TRIM_MIN_FENCE_ABS)
    if use_log and max_ratio and max_ratio > 1.0:
        fence = min(fence, max(math.log(float(max_ratio)), _TRIM_MIN_FENCE_LOG))
    kept, trimmed = [], []
    for p, x in zip(pairs, xs):
        (trimmed if abs(x - med) > fence else kept).append(p)
    return kept, trimmed


def _multiples_mcap(metrics: Optional[dict]) -> Optional[float]:
    """The market cap a member's multiples were computed on (key-metrics TTM), raw or stored form."""
    v = (metrics or {}).get("_mcap_multiples")
    if isinstance(v, dict):
        v = v.get("value")
    if v is None:
        v = (metrics or {}).get("mcap_multiples")
    try:
        f = float(v)
    except (TypeError, ValueError):
        return None
    return f if f > 0 and not math.isnan(f) else None


def mcap_mismatch(market_cap: Optional[float], metrics: Optional[dict]) -> bool:
    """True when both caps exist and differ by more than MCAP_SANITY_RATIO."""
    m2 = _multiples_mcap(metrics)
    try:
        m1 = float(market_cap) if market_cap is not None else None
    except (TypeError, ValueError):
        m1 = None
    if not (m1 and m1 > 0 and m2):
        return False
    return max(m1 / m2, m2 / m1) > MCAP_SANITY_RATIO


def screened_median(field: str, members: list, floor: int, *, value_of, symbol_of,
                    mcap_of=None, metrics_of=None, max_ratio: Optional[float] = None) -> dict:
    """The shared screen behind every basket median: market-cap sanity, then the MAD trim, then the floor.

    Returns {"value", "kept", "trimmed", "mcap_mismatch"} or {"short": n} when fewer than `floor` survive."""
    mism = []
    pool = []
    for m in members:
        if mcap_of is not None and metrics_of is not None and mcap_mismatch(mcap_of(m), metrics_of(m)):
            mism.append(m)
            continue
        pool.append((m, float(value_of(m))))
    kept, trimmed = robust_trim(field, pool, max_ratio=max_ratio)
    if len(kept) < max(floor, 1):
        return {"short": len(kept), "trimmed": trimmed, "mcap_mismatch": mism}
    return {"value": statistics.median(v for _, v in kept), "kept": kept, "trimmed": trimmed,
            "mcap_mismatch": mism}


#: Owner, 2026-12-23 (Dawning): a name joins or leaves the "large" half only once it is clearly past the line, by this
#: share of the half's seats -- the buffer index providers use. Without it, two names swapping at the line took the
#: Shanghai tech EV/EBITDA from 25.6x to 50.8x in a week while the whole sector stood still. Replayed on 13 weekly
#: dates (2026-09-26 to 12-19): >30% weekly moves with the whole group under 10% fall from 184 to 48; 30% adds nothing.
COHORT_BUFFER = 0.20


def cohort_buffer() -> float:
    """COMPS_COHORT_BUFFER; 0 restores the plain halving."""
    try:
        return min(max(float(os.environ.get("COMPS_COHORT_BUFFER", COHORT_BUFFER)), 0.0), 1.0)
    except ValueError:
        return COHORT_BUFFER


def split_cohorts(members: list[dict], incumbents: Optional[set] = None) -> dict[str, list[dict]]:
    """{"all": every member, "large": the upper half by market cap}.

    Members arrive sorted by market cap descending. "large" is omitted when
    halving it would leave too few names to clear a peer floor anyway.

    `incumbents` (the symbols of the last refresh's "large" half) keeps the half steady: names ranked clearly
    inside are in, names clearly outside are out, and the seats around the line go to incumbents first, then by
    size. The half keeps its size either way.
    """
    out = {"all": members}
    half = len(members) // 2
    if half < MIN_INDUSTRY_PEERS:
        return out
    band = math.ceil(half * cohort_buffer()) if incumbents else 0
    if not band:
        out["large"] = members[:half]
        return out
    core, zone = members[:half - band], members[half - band:half + band]
    held = [m for m in zone if m["symbol"] in incumbents]
    seats = {m["symbol"] for m in (held + [m for m in zone if m["symbol"] not in incumbents])[:half - len(core)]}
    out["large"] = core + [m for m in zone if m["symbol"] in seats]
    return out


def large_incumbents(exchange: str) -> dict[tuple[str, str], set]:
    """{(level, key): symbols} of the stored "large" halves. {} when nothing is stored or the read fails: the
    refresh then halves by size alone, as it did before."""
    _ensure_table()
    out: dict[tuple[str, str], set] = {}
    try:
        for r in _db.query("SELECT level, key, symbol FROM regional_comps_members "
                           "WHERE exchange = ? AND cohort = 'large'", [exchange]) or []:
            out.setdefault((r["level"], r["key"]), set()).add(r["symbol"])
    except Exception as exc:                               # noqa: BLE001
        logger.warning("regional_comps large_incumbents failed: %s", exc)
        return {}
    return out


def compute_medians(baskets: dict[str, list[dict]], metrics: dict[str, dict],
                    level: str, min_peers: int, incumbents: Optional[dict] = None) -> list[dict]:
    """Median per (grouping, cohort, field), keeping only combinations that
    clear the peer floor for that field."""
    rows: list[dict] = []
    for key, members in baskets.items():
        for cohort, group in split_cohorts(members, (incumbents or {}).get((level, key))).items():
            # Smallest member of the cohort — the caller compares the
            # target's own market cap against this to pick its cohort.
            floor_mcap = min((m.get("market_cap") or 0.0) for m in group) if group else 0.0
            for field in FIELDS:
                # Owner, 2026-11-25: the stored median is screened like every read-time median (market-cap
                # sanity, MAD trim), so the label row a caller falls back to carries no outlier either.
                _ok = {m["symbol"]: _clean(field, [metrics.get(m["symbol"], {}).get(field)]) for m in group}
                cand = [m for m in group if _ok[m["symbol"]]]
                if len(cand) < min_peers:
                    continue
                sm = screened_median(field, cand, min_peers,
                                     value_of=lambda m_: _ok[m_["symbol"]][0],
                                     symbol_of=lambda m_: m_["symbol"],
                                     mcap_of=lambda m_: m_.get("market_cap"),
                                     metrics_of=lambda m_: metrics.get(m_["symbol"]) or {})
                if "value" not in sm:
                    continue
                rows.append({
                    "level": level,
                    "key": key,
                    "cohort": cohort,
                    "field": field,
                    "value": round(sm["value"], 6),
                    "peer_count": len(sm["kept"]),
                    "min_market_cap": float(floor_mcap),
                })
    return rows


# ── Storage ─────────────────────────────────────────────────────────────────
#
# A brand-new table, so CREATE TABLE IF NOT EXISTS is sufficient — the
# schema-guard requirement applies to new COLUMNS on existing tables, which
# neither create_all nor Railway's predeploy Alembic reliably applies.

_DDL = """
CREATE TABLE IF NOT EXISTS regional_comps (
    exchange       TEXT NOT NULL,
    level          TEXT NOT NULL,
    key            TEXT NOT NULL,
    cohort         TEXT NOT NULL,
    field          TEXT NOT NULL,
    value          REAL NOT NULL,
    peer_count     INTEGER NOT NULL,
    min_market_cap REAL,
    computed_at    TEXT NOT NULL,
    PRIMARY KEY (exchange, level, key, cohort, field)
)
"""
_INDEXES = [
    "CREATE INDEX IF NOT EXISTS idx_regional_comps_lookup "
    "ON regional_comps(exchange, level, key, cohort)",
]

# The NAMED members behind each median, with each member's own multiples, so
# a valuation can show which companies its peer multiple came from. A new
# table (not a new column), so CREATE TABLE IF NOT EXISTS is sufficient.
# `in_band` says whether the member's value passed the plausibility band and
# therefore entered the median.
_MEMBERS_DDL = """
CREATE TABLE IF NOT EXISTS regional_comps_members (
    exchange     TEXT NOT NULL,
    level        TEXT NOT NULL,
    key          TEXT NOT NULL,
    cohort       TEXT NOT NULL,
    symbol       TEXT NOT NULL,
    name         TEXT,
    market_cap   REAL,
    metrics_json TEXT NOT NULL,
    computed_at  TEXT NOT NULL,
    PRIMARY KEY (exchange, level, key, cohort, symbol)
)
"""
_MEMBERS_INDEX = ("CREATE INDEX IF NOT EXISTS idx_regional_comps_members_lookup "
                  "ON regional_comps_members(exchange, level, key, cohort)")

# Append-only history of every median ever computed (Phase 2, 2026-09-21).
# `regional_comps` is upserted in place, so until this table existed only
# today's median survived a refresh -- and the dynamic multiples engine cannot
# be backtested against a series that is overwritten weekly. `source` says
# whether a row was measured by a refresh or reconstructed by the backfill,
# because a backfilled median carries survivorship bias (it is built from
# TODAY's basket membership) and must never be read as a measured one.
_HISTORY_DDL = """
CREATE TABLE IF NOT EXISTS regional_comps_history (
    exchange    TEXT NOT NULL,
    level       TEXT NOT NULL,
    key         TEXT NOT NULL,
    cohort      TEXT NOT NULL,
    field       TEXT NOT NULL,
    value       REAL NOT NULL,
    peer_count  INTEGER NOT NULL,
    as_of       TEXT NOT NULL,
    source      TEXT NOT NULL,
    recorded_at TEXT NOT NULL,
    PRIMARY KEY (exchange, level, key, cohort, field, as_of, source)
)
"""
_HISTORY_INDEX = ("CREATE INDEX IF NOT EXISTS idx_regional_comps_history_lookup "
                  "ON regional_comps_history(exchange, key, field, cohort)")

_tables_ready_key: Optional[tuple] = None


def _ensure_table() -> None:
    global _tables_ready_key
    key = ("pg",) if _db.is_postgres() else ("sqlite", _db.get_db_path())
    if key == _tables_ready_key:
        return
    try:
        _db.execute_script(";".join([_DDL] + _INDEXES + [_MEMBERS_DDL, _MEMBERS_INDEX,
                                                           _HISTORY_DDL, _HISTORY_INDEX]))
        _tables_ready_key = key
    except Exception as exc:
        logger.warning("regional_comps _ensure_table: %s", exc)


_SAVE_SQL = """
INSERT INTO regional_comps
    (exchange, level, key, cohort, field, value, peer_count,
     min_market_cap, computed_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(exchange, level, key, cohort, field) DO UPDATE SET
    value = excluded.value,
    peer_count = excluded.peer_count,
    min_market_cap = excluded.min_market_cap,
    computed_at = excluded.computed_at
"""


_HISTORY_SQL = """
INSERT INTO regional_comps_history
    (exchange, level, key, cohort, field, value, peer_count, as_of, source, recorded_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(exchange, level, key, cohort, field, as_of, source) DO NOTHING
"""


def save_comps(exchange: str, rows: list[dict], computed_at: str) -> int:
    if not rows:
        return 0
    _ensure_table()
    _db.executemany(_SAVE_SQL, [
        [exchange, r["level"], r["key"], r.get("cohort", "all"), r["field"],
         float(r["value"]), int(r["peer_count"]),
         float(r.get("min_market_cap") or 0.0), computed_at]
        for r in rows
    ])
    # History is best-effort by design: a failure here must never cost the
    # live table its refresh, so it is logged and swallowed.
    try:
        save_history(exchange, rows, as_of=str(computed_at)[:10], source="refresh")
    except Exception as exc:                                   # noqa: BLE001
        logger.warning("regional_comps history append failed: %s", exc)
    return len(rows)


_HISTORY_REPLACE_SQL = """
INSERT INTO regional_comps_history
    (exchange, level, key, cohort, field, value, peer_count, as_of, source, recorded_at)
VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(exchange, level, key, cohort, field, as_of, source) DO UPDATE SET
    value = excluded.value,
    peer_count = excluded.peer_count,
    recorded_at = excluded.recorded_at
"""


def save_history(exchange: str, rows: list[dict], as_of: str, source: str,
                 replace: bool = False) -> int:
    """Append medians to the history table. Idempotent per (as_of, source).

    `replace=True` overwrites an existing row for the same (as_of, source) --
    the quarterly backfill uses it, because a late filer changes a past year's
    median and the latest reconstruction is the best one. It can only ever
    replace a row with the SAME source, so a measured "refresh" row is never
    touched by a backfill.
    """
    if not rows:
        return 0
    _ensure_table()
    from datetime import datetime, timezone
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _db.executemany(_HISTORY_REPLACE_SQL if replace else _HISTORY_SQL, [
        [exchange, r["level"], r["key"], r.get("cohort", "all"), r["field"],
         float(r["value"]), int(r["peer_count"]), as_of, source, now]
        for r in rows
    ])
    return len(rows)


def load_history(exchange: str, key: str, field: str, cohort: str = "all",
                 level: Optional[str] = None) -> list[dict]:
    """The dated series for one basket field, oldest first.

    Each row carries its `source`, so a caller can tell a measured refresh from
    a reconstructed backfill. When both exist for one date the measured row
    wins.
    """
    _ensure_table()
    # Rows labelled "*_superseded" are kept for the audit and never read. The
    # through-cycle basis was corrected on 2026-09-21 (EV / mean-margin x
    # revenue, not EV / mean EBITDA level); a basket-year the corrected rebuild
    # no longer produces keeps its old-basis row under that label rather than
    # being deleted or silently read.
    sql = ("SELECT as_of, value, peer_count, source, level FROM regional_comps_history "
           "WHERE exchange = ? AND key = ? AND field = ? AND cohort = ? "
           "AND source NOT LIKE ?")
    params: list = [exchange, key, field, cohort, "%_superseded"]
    if level:
        sql += " AND level = ?"
        params.append(level)
    rows = _db.query(sql + " ORDER BY as_of", params) or []
    by_date: dict[str, dict] = {}
    for r in rows:
        r = dict(r)
        prev = by_date.get(r["as_of"])
        if prev is None or (prev["source"] != "refresh" and r["source"] == "refresh"):
            by_date[r["as_of"]] = r
    return [by_date[d] for d in sorted(by_date)]


#: A Hong Kong line whose multiples-cap sits more than this far from its own quoted cap is priced off another line
#: (A/H dual listings: FMP's key metrics use the A-share price -- China Telecom HK$758bn against HK$498bn, its
#: EV/EBITDA 7.4x against ~5x at the H price). Inside the band the gap is snapshot timing and nothing moves.
AH_RESTATE_BAND = 0.05
_PRICE_FIELDS = ("pe", "pb", "pe_ntm", "pe_norm", "p_ffo")
_EV_FIELDS = ("ev_ebitda", "ev_revenue", "ev_ebit", "ev_ocf", "ev_ebitda_ntm", "ev_revenue_ntm", "ev_ebitda_norm",
              "ev_ebit_norm", "ev_gross_profit")


#: Owner, 2026-11-27 (China Mobile trace, option A). FMP's enterprise value is market cap + total debt - cash and
#: equivalents ONLY; the valued company's bridge also counts its short-term investments as cash, and under audit E18
#: its long-term investments. A cash-only peer multiple, applied to operating EBITDA and then topped up with the
#: subject's whole investment book, counts the investments generously: China Mobile's peers sat at 7.2x cash-only,
#: China Mobile at 1.8x on its own bridge, and its EV/EBITDA leg at 2.3x spot. The weekly refresh stores each
#: member's investments as a share of its EV (`_ev_x_sti`, `_ev_x_inv`); a run sets PEER_EV_BASIS to its own bridge
#: and every member read restates the EV multiples onto it. None = the feed's cash-only basis (any caller that is
#: not valuing a company, and members stored before the refresh carried the shares).
PEER_EV_BASIS: contextvars.ContextVar = contextvars.ContextVar("peer_ev_basis", default=None)
_EV_BASIS_CELL = {"sti": "_ev_x_sti", "sti_lti": "_ev_x_inv"}
EV_BASIS_LABEL = {"sti": "net of short-term investments",
                  "sti_lti": "net of short- and long-term investments"}


def investment_ev_shares(symbol: str, sector: Optional[str], industry: Optional[str],
                         x_sti: Optional[float], x_lti: Optional[float]) -> tuple[Optional[float], Optional[float]]:
    """(short-term investments / EV, short + long-term investments / EV) for a member, on the rules the valued
    company's own bridge uses (dcf_agent._valuation_net_debt / _apply_lti_netting): nothing for financials,
    claims-backed health plans or customer-fund holders; property keeps its long-term investments (operating
    assets); healthcare counts long-term investments only for biotechnology. (None, None) = not on record."""
    if x_sti is None and x_lti is None:
        return None, None
    sec, ind = str(sector or ""), str(industry or "").lower()
    try:
        from src.agents.analysis.dcf_agent import _CUSTOMER_FUND_HOLDERS as _cfh
    except Exception:                                      # noqa: BLE001
        _cfh = frozenset()
    if sec == "Financial Services" or "healthcare plans" in ind or str(symbol or "").upper() in _cfh:
        return 0.0, 0.0
    s, lt = float(x_sti or 0.0), float(x_lti or 0.0)
    if sec == "Real Estate" or (sec == "Healthcare" and "biotech" not in ind):
        lt = 0.0
    return s, s + lt


#: Owner, 2026-11-27 (E31, option 1A): annual lease principal = lease liability / this many years, for IFRS 16
#: filers. A filed remaining term replaces it when one is on record (none yet).
LEASE_PRINCIPAL_TERM_YEARS = 5.0


def lease_principal_proxy(symbol: str, bs_row: Optional[dict]) -> float:
    """Annual lease principal for an IFRS 16 filer (lease liability / LEASE_PRINCIPAL_TERM_YEARS), in the
    balance sheet's currency; 0 for a US GAAP filer, whose operating cash flow already pays the rent."""
    from src.data.filing_basis import reports_us_gaap
    if not bs_row:
        return 0.0
    if reports_us_gaap(symbol, bs_row.get("reportedCurrency")):
        return 0.0
    lease = _safe_float(bs_row.get("capitalLeaseObligations"))
    return max(float(lease or 0.0), 0.0) / LEASE_PRINCIPAL_TERM_YEARS


def _store_investment_shares(vals: dict, symbol: str, sector: Optional[str], industry: Optional[str],
                             mm: dict) -> None:
    """Write the member's investment shares and lease-principal share (never in band: they are not multiples),
    on its restated EV and cap."""
    if isinstance(mm.get("fcf_lease_x"), (int, float)):
        _r = float(((vals.get("_listing_restated") or {}).get("value")) or 1.0) or 1.0
        vals["_fcf_lease_x"] = {"value": float(mm["fcf_lease_x"]) / _r, "in_band": False}
    for k in ("ebitda_op_x", "ebit_op_x"):                 # connector sweep 2026-12-04: scale-free earnings ratios
        if isinstance(mm.get(k), (int, float)):
            vals["_" + k] = {"value": float(mm[k]), "in_band": False}
    xs, xi = investment_ev_shares(symbol, sector, industry, mm.get("ev_x_sti"), mm.get("ev_x_lti"))
    if xs is None:
        return
    sc = float(mm.get("_ev_scale") or 1.0) or 1.0
    vals["_ev_x_sti"] = {"value": xs / sc, "in_band": False}
    vals["_ev_x_inv"] = {"value": xi / sc, "in_band": False}
    if isinstance(mm.get("ev_x_nci"), (int, float)):
        vals["_ev_x_nci"] = {"value": float(mm["ev_x_nci"]) / sc, "in_band": False}


def on_subject_ev_basis(metrics: dict, basis: Optional[str] = None) -> dict:
    """A member's stored multiples with the EV fields restated onto the valued company's bridge (PEER_EV_BASIS).
    Unchanged with no basis set, or for a member stored without its investment shares. A restated cell carries
    `ev_basis`; an EV that nets to zero or below gives no reading."""
    basis = basis if basis is not None else PEER_EV_BASIS.get()
    ck = _EV_BASIS_CELL.get(basis or "")
    if not ck or not isinstance(metrics, dict):
        return metrics
    out = dict(metrics)
    # E31 (1A): inside a valuation the peers' FCF yield is after IFRS 16 lease principal, as the subject's is.
    _lx = (metrics.get("_fcf_lease_x") or {}).get("value")
    _fy = metrics.get("fcf_yield")
    if isinstance(_lx, (int, float)) and _lx > 0 and isinstance(_fy, dict) and isinstance(_fy.get("value"), (int, float)):
        nv = float(_fy["value"]) - float(_lx)
        lo, hi = _BANDS.get("fcf_yield", (float("-inf"), float("inf")))
        out["fcf_yield"] = {"value": nv, "in_band": bool(_fy.get("in_band")) and lo <= nv <= hi,
                            "lease_basis": "after lease principal", "feed_value": _fy["value"]}
    x = (metrics.get(ck) or {}).get("value")
    if not isinstance(x, (int, float)):
        return out if out.get("fcf_yield") is not metrics.get("fcf_yield") else metrics
    # Connector sweep 2026-12-04: like-for-like with the valued company's bridge. (1) The bridge deducts minority
    # interest (dcf_agent._ev_to_equity_ps) and FMP's EV omits it, so the member's EV takes it back in -- once the
    # investments are out, it is a large share of what is left (JD: NCI 64bn against a 99bn EV ex short-term
    # investments; the China Internet Platform median fell to 3.8x). (2) Owner, 2026-12-04 (3a): on every restated
    # basis ("sti" and "sti_lti") the member's TTM EBITDA / EBIT lose their non-operating income (interest, investment
    # gains, associates; lower-only, as _operating_earnings_for_netted_holdings). Members stored before the refresh
    # carried these shares restate on investments alone, as before.
    nci = (metrics.get("_ev_x_nci") or {}).get("value")
    k = 1.0 - float(x) + (float(nci) if isinstance(nci, (int, float)) and nci > 0 else 0.0)
    _op = ({"ev_ebitda": (metrics.get("_ebitda_op_x") or {}).get("value"),
            "ev_ebit": (metrics.get("_ebit_op_x") or {}).get("value")})
    for f in _EV_FIELDS:
        cell = out.get(f)
        v = cell.get("value") if isinstance(cell, dict) else None
        if not isinstance(v, (int, float)):
            continue
        r = _op.get(f)
        e = max(float(r), 1.0) if isinstance(r, (int, float)) and r > 0 else (0.0 if r == 0 else 1.0)
        nv = v * k * e
        lo, hi = _BANDS.get(f, (float("-inf"), float("inf")))
        out[f] = {"value": nv, "in_band": bool(v > 0 and k > 0 and e > 0 and lo <= nv <= hi), "ev_basis": basis,
                  "feed_value": v,
                  **({"operating_earnings_factor": round(e, 6)} if e not in (1.0,) else {}),
                  **({"minority_interest_share": round(float(nci), 6)} if isinstance(nci, (int, float)) and nci > 0
                     else {})}
    return out


def _restate_at_listing_price(symbol: str, listing_cap, mm: dict, vals: dict) -> None:
    """Restate an HK member's multiples at its own quote when FMP computed them on a different line's price. In
    place on `vals` (the stored multiples) and `mm` (so the sanity check then compares like with like)."""
    if not str(symbol or "").upper().endswith(".HK"):
        return
    # The first basket row overwrites mm's cap (below); keep the key-metrics cap so every later row of the same
    # member (its "large" cohort, its sector basket) is restated too, not stored at the A-share price (2026-11-27).
    km_cap = mm.get("_km_cap_original") or _multiples_mcap(mm)
    mm["_km_cap_original"] = km_cap
    ev = _safe_float(mm.get("ev_multiples"))
    try:
        cap = float(listing_cap) if listing_cap else None
    except (TypeError, ValueError):
        cap = None
    if not (cap and km_cap and cap > 0 and km_cap > 0):
        return
    r = cap / km_cap
    if abs(r - 1.0) <= AH_RESTATE_BAND or not (1.0 / MCAP_SANITY_RATIO < r < MCAP_SANITY_RATIO):
        return
    ev_f = ((ev - km_cap + cap) / ev) if (ev and ev > 0 and ev - km_cap + cap > 0) else None
    for f, cell in vals.items():
        v = cell.get("value") if isinstance(cell, dict) else None
        if not isinstance(v, (int, float)):
            continue
        if f in _PRICE_FIELDS:
            nv = v * r
        elif f in _EV_FIELDS and ev_f:
            nv = v * ev_f
        elif f == "fcf_yield":
            nv = v / r
        else:
            continue
        lo, hi = _BANDS.get(f, (float("-inf"), float("inf")))
        vals[f] = {"value": nv, "in_band": lo <= nv <= hi}
    vals["_listing_restated"] = {"value": round(r, 4), "in_band": False}
    mm["mcap_multiples"] = cap
    if ev_f:
        mm["_ev_scale"] = ev_f


def compute_members(baskets: dict[str, list[dict]], metrics: dict[str, dict],
                    level: str, incumbents: Optional[dict] = None) -> list[dict]:
    """One row per (grouping, cohort, member) with the member's multiples."""
    rows: list[dict] = []
    for key, members in baskets.items():
        for cohort, group in split_cohorts(members, (incumbents or {}).get((level, key))).items():
            for m in group:
                mm = metrics.get(m["symbol"]) or {}
                if not mm:
                    continue
                vals = {}
                for field in FIELDS:
                    v = mm.get(field)
                    try:
                        f = float(v) if v is not None else None
                    except (TypeError, ValueError):
                        f = None
                    lo, hi = _BANDS[field]
                    vals[field] = {"value": f,
                                   "in_band": f is not None and not math.isnan(f)
                                   and lo <= f <= hi}
                _restate_at_listing_price(m["symbol"], m.get("market_cap"), mm, vals)
                _store_investment_shares(vals, m["symbol"], m.get("sector"), m.get("industry"), mm)
                # not a multiple (never in band): the cap the multiples were computed on, for mcap_mismatch
                if _multiples_mcap(mm):
                    vals["_mcap_multiples"] = {"value": _multiples_mcap(mm), "in_band": False}
                rows.append({"level": level, "key": key, "cohort": cohort,
                             "symbol": m["symbol"], "name": m.get("name"),
                             "market_cap": m.get("market_cap"), "metrics": vals})
    return rows


def save_members(exchange: str, rows: list[dict], computed_at: str) -> int:
    """Replace this exchange's basket membership with the fresh one.

    Membership is derived data rebuilt on every refresh: a name that left a
    basket must stop being listed as a peer, so the exchange's rows are
    replaced rather than upserted.
    """
    _ensure_table()
    _db.execute("DELETE FROM regional_comps_members WHERE exchange = ?", [exchange])
    if not rows:
        return 0
    _db.executemany(
        "INSERT INTO regional_comps_members (exchange, level, key, cohort, symbol, "
        "name, market_cap, metrics_json, computed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [[exchange, r["level"], r["key"], r["cohort"], r["symbol"], r.get("name"),
          float(r["market_cap"]) if r.get("market_cap") is not None else None,
          json.dumps(r["metrics"]), computed_at] for r in rows])
    return len(rows)


def load_members(exchange: str, level: str, key: str, cohort: str = "all") -> list[dict]:
    """The named members of one comps basket, largest first. [] if unknown."""
    if not (exchange and level and key):
        return []
    _ensure_table()
    try:
        rows = _db.query(
            "SELECT symbol, name, market_cap, metrics_json, computed_at "
            "FROM regional_comps_members WHERE exchange = ? AND level = ? "
            "AND key = ? AND cohort = ?", [exchange, level, key, cohort])
    except Exception as exc:
        logger.warning("regional_comps load_members failed: %s", exc)
        return []
    out = []
    for r in rows or []:
        try:
            metrics = on_subject_ev_basis(json.loads(r["metrics_json"] or "{}"))
        except (TypeError, ValueError):
            metrics = {}
        out.append({"symbol": r["symbol"], "name": r["name"],
                    "market_cap": r["market_cap"], "metrics": metrics,
                    "computed_at": r["computed_at"]})
    out.sort(key=lambda x: -(x["market_cap"] or 0))
    return out


def _age_days(computed_at: str) -> Optional[float]:
    try:
        ts = datetime.fromisoformat(str(computed_at))
        if ts.tzinfo is None:
            ts = ts.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - ts).total_seconds() / 86400.0
    except Exception:
        return None


#: A refresh stamps every row it writes with one timestamp; anything older
#: than the exchange's newest row by more than this was not rewritten by it.
_SUPERSEDED_SLACK_HOURS = 1.0


def load_comps(exchange: str, level: str, key: str, cohort: str = "all",
               max_age_days: float = MAX_AGE_DAYS) -> dict[str, dict]:
    """{field: {value, peer_count, min_market_cap, ...}} for one grouping+cohort.

    Empty when nothing is stored or every row is staler than max_age_days.

    Only rows the exchange's LATEST refresh wrote are current. The refresh
    upserts, so a (grouping, cohort, field) that stops clearing the peer floor
    keeps its old row; it is superseded, not refreshed. On 2026-09-19 JD
    (09618.HK) read an HKSE Specialty Retail / large FCF-yield median of
    0.0017 written on 2026-09-13 under the pre-band rule (negative yields
    included), while every neighbouring field was hours old -- so the
    reported comps age said 0.01 days. 412 such rows across all seven
    markets, mostly FCF yield. A row older than the exchange's newest
    median row by more than _SUPERSEDED_SLACK_HOURS is skipped.
    """
    if not key:
        return {}
    _ensure_table()
    try:
        rows = _db.query(
            "SELECT field, value, peer_count, min_market_cap, computed_at, "
            "(SELECT MAX(computed_at) FROM regional_comps n "
            " WHERE n.exchange = ? AND n.field IN (" + ",".join("?" * len(FIELDS)) + ")) AS newest "
            "FROM regional_comps "
            "WHERE exchange = ? AND level = ? AND key = ? AND cohort = ?",
            [exchange, *FIELDS, exchange, level, key, cohort],
        )
    except Exception as exc:
        logger.warning("regional_comps load failed: %s", exc)
        return {}

    out: dict[str, dict] = {}
    for row in rows or []:
        # Index BY NAME. Postgres returns plain dicts, whose keys are the
        # column names — `row[0]` raises KeyError there, not IndexError, so
        # the old positional access killed every lookup in production while
        # working locally on SQLite's Row (which supports both forms). The
        # exception escaped load_comps and was swallowed by the caller's
        # try/except, so the whole comps table — refreshed weekly, 2,503
        # rows across US/HKSE/SES — was silently unread and every valuation
        # fell back to the static multiples.
        field    = row["field"]
        value    = row["value"]
        peers    = row["peer_count"]
        min_mcap = row["min_market_cap"]
        computed = row["computed_at"]
        age = _age_days(computed)
        if age is not None and age > max_age_days:
            continue
        try:
            newest_age = _age_days(row["newest"])
        except (KeyError, IndexError):
            newest_age = None
        if (age is not None and newest_age is not None
                and age - newest_age > _SUPERSEDED_SLACK_HOURS / 24.0):
            continue
        out[field] = {
            "value": float(value),
            "peer_count": int(peers),
            "min_market_cap": float(min_mcap or 0.0),
            "computed_at": computed,
            "age_days": None if age is None else round(age, 2),
        }
    return out


# ── Public read: the resolution ladder ──────────────────────────────────────

def subject_symbol(sym: str) -> str:
    """A ticker as the members table stores it (HK: four-digit code)."""
    s_ = str(sym or "").upper()
    if s_.endswith(".HK"):
        return (s_.split(".")[0].lstrip("0") or "0").zfill(4) + ".HK"
    return s_


def label_cohort_multiple(exchange: str, label: str, cohort: str, field: str, *,
                          exclude: Optional[str] = None, max_age_days: float = MAX_AGE_DAYS) -> dict:
    """One industry label's cohort median for one field, re-taken over its NAMED members, with its derivation.

    Owner, 2026-12-09 (TSLA, option (a)): a segment of a company is priced at the median of the listed businesses it
    resembles, read from this store -- never a literal. The median is re-screened exactly as `get_regional_multiples`
    re-screens a rung: the valued company out of its own basket, members without a market cap or with multiples on a
    cap 3x off the screener's out, the MAD trim, then the floor (MIN_INDUSTRY_PEERS). The label's stored median must
    be current (`load_comps`, max_age_days); the members are the ones the store holds for it. Returns
    {value, peer_count, members_used [{symbol, name, market_cap, value}], label_median, label_computed_at,
    members_as_of, ...}, or {"short": n, ...} when fewer than the floor survive, or {} when the label has no current
    median for the field."""
    row = load_comps(exchange, "industry", label, cohort, max_age_days).get(field)
    if row is None:
        return {}
    mem = load_members(exchange, "industry", label, cohort)
    _subj = subject_symbol(exclude) if exclude else None
    _cell = lambda m_: ((m_.get("metrics") or {}).get(field) or {})        # noqa: E731
    inband = [m_ for m_ in mem if _cell(m_).get("in_band") and isinstance(_cell(m_).get("value"), (int, float))]
    self_rows = [m_ for m_ in inband if _subj and subject_symbol(m_.get("symbol")) == _subj]
    no_mcap = [m_ for m_ in inband if not (m_.get("market_cap") or 0) > 0]
    base = [m_ for m_ in inband if m_ not in self_rows and m_ not in no_mcap]
    sm = screened_median(field, base, MIN_INDUSTRY_PEERS, value_of=lambda m_: float(_cell(m_)["value"]),
                         symbol_of=lambda m_: m_.get("symbol"), mcap_of=lambda m_: m_.get("market_cap"),
                         metrics_of=lambda m_: m_.get("metrics"))
    out: dict = {"exchange": exchange, "label": label, "cohort": cohort, "field": field,
                 "label_median": round(float(row["value"]), 6), "label_peer_count": row["peer_count"],
                 "label_computed_at": row.get("computed_at"), "floor": MIN_INDUSTRY_PEERS,
                 **({"subject_excluded": True} if self_rows else {}),
                 **({"excluded_no_market_cap": [m_.get("symbol") for m_ in no_mcap]} if no_mcap else {}),
                 **({"excluded_mcap_mismatch": [m_.get("symbol") for m_ in sm.get("mcap_mismatch") or []]}
                    if sm.get("mcap_mismatch") else {}),
                 **({"members_trimmed": [{"symbol": m_.get("symbol"), "value": v_} for m_, v_ in sm["trimmed"]]}
                    if sm.get("trimmed") else {})}
    if "value" not in sm:
        return {**out, "short": int(sm.get("short") or 0)}
    kept = sm["kept"]
    out.update(value=round(float(sm["value"]), 6), peer_count=len(kept),
               members_used=[{"symbol": m_.get("symbol"), "name": m_.get("name"),
                              "market_cap": m_.get("market_cap"), "value": round(float(v_), 6)} for m_, v_ in kept],
               members_as_of=max((str(m_.get("computed_at") or "") for m_, _ in kept), default=None))
    return out


def get_regional_multiples(
    exchange: str,
    industry: Optional[str] = None,
    sector: Optional[str] = None,
    market_cap: Optional[float] = None,
    max_age_days: float = MAX_AGE_DAYS,
    exclude_symbol: Optional[str] = None,
    *,
    block_sector: bool = False,
    anchor_field: Optional[str] = None,
    diagnostics: Optional[dict] = None,
) -> dict[str, dict]:
    """Live comps for one stock.

    Returns {field: {value, basis, cohort, peer_count, ...}}. Fields with no
    qualifying comp set are simply absent -- the caller keeps its static
    value for those, and can tell the difference.

    Rungs, in ladder order:

        industry / large   (only when the target is itself a large name)
        industry / all
        family   / large   (same-exchange pool, see INDUSTRY_FAMILIES)
        family   / all
        sector   / large   (likewise)
        sector   / all

    Passing `market_cap` is what unlocks the "large" rungs. Without it the
    caller gets whole-grouping medians, which for a mega-cap on HKEX can be
    a comp set two orders of magnitude smaller than the target.

    Owner, 2026-11-25 (relative-valuation mechanics):

      * ONE PEER SET. `anchor_field` (the profile's anchor multiple) is resolved
        first, and every other field tries the anchor's rung before the rest of
        the ladder -- so P/E and EV/EBITDA are not taken over two different
        baskets because one cohort happened to be a seat short. Fields still
        fall down the ladder when the anchor's basket has no reading at all.
      * NEVER THE SUBJECT. When the named members are on record the median is
        re-taken without the valued company (and without feed errors); if fewer
        than the rung's floor remain, that rung does not price the field and the
        ladder moves on. The stored median (which includes the subject) is never
        used in its place.
      * SCREENED. The same MAD trim and market-cap sanity check as every other
        basket (`screened_median`); trimmed members are named, and the floor
        applies after the screen.
      * `block_sector`: the whole-sector rung is refused (cyclical and industrial
        profiles -- an auto OEM priced on Amazon, Home Depot and McDonald's is
        not a comparable). A field with no industry or family reading is
        dropped rather than resolved there, and the reason is recorded.

    `diagnostics`, when a dict is passed, receives {"dropped": {field: [reasons]},
    "anchor": {...}} so the caller can flag what was refused.
    """
    resolved: dict[str, dict] = {}
    _members_seen: dict[tuple, list] = {}
    _rows_seen: dict[tuple, dict] = {}
    reasons: dict[str, list] = {}

    rungs: list[tuple[str, str, str, int]] = []
    if market_cap:
        rungs.append(("industry", industry or "", "large", MIN_INDUSTRY_PEERS))
    rungs.append(("industry", industry or "", "all", MIN_INDUSTRY_PEERS))
    _fam = family_of(industry)
    if _fam:
        if market_cap:
            rungs.append(("industry", _fam, "large", MIN_INDUSTRY_PEERS))
        rungs.append(("industry", _fam, "all", MIN_INDUSTRY_PEERS))
    if market_cap:
        rungs.append(("sector", sector or "", "large", MIN_SECTOR_PEERS))
    rungs.append(("sector", sector or "", "all", MIN_SECTOR_PEERS))
    rungs = [r for r in rungs if r[1]]
    _subj = subject_symbol(exclude_symbol) if exclude_symbol else None

    def _note(field: str, msg: str) -> None:
        lst = reasons.setdefault(field, [])
        if msg not in lst:
            lst.append(msg)

    def _rows(rung) -> dict:
        if rung not in _rows_seen:
            level, key, cohort, _f = rung
            _rows_seen[rung] = {f: r for f, r in load_comps(exchange, level, key, cohort, max_age_days).items()
                                # Only the multiples this module computes (e.g. not the retired
                                # `<field>__p25` quartile rows).
                                if f in FIELDS}
        return _rows_seen[rung]

    def _members(rung) -> list:
        mk = rung[:3]
        if mk not in _members_seen:
            try:
                _members_seen[mk] = load_members(exchange, *mk)
            except Exception:                              # noqa: BLE001
                _members_seen[mk] = []
        return _members_seen[mk]

    def _resolve(field: str, rung) -> Optional[dict]:
        level, key, cohort, floor = rung
        row = _rows(rung).get(field)
        if row is None:
            return None
        if level == "sector" and block_sector:
            _note(field, f"sector rung refused for this profile ({key}, {cohort})")
            return None
        if row["peer_count"] < floor:
            return None
        # A "large" cohort only applies to a target that belongs in it.
        if cohort == "large" and market_cap and float(market_cap) < row.get("min_market_cap", 0.0):
            return None
        out = {"value": row["value"], "basis": level, "cohort": cohort, "peer_count": row["peer_count"],
               # The basket's identity, so its named members can be listed.
               "key": key, "exchange": exchange,
               # the stored label median of this rung, so a through-cycle multiple can be re-based onto the
               # screened basket (dcf_agent._dynamic_norm_multiple)
               "label_value": row["value"]}
        # Owner, 2026-10-04 (plan 1F.3 / EN8) and 2026-11-25: the median is re-taken over the named in-band
        # members without the valued company, without feed errors (no market cap, or multiples computed on a
        # cap 3x off the screener's) and without MAD outliers, and the members and values it was taken over
        # are frozen into the run. Too few left -> this rung does not price the field.
        mem = _members(rung)
        if not mem:
            if field in _EV_FIELDS and PEER_EV_BASIS.get():
                out["ev_basis"] = "cash only (stored median, no named members)"
            return out
        _cell = lambda m_: ((m_.get("metrics") or {}).get(field) or {})        # noqa: E731
        inband = [m_ for m_ in mem if _cell(m_).get("in_band") and _cell(m_).get("value") is not None]
        self_rows = [m_ for m_ in inband if _subj and subject_symbol(m_.get("symbol")) == _subj]
        no_mcap = [m_ for m_ in inband if not (m_.get("market_cap") or 0) > 0]
        base = [m_ for m_ in inband if m_ not in self_rows and m_ not in no_mcap]
        sm = screened_median(field, base, 0, value_of=lambda m_: float(_cell(m_)["value"]),
                             symbol_of=lambda m_: m_.get("symbol"), mcap_of=lambda m_: m_.get("market_cap"),
                             metrics_of=lambda m_: m_.get("metrics"))
        kept = [m_ for m_, _ in sm.get("kept") or []]
        _restated = any(_cell(m_).get("ev_basis") for m_ in base)
        changed = bool(self_rows or no_mcap or sm.get("trimmed") or sm.get("mcap_mismatch") or _restated)
        if changed:
            if len(kept) < floor:
                why = []
                if self_rows:
                    why.append("the subject")
                if no_mcap or sm.get("mcap_mismatch"):
                    why.append("feed errors")
                if sm.get("trimmed"):
                    why.append("outliers")
                _note(field, f"{level}/{cohort} {key}: {len(kept)} peers left after excluding "
                             f"{' and '.join(why)} (floor {floor})")
                return None
            out.update(value=round(statistics.median(float(_cell(m_)["value"]) for m_ in kept), 4),
                       peer_count=len(kept), value_with_subject=row["value"])
            if self_rows:
                out["subject_excluded"] = True
            if no_mcap:
                out["excluded_no_market_cap"] = [m_.get("symbol") for m_ in no_mcap]
            if sm.get("mcap_mismatch"):
                out["excluded_mcap_mismatch"] = [m_.get("symbol") for m_ in sm["mcap_mismatch"]]
            if sm.get("trimmed"):
                out["members_trimmed"] = [{"symbol": m_.get("symbol"), "name": m_.get("name"), "value": v_}
                                          for m_, v_ in sm["trimmed"]]
        frozen = kept if changed else inband
        if not changed and frozen:
            # CFA review 2026-12-05 (M14): nothing was excluded, so the rung prices the STORED basket median, while
            # the members frozen below are today's in-band names. When their median differs, say so -- recording
            # only, the priced value is unchanged -- so the export does not present the members as the source.
            try:
                _mm = round(statistics.median(float(_cell(m_)["value"]) for m_ in frozen), 4)
                if abs(_mm - float(row["value"])) > 1e-4 * max(1.0, abs(float(row["value"]))):
                    out["members_median"] = _mm
                    out["median_source"] = "stored basket median (members re-screened since the store was written)"
            except (TypeError, ValueError, statistics.StatisticsError):
                pass
        out.update(_ev_basis_note(field, [m_.get("metrics") for m_ in frozen]))
        out["members_used"] = [{"symbol": m_.get("symbol"), "name": m_.get("name"), "market_cap": m_.get("market_cap"),
                                "value": float(_cell(m_)["value"])} for m_ in frozen]
        return out

    anchor = anchor_field if anchor_field in FIELDS else None
    anchor_rung = next((r for r in rungs if _resolve(anchor, r)), None) if anchor else None
    order = ([anchor_rung] if anchor_rung else []) + [r for r in rungs if r != anchor_rung]
    for field in FIELDS:
        for rung in order:
            got = _resolve(field, rung)
            if got:
                if anchor_rung and rung != anchor_rung:
                    got["off_anchor_basket"] = True
                resolved[field] = got
                break
    dropped = {f: r for f, r in reasons.items() if f not in resolved}
    if isinstance(diagnostics, dict):
        diagnostics["dropped"] = dropped
        if anchor_rung:
            diagnostics["anchor"] = {"field": anchor, "basis": anchor_rung[0], "key": anchor_rung[1],
                                     "cohort": anchor_rung[2]}
    # Aging out is the failure mode this module exists to prevent, and it is
    # the one that hides best: every field simply goes missing, the caller
    # keeps its static table, and an HK stock is quietly valued on US
    # multiples again -- the exact regression described at the top of this
    # file. It bit on 2026-09-13: the weekly refresh last ran on 2026-08-27,
    # 17.3 days earlier against a 14-day limit, so the whole HK and SG
    # universe fell back to the static Consumer/Tech tables. Chinese autos
    # took EV/Revenue at 2.5x instead of the HKSE industry median of 0.68x,
    # and Geely blended out at +112% over consensus.
    #
    # A weekly job against a 14-day limit has exactly one week of slack, so
    # ONE missed run does this. Say so.
    if not resolved:
        try:
            age = latest_refresh_age_days(exchange)
        except Exception:                                  # noqa: BLE001
            age = None
        if age is not None and age > max_age_days:
            logger.warning(
                "[comps] %s: every field aged out — newest row is %.1f days "
                "old against a %.0f-day limit, so STATIC (US-anchored) "
                "multiples will be used for this market. The weekly refresh "
                "has not run. Fix with refresh_regional_comps(%r).",
                exchange, age, max_age_days, exchange)
    return resolved


# ── Public refresh ──────────────────────────────────────────────────────────

def refresh_regional_comps(
    exchange: str,
    max_workers: int = 8,
    persist: bool = True,
) -> dict:
    """Rebuild every industry and sector median for one exchange.

    HKSE is refreshed before SES so the Singapore pass can exclude companies
    that are primary-listed in Hong Kong.
    """
    if exchange not in EXCHANGES:
        return {"error": f"unsupported market {exchange!r}"}

    t0 = time.time()
    floor_local, floor_basis = market_cap_floor(exchange)
    universe = fetch_universe(exchange, min_market_cap=floor_local)
    if not universe:
        return {"error": "screener_fetch_failed", "exchange": exchange}
    raw_count = len(universe)

    exclude: set[str] = set()
    if exchange == "SES":
        # Drop SGX depositary receipts over HK-primary companies so mainland
        # China risk pricing cannot leak into Singapore comps.
        hk = fetch_universe("HKSE", min_market_cap=market_cap_floor("HKSE")[0])
        exclude = {normalize_name(r["name"]) for r in hk}

    universe = dedupe_universe(universe, exclude_names=exclude)
    industry_baskets, sector_baskets, symbols = build_baskets(universe)
    # Wave 8b step 3: the REIT-labelled members take the extra cash-flow call for p_ffo.
    _FFO_SYMBOLS.clear()
    _FFO_SYMBOLS.update(r["symbol"] for key, rows in industry_baskets.items()
                        if str(key).startswith(_FFO_LABEL_PREFIXES) for r in rows if r.get("symbol"))

    metrics = _fetch_all(symbols, max_workers=max_workers)

    held = large_incumbents(exchange)                      # read before save_members replaces them
    rows = compute_medians(industry_baskets, metrics, "industry", MIN_INDUSTRY_PEERS, held)
    rows += compute_medians(sector_baskets, metrics, "sector", MIN_SECTOR_PEERS, held)

    computed_at = datetime.now(timezone.utc).isoformat()
    written = 0
    members_written = 0
    if persist:
        try:
            written = save_comps(exchange, rows, computed_at)
        except Exception as exc:
            logger.exception("regional_comps persist failed: %s", exc)
        try:
            members_written = save_members(
                exchange,
                compute_members(industry_baskets, metrics, "industry", held)
                + compute_members(sector_baskets, metrics, "sector", held),
                computed_at)
        except Exception as exc:
            logger.exception("regional_comps members persist failed: %s", exc)

    return {
        "exchange": exchange,
        "computed_at": computed_at,
        "universe_raw": raw_count,
        "market_cap_floor": round(floor_local, 2), "market_cap_floor_basis": floor_basis,
        "universe_deduped": len(universe),
        "excluded_cross_listings": raw_count - len(universe),
        "industries": len(industry_baskets),
        "sectors": len(sector_baskets),
        "symbols_fetched": len(symbols),
        "symbols_with_data": len(metrics),
        "industry_rows": sum(1 for r in rows if r["level"] == "industry"),
        "sector_rows": sum(1 for r in rows if r["level"] == "sector"),
        "persisted": written,
        "members_persisted": members_written,
        "elapsed_sec": round(time.time() - t0, 1),
    }


def latest_refresh_age_days(exchange: str) -> Optional[float]:
    """Age of the freshest stored row, or None when nothing is stored."""
    _ensure_table()
    try:
        # Aliased on purpose: an unaliased MAX() comes back from Postgres
        # under a driver-chosen key ("max"), and `row[0]` on a dict raises
        # KeyError — the same trap that killed load_comps above.
        row = _db.query_one(
            "SELECT MAX(computed_at) AS newest FROM regional_comps "
            "WHERE exchange = ?",
            [exchange],
        )
    except Exception:
        return None
    if not row:
        return None
    try:
        newest = row["newest"]
    except Exception:
        newest = row[0]          # SQLite Row positional fallback
    if newest is None:
        return None
    return _age_days(newest)


# ── Per-ticker classification ───────────────────────────────────────────────

# FMP /profile is the only place the exchange + FMP industry string live for
# an arbitrary ticker. One call per ticker per process is negligible next to
# the rest of a pipeline run, and the result never changes within a run.
_CLASSIFICATION_CACHE: dict[str, dict] = {}


def get_fmp_classification(ticker: str) -> dict:
    """{exchange, sector, industry, name, currency} for a ticker.

    Exchange is FMP's short code — "HKSE", "SES", "NASDAQ", ... — which is
    what keys the regional_comps table. Returns {} on any failure so callers
    fall straight through to their static tables.
    """
    if not ticker:
        return {}
    key = ticker.strip().upper()
    if key in _CLASSIFICATION_CACHE:
        return _CLASSIFICATION_CACHE[key]

    result: dict = {}
    try:
        from src.tools.intl_provider import detect_market, fmp_symbol
        market = detect_market(key)
        symbol = fmp_symbol(key, market) if market else key
        rows = _fmp_get(f"{_STABLE}/profile", {"symbol": symbol}, api_key=None)
        if isinstance(rows, list) and rows:
            row = rows[0]
            result = {
                "exchange": (row.get("exchangeShortName")
                             or row.get("exchange") or "").strip(),
                "sector": (row.get("sector") or "").strip(),
                "industry": (row.get("industry") or "").strip(),
                "name": (row.get("companyName") or "").strip(),
                "currency": (row.get("currency") or "").strip(),
                "beta": row.get("beta"),          # owner, 2026-10-04: the CAPM cross-check (same request)
                "isin": (row.get("isin") or "").strip().upper(),   # H-share test: PRC-incorporated = CNE... (WHT)
                # Domicile (owner, 2026-12-05: a loss-maker with no filed tax rate pays its own market's statutory
                # rate -- GRAB is Singapore, not the US of its NASDAQ listing). Same request.
                "country": (row.get("country") or "").strip().upper(),
                # Gap 11 (2026-12-05, WBA): the provider's own listing status, same request (False = delisted or
                # taken private; None when the field is absent).
                "is_actively_trading": (row.get("isActivelyTrading")
                                        if isinstance(row.get("isActivelyTrading"), bool) else None),
            }
    except Exception as exc:
        logger.debug("get_fmp_classification(%s) failed: %s", ticker, exc)
        result = {}

    _CLASSIFICATION_CACHE[key] = result
    return result


# ── Weekly refresh schedule ─────────────────────────────────────────────────
#
# Default fire: Saturday 01:00 UTC = Saturday 09:00 Singapore Time. The
# weekend is the right slot — no market is open, the refresh spends ~15k FMP
# calls across the three markets, and nothing else competes for the token
# bucket in api.py.
#
# Env overrides follow the same convention as the other schedulers:
#   REGIONAL_COMPS_SCHEDULER_DISABLED=1   — skip entirely
#   REGIONAL_COMPS_HOUR_UTC=1             — UTC fire hour (default 1 = SGT 09:00)
#   REGIONAL_COMPS_WEEKDAY=5              — 0=Monday .. 5=Saturday

_FIRE_HOUR_UTC = int(os.environ.get("REGIONAL_COMPS_HOUR_UTC", "1"))
_FIRE_WEEKDAY = int(os.environ.get("REGIONAL_COMPS_WEEKDAY", "5"))   # Saturday

#: A refresh younger than this counts as "already ran this week".
_IDEMPOTENCY_HOURS = 6 * 24


def seconds_until_next_fire() -> float:
    """Seconds until the next Saturday 01:00 UTC boundary."""
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    target = now.replace(hour=_FIRE_HOUR_UTC, minute=0, second=0, microsecond=0)
    target += timedelta(days=(_FIRE_WEEKDAY - target.weekday()) % 7)
    if target <= now:
        target += timedelta(days=7)
    return (target - now).total_seconds()


def current_slot_start() -> datetime:
    """Start of the scheduling slot we are currently inside.

    The most recent Saturday 01:00 UTC at or before now — the mirror image of
    seconds_until_next_fire().
    """
    from datetime import timedelta
    now = datetime.now(timezone.utc)
    start = now.replace(hour=_FIRE_HOUR_UTC, minute=0, second=0, microsecond=0)
    start -= timedelta(days=(start.weekday() - _FIRE_WEEKDAY) % 7)
    if start > now:
        start -= timedelta(days=7)
    return start


def already_ran_this_week() -> bool:
    """True when every market has been refreshed INSIDE the current slot.

    Partial completion counts as NOT done, so a run that died halfway through
    (say after HKSE but before US) is retried rather than skipped.

    This asks about the SLOT, not about age, and the difference is not
    academic. The gate used to accept any refresh younger than six days, which
    meant a run that completed LATE poisoned the following slot: the week of
    2026-09-01 finished on Tuesday the 8th (the recheck loop retrying after a
    failed Saturday), so when Saturday the 12th came round the data was 3.7
    days old, the gate said "already ran this week", and the whole refresh was
    skipped. Cadence silently halves to fortnightly, and the comps peak at
    ~11 days against a 14-day usability limit — three days of margin, on a
    mechanism whose failure is invisible.

    A slot-based gate cannot do that: work done in the previous slot never
    satisfies this one, however recently it finished.
    """
    slot = current_slot_start()
    for market in EXCHANGES:
        age = latest_refresh_age_days(market)
        if age is None:
            return False
        refreshed_at = datetime.now(timezone.utc) - timedelta(days=age)
        if refreshed_at < slot:
            return False
    return True


def run_weekly_refresh(force: bool = False) -> Optional[dict]:
    """Refresh every market. Returns None when the idempotency gate skips it.

    Markets run in order so the SES pass can exclude companies that are
    primary-listed in Hong Kong.
    """
    if not force and already_ran_this_week():
        logger.info("[regional_comps] already refreshed this week — skipping")
        return None
    results = {}
    for market in EXCHANGES:
        try:
            results[market] = refresh_regional_comps(market)
        except Exception as exc:
            logger.exception("[regional_comps] %s refresh failed: %s", market, exc)
            results[market] = {"error": str(exc)[:200]}
    try:   # plan I11 (2026-10-07): the owner-named cross-market baskets
        results[CROSS_MARKET_EXCHANGE] = {"members": refresh_cross_market_baskets()}
    except Exception as exc:                                   # noqa: BLE001
        logger.exception("[regional_comps] cross-market refresh failed: %s", exc)
        results[CROSS_MARKET_EXCHANGE] = {"error": str(exc)[:200]}
    return results


if __name__ == "__main__":
    # Manual seed:
    #   .\.venv\Scripts\python.exe -m src.data.regional_comps
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    for _ex in EXCHANGES:
        print(f"\n=== {_ex} ===")
        for k, v in refresh_regional_comps(_ex).items():
            print(f"  {k:26s} {v}")
