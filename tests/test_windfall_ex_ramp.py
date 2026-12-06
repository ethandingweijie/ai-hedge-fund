"""Windfall years leave the ex-ramp normalisation too (owner, 2026-12-06).

The P/E (norm) and EV/EBITDA (norm) legs prefer the "pre-profit ramp years left out" figure for a non-cyclical
whose window opens on losses. That figure skipped Plan E1's windfall exclusion: Hotel Properties (H15.SI) dropped
its 2021 COVID loss and averaged in the 2023 disposal year (87% net margin), so the leg priced S$113M of
"normal" earnings against a loss in the latest year.
"""
from src.agents.analysis import dcf_agent as d

H15_LIKE = [
    {"period": "2021-12-31", "revenue": 300.0, "net_income": -60.0},
    {"period": "2022-12-31", "revenue": 525.0, "net_income": 40.0},
    {"period": "2023-12-31", "revenue": 642.0, "net_income": 561.0},     # disposal gain
    {"period": "2024-12-31", "revenue": 693.0, "net_income": 27.0},
    {"period": "2025-12-31", "revenue": 743.0, "net_income": 30.0},
]


def test_the_ex_ramp_figure_keeps_the_windfall_unless_asked():
    kept = d._normalized_ex_ramp(H15_LIKE, "net_income")
    dropped = d._normalized_ex_ramp(H15_LIKE, "net_income", exclude_windfalls=True)
    assert kept is not None and dropped is not None
    # 2023's 87% margin is more than 2x the other years' median: out of the windfall-free figure
    assert dropped < kept / 3
    # the remaining years (7.6%, 3.9%, 4.0%) at today's revenue
    assert 30.0 < dropped < 45.0


def test_no_leading_loss_means_no_ex_ramp_figure_either_way():
    series = H15_LIKE[1:]
    assert d._normalized_ex_ramp(series, "net_income") is None
    assert d._normalized_ex_ramp(series, "net_income", exclude_windfalls=True) is None
