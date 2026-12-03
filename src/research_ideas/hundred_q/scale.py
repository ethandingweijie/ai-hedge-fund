"""
src/research_ideas/hundred_q/scale.py
=======================================
The 100-Question screen's scoring scale, published to the page (P2-8,
owner 2026-12-04), and per-ticker pillar rollups for the filterable
Moat / Management columns.

Everything here is read from the registries and stored answers, with no
model calls and no network, so the published scale is always the one
being scored with.
"""
from __future__ import annotations

from typing import Optional

from src.research_ideas.hundred_q import qualitative, storage
from src.research_ideas.hundred_q.questions_registry import REGISTRY
from src.research_ideas.hundred_q.schemas import PILLAR_LABELS, QUAL_MIN_CONFIDENCE, QuestionAnswer
from src.research_ideas.hundred_q.scoring import aggregate_answers, gate_qual_answer

TIER_THRESHOLDS = {"active_pass": 0.65, "on_deck": 0.55}

# The pillars that are mostly judgement rather than arithmetic: the page
# shows these as filterable columns.
QUALITATIVE_PILLARS = ("P3", "P4")


def _qid_key(qid: str) -> tuple:
    pillar, _, rest = qid.partition(".")
    digits = "".join(c for c in rest if c.isdigit())
    return (pillar, int(digits) if digits else 0, rest)


def scoring_scale() -> dict:
    """Method + every question's yes/no test, grouped by pillar."""
    questions: list[dict] = []
    seen: set[str] = set()
    for qid, qdef in qualitative._QUAL_INDICATORS.items():
        seen.add(qid)
        questions.append({
            "question_id": qid, "pillar": qdef["pillar"], "label": qdef["label"], "q_type": "qual",
            "scale": qualitative.rubric_for(qid),
            "alias_of": qdef.get("alias_of"),
            "scored": True,
        })
    for qid, qdef in REGISTRY.items():
        if qid in seen:
            continue
        # Registry placeholders for questions the qualitative layer owns
        # have no quant function and no label of their own.
        questions.append({
            "question_id": qid, "pillar": qdef.pillar, "label": qdef.label, "q_type": "quant",
            "scale": qdef.threshold_desc or qdef.label,
            "alias_of": None,
            "scored": qdef.quant_fn is not None,
            "not_scored_reason": qdef.deferred_reason if qdef.quant_fn is None else None,
        })
    questions.sort(key=lambda q: _qid_key(q["question_id"]))
    pillars = [
        {
            "pillar": pid, "label": label,
            "qualitative": pid in QUALITATIVE_PILLARS,
            "questions": [q for q in questions if q["pillar"] == pid],
        }
        for pid, label in PILLAR_LABELS.items()
    ]
    return {
        "method": {
            "answers": [
                {"state": "yes", "label": "Yes", "scores": 1},
                {"state": "no", "label": "No", "scores": 0},
                {"state": "insufficient", "label": "Not enough evidence", "scores": None},
                {"state": "unavailable", "label": "No data", "scores": None},
            ],
            "qual_min_confidence": QUAL_MIN_CONFIDENCE,
            "composite": "yes answers ÷ answered questions, quant and qualitative together, no pillar weights",
            "tiers": TIER_THRESHOLDS,
        },
        "pillars": pillars,
    }


def pillar_rollups(tickers: list[str]) -> dict[str, dict[str, dict]]:
    """{ticker: {pillar: {yes, answered, insufficient, total, pct}}} from
    stored answers, with the same gate as the ticker view."""
    if not tickers:
        return {}
    quant = storage.get_latest_quant_answers_bulk(tickers)
    qual = storage.get_qual_cache_bulk(tickers)
    out: dict[str, dict[str, dict]] = {}
    for t in (x.upper() for x in tickers):
        ledger: list[QuestionAnswer] = []
        for qid, r in (quant.get(t) or {}).items():
            a: Optional[bool] = None if r["answer"] is None else bool(r["answer"])
            ledger.append(QuestionAnswer(question_id=qid, pillar=r["pillar"], label=qid, q_type="quant", answer=a))
        for qid, r in (qual.get(t) or {}).items():
            model = None if r["answer"] is None else bool(r["answer"])
            a, state = gate_qual_answer(model, r.get("confidence"))
            ledger.append(QuestionAnswer(question_id=qid, pillar=r["pillar"], label=qid, q_type="qual",
                                         answer=a, answer_state=state))
        if not ledger:
            continue
        out[t] = {
            p.pillar: {
                "yes": p.questions_yes, "answered": p.questions_answered,
                "insufficient": p.questions_insufficient, "total": p.questions_total,
                "pct": p.pillar_pct,
            }
            for p in aggregate_answers(ledger)["pillar_scores"]
        }
    return out
