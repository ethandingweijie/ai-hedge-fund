"""
src/research_ideas/sw46/aict.py
================================
AI Competitive Threat (AICT) tiering, Cassandra Unchained / Scion (2026-12-03).

Five tiers, best to worst:
  Fortress  regulated, platform OR enterprise/institutional + owned AI + AI-aggressor,
            OR no acute AI threat to seats
  Castle    strong moat + owned AI at material scale + outcome reasonably certain
            (seat-based OK if so)
  Chapel    acute AI threat + owned AI at decent scale + switching costs +
            outcome significantly uncertain
  Stone     meaningful AI threat without strong adaptability + mid R&D effort,
            OR low threat + chronic industry pressure
  Wood      borrowed AI, no credible R&D effort, current direct attack from
            foundation models

Special rules: LLM wrappers / borrowed AI cannot reach Chapel (they cap at
Stone). AICT and Tragic Algebra do not influence each other; both feed IV15 —
AICT drives the valuation factors (growth haircut, terminal multiple, blend
weight), Tragic Algebra drives owners' earnings.

Source: hand-curated table (data/sw46_aict_tiers.json), per-name rationale
and attributes. Owner decision 6 (2026-12-05, "Match his definition"): each
tier follows the WRITTEN definitions above, not our reading of the published
chart colour; the chart tier is kept as `published_tier` and the result is
marked `differs_from_published` when the two disagree (LULU, BBW, CHWY ->
Stone; PLTR -> Castle; NVDA confirmed Chapel).

HK50 applies AICT only to software / internet-platform names; everyone else
gets neutral_aict() (no haircut, pure Gordon terminal, AICT shown as "—").
"""
from __future__ import annotations

from typing import Optional

from src.research_ideas.sw46.schemas import AICTResult, AICTTier
from src.research_ideas.sw46.universe import load_aict_table


TIER_ORDER: tuple[AICTTier, ...] = ("Fortress", "Castle", "Chapel", "Stone", "Wood")

# AICT tier -> (growth_haircut, terminal_multiple, blend_buffett_weight).
# growth_haircut: fraction subtracted from raw 1-5yr growth in IV15.
# terminal_multiple: applied to Year-15 OE in the Buffett-flavour valuation.
# blend_buffett_weight: weight on the Buffett-multiple valuation in the
#                      final blend (1 - this = DDM weight).
_TIER_TABLE: dict[AICTTier, tuple[float, float, float]] = {
    "Fortress": (0.00, 25.0, 0.50),
    "Castle":   (0.10, 20.0, 0.45),
    "Chapel":   (0.20, 17.0, 0.42),
    "Stone":    (0.30, 13.0, 0.35),
    "Wood":     (0.55,  7.0, 0.15),
}

# Borrowed AI cannot reach Chapel or above.
_BORROWED_BEST_TIER: AICTTier = "Stone"


def check_special_rules(tier: str, ai_ownership: Optional[str]) -> Optional[str]:
    """Violation message, or None when the tier respects the special rules."""
    if ai_ownership == "borrowed" and tier in TIER_ORDER and \
            TIER_ORDER.index(tier) < TIER_ORDER.index(_BORROWED_BEST_TIER):  # type: ignore[arg-type]
        return f"borrowed AI cannot reach {tier}; capped at {_BORROWED_BEST_TIER}"
    return None


def classify_aict(ticker: str) -> AICTResult:
    row = load_aict_table().get(ticker) or {"tier": "Stone"}
    raw = row.get("tier", "Stone")
    if raw not in _TIER_TABLE:
        raw = "Stone"
    tier: AICTTier = raw  # type: ignore[assignment]
    violation = check_special_rules(tier, row.get("ai_ownership"))
    if violation:
        # Enforce the rule rather than carry an impossible tier.
        tier = _BORROWED_BEST_TIER
    haircut, multiple, weight = _TIER_TABLE[tier]
    return AICTResult(
        tier=tier,
        growth_haircut=haircut,
        terminal_multiple=multiple,
        blend_buffett_weight=weight,
        ai_ownership=row.get("ai_ownership"),
        ai_threat=row.get("ai_threat"),
        rationale=row.get("rationale"),
        rule_check=violation,
        read_confidence=row.get("read_confidence"),
        rule_note=row.get("rule_note"),
        published_tier=row.get("published_tier"),
        differs_from_published=bool(row.get("published_tier") and row.get("published_tier") != tier),
    )


def aict_for_tier(tier: str, rationale: Optional[str] = None) -> AICTResult:
    """AICTResult for an explicit tier (HK50's software / internet names)."""
    t: AICTTier = tier if tier in _TIER_TABLE else "Chapel"  # type: ignore[assignment]
    haircut, multiple, weight = _TIER_TABLE[t]
    return AICTResult(tier=t, growth_haircut=haircut, terminal_multiple=multiple,
                      blend_buffett_weight=weight, rationale=rationale)


def neutral_aict() -> AICTResult:
    """AICT not applicable (HK50 non-software sectors): no growth haircut,
    pure Gordon terminal (no Buffett-multiple leg)."""
    return AICTResult(tier="—", growth_haircut=0.0, terminal_multiple=0.0,
                      blend_buffett_weight=0.0, applicable=False,
                      rationale="AICT applies only to software / internet-platform names")
