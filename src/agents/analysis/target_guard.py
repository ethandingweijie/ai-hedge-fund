"""CFA round 2, D1 (owner, 2026-12-05): the 12-month target's direction guard and its carry / capture split.

The two-tier rule stays: target_s = [spot + capture x (IV_s - spot)] x carry, carry = 1 + Ke - dividend yield, and
the published target is the probability-weighted target. Carry applied to a partial-capture price can dominate a
negative gap -- MU: probability-weighted IV 721 below a 748 spot, yet every scenario target above spot and the
weighted target +10.5%. The rating then contradicts the valuation.

The guard: the probability-weighted target must sit on the same side of spot as the probability-weighted IV.
  * PW-IV < spot  ->  PW target <= spot;    PW-IV > spot  ->  PW target >= spot.
When the carried target crosses spot, the carry is cut to the factor that puts the weighted target exactly on spot,
c' = spot / PW(spot + capture x (IV - spot)), and that one factor is applied to every scenario, so the published
target is still the probability-weighted sum of the scenario targets. Capture and the IVs are never touched.

Every target is split (I(C) / V(B) disclosure):
  target = spot + carry part + capture part
  carry part   = spot x (c - 1)                      (the price path a fairly valued stock earns)
  capture part = capture x (IV - spot) x c           (the share of the valuation gap closed in 12 months)

TARGET_DIRECTION_GUARD=off is the rollback lever (the split is still published).
"""
from __future__ import annotations

import math
import os
from typing import Optional

SCENARIOS = ("bear", "base", "bull")


def _on() -> bool:
    return os.environ.get("TARGET_DIRECTION_GUARD", "on").strip().lower() not in ("0", "false", "no", "off")


def _f(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def _split(spot: float, capture: float, iv: float, c: float) -> dict:
    carry_part = spot * (c - 1.0)
    capture_part = capture * (iv - spot) * c
    return {"target": round(spot + carry_part + capture_part, 4), "carry_part": round(carry_part, 4),
            "capture_part": round(capture_part, 4),
            "carry_pct": round(carry_part / spot, 6), "capture_pct": round(capture_part / spot, 6)}


def direction_guard(ivs: dict, probs: dict, *, spot, capture, carry) -> Optional[dict]:
    """The guarded scenario targets and the carry / capture split; None when the inputs are incomplete.

    `ivs` {scenario: intrinsic value}; `probs` {scenario: probability} (renormalised over the scenarios with an IV);
    `carry` the nominal factor 1 + Ke - dividend yield.

    >>> g = direction_guard({"bear": 557.0, "base": 735.0, "bull": 860.0}, {"bear": .2, "base": .55, "bull": .25},
    ...                     spot=748.44, capture=0.35, carry=1.105)
    >>> g["binds"], round(g["weighted"]["target"], 2), round(g["carry_effective"], 6)
    (True, 748.44, 1.008389)
    """
    spot, capture, carry = _f(spot), _f(capture), _f(carry)
    if not spot or spot <= 0 or capture is None or carry is None or carry <= 0:
        return None
    rows = {s: _f(ivs.get(s)) for s in SCENARIOS}
    rows = {s: v for s, v in rows.items() if v is not None and v > 0}
    p = {s: max(_f(probs.get(s)) or 0.0, 0.0) for s in rows}
    tot = sum(p.values())
    if not rows or tot <= 0:
        return None
    p = {s: v / tot for s, v in p.items()}
    pw_iv = sum(p[s] * rows[s] for s in rows)
    pw_conv = sum(p[s] * (spot + capture * (rows[s] - spot)) for s in rows)
    pw_target_nominal = pw_conv * carry
    side_iv = (pw_iv > spot) - (pw_iv < spot)
    side_tgt = (pw_target_nominal > spot) - (pw_target_nominal < spot)
    binds = bool(_on() and side_iv != 0 and side_tgt == -side_iv and pw_conv > 0)
    c = (spot / pw_conv) if binds else carry
    per = {s: {**_split(spot, capture, rows[s], c), "intrinsic_value": rows[s], "probability": round(p[s], 6),
               "target_unguarded": round((spot + capture * (rows[s] - spot)) * carry, 4)} for s in rows}
    weighted = _split(spot, capture, pw_iv, c)
    weighted["intrinsic_value"] = round(pw_iv, 4)
    weighted["target_unguarded"] = round(pw_target_nominal, 4)
    sentence = None
    if binds:
        _dir, _rel = ("below", "above") if side_iv < 0 else ("above", "below")
        sentence = (f"The probability-weighted intrinsic value ({pw_iv:,.2f}) sits {_dir} the {spot:,.2f} spot, so the "
                    f"12-month target may not sit {_rel} it: the carry of {carry - 1.0:+.2%} (1 + Ke - dividend yield) "
                    f"would have taken the weighted target to {pw_target_nominal:,.2f} ({pw_target_nominal / spot - 1:+.1%}). "
                    f"The carry is cut to {c - 1.0:+.2%} and the target is held at spot.")
    return {"rule": "PW target on the same side of spot as PW-IV; when the carried target crosses, carry is cut to "
                    "spot / PW(spot + capture x (IV - spot)) on every scenario",
            "binds": binds, "spot": spot, "capture": capture, "carry_nominal": carry, "carry_effective": round(c, 6),
            "scenarios": per, "weighted": weighted, "sentence": sentence,
            "formula": "target = spot + spot x (carry - 1) + capture x (IV - spot) x carry"}
