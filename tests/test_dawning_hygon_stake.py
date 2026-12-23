"""Dawning (603019.SS) and its 27.96% of Hygon (owner, 2026-12-23): 30% discount, own five server-maker peers."""
from types import SimpleNamespace

import pytest

import src.data.sector_profiles as sp
from src.agents.analysis import dcf_agent as d
from src.agents.analysis import holdco_sotp as hs
from src.data import regional_comps as rc

T = "603019.SS"


@pytest.fixture(autouse=True)
def _clean():
    yield
    d._BRIDGE_NON_OPERATING_ASSETS.set(0.0)
    d._PE_LEG_STAKES.set(None)


def test_the_stake_is_filed_shares_at_the_last_close_less_thirty_percent(monkeypatch):
    monkeypatch.setattr(hs, "_share_price", lambda sym, end: 181.0 if sym == "688041.SS" else None)
    st = d._equity_accounted_stakes(T, "2026-12-23", "CNY")
    assert st["gross_value"] == pytest.approx(649.9e6 * 181.0) and st["holdco_discount"] == pytest.approx(0.30)
    assert st["value"] == pytest.approx(649.9e6 * 181.0 * 0.70) and st["in_pe_leg"] is True
    assert d._equity_method_book_in_lti(T, "CNY") == pytest.approx(7.834e9)


def test_no_other_template_changes_its_pe_leg():
    assert [t for t, v in hs._load()["templates"].items() if v.get("stakes_in_pe_leg")] == [T]


def test_profit_share_is_the_filed_year_else_the_listed_income_times_the_stake(monkeypatch):
    assert d._stakes_profit_share(T, "2025-12-31", "2026-12-23", "CNY")["amount"] == pytest.approx(710602225.55)
    rows = [SimpleNamespace(report_period="2026-12-31", net_income=4.0e9, currency="CNY")]
    monkeypatch.setattr(d, "search_line_items", lambda *a, **k: rows)
    assert d._stakes_profit_share(T, "2026-12-31", "2027-05-01", "CNY")["amount"] == pytest.approx(4.0e9 * 0.2796)
    assert d._stakes_profit_share(T, "2027-12-31", "2028-05-01", "CNY") is None      # never a guess


def test_the_pe_leg_never_counts_the_stake_twice_and_stays_trailing(monkeypatch):
    monkeypatch.setattr(d, "get_sector_peer_multiples", lambda *a, **k: {"pe": 20.0, "pe_ntm": 15.0})

    def call(name, fc=None):
        return d._compute_method_value(
            method_name=name, most_recent={"net_income": 2.0e9}, revenue_base=1.5e10, shares=1.0e9, net_debt=0.0,
            market_cap=1e11, wacc=0.08, growth_base=0.1, fcf_margin_base=0.08, tgr=0.02, fcf_floor=0.02, sector="Tech",
            scenario="base", profile_name="Mature Platform", ticker=T, end_date="2026-12-23", forward_consensus=fc)

    plain = call("P/E")
    d._BRIDGE_NON_OPERATING_ASSETS.set(10.0e9)
    assert call("P/E") == pytest.approx(plain)                                      # opted out (Singtel): untouched
    d._PE_LEG_STAKES.set({"amount": 0.5e9})
    adj = call("P/E")
    assert adj == pytest.approx(plain * 0.75 + 10.0)                                # 1.5bn of 2.0bn at 20x, plus ¥10
    fc = {"eps": {"base": 3.0}, "analyst_count_eps": 9}
    assert call("P/E", fc) == pytest.approx(adj)                                    # consensus EPS holds the stake's profit
    assert call("Forward P/E", fc) is None


def _basket(monkeypatch, fields):
    monkeypatch.setattr(rc, "basket_multiples", lambda ex, syms, key, **k: {
        f: {"value": v, "basis": "profile", "peer_count": 5, "key": key} for f, v in fields.items()}
        if key == "CN server makers" else {})
    monkeypatch.setattr(rc, "get_fmp_classification", lambda t: {"exchange": "SHH", "industry": "Computer Hardware"})
    monkeypatch.setattr(sp, "_regional_peer_multiples", lambda *a, **k: {
        f: {"value": v, "basis": "sector", "peer_count": 15, "key": "Technology"} for f, v in
        {"pe": 62.0, "pe_ntm": 42.0, "ev_ebitda": 49.0, "ev_ebitda_ntm": 35.8, "pb": 5.0}.items()})


def test_dawning_prices_on_its_own_peers_and_never_on_a_sector_field_they_lack(monkeypatch):
    _basket(monkeypatch, {"pe": 20.7, "ev_ebitda": 17.9})
    p = sp.get_sector_peer_multiples("Tech", ticker=T, exchange="SHH", profile_name="Mature Platform")
    assert (p["pe"], p["ev_ebitda"], p["pb"]) == (20.7, 17.9, 5.0)
    assert "pe_ntm" not in p and "ev_ebitda_ntm" not in p
    q = sp.get_sector_peer_multiples("Tech", ticker="600570.SS", exchange="SHH", profile_name="Mature Platform")
    assert (q["pe"], q["ev_ebitda_ntm"]) == (62.0, 35.8)


def test_the_five_peers_keep_their_own_baskets():
    name, peers = sp.SUBJECT_PEER_BASKETS[T]
    assert len(peers) == 5 and T not in peers and name not in sp.SUBCOHORT_BASKETS
    assert sp.SUBCOHORT_OF["601138.SS"] == sp.SUBCOHORT_OF["603296.SS"] == "CN EMS & ASSEMBLY"


def test_the_monthly_discount_check_skips_a_stakes_only_template():
    from src.monitoring import holdco_refresh as hr
    for t in (T, "00941.HK"):
        m = hr.measure(t, hs._load()["templates"][t], "2026-12-23", inputs={"market_cap": 1e11, "currency": "CNY"})
        assert m["status"] == "unmeasurable" and "stakes only" in m["why"]


def test_the_workbook_adds_the_stake_to_the_pe_leg():
    """D x I alone would miss the stake: the Multiples tab must add it over the diluted shares."""
    import inspect
    from src.utils import valuation_workbook as vw
    assert 'f"=D{r}*I{r}+IFERROR(M{r}/N{r},0)"' in inspect.getsource(vw)
