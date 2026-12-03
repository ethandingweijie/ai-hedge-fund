"""P2-8 (owner 2026-12-04): the 100-Question screen's scoring scale.

- A qualitative answer below QUAL_MIN_CONFIDENCE is "not enough evidence"
  and scores as None (left out of every score); the model's lean is kept.
- Qualitative answers copied into hq_question_ledger by save_run are never
  read back as quant answers (they were counted twice).
- The weekly quant batch folds cached qualitative answers in, so the list
  and the ticker view agree.
- A ledger with qualitative answers states its qual score even when None.
- The published scale covers every question, and the tier route carries
  per-pillar rollups.
"""
from __future__ import annotations

import importlib

import pytest

HQ = "src.research_ideas.hundred_q.storage"


@pytest.fixture
def hq_db(tmp_path, monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setenv("RUN_ARCHIVE_PATH", str(tmp_path / "hq.db"))
    importlib.import_module(HQ)._ensured_for = None
    yield importlib.import_module(HQ)
    importlib.import_module(HQ)._ensured_for = None


def test_gate_states():
    from src.research_ideas.hundred_q.scoring import gate_qual_answer
    assert gate_qual_answer(True, 0.9) == (True, "yes")
    assert gate_qual_answer(False, 0.4) == (False, "no")
    assert gate_qual_answer(False, 0.39) == (None, "insufficient")
    assert gate_qual_answer(True, None) == (None, "insufficient")
    assert gate_qual_answer(None, 0.9) == (None, "unavailable")


def test_low_confidence_answer_is_shown_but_not_scored():
    from src.research_ideas.hundred_q.qualitative import _answer_to_question_answer
    from src.research_ideas.hundred_q.scoring import aggregate_answers
    weak = _answer_to_question_answer("P3.2", {"pillar": "P3", "answer": 0, "confidence": 0.2,
                                               "evidence_json": "[]", "summary": "no evidence"})
    strong = _answer_to_question_answer("P3.3", {"pillar": "P3", "answer": 1, "confidence": 0.8,
                                                 "evidence_json": "[]", "summary": "lock-in"})
    assert (weak.answer, weak.answer_state, weak.model_answer) == (None, "insufficient", False)
    assert (strong.answer, strong.answer_state) == (True, "yes")
    assert weak.rubric and "network effects" in weak.rubric
    p3 = next(p for p in aggregate_answers([weak, strong])["pillar_scores"] if p.pillar == "P3")
    assert (p3.questions_yes, p3.questions_answered, p3.questions_insufficient, p3.questions_total) == (1, 1, 1, 2)
    assert p3.pillar_pct == 1.0


def test_alias_rubric_follows_target():
    from src.research_ideas.hundred_q.qualitative import rubric_for
    assert rubric_for("P6.6") == rubric_for("P3.11") and rubric_for("P6.6")


def _result(ticker, ledger, tier="on_deck", comp=0.6, qual=None):
    from src.research_ideas.hundred_q.schemas import HundredQTickerResult
    return HundredQTickerResult(ticker=ticker, name=ticker, tier=tier, composite_pct=comp,
                                qual_composite_pct=qual, question_ledger=ledger)


def _qa(qid, pillar, q_type, answer, ts="2026-12-01T00:00:00+00:00"):
    from src.research_ideas.hundred_q.schemas import QuestionAnswer
    return QuestionAnswer(question_id=qid, pillar=pillar, label=qid, q_type=q_type, answer=answer, evaluated_at=ts)


def test_qual_rows_in_ledger_are_not_read_back_as_quant(hq_db):
    from src.research_ideas.hundred_q.schemas import HundredQCohortResult
    s = hq_db
    led = [_qa("P1.1", "P1", "quant", True), _qa("P3.2", "P3", "qual", False)]
    s.save_run(HundredQCohortResult(run_id="r1", created_at="2026-12-01T00:00:00+00:00",
                                    results=[_result("MSFT", led)]))
    assert set(s.get_latest_quant_answers("MSFT")) == {"P1.1"}
    assert set(s.get_latest_quant_answers_bulk(["msft"])["MSFT"]) == {"P1.1"}


def test_legacy_llm_rows_tagged_quant_are_not_read_back(hq_db):
    """Older saves wrote qualitative answers with q_type='quant'; the model
    source gives them away."""
    from src.research_ideas.hundred_q.schemas import HundredQCohortResult, QuestionAnswer
    s = hq_db
    legacy = QuestionAnswer(question_id="P3.9", pillar="P3", label="x", q_type="quant", answer=False,
                            source="llm_deepseek-v4-flash", evaluated_at="2026-08-01T00:00:00+00:00")
    real = QuestionAnswer(question_id="P3.17", pillar="P3", label="x", q_type="quant", answer=True,
                          source="fmp_edgar_derived", evaluated_at="2026-08-01T00:00:00+00:00")
    s.save_run(HundredQCohortResult(run_id="r0", created_at="2026-08-01T00:00:00+00:00",
                                    results=[_result("MA", [legacy, real])]))
    assert set(s.get_latest_quant_answers("MA")) == {"P3.17"}
    assert set(s.get_latest_quant_answers_bulk(["MA"])["MA"]) == {"P3.17"}


def test_assembled_view_counts_each_answer_once_and_gates(hq_db, monkeypatch):
    from src.research_ideas.hundred_q import runner
    from src.research_ideas.hundred_q.schemas import HundredQCohortResult
    monkeypatch.setattr(runner, "get_ticker_metadata", lambda t: {"name": t})
    s = hq_db
    led = [_qa("P1.1", "P1", "quant", True), _qa("P1.2", "P1", "quant", False), _qa("P3.2", "P3", "qual", False)]
    s.save_run(HundredQCohortResult(run_id="r1", created_at="2026-12-01T00:00:00+00:00",
                                    results=[_result("MSFT", led)]))
    s.set_qual_answer("MSFT", "P3.2", "P3", False, 0.1, "thin", "[]", "m", 0.0, "t")
    s.set_qual_answer("MSFT", "P3.3", "P3", True, 0.9, "lock-in", "[]", "m", 0.0, "t")
    r = runner.assemble_full_ticker_result("MSFT")
    ids = [qa.question_id for qa in r.question_ledger]
    assert sorted(ids) == ["P1.1", "P1.2", "P3.2", "P3.3"]          # no duplicate P3.2
    assert r.composite_pct == pytest.approx(2 / 3)                     # P1.1 yes, P1.2 no, P3.3 yes; P3.2 set aside
    assert r.qual_composite_pct == 1.0
    p11 = next(qa for qa in r.question_ledger if qa.question_id == "P1.1")
    assert p11.answer_state == "yes" and p11.threshold_desc


def test_weekly_batch_folds_cached_qual_in(hq_db):
    from src.research_ideas.hundred_q import runner
    s = hq_db
    s.set_qual_answer("AAPL", "P3.3", "P3", True, 0.9, "", "[]", "m", 0.0, "t")
    s.set_qual_answer("AAPL", "P3.2", "P3", False, 0.2, "", "[]", "m", 0.0, "t")
    quant_only = _result("AAPL", [_qa("P1.1", "P1", "quant", False), _qa("P1.2", "P1", "quant", False)],
                         tier="cooloff", comp=0.0)
    r = runner._with_cached_qual(quant_only)
    assert r.composite_pct == pytest.approx(1 / 3) and r.qual_composite_pct == 1.0
    assert r.tier == "cooloff"
    assert any(qa.answer_state == "insufficient" for qa in r.question_ledger)


def test_qual_composite_written_as_none_when_all_qual_set_aside(hq_db):
    from src.research_ideas.hundred_q.schemas import HundredQCohortResult, QuestionAnswer
    s = hq_db
    s.save_run(HundredQCohortResult(run_id="r1", created_at="2026-12-01T00:00:00+00:00",
                                    results=[_result("V", [_qa("P1.1", "P1", "quant", True)], qual=0.3)]))
    weak = QuestionAnswer(question_id="P3.2", pillar="P3", label="x", q_type="qual", answer=None,
                          answer_state="insufficient", evaluated_at="2026-12-02T00:00:00+00:00")
    s.save_run(HundredQCohortResult(run_id="r2", created_at="2026-12-02T00:00:00+00:00",
                                    results=[_result("V", [_qa("P1.1", "P1", "quant", True), weak], qual=None)]))
    assert s.get_watchlist()[0]["qual_composite_pct"] is None
    # quant-only save keeps the last known qual score
    s.save_run(HundredQCohortResult(run_id="r3", created_at="2026-12-03T00:00:00+00:00",
                                    results=[_result("AAPL", [_qa("P1.1", "P1", "quant", True)], qual=0.5)]))
    s.save_run(HundredQCohortResult(run_id="r4", created_at="2026-12-04T00:00:00+00:00",
                                    results=[_result("AAPL", [_qa("P1.1", "P1", "quant", True)], qual=None)]))
    assert next(w for w in s.get_watchlist() if w["ticker"] == "AAPL")["qual_composite_pct"] == 0.5


def test_pillar_rollups(hq_db):
    from src.research_ideas.hundred_q.scale import pillar_rollups
    from src.research_ideas.hundred_q.schemas import HundredQCohortResult
    s = hq_db
    s.save_run(HundredQCohortResult(run_id="r1", created_at="2026-12-01T00:00:00+00:00",
                                    results=[_result("MSFT", [_qa("P3.17", "P3", "quant", True)])]))
    s.set_qual_answer("MSFT", "P3.2", "P3", False, 0.1, "", "[]", "m", 0.0, "t")
    s.set_qual_answer("MSFT", "P3.3", "P3", False, 0.7, "", "[]", "m", 0.0, "t")
    r = pillar_rollups(["msft", "NONE"])
    assert set(r) == {"MSFT"}
    assert r["MSFT"]["P3"] == {"yes": 1, "answered": 2, "insufficient": 1, "total": 3, "pct": 0.5}
    assert r["MSFT"]["P4"]["answered"] == 0 and r["MSFT"]["P4"]["pct"] is None


def test_scale_covers_every_question():
    from src.research_ideas.hundred_q import qualitative
    from src.research_ideas.hundred_q.questions_registry import REGISTRY
    from src.research_ideas.hundred_q.scale import scoring_scale
    sc = scoring_scale()
    ids = [q["question_id"] for p in sc["pillars"] for q in p["questions"]]
    assert len(ids) == len(set(ids))
    assert set(ids) == set(REGISTRY) | set(qualitative._QUAL_INDICATORS)
    assert all(q["scale"] for p in sc["pillars"] for q in p["questions"])
    assert sc["method"]["qual_min_confidence"] == 0.4
    assert [p["pillar"] for p in sc["pillars"] if p["qualitative"]] == ["P3", "P4"]


def test_scale_route_is_not_shadowed_by_ticker_route():
    from app.backend.routes import research
    paths = [getattr(r, "path", "") for r in research.router.routes]
    scale = next(i for i, p in enumerate(paths) if p.endswith("/ideas/hundred-q/scale"))
    ticker = next(i for i, p in enumerate(paths) if p.endswith("/ideas/hundred-q/{ticker}"))
    assert scale < ticker
