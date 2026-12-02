"""Owner review holds (owner, 2026-12-02): withdraw a rating and target on read; never publish a number."""
import pytest

from src.data import db


@pytest.fixture()
def temp_db(monkeypatch, tmp_path):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "run_archive.db"))
    db.close_all_connections()
    yield
    db.close_all_connections()


def _payload():
    rv = {"research_rating": "OVERWEIGHT", "rating_label": "Overweight", "under_review": False, "trade_action": "BUY",
          "target_12m": 4.93, "tsr_12m": 0.23, "capital_gain_12m": 0.19, "excess_return_bps": 1300, "intrinsic_value": 5.65,
          "publication": {"mode": "point"}, "compliance": {"status": "clean", "notes": ["n1"]}, "callout": "c"}
    return {"decisions": {"Z74.SI": {"research_view": dict(rv), "action": "BUY", "price_target": 4.93}},
            "data": {"decisions": {"Z74.SI": {"research_view": dict(rv), "action": "BUY", "price_target": 4.93}},
                     "dcf_range": {"Z74.SI": {"rating_state": {"state": "rated"}, "base": {"intrinsic_value": 5.65}}}}}


def test_a_hold_withdraws_rating_and_target_everywhere(temp_db):
    from app.backend.services import review_holds as rh
    rh.place("Z74.SI", "the valuation counted Singtel's associates twice; it is being corrected.")
    p = rh.attach(_payload())
    for dec in (p["decisions"]["Z74.SI"], p["data"]["decisions"]["Z74.SI"]):
        rv = dec["research_view"]
        assert rv["research_rating"] == "UNRATED" and rv["rating_label"] == "Under Review" and rv["trade_action"] == "HOLD"
        assert rv["target_12m"] is None and rv["tsr_12m"] is None and rv["intrinsic_value"] is None
        assert rv["compliance"]["status"] == "under_review" and rv["compliance"]["notes"][0].startswith("Rating Under Review")
        assert dec["action"] == "HOLD" and dec["price_target"] is None
    assert p["data"]["dcf_range"]["Z74.SI"]["rating_state"]["state"] == "unrated"
    assert p["data"]["dcf_range"]["Z74.SI"]["base"]["intrinsic_value"] == 5.65      # the stored valuation is untouched


def test_lift_restores_and_other_tickers_are_untouched(temp_db):
    from app.backend.services import review_holds as rh
    rh.place("Z74.SI", "the valuation counted Singtel's associates twice; it is being corrected.")
    other = {"decisions": {"D05.SI": {"research_view": {"research_rating": "NEUTRAL", "target_12m": 40.0}}}}
    assert rh.attach(other)["decisions"]["D05.SI"]["research_view"]["target_12m"] == 40.0
    assert rh.lift("Z74.SI", "fixed run published") and not rh.lift("Z74.SI")
    p = rh.attach(_payload())
    assert p["decisions"]["Z74.SI"]["research_view"]["target_12m"] == 4.93
    assert rh.list_active() == []


def test_hold_is_canonical(temp_db):
    from app.backend.services import review_holds as rh
    rh.place("9988.HK", "a defect is being corrected in this valuation.")
    assert rh.active("09988.HK") and rh.active("9988.HK")
