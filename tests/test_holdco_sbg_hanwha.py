"""2026-12-09 (PROPOSED): SoftBank Group (9984.T) leaves Telecom Carrier and Hanwha (000880.KS) leaves Blended Industrial
OpCo; both are valued only on a look-through template, withheld when it does not price. A template's filed share count
(`shares_override`) replaces the run's count, so a discount measured on one count is applied on the same one."""
import json
from pathlib import Path

from src.agents.analysis import holdco_sotp as h
from src.markets import japan, korea

ROOT = Path(__file__).resolve().parents[1]


def _map():
    return json.loads((ROOT / "src/data/industry_profile_map.json").read_text(encoding="utf-8"))


def _templates():
    return json.loads((ROOT / "src/data/holdco_sotp_templates.json").read_text(encoding="utf-8"))["templates"]


def test_both_route_to_the_look_through_profile_in_scope():
    m = _map()
    for t in ("9984.T", "000880.KS"):
        assert m["ticker_overrides"][t] == ["Financials", "Asian Holding Company (Look-Through)"]
        assert t in m["routing_scope_tickers"]


def test_look_through_only_method_sets():
    lt = [{"name": "SOTP / NAV", "weight": 1.0, "anchor": True, "implementable": True}]
    assert japan.lookthrough_only_methods("9984.T") == lt
    assert korea.lookthrough_only_methods("000880.KS") == lt
    assert japan.lookthrough_only_methods("8031.T") is None          # trading houses keep their own profile


def test_withheld_when_the_look_through_does_not_price():
    v = japan.holdco_pending_verdict("9984.T", {"effective_weights": [], "leg_inputs": {}})
    assert v["code"] == "holdco_lookthrough_inactive" and v["label"] == "Valuation withheld"
    assert japan.holdco_pending_verdict("9984.T") is None             # template exists, no scenario to judge
    assert japan.holdco_pending_verdict("7203.T") is None
    assert korea.holdco_pending_verdict("000880.KS", {"effective_weights": [], "leg_inputs": {}})["code"] == \
        "holdco_lookthrough_inactive"


def test_sbg_template_rebuilds_its_own_30_sep_nav():
    t = _templates()["9984.T"]
    assert "ACCEPTED" in t["status"] and "owner" in t["discount_source"].lower()
    m = t["discount_measurement"]
    for s in m["samples"]:                                              # each point is SBG's own disclosed gap
        assert abs(s["discount"] - (1 - s["price"] / s["nav_per_share"])) < 1e-4
    ds = sorted(s["discount"] for s in m["samples"])
    assert m["n"] == len(ds) == 6 and t["holdco_discount"] == [m["median"]] * 2
    assert abs(m["median"] - (ds[2] + ds[3]) / 2) < 1e-4                # median, not the latest or a peer figure
    gross = {d["name"]: d for d in t["divisions"]}
    arm = gross["Arm Holdings (ARM)"]["shares_held"] * 289.66 * 157.35          # 2026-09-30 close, SBG's USD/JPY
    sbkk = gross["SoftBank Corp. (9434.T)"]["shares_held"] * 241.1
    stated = sum(d["amount"] * d["units_multiplier"] * (157.35 if d["currency"] == "USD" else 1.0)
                 for d in t["divisions"] if d["basis"] == "fixed_value")
    nav = arm + sbkk + stated - t["net_debt_override"]["value"]
    assert abs(nav / 1e12 - 59.84) < 0.02                              # SBG: 71.14tn - 11.30tn
    assert abs(nav / 5_699e6 - 10_499) < 5                             # SBG: JPY 10,499 per share


def test_hanwha_template_carries_dart_stakes_and_share_count():
    t = _templates()["000880.KS"]
    listed = {d["listed"] for d in t["divisions"]}
    assert {"012450.KS", "088350.KS", "009830.KS"} <= listed           # Hanwha Life resolved through the alias
    assert t["shares_override"]["value"] == t["discount_measurement"]["current"]["shares"]


def test_shares_override_replaces_the_run_count():
    tpl = {"name": "T", "currency": "JPY", "holdco_discount": [0.0, 0.0],
           "divisions": [{"name": "A", "basis": "fixed_value", "amount": 1000, "currency": "JPY",
                          "units_multiplier": 1, "fiscal_year": 2026, "source": "x"}],
           "net_debt_override": {"value": 0, "currency": "JPY", "as_of": "2026-09-30", "source": "x"}}
    assert h.value_per_share("9999.T", "2026-12-09", 100, template=tpl) == 10.0
    d: dict = {}
    tpl["shares_override"] = {"value": 10, "as_of": "2026-12-09", "source": "filed"}
    assert h.value_per_share("9999.T", "2026-12-09", 100, template=tpl, detail=d) == 100.0
    assert d["shares_source"]["replaced"] == 100 and d["shares"] == 10.0
