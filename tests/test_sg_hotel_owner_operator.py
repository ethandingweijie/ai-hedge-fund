"""SG hotel owner-operators (owner, 2026-12-05, option A).

Banyan Tree (B58.SI), Hotel Properties (H15.SI) and Far East Orchard (O10.SI) were pinned to Property Developer (SG).
With no published NAV, that profile's NAV leg ran the REIT cap-rate formula on EBITDA -- Banyan Tree's residence
sales and management fees capitalised as rent at a 6.6% yield: S$2.53/share against S$0.45 spot, 2.8x book, and a
bear case above spot because the leg is scenario-invariant at 55% weight. They now price on their real estate:
a published RNAV once accepted, book at the SES hotel owners' median P/B until then, with normalised P/E and DDM.
"""
import pytest

from src.data import industry_profile_map as ipm
from src.data import regional_comps as rc
from src.data import sector_profiles as sp

PROFILE = "Hotel Owner-Operator (SG)"


@pytest.mark.parametrize("ticker,label", [
    ("B58.SI", "Gambling, Resorts & Casinos"),
    ("H15.SI", "Travel Lodging"),
    ("O10.SI", "Real Estate - Services"),
])
def test_the_hotel_owners_leave_the_developer_profile(ticker, label):
    assert ipm.profile_for_ticker(ticker, label) == ("Property", PROFILE)


def test_option_a_weights_and_the_rnav_bridge():
    prof = sp.INDUSTRY_VALUATION_PROFILES["Property"][PROFILE]
    w = {m["name"]: m["weight"] for m in prof["methods"]}
    assert w == {"RNAV (published)": 0.50, "P/B (ROE vs CoE)": 0.30, "DDM": 0.20}
    anchor = next(m for m in prof["methods"] if m.get("anchor"))
    # until an RNAV input is accepted the anchor's full weight goes to book at the basket P/B, never Forward P/E
    assert anchor["name"] == "RNAV (published)" and anchor["fallback"] == "P/BV" and anchor["no_forward_pe_fallback"]
    # no cap-rate NAV, and EBITDA is not weighted (freehold-hotel EBITDA is a different basis from fees + residences)
    assert "NAV" not in w and "NAV (Cap Rates)" not in w and "EV/EBITDA" not in w
    # owner 2026-12-06: no basket P/E -- low-ROE hotel landlords' ~17x on a ~5% ROE implied ~1x book beside 0.4x
    assert "P/E (norm)" not in w


def test_the_justified_pb_reads_normalised_roe_not_the_five_year_mean():
    from src.agents.analysis import dcf_agent as d
    assert PROFILE in d._PB_ROE_NORMALISED_PROFILES and PROFILE not in d._PB_ROE_MEDIAN_PROFILES
    common = dict(projection=None, revenue_base=1.0e9, shares=1.0e9, net_debt=0.0, market_cap=4.0e8, wacc=0.06,
                  growth_base=0.02, fcf_margin_base=0.05, tgr=0.02, fcf_floor=0.0, sector="Property",
                  scenario="base", reported_currency="SGD", is_hk=False, growth_premium=1.0, sbc_pe_discount=1.0)
    mr = {"normalized_net_income": 5.0e7, "total_equity": 1.0e9, "_roe_mean_5y": 0.009, "_roe_mean_5y_n": 5,
          "_firm_cost_of_equity": 0.07, "book_value_per_share": 1.0}
    hotel = d._traced_method_value(method_name="P/B (ROE vs CoE)", most_recent=dict(mr), profile_name=PROFILE, **common)
    other = d._traced_method_value(method_name="P/B (ROE vs CoE)", most_recent=dict(mr), profile_name="Insurance", **common)
    # 5% ROE, 7% CoE, 2% g -> 0.6x book; the five-year mean (0.9%) is below g, so the leg declines (owner, 2026-12-07:
    # no 0.3x floor -- a return at or below growth has no franchise value to price)
    assert abs(hotel[0] - 0.6) < 1e-6
    assert other is None or other[0] is None


def test_the_basket_is_the_ses_hotel_owners():
    assert rc.PROFILE_PEER_BASKETS[PROFILE] == {"SES": ("H18.SI", "B28.SI", "H07.SI", "O10.SI")}
    assert rc.BASKET_FLOORS[PROFILE] == 3
    # Centurion (dormitories) shares FMP's Travel Lodging label but keeps Specialised Accommodation (SG)
    assert "OU8.SI" not in rc.PROFILE_PEER_BASKETS[PROFILE]["SES"]
    assert ipm.profile_for_ticker("OU8.SI", "Travel Lodging") == ("Property", "Specialised Accommodation (SG)")
