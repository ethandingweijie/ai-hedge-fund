"""Owner, 2026-12-07: the 0.3x-4.0x justified P/B clamp is removed everywhere (no arbitrary caps). The Gordon form
(ROE - g) / (CoE - g) is published as computed; only the denominator guards (CoE - g > 0.5pt, ROE > g) and the
owner's recorded mid-cycle floors remain."""
from __future__ import annotations

import inspect
import re

import pytest

from src.agents.analysis import dcf_agent, segment_earnings_sotp
from src.agents.analysis.dcf_agent import _compute_ggm_pb
from tests.test_bank_valuation_profile import DBS_FY2025


def test_no_justified_pb_clamp_remains_in_the_engine():
    for mod in (dcf_agent, segment_earnings_sotp):
        src = inspect.getsource(mod)
        assert not re.search(r"max\(0\.3,\s*min\(", src), mod.__name__


def test_a_high_return_bank_is_published_above_four_times_book():
    row = {**DBS_FY2025, "_bank_target_roe_research": 0.40}
    out = _compute_ggm_pb("D05.SI", "Money Center Bank (SG)", row, DBS_FY2025["shares_outstanding"])
    assert out is not None
    v, pb, a = out
    assert pb > 4.0
    assert pb == pytest.approx((a["roe_book"] - a["g"]) / (a["coe"] - a["g"]), abs=1e-4)          # published to 4 d.p.
