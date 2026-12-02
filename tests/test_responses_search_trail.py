"""Owner, 2026-12-02 (Mitsui trail read "Web search 12/10"): one search = one item_id, and the trail names the query."""
from types import SimpleNamespace as NS

from src.agents.industry import deep_research as dr


class _Action:
    def __init__(self, q):
        self.q = q

    def model_dump(self):
        return {"type": "search", "query": self.q}


def _stream():
    for i, q in enumerate(["Mitsui FY2026 results", "Mitsui guidance FY2027"]):
        for _ in range(2):   # DashScope fires "searching" more than once per call
            yield NS(type="response.web_search_call.searching", item_id=f"ws_{i}", output_index=i)
        yield NS(type="response.output_item.done",
                 item=NS(type="web_search_call", action=_Action(q), status="completed"))
    yield NS(type="response.completed", response=NS(output=[], status="completed"))


def test_trail_counts_each_search_once_and_names_the_query(monkeypatch):
    msgs = []
    monkeypatch.setattr(dr.progress, "update_status", lambda a, t, m, **k: msgs.append(m))
    client = NS(responses=NS(create=lambda **k: _stream()))
    dr._run_qwen_responses_search(client, "qwen3.8-flash", "sys", "user", agent_id="a", ticker="8031.T")
    searches = [m for m in msgs if m.startswith("Web search")]
    assert searches == ["Web search 1...", "Web search 2..."]
    assert "Searched: Mitsui FY2026 results" in msgs and "Searched: Mitsui guidance FY2027" in msgs
    assert not any("/" in m for m in searches)
