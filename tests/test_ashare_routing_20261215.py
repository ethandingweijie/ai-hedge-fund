"""A-share run review 2026-12-15: routing pins (A1), CN sub-cohorts pooled across SHH/SHZ (A2), A-share broker
multiples (A3)."""
import json

from src.agents.analysis import dcf_agent as d
from src.data import regional_comps as rc
from src.data import sector_profiles as sp
from src.data.sector_profiles import get_wacc_profile_for_ticker as route


def test_equipment_and_designers_no_longer_route_as_foundries():
    assert route("002371.SZ") == ("Semiconductor", "Equipment / EDA")
    assert route("688012.SS") == ("Semiconductor", "Equipment / EDA")
    assert route("603986.SS") == ("Semiconductor", "Fabless")
    assert route("688041.SS") == ("Semiconductor", "Fabless")
    assert route("600150.SS") == ("Industrials", "Capital Goods")         # was Defense Primes (DoD programmes)
    assert route("601211.SS") == ("Financials", "Investment Bank")
    assert route("688981.SS") == ("Semiconductor", "IDM / Foundry")       # SMIC unchanged


def test_cn_subcohorts_are_disjoint_and_smic_has_none():
    cn = {k: v for k, v in sp.SUBCOHORT_BASKETS.items() if k.startswith("CN ")}
    seen = [t for v in cn.values() for t in v]
    assert len(seen) == len(set(seen))
    assert all(t.endswith((".SS", ".SZ")) for t in seen)
    assert "688981.SS" not in sp.SUBCOHORT_OF and sp.SUBCOHORT_OF["601816.SS"] == "CN RAIL & TOLL ROADS"


def _member(sym, pe):
    return {"pe": {"value": pe, "in_band": True}}


def test_curated_basket_reads_both_a_share_exchanges(tmp_path, monkeypatch):
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "c.db"))
    monkeypatch.delenv("DATABASE_URL", raising=False)
    rc._tables_ready_key = None
    rows_shh = [{"level": "industry", "key": "Semiconductors", "cohort": "all", "symbol": s, "name": s,
                 "market_cap": 5e10, "metrics": _member(s, pe)} for s, pe in (("688012.SS", 40), ("688072.SS", 50), ("688082.SS", 45))]
    rows_shz = [{"level": "industry", "key": "Semiconductors", "cohort": "all", "symbol": s, "name": s,
                 "market_cap": 5e10, "metrics": _member(s, pe)} for s, pe in (("002371.SZ", 30), ("300316.SZ", 35), ("300661.SZ", 38))]
    rc.save_members("SHH", rows_shh, "2099-01-01T00:00:00+00:00")
    rc.save_members("SHZ", rows_shz, "2099-01-01T00:00:00+00:00")
    syms = ("688012.SS", "688072.SS", "688082.SS", "002371.SZ", "300316.SZ", "300661.SZ")
    out = rc.basket_multiples("SHZ", syms, "t", max_age_days=1e9)
    assert set(out["pe"]["members"]) == set(syms)
    assert rc.POOLED_BASKET_EXCHANGES.get("HKSE") is None


def test_a_share_investment_bank_prices_on_a_share_brokers():
    tok = d._CALIBRATION_MARKET.set(d._calibration_market("600030.SS"))
    try:
        cfg = d._bank_profile_calibration("Investment Bank")
        assert (cfg["p_tbv"], cfg["pe"]) == (0.91, 12.6) and cfg["coe"] == 0.095
        assert d._bank_profile_calibration("Brokerage")["pe"] == 18.0       # East Money: owner item, unchanged
    finally:
        d._CALIBRATION_MARKET.reset(tok)
    assert d._bank_profile_calibration("Investment Bank")["p_tbv"] == 2.4   # GS / MS unchanged
