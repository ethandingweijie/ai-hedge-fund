"""Owner, 2026-12-09: trailing P/E and EV/Revenue legs price on the forward basis (consensus FY+1 / NTM figure against
the peers' forward multiple) whenever 3+ analysts cover the figure -- the E23 rule for EV/EBITDA, extended."""
import inspect

from src.agents.analysis import dcf_agent as d


def test_kill_switch(monkeypatch):
    assert d._trailing_to_forward_enabled()
    monkeypatch.setenv("TRAILING_TO_FORWARD", "off")
    assert not d._trailing_to_forward_enabled()


def test_swap_is_gated_like_e23_and_runs_before_the_trailing_legs():
    src = inspect.getsource(d._compute_method_value)
    at = src.index("if _trailing_to_forward_enabled() and _ntm_forward_enabled() and forward_consensus:")
    block = src[at: at + 1200]
    assert 'method_name in ("P/E", "P/E (ops)")' in block and 'method_name = "Forward P/E"' in block
    assert '(forward_consensus.get("analyst_count_eps") or 0) >= 3' in block and 'peer["pe_ntm"] > 0' in block
    assert '"EV/NTM Revenue"' not in block          # the SaaS-terminal leg would change the peers, not the year
    # the swap precedes the legs that would otherwise price the trailing figure
    assert at < src.index('if method_name in {"EV/Revenue"}:')
    assert at < src.index('if method_name in {"P/E", "P/E (ops)", "P/E (Premium)", "P/E (Ops)"}:')
    # normalised and book legs are not swapped
    assert '"P/E (norm)"' not in block and '"P/BV"' not in block


def test_ev_revenue_moves_forward_on_its_own_peer_basket():
    src = inspect.getsource(d._compute_method_value)
    leg = src[src.index('if method_name in {"EV/Revenue"}:'):]
    leg = leg[: leg.index('mult = peer.get("ev_revenue", 4.0) * sm * growth_premium')]
    assert '_trailing_to_forward_enabled()' in leg and 'peer.get("ev_revenue_ntm")' in leg
    assert '"analyst_count_revenue") or 0) >= 3' in leg and '"peer median ev_revenue_ntm (forward basis)"' in leg
