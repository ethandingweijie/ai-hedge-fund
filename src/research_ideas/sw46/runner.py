"""
src/research_ideas/sw46/runner.py
==================================
SW50 cohort orchestrator (module keeps its historical sw46 name).

  run_sw46(history_years=10, max_workers=6, save=True) -> SW46CohortResult

For each ticker in src/research_ideas/data/sw46_universe.json (60 names as of
the 2026-12-03 anchor set, incl. the Generals and TPW / LVMH in AUD / EUR):
  fetch -> tragic_algebra -> roic -> aict -> iv15 -> composite_score
Each result also carries the investor's own published row (dated anchor) for
side-by-side display. Everything stays inside this research idea; nothing here
feeds the main valuation engine.

Parallel via ThreadPoolExecutor. Per-ticker exceptions go into
failed_tickers; the cohort run never aborts on a single bad ticker.

Persistence is via app/backend/services/sw46_storage.py (SQLite).
"""
from __future__ import annotations

import logging
import traceback
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone

from src.research_ideas.sw46.aict import classify_aict
from src.research_ideas.sw46.capital_cycle import (
    compute_capital_cycle,
    latest_intensity,
    sector_medians,
)
from src.research_ideas.sw46.composite_score import compute_composite
from src.research_ideas.sw46.data_fetch import TickerBundle, fetch_ticker_bundle
from src.research_ideas.sw46.iv15 import compute_iv, solve_ivb
from src.research_ideas.sw46.roic import compute_roic
from src.research_ideas.sw46.schemas import (
    METHOD_VERSION,
    PublishedAnchor,
    SW46CohortResult,
    SW46TickerResult,
)
from src.research_ideas.sw46.tragic_algebra import (
    compute_tragic_algebra,
    pooled_delta_e_across_cohort,
)
from src.research_ideas.sw46.universe import (
    get_ticker_metadata,
    list_tickers,
    load_anchor_set,
    load_anchors,
)


logger = logging.getLogger(__name__)


def _generate_justification(
    name: str,
    composite_total: float,
    ta_tier: str,
    aict_tier: str,
    roic: float | None,
    ivb_pct: float | None,
    p_iv15: float | None,
    sbc_trend: float | None,
    fwd_growth: float | None,
    iv15_negative: bool = False,
) -> str:
    """
    Auto-generate a one-line Cassandra-style narrative summarising the verdict.
    Composes from observed metric signals only — no LLM, no hand curation.
    """
    parts: list[str] = []

    # Headline verdict
    if composite_total >= 60:
        parts.append("Fat Pitch territory")
    elif composite_total >= 45:
        parts.append("watch-list quality")
    elif composite_total >= 25:
        parts.append("not close to a buy")
    elif composite_total >= 10:
        parts.append("avoid at current levels")
    else:
        parts.append("deeply unattractive")

    # TA observation
    if ta_tier in ("TT", "TT*"):
        parts.append("Tragic Tier: SBC cost eats most of earnings")
    elif ta_tier in ("NEAR-TT", "Near-TT"):
        parts.append("near the Tragic Tier on shareholder retention")
    elif ta_tier in ("NOT-TT", "Not-TT"):
        parts.append("not Tragic Tier: SBC cost contained")
    else:
        parts.append("ΔE undefined (losses or short history)")

    # SBC trend
    if sbc_trend is not None:
        if sbc_trend <= -0.005:
            parts.append("improving SBC trajectory")
        elif sbc_trend >= 0.005:
            parts.append("SBC/revenue ratio worsening")

    # AICT
    aict_phrase = {
        "Fortress": "Fortress — minimal AI threat",
        "Castle":   "Castle — defensible against AI",
        "Chapel":   "Chapel — acute AI threat, real R&D",
        "Stone":    "Stone — moderate threat, shallower moat",
        "Wood":     "Wood — AI strategy fully borrowed",
    }.get(aict_tier, aict_tier)
    parts.append(aict_phrase)

    # ROIC
    if roic is not None:
        if roic >= 0.25:
            parts.append(f"strong ROIC {roic*100:.0f}%")
        elif roic >= 0.10:
            parts.append(f"ROIC {roic*100:.0f}% (adequate)")
        elif roic > 0:
            parts.append(f"thin ROIC {roic*100:.0f}%")
        else:
            parts.append("negative ROIC")

    # Growth
    if fwd_growth is not None:
        if fwd_growth >= 0.25:
            parts.append(f"~{fwd_growth*100:.0f}% fwd growth")
        elif fwd_growth >= 0.10:
            parts.append(f"~{fwd_growth*100:.0f}% growth")
        else:
            parts.append("low growth outlook")

    # Valuation verdict via IVB
    if iv15_negative:
        parts.append("IV15 negative: owners' earnings below zero after SBC cost and adjustments")
    elif ivb_pct is not None:
        ivb_p = ivb_pct * 100
        if ivb_p >= 15:
            parts.append(f"current price implies {ivb_p:.1f}% LT return — Fat Pitch Zone")
        elif ivb_p >= 12:
            parts.append(f"{ivb_p:.1f}% implied return — just outside")
        elif ivb_p >= 8:
            parts.append(f"{ivb_p:.1f}% implied return — bougie")
        else:
            parts.append(f"only {ivb_p:.1f}% implied return — expensive")
    elif p_iv15 is not None:
        if p_iv15 <= 1.0:
            parts.append("trades below IV15")
        elif p_iv15 <= 1.5:
            parts.append(f"P/IV15 {p_iv15:.2f}x — near IV15")
        elif p_iv15 <= 3.0:
            parts.append(f"P/IV15 {p_iv15:.2f}x — overpriced")
        else:
            parts.append(f"P/IV15 {p_iv15:.2f}x — far above IV15")
    else:
        parts.append("IV15 N/A (pooled ΔE undefined: fewer than 4 profitable years)")

    return f"{name}: " + "; ".join(parts) + "."


def _published_anchor(ticker: str) -> PublishedAnchor | None:
    """The investor's latest published row for this name (display/calibration only)."""
    try:
        aset = load_anchor_set()
        row = load_anchors().get(ticker)
    except Exception:  # noqa: BLE001
        return None
    if not row or not aset.get("as_of"):
        return None
    return PublishedAnchor(
        as_of=aset["as_of"], rank=row.get("rank"), tier=row.get("tier"), price=row.get("price"),
        iv15=row.get("iv15"), p_iv15=row.get("p_iv15"), score=row.get("score"),
        currency=row.get("currency", "USD"), tier_read_confidence=row.get("tier_read_confidence"),
        rank_prev=row.get("rank_prev"), iv8=row.get("iv8"), implied_return=row.get("implied_return"),
        implied_return_note=row.get("implied_return_note"),
    )


def _fetch(ticker: str, history_years: int) -> tuple[dict, TickerBundle] | dict:
    """(metadata, bundle) or a {"ticker", "reason"} failure dict."""
    try:
        md = get_ticker_metadata(ticker)
        bundle = fetch_ticker_bundle(
            ticker, history_years=history_years,
            fmp_symbol=md.get("fmp_symbol") or ticker,
            quote_currency=md.get("currency") or "USD",
        )
        if bundle is None:
            return {"ticker": ticker, "reason": "fetch_returned_none"}
        return md, bundle
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("SW46 ticker %s fetch failed: %s", ticker, exc)
        return {"ticker": ticker, "reason": f"{type(exc).__name__}: {exc}", "trace": tb}


def _process_ticker(
    ticker: str,
    history_years: int,
    fetched: tuple[dict, TickerBundle] | None = None,
    peers: dict[str, tuple[float, int]] | None = None,
) -> SW46TickerResult | dict:
    """
    Returns SW46TickerResult on success, or {"ticker", "reason"} dict on failure.
    `fetched` skips the network fetch (run_sw46 fetches the cohort first so the
    capital-cycle signal can compare each name with its sector peers).
    """
    if fetched is None:
        got = _fetch(ticker, history_years)
        if isinstance(got, dict):
            return got
        fetched = got
    md, bundle = fetched
    try:
        sector = md.get("sector")
        peer_med, peer_n = (peers or {}).get(sector or "", (None, 0))
        cycle = compute_capital_cycle(bundle, sector=sector, sector_median=peer_med, sector_peers=peer_n)

        ta = compute_tragic_algebra(bundle)
        roic = compute_roic(bundle, ta)
        aict = classify_aict(ticker)

        # Multi-RR sensitivity: IV12 / IV15 / IV18 + IVB solved for current price
        iv15 = compute_iv(bundle, ta, roic, aict, required_return=0.15, cycle=cycle)
        iv12 = compute_iv(bundle, ta, roic, aict, required_return=0.12, cycle=cycle)
        iv18 = compute_iv(bundle, ta, roic, aict, required_return=0.18, cycle=cycle)
        ivb_pct = solve_ivb(bundle, ta, roic, aict, cycle=cycle)

        p_iv12 = None
        p_iv18 = None
        if bundle.current_price and iv12.iv15_per_share and iv12.iv15_per_share > 0:
            p_iv12 = bundle.current_price / iv12.iv15_per_share
        if bundle.current_price and iv18.iv15_per_share and iv18.iv15_per_share > 0:
            p_iv18 = bundle.current_price / iv18.iv15_per_share

        composite = compute_composite(bundle, ta, roic, aict, iv15)

        flags: list[str] = []
        if ta.proxy_omega_years:
            flags.append(f"omega_proxy_{ta.proxy_omega_years}y")
        if ta.estimated_c_years:
            flags.append(f"cw_estimated_{ta.estimated_c_years}y")
        if composite.iv15_na:
            flags.append("iv15_na")
        if ta.loss_years_excluded:
            flags.append(f"loss_years_excluded_{ta.loss_years_excluded}")
        if bundle.fx_rate_applied and bundle.fx_rate_applied != 1.0:
            flags.append(f"fx_{bundle.reported_currency}_{bundle.quote_currency}")
        if aict.rule_check:
            flags.append("aict_rule_enforced")
        if aict.read_confidence == "low":
            flags.append("aict_tier_read_low_confidence")
        if aict.differs_from_published:
            flags.append("aict_differs_from_published")
        if cycle.phase == "heavy":
            flags.append("capital_cycle_heavy")
        if not roic.forensic or roic.forensic.get("available") is False:
            flags.append("forensic_inputs_unavailable")
        est_ccy = getattr(bundle, "estimates_currency", "n/a")
        if est_ccy not in ("reporting", "n/a"):
            flags.append(f"estimates_currency: {est_ccy}")
        if md.get("forward_estimates_confidence") == "low":
            flags.append("forward_estimates_low_confidence")

        justification = _generate_justification(
            name=md.get("name", ticker),
            composite_total=composite.total,
            ta_tier=ta.ta_tier,
            aict_tier=aict.tier,
            roic=roic.roic,
            ivb_pct=ivb_pct,
            p_iv15=composite.p_iv15,
            sbc_trend=ta.sbc_trend,
            fwd_growth=bundle.forward_revenue_growth,
            iv15_negative=composite.iv15_negative,
        )

        return SW46TickerResult(
            ticker=ticker,
            name=md.get("name", ticker),
            aict=aict,
            tragic_algebra=ta,
            roic=roic,
            iv15=iv15,
            iv12=iv12,
            iv18=iv18,
            ivb_pct=ivb_pct,
            p_iv12=p_iv12,
            p_iv18=p_iv18,
            composite=composite,
            price=bundle.current_price,
            market_cap=bundle.market_cap,
            fwd_revenue_growth=bundle.forward_revenue_growth,
            justification=justification,
            quote_symbol=bundle.fmp_symbol,
            currency=bundle.quote_currency,
            reported_currency=bundle.reported_currency,
            fx_rate_applied=bundle.fx_rate_applied,
            general=bool(md.get("general")),
            on_map=bool(md.get("on_map")),
            published=_published_anchor(ticker),
            flags=flags,
            sector=md.get("sector"),
            capital_cycle=cycle,
        )
    except Exception as exc:
        tb = traceback.format_exc()
        logger.exception("SW46 ticker %s failed: %s", ticker, exc)
        return {"ticker": ticker, "reason": f"{type(exc).__name__}: {exc}", "trace": tb}


def run_sw46(
    history_years: int = 10,
    max_workers: int = 6,
    save: bool = True,
    run_id: str | None = None,
    tickers: list[str] | None = None,
) -> SW46CohortResult:
    tickers = list(tickers) if tickers else list_tickers()
    results: list[SW46TickerResult] = []
    failed: list[dict] = []

    # Pass 1: fetch every name (network-bound, parallel).
    fetched: dict[str, tuple[dict, TickerBundle]] = {}
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(_fetch, t, history_years): t for t in tickers}
        for fut in as_completed(futures):
            t = futures[fut]
            out = fut.result()
            if isinstance(out, dict):
                failed.append({k: v for k, v in out.items() if k != "trace"})
            else:
                fetched[t] = out

    # Sector peer medians for the capital-cycle signal.
    peers = sector_medians({t: (md.get("sector"), latest_intensity(b)) for t, (md, b) in fetched.items()})

    # Pass 2: compute (CPU-bound, cheap).
    for t in tickers:
        if t not in fetched:
            continue
        out = _process_ticker(t, history_years, fetched=fetched[t], peers=peers)
        if isinstance(out, SW46TickerResult):
            results.append(out)
        elif isinstance(out, dict):
            failed.append({k: v for k, v in out.items() if k != "trace"})

    # Stable display order: highest composite first, ties broken by ticker.
    results.sort(key=lambda r: (-(r.composite.total or 0.0), r.ticker))
    for i, r in enumerate(results, start=1):
        r.rank = i

    # Cohort pooled dE sums money across names: USD-listed names only.
    pooled = pooled_delta_e_across_cohort(
        [r.tragic_algebra for r in results if r.currency == "USD"])

    try:
        aset = load_anchor_set()
    except Exception:  # noqa: BLE001
        aset = {}

    cohort = SW46CohortResult(
        run_id=run_id or uuid.uuid4().hex[:12],
        created_at=datetime.now(timezone.utc).isoformat(),
        pooled_delta_e=pooled,
        ticker_count=len(results),
        failed_tickers=failed,
        results=results,
        method_version=METHOD_VERSION,
        anchor_as_of=aset.get("as_of"),
        anchor_footnotes=list(aset.get("footnotes") or []),
    )

    if save:
        # Late import — avoid circular dependency with app/backend
        # when this module is imported standalone (e.g., notebook).
        try:
            from app.backend.services.sw46_storage import save_sw46_run

            save_sw46_run(cohort)
        except Exception as exc:
            logger.warning("SW46: persistence skipped — %s", exc)

    return cohort


if __name__ == "__main__":
    # Manual smoke test (no persistence):
    #   .venv\Scripts\python -m src.research_ideas.sw46.runner
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    res = run_sw46(history_years=10, max_workers=4, save=False)
    print(f"\nSW50 cohort run_id={res.run_id}")
    print(f"pooled_delta_e = {res.pooled_delta_e}")
    print(f"successes = {len(res.results)}    failures = {len(res.failed_tickers)}")
    for r in res.results[:5]:
        print(
            f"  {r.ticker:6s} AICT={r.aict.tier:9s} dE={r.tragic_algebra.pooled_delta_e}"
            f"  ROIC={r.roic.roic}  P/IV15={r.composite.p_iv15}  score={r.composite.total:.1f}"
        )
    if res.failed_tickers:
        print(f"\nFailures: {res.failed_tickers}")
