"""Routing learning loop (owner, 2026-12-15): lessons -> signals -> suggestion -> proposal -> accepted overlay ->
exemplar. No network: the FMP description is injected."""
import asyncio
import json

import pytest

from src.data import db
from src.data import routing_overlay_store as store
from src.data.sector_profiles import INDUSTRY_VALUATION_PROFILES, SUBCOHORT_BASKETS, get_wacc_profile_for_ticker
from src.monitoring import routing_review as rr
from src.monitoring import steward as sw


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    for k in ("STEWARD", "STEWARD_HYGIENE", "STEWARD_PROPOSALS"):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("STEWARD_ROUTING_REVIEW", "on")
    monkeypatch.setenv("ROUTING_OVERLAY", "on")
    db.close_all_connections()
    store.invalidate()
    sw.ensure_tables()
    yield
    store.invalidate()
    db.close_all_connections()


def _payload(t, *, profile="Mature Platform", label="Computer Hardware", winner="router_industry_map", spot=100.0,
             legs=None, leg_inputs=None):
    legs = legs or {"DCF (FCF+)": (0.5, 15.0), "P/E": (0.25, 90.0), "EV/EBITDA": (0.25, 110.0)}
    return {"data": {"dcf_range": {t: {
        "profile": profile, "sector": "Tech", "pt_bridge": {"spot": spot},
        "routing_trace": {"winner": winner, "industry_routing": {"industry": label}},
        "base": {"intrinsic_value": 50.0,
                 "effective_weights": [{"value_key": k, "weight": w} for k, (w, _) in legs.items()],
                 "method_iv_table": {k: v for k, (_, v) in legs.items()},
                 "leg_inputs": leg_inputs or {}}}}}}


EQUIP = ("The company researches, develops and sells semiconductor equipment, including etch and deposition (CVD, "
         "PVD) systems and wafer cleaning tools for integrated circuit makers.")


# ── lessons file ────────────────────────────────────────────────────────────

def test_every_rule_resolves_to_a_profile_and_basket():
    L = rr.load_lessons()
    assert set(L["lessons"]) == {f"L{i}" for i in range(1, 8)}
    for r in L["rules"]:
        assert INDUSTRY_VALUATION_PROFILES.get(r["sector"], {}).get(r["profile"]), r
        assert r.get("subcohort_cn") is None or r["subcohort_cn"] in SUBCOHORT_BASKETS, r


# ── 1. detect ───────────────────────────────────────────────────────────────

def test_hygon_like_report_fires_mixed_label_foreign_map_and_dcf_misfit():
    fired = {s["lesson"] for s in rr.signals("688999.SS", _payload("688999.SS"))}
    assert fired == {"L1", "L2", "L3"}


def test_basket_far_from_price_trailing_fallback_and_foreign_calibration():
    p = _payload("688998.SS", profile="Insurance (P&C)", label="Insurance - Property & Casualty", winner="lookup",
                 legs={"EV/Revenue": (0.5, 22.9), "P/E (norm)": (0.5, 100.0)},
                 leg_inputs={"EV/Revenue": {"multiple_parts": {"peer_source": "peer median ev_revenue_ntm"}},
                             "P/E (norm)": {"metric": "EPS (TTM; relabelled trailing -- no forward peer P/E)",
                                            "multiple_parts": {"peer_source": "bank calibration P/E"}}})
    assert {s["lesson"] for s in rr.signals("688998.SS", p)} == {"L4", "L5", "L6"}


def test_a_us_name_on_its_own_map_with_sane_legs_fires_nothing():
    p = _payload("ZZZQ", label="Software - Application",
                 legs={"DCF": (0.3, 95.0), "P/E": (0.7, 105.0)})
    assert rr.signals("ZZZQ", p) == []


# ── 2. suggest ──────────────────────────────────────────────────────────────

def test_rule_suggests_equipment_with_the_cn_subcohort_only_for_a_shares():
    s = rr.suggest("300999.SZ", label="Semiconductors", description=EQUIP, exemplars=[])
    assert (s["profile"], s["subcohort"], s["source"]) == ("Equipment / EDA", "CN SEMI EQUIPMENT", "rule")
    s2 = rr.suggest("EQPX", label="Semiconductors", description=EQUIP, exemplars=[])
    assert s2["profile"] == "Equipment / EDA" and "subcohort" not in s2


def test_keywords_match_whole_words_only():
    # "systems" must not read as the EMS keyword
    assert rr.suggest("300997.SZ", label="Software - Application", description="Builds billing systems.",
                      exemplars=[]) is None


def test_an_owner_decision_outranks_the_rules():
    ex = [{"ticker": "002999.SZ", "sector": "Tech", "profile": "Consumer Electronics / Hardware Ecosystem",
           "subcohort": None, "label": "Semiconductors", "market": "SHZ", "tokens": rr.tokens(EQUIP)}]
    s = rr.suggest("300999.SZ", label="Semiconductors", description=EQUIP, exemplars=ex)
    assert s["source"] == "exemplar" and s["profile"] == "Consumer Electronics / Hardware Ecosystem"
    # another label: the exemplar does not apply
    assert rr.suggest("300999.SZ", label="Industrial - Machinery", description=EQUIP, exemplars=ex)["source"] == "rule"


# ── 3-5. the loop ───────────────────────────────────────────────────────────

def _view(t, run_id="r1"):
    return {"ticker": t, "run_id": run_id, "run_at": "2026-12-15T00:00:00", "valued": True}


def test_loop_proposes_accepts_routes_and_learns(temp_db):
    t = "300999.SZ"
    pay = _payload(t, label="Semiconductors", profile="IDM / Foundry",
                   legs={"DCF": (0.5, 10.0), "EV/EBITDA": (0.5, 100.0)})
    out = rr.run([_view(t)], lambda rid: pay, describe_fn=lambda x: {"description": EQUIP})
    assert len(out["proposals"]) == 1 and out["findings"][0]["kind"] == rr.ISSUE_KIND
    pid = out["proposals"][0]["id"]
    p = sw.get_proposal(pid)
    assert p["kind"] == "routing_update" and p["causes"][0]["suggested"]["profile"] == "Equipment / EDA"
    # a second pass does not propose again while it is pending
    assert rr.run([_view(t)], lambda rid: pay, describe_fn=lambda x: {"description": EQUIP})["proposals"] == []
    from app.backend.services import steward_actions as sa
    res = asyncio.run(sa.approve(pid, by="owner"))
    assert res["status"] == "done" and res["accepted_version"] == 1
    assert get_wacc_profile_for_ticker(t) == ("Semiconductor", "Equipment / EDA")
    assert store.subcohort_for(t) == "CN SEMI EQUIPMENT"
    assert rr.is_pinned(t)                                 # decided: the loop leaves it alone now
    # learned: a new name with a similar description is suggested from the owner's decision
    s = rr.suggest("300998.SZ", label="Semiconductors", description=EQUIP + " Also sells CMP tools.")
    assert s["source"] == "exemplar" and "300999.SZ" in s["basis"]


def test_rejected_candidate_is_never_proposed_again(temp_db):
    t = "300996.SZ"
    pay = _payload(t, label="Semiconductors", profile="IDM / Foundry",
                   legs={"DCF": (0.5, 10.0), "EV/EBITDA": (0.5, 100.0)})
    pid = rr.run([_view(t)], lambda rid: pay, describe_fn=lambda x: {"description": EQUIP})["proposals"][0]["id"]
    assert sw.reject(pid, "equipment is not this company's business")
    again = rr.run([_view(t)], lambda rid: pay, describe_fn=lambda x: {"description": EQUIP})
    assert again["proposals"] == [] and again["findings"]           # still an open issue, no repeat proposal
    assert store.list_versions(t)[0]["status"] == "rejected"


def test_pinned_names_are_not_checked(temp_db):
    out = rr.run([_view("688981.SS")], lambda rid: _payload("688981.SS"), describe_fn=lambda x: {})
    assert out["checked"] == [] and out["findings"] == []


def test_overlay_never_beats_a_code_pin(temp_db):
    v = store.propose("688981.SS", {"sector": "Semiconductor", "profile": "Fabless"}, source="t")
    store.accept("688981.SS", v, "owner")
    assert get_wacc_profile_for_ticker("688981.SS") == ("Semiconductor", "IDM / Foundry")


def test_overlay_off_routes_on_code_only(temp_db, monkeypatch):
    v = store.propose("300995.SZ", {"sector": "Semiconductor", "profile": "Fabless"}, source="t")
    store.accept("300995.SZ", v, "owner")
    assert get_wacc_profile_for_ticker("300995.SZ") == ("Semiconductor", "Fabless")
    monkeypatch.setenv("ROUTING_OVERLAY", "off")
    store.invalidate()
    assert get_wacc_profile_for_ticker("300995.SZ") == ("Tech", "")


def test_old_acceptances_are_listed_for_promotion_into_code(temp_db):
    v = store.propose("300994.SZ", {"sector": "Semiconductor", "profile": "Fabless"}, source="t")
    store.accept("300994.SZ", v, "owner")
    db.execute("UPDATE routing_overlay_versions SET decided_at = '2026-01-01T00:00:00' WHERE ticker = '300994.SZ'")
    due = rr.promotion_due()
    assert [d["ticker"] for d in due] == ["300994.SZ"] and due[0]["profile"] == "Fabless"


def test_steward_pass_carries_the_routing_review(temp_db):
    t = "300993.SZ"
    pay = _payload(t, label="Semiconductors", profile="IDM / Foundry",
                   legs={"DCF": (0.5, 10.0), "EV/EBITDA": (0.5, 100.0)})
    seen = {}

    def routing_fn(views, payload_fn, propose_on=True):
        seen["views"] = [v["ticker"] for v in views]
        return rr.run(views, payload_fn, propose_on=propose_on, describe_fn=lambda x: {"description": EQUIP})

    d = sw.run_steward(hygiene=False, health={}, runs=[{"run_id": "r1", "ticker": t, "run_at": "2026-12-15T00:00:00"}],
                       payload_fn=lambda rid: pay, comps_age=lambda ex: 1.0, ready={}, view_for=lambda rid: None,
                       filings_fn=lambda t_, at: [], holdco=False, captive=False, coverage_fn=lambda: None,
                       routing_fn=routing_fn)
    assert seen["views"] == [t]
    assert d["routing"]["checked"] == 1 and len(d["routing"]["proposals"]) == 1
    assert any("routing lessons" in json.dumps(n) for n in d["new"])


# ── semantic suggestion (owner, 2026-12-15: semantic with owner precedent as the guide) ─────────────────────────

def _llm(answer):
    seen = {}

    def fn(system, human):
        seen["system"], seen["human"] = system, human
        return answer
    return fn, seen


_CUR = {"sector": "Semiconductor", "profile": "IDM / Foundry", "label": "Semiconductors"}
_FIRED = [{"lesson": "L1", "detail": "mixed label"}]


def test_semantic_answer_is_used_when_it_exists_in_code(monkeypatch):
    monkeypatch.setenv("ROUTING_SEMANTIC", "on")
    fn, seen = _llm({"sector": "Semiconductor", "profile": "Equipment / EDA", "subcohort": "CN SEMI EQUIPMENT",
                     "no_fit": False, "confidence": 0.8, "reasoning": "Sells etch tools."})
    r = rr.semantic_suggest("300999.SZ", label="Semiconductors", info={"description": EQUIP}, current=_CUR,
                            fired=_FIRED, llm_fn=fn)
    assert (r["profile"], r["subcohort"], r["source"]) == ("Equipment / EDA", "CN SEMI EQUIPMENT", "semantic")
    # the prompt carries the lessons, the catalogue, the market's baskets and the owner's seed precedent
    assert "L4" in seen["system"] and "Equipment / EDA" in seen["human"] and "CN SEMI EQUIPMENT" in seen["human"]
    assert "ACCEPTED" in seen["human"] and "REJECTED" in seen["human"]


def test_semantic_answer_not_in_code_or_unsure_falls_back(monkeypatch):
    monkeypatch.setenv("ROUTING_SEMANTIC", "on")
    for ans in ({"sector": "Semiconductor", "profile": "Quantum Foundry", "confidence": 0.9},
                {"sector": "Semiconductor", "profile": "Equipment / EDA", "confidence": 0.3},
                {"sector": "Semiconductor", "profile": "Equipment / EDA", "confidence": 0.9, "no_fit": True},
                None):
        fn, _ = _llm(ans)
        assert rr.semantic_suggest("300999.SZ", label="Semiconductors", info={"description": EQUIP},
                                   current=_CUR, fired=_FIRED, llm_fn=fn) is None


def test_semantic_repairs_a_sector_prefixed_profile_and_drops_foreign_baskets(monkeypatch):
    monkeypatch.setenv("ROUTING_SEMANTIC", "on")
    fn, _ = _llm({"sector": "Tech", "profile": "Tech | Networking & Communication Equipment",
                  "subcohort": "CN PCB & LAMINATES", "confidence": 0.8})
    r = rr.semantic_suggest("ZZZQ", label="Communication Equipment", info={"description": "Makes optical parts."},
                            current=_CUR, fired=_FIRED, llm_fn=fn)
    assert r["profile"] == "Networking & Communication Equipment" and "subcohort" not in r   # US name: no CN basket


def test_semantic_off_never_calls_the_model(monkeypatch):
    monkeypatch.setenv("ROUTING_SEMANTIC", "off")
    called = []
    assert rr.semantic_suggest("300999.SZ", label="Semiconductors", info={"description": EQUIP}, current=_CUR,
                               fired=_FIRED, llm_fn=lambda s, h: called.append(1)) is None and not called


def test_rejection_with_reason_becomes_precedent(temp_db):
    t = "300992.SZ"
    pay = _payload(t, label="Semiconductors", profile="IDM / Foundry",
                   legs={"DCF": (0.5, 10.0), "EV/EBITDA": (0.5, 100.0)})
    pid = rr.run([_view(t)], lambda rid: pay, describe_fn=lambda x: {"description": EQUIP})["proposals"][0]["id"]
    assert sw.reject(pid, "a materials supplier, not an equipment maker")
    lines = rr.precedent("Semiconductors", EQUIP)
    assert any("300992.SZ" in l and "REJECTED" in l and "materials supplier" in l for l in lines)


def test_loop_prefers_semantic_and_records_its_reasoning(temp_db, monkeypatch):
    monkeypatch.setenv("ROUTING_SEMANTIC", "on")
    t = "300991.SZ"
    pay = _payload(t, label="Semiconductors", profile="IDM / Foundry",
                   legs={"DCF": (0.5, 10.0), "EV/EBITDA": (0.5, 100.0)})
    fn, _ = _llm({"sector": "Semiconductor", "profile": "Fabless", "subcohort": "CN FABLESS", "confidence": 0.7,
                  "reasoning": "Designs chips and outsources fabrication."})
    out = rr.run([_view(t)], lambda rid: pay, describe_fn=lambda x: {"description": EQUIP, "name": "X"}, llm_fn=fn)
    sug = sw.get_proposal(out["proposals"][0]["id"])["causes"][0]["suggested"]
    assert (sug["profile"], sug["source"]) == ("Fabless", "semantic") and "outsources" in sug["basis"]
