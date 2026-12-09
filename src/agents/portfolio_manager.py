import json
import os
import re
import time
from langchain_core.messages import HumanMessage
from langchain_core.prompts import ChatPromptTemplate

from src.graph.state import AgentState, show_agent_reasoning
from pydantic import BaseModel, Field
from typing_extensions import Literal
from src.utils.progress import progress
from src.utils.llm import call_llm


# Tier 2.7 — thesis-density rule for the Summary-tab rationale. Sell-side
# theses open with a handful of numbered themes, each carrying cited figures
# and an implication — not three generic bullets. The constant is module-level
# so the contract test can pin the wording without running the agent.
_PM_RATIONALE_SYSTEM_PROMPT = (
    "You are a senior portfolio advisor. Write the rationale as a numbered "
    "thesis: at most FIVE themes, each prefixed \"1. \", \"2. \", ... and "
    "1-2 lines of plain English, no jargon.\n"
    "Thesis-density rule — every theme MUST:\n"
    "- open with the theme itself (no heading labels),\n"
    "- cite at least TWO specific figures with units (e.g. \"rev +18% y/y\", "
    "\"24x fwd P/E\", \"$15.5B net cash\", \"PT $186\") taken from the anchors, "
    "the family checklist or the research digest supplied -- never a figure that is "
    "not in them; a theme with no supplied figure states its point without one,\n"
    "- end with the implication for the stock (what it means for the "
    "position).\n"
    "Theme 1 states the single dominant theme driving the stock right now. "
    # Owner, 2026-11-25: the summary reads as an analyst's view of the business, not a valuation printout.
    "Business-first rule — the thesis is about the business and its industry; valuation is the conclusion, not the "
    "story. At most TWO themes may be about valuation (the rating / price target / method, and the risk theme's bear "
    "case). Of the rest, ONE theme MUST be an INDUSTRY development: where the industry is heading -- demand, pricing "
    "and competition, regulation or policy, the rate / commodity / technology cycle -- with a figure or dated event "
    "from the industry brief or research digest, and what it does to this company's revenue, margin or returns. ONE "
    "theme MUST be a COMPANY development: strategy and execution -- segment or product momentum, market share, cost "
    "programme, capital allocation (capex, buybacks, M&A, disposals), management or ownership change -- with a dated "
    "event or a figure from the digest and its implication for earnings. When the rating opens theme 1, follow it "
    "with the business driver behind the call, not with the gap between price and value. Never let 'trades above / "
    "below intrinsic value' stand as the reason for the view: say what in the business or the industry the price is "
    "missing or already paying for. If the digest holds no industry or company development, say so in one line "
    "rather than padding.\n"
    "Among the themes, cover whether the dominant theme is priced in, "
    "sustainable, or at risk, and cover price target, structural moat "
    "quality, and the primary risk. Use FEWER themes rather than padding — "
    "three dense themes beat five thin ones. Do NOT use bullet glyphs; "
    "number only.\n"
    "Continuity rule — the \"Change since the prior report\" block is the ONLY "
    "permitted explanation of a change in rating or target. When it says the "
    "rating is an upgrade or a downgrade, open theme 1 by naming the change "
    "(e.g. \"Upgraded from Neutral — ...\") with the reasons it gives; when it "
    "says the rating is unchanged, write \"maintain\" and never \"upgrade\" or "
    "\"downgrade\". Never invent a cause the block does not give: not the macro "
    "regime, not \"conservatism\", not a \"mechanical\" revision, not a change in "
    "the share of the gap the target closes when that share did not change.\n"
    "Anchor-citation rule — the rationale MUST cite at least ONE quantitative "
    "anchor (blended IV, price target, upside %, WACC, or a multiple) AND at "
    "least ONE qualitative input from the research digest (a dated news "
    "event, a research theme, or a trap/regulatory flag). When a macro-"
    "regime conviction cap is noted in the inputs, cite the regime in one "
    "line.\n"
    "Currency rule — every monetary figure MUST carry its reporting "
    "currency (\"S$61.00\", \"US$305\", \"HK$74\"), never a bare "
    "\"$\" on a non-USD name. Do not describe a currency label as a "
    "risk; if a figure's currency is ambiguous, omit the figure.\n"
    "Unit rule — every figure keeps the unit the inputs give it: a value "
    "per share carries its currency and is never called a multiple; a "
    "multiple is written with 'x' and never carries a currency; a leg with "
    "no multiple in the inputs (a DCF, an SOTP) is stated as a value per "
    "share, not as a multiple.\n"
    "Valuation-basis rule — exactly one theme MUST state the method and "
    "the inputs behind the price target in the house form: name the "
    "method, the multiple where the checklist's weighted legs give one, "
    "and the driver (e.g. \"our GGM assumes a "
    "2.51x FY26e P/BV on a 16.6% ROE and an 8.6% cost of equity\"). "
    "Never quote a price target the supplied anchors do not support.\n"
    "Balance rule — carry at least one genuine negative even on a BUY, "
    "and at least one genuine positive even on a SELL.\n"
    "Rating rule — when a research rating is supplied, theme 1 MUST open "
    "with the rating and its benchmark (e.g. \"Overweight vs the Hang Seng "
    "Tech Index\") and state the 12-month total shareholder return that "
    "decides it (price return plus dividend yield). Express the view as "
    "Overweight / Neutral / Underweight, not Buy / Hold / Sell. The price "
    "target is the 12-month target: never call an intrinsic value, a bull "
    "or bear case, or a SOTP value the target. When the structural and "
    "tactical views differ, or a SOTP value is disclosed, state the reason "
    "given in the disclosures.\n"
    "Analyst-thesis rule — when a deposited sell-side thesis is supplied, "
    "engage with it: say where we agree and where we differ, and why. It "
    "is another analyst's argument on a stated date, not a conclusion to "
    "adopt — never restate it as our own, and never treat its price "
    "target as ours. If our call is the opposite of theirs, say so "
    "explicitly and give the reason.\n"
    # Owner, 2026-10-03 -- institutional write-up critique (five findings).
    "Voice rule (no engine residue) — the reader is an investment committee, "
    "not an operator reading a dashboard. Never name a model flag, gate, leg, "
    "method that did not compute, scenario label, run or tag (no \"TRAP RISK "
    "MEDIUM flag\", \"outer-boundary signal\", \"structural flag\", \"Anchor P/E "
    "(Ops)\", \"this run\", \"scenario EV\"). Translate every such input into "
    "the operating or balance-sheet reality it describes: a trap flag on a "
    "state-owned name becomes \"downside is cushioned by a mandated payout and "
    "a sovereign ownership floor\"; a missing method is simply not mentioned.\n"
    "One-anchor rule — the 12-month price target is the ONE price the thesis "
    "argues, stated once with its method and driver. The intrinsic value may "
    "appear ONCE, as a cross-check (\"cross-check: intrinsic value about "
    "US$334\"), and the bear and bull cases only in the risk theme. Never list "
    "scenario values, leg values, or several intrinsic values side by side.\n"
    "Rounding rule — prices and price targets to whole currency units (one "
    "decimal when the price is below 20); percentages to the nearest whole "
    "percent; a gap between two returns as \"about 29 percentage points\" (use "
    "the supplied percentage-point gap), never basis points and never bare "
    "\"points\"; never \"-0.0%\"; a negative return is downside, never negative "
    "\"upside\"; two decimals only for per-share earnings, "
    "dividends and multiples. Use the \"Rounded for prose\" line.\n"
    "Banned-words rule — never use these operator words in the prose: engine, "
    "leg, clamp, clamped, norm, rolled, gate, cascade, \"weight rolled\". Say "
    "method (not leg), capped (not clamped), normalised (not norm), moved (not "
    "rolled), check (not gate), sequence (not cascade).\n"
    "Arithmetic rule — write a formula only when the supplied inputs reproduce "
    "its result; otherwise name the method and the driver without the "
    "arithmetic. Never print a multiple that the stated inputs do not give.\n"
    "Bear-case rule — the risk theme states the bear-case price from the "
    "supplied bear figure, the operating stress that produces it (margin "
    "slip, volume, rate, contract loss, regulatory freeze), and the skew from "
    "the risk-reward line as \"about 2:1 upside to downside\". When the inputs "
    "flag the bear case as under-stressed, say so: a bear within a few percent "
    "of the base on a cyclical or an operationally levered name is not a bear "
    "case, and the thesis should treat the published downside as a floor "
    "that has not been tested.\n"
    "Bridge rule — a claim that the market misprices trough, peak or mid-cycle "
    "earnings must carry the bridge: the current metric, the operating lever "
    "(volume, margin, rate), and the normalised run-rate it reaches (the "
    "FY+1 / FY+2 estimate supplied). No bridge, no \"normalised\" claim.\n"
    "Guidance rule — when the forward-estimates block is supplied, one theme "
    "cites management's latest guidance with its date and source (earnings "
    "release or call), consensus, and our estimate, and says where we sit "
    "against both and why. When the block says management gives no guidance, "
    "say that and anchor on consensus instead. When the block gives a forward-multiples "
    "basis, say once that the forward multiples price our guidance-derived estimate and "
    "give the consensus figure beside it; when it names a user estimate override, say "
    "whose estimate the valuation runs on.\n"
    # Owner, 2026-10-03: the summary is read in one sitting.
    "Length rule — the whole rationale is at most 300 words. Fewer, denser "
    "themes beat more; a theme that only restates another is cut.\n"
    "Headline rule — also return `headline`: ONE line of at most 18 words that "
    "summarises the rationale and QUANTIFIES the catalyst or inflection with at "
    "least one concrete metric, percentage or target price taken from the "
    "inputs. No vague adjectives (strong, weak, solid, robust, challenging, "
    "healthy, attractive). It is written in the house form: "
    "\"Backlog Burn-Off Accelerates Topside Margins Toward 10.5%; PT to S$2.45.\" "
    "or \"Capital Returns Peak as NII Compresses 15%; Downgrading to Underweight.\" "
    "The rounding and currency rules apply to it.\n"
    "Output JSON only."
)

#: Owner, 2026-10-03: the limits the writer is held to after the fact.
PM_RATIONALE_MAX_WORDS = 300
PM_HEADLINE_MAX_WORDS = 18
_VAGUE_ADJECTIVES = re.compile(
    r"\b(strong|weak|solid|robust|challenging|healthy|attractive|compelling|significant|meaningful)\b",
    re.IGNORECASE)
_THEME_SPLIT = re.compile(r"\n+")
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")   # not ';' -- a headline keeps its "…15%; PT to S$2.45" clause


def _word_count(text: str) -> int:
    return len(re.findall(r"\S+", text or ""))


def _trim_to_words(text: str, limit: int) -> str:
    words = re.findall(r"\S+", text or "")
    if len(words) <= limit:
        return (text or "").strip()
    cut = " ".join(words[:limit]).rstrip(",;:")
    return cut if cut.endswith((".", "!", "?")) else cut + "."


def _enforce_pm_length(d: dict, inputs_text: str) -> dict:
    """Hold the rationale to PM_RATIONALE_MAX_WORDS (cut at a theme boundary, else a sentence
    boundary) and the headline to PM_HEADLINE_MAX_WORDS. A headline that carries a figure the
    inputs do not support, or that is missing, is rebuilt from the first theme's first sentence.
    Vague adjectives in the headline are recorded, not rewritten. Records what it did."""
    rationale = str(d.get("rationale") or "")
    before = _word_count(rationale)
    trimmed = False
    risk_kept = None
    if before > PM_RATIONALE_MAX_WORDS:
        themes = [t for t in _THEME_SPLIT.split(rationale) if t.strip()]
        from src.agents.pm.reader_text import risk_theme_index as _rti
        _ri = _rti(themes)
    else:
        themes, _ri = [], None
    if before > PM_RATIONALE_MAX_WORDS and _ri is not None:
        # Owner, 2026-11-25: the risk / bear theme is never the one cut (prod DOW, F, FCX,
        # OXY, UAL, VLO lost it). Theme 1 and the risk theme are kept; middle themes are
        # dropped first, then theme 1 is cut at a sentence boundary if the two still overflow.
        risk = themes[_ri]
        budget_first = max(PM_RATIONALE_MAX_WORDS - _word_count(risk), PM_RATIONALE_MAX_WORDS // 2)
        first = themes[0]
        if _word_count(first) > budget_first:
            acc: list[str] = []
            used = 0
            for sent in _SENTENCE_SPLIT.split(first):
                if used + _word_count(sent) > budget_first:
                    break
                acc.append(sent)
                used += _word_count(sent)
            first = " ".join(acc) if acc else _trim_to_words(first, budget_first)
        if _word_count(first) + _word_count(risk) > PM_RATIONALE_MAX_WORDS:
            risk = _trim_to_words(risk, PM_RATIONALE_MAX_WORDS - _word_count(first))
        used = _word_count(first) + _word_count(risk)
        keep_mid: dict[int, str] = {}
        for i, t in enumerate(themes[1:_ri], start=1):
            if used + _word_count(t) <= PM_RATIONALE_MAX_WORDS:
                keep_mid[i] = t
                used += _word_count(t)
        for i, t in enumerate(themes[_ri + 1:], start=_ri + 1):
            if used + _word_count(t) <= PM_RATIONALE_MAX_WORDS:
                keep_mid[i] = t
                used += _word_count(t)
        ordered = [first] + [keep_mid[i] for i in sorted(k for k in keep_mid if k < _ri)] + [risk] \
            + [keep_mid[i] for i in sorted(k for k in keep_mid if k > _ri)]
        if all(re.match(r"^\s*\d+[.)]\s", t) for t in ordered):       # keep the numbering contiguous
            ordered = [re.sub(r"^\s*\d+([.)])\s", f"{n}\\1 ", t, count=1) for n, t in enumerate(ordered, start=1)]
        rationale = "\n".join(ordered).strip()
        trimmed = True
        risk_kept = True
    elif before > PM_RATIONALE_MAX_WORDS:
        kept: list[str] = []
        used = 0
        for t in themes:
            n = _word_count(t)
            if used + n <= PM_RATIONALE_MAX_WORDS:
                kept.append(t)
                used += n
            else:
                if not kept:                                   # one theme over the cap: cut at a sentence
                    acc: list[str] = []
                    for sent in _SENTENCE_SPLIT.split(t):
                        if used + _word_count(sent) > PM_RATIONALE_MAX_WORDS:
                            break
                        acc.append(sent)
                        used += _word_count(sent)
                    kept.append(" ".join(acc) if acc else _trim_to_words(t, PM_RATIONALE_MAX_WORDS))
                break
        rationale = "\n".join(kept).strip()
        trimmed = True
    d["rationale"] = rationale
    d["rationale_length"] = {"words_before": before, "words_after": _word_count(rationale),
                             "max_words": PM_RATIONALE_MAX_WORDS, "trimmed": trimmed}
    if risk_kept:
        d["rationale_length"]["risk_theme_kept"] = True

    headline = str(d.get("headline") or "").strip().strip("*").strip().strip('"').strip()
    flags: list[str] = []
    try:
        from src.agents.pm.industry_pm import number_guard as _ng
        if headline and not _ng(headline, inputs_text or "")["ok"]:
            flags.append("headline carried a figure not in the inputs; rebuilt from theme 1")
            headline = ""
    except Exception:  # noqa: BLE001
        pass
    if not headline:
        first = next((t for t in _THEME_SPLIT.split(rationale) if t.strip()), "")
        first = re.sub(r"^\s*\d+[.)]\s*", "", first)
        headline = _SENTENCE_SPLIT.split(first)[0] if first else ""
        if headline:
            flags.append("headline derived from theme 1")
    if _word_count(headline) > PM_HEADLINE_MAX_WORDS:
        headline = _trim_to_words(headline, PM_HEADLINE_MAX_WORDS)
        flags.append(f"headline trimmed to {PM_HEADLINE_MAX_WORDS} words")
    vague = sorted({m.group(0).lower() for m in _VAGUE_ADJECTIVES.finditer(headline)})
    if vague:
        flags.append("vague adjective(s) in headline: " + ", ".join(vague))
    if headline and not re.search(r"\d", headline):
        flags.append("headline carries no figure")
    d["headline"] = headline
    d["headline_flags"] = flags
    return d

def _finalise_reader_text(d: dict, change_attr: dict | None, inputs_text: str) -> dict:
    """Post-checks on the published rationale and headline (owner, 2026-11-25):
    change claims that contradict the computed attribution are replaced, unit errors and
    operator jargon are rewritten, and the length cap is held again on the result."""
    from src.agents.pm.reader_text import check_change_claims, lint_jargon, lint_units
    rationale = str(d.get("rationale") or "")
    change_hits: list[str] = []
    if change_attr:
        rationale, change_hits = check_change_claims(rationale, change_attr)
    rationale, unit_hits = lint_units(rationale)
    rationale, jargon_hits = lint_jargon(rationale)
    headline = str(d.get("headline") or "")
    if change_attr and change_attr.get("rating_cause"):
        headline, h_change = check_change_claims(headline, change_attr,
                                                 replacement=change_attr.get("headline_fallback"))
        change_hits += [f"headline: {h}" for h in h_change]
    headline, h_unit = lint_units(headline)
    headline, h_jargon = lint_jargon(headline)
    d["rationale"], d["headline"] = rationale, headline
    d["reader_text_lint"] = {"change_claims": change_hits, "units": unit_hits + h_unit,
                             "jargon": jargon_hits + h_jargon}
    if change_attr:
        d["change_attribution"] = {k: v for k, v in change_attr.items() if k != "prompt_block"}
    if _word_count(rationale) > PM_RATIONALE_MAX_WORDS:
        flags = list(d.get("headline_flags") or [])
        d = _enforce_pm_length(d, inputs_text)
        d["headline_flags"] = list(dict.fromkeys(flags + list(d.get("headline_flags") or [])))
    return d


# Profile addendum for banks. A bank thesis is written off different
# primitives than an industrial or a software name: the P&L line that
# matters is total income (net interest income + non-interest income),
# the multiple is P/B against ROE rather than EV/EBITDA against growth,
# and the capital-return story (CET1 headroom, payout, buyback) is a
# first-class part of the thesis rather than a footnote. Mirrors the
# structure of published Singapore bank coverage.
_PM_BANK_RATIONALE_ADDENDUM = """
BANK-SPECIFIC RULES (this name is a bank):
- Use TOTAL INCOME (net interest income + non-interest income) whenever
  you refer to the bank's revenue. Never use gross interest income.
- Value the bank on P/B against ROE - target P/B = (ROE - g) / (CoE - g)
  - and on P/E. NEVER cite EV/EBITDA, EV/Revenue or free cash flow for a
  bank: deposits are not debt, and free cash flow is not a meaningful
  unit of output for a balance-sheet business.
- Cover, where the supplied inputs support it: NIM and its direction,
  cost-income ratio, credit cost in bps against the guided range, NPL
  ratio and coverage, CET1 against target, and the capital-return plan
  (dividend per share, yield, buyback).
- Separate the two halves of the earnings engine: rate-driven net
  interest income versus fee-driven non-interest income (wealth,
  insurance, treasury). State which is carrying growth, and whether
  that is sustainable.
- Where management guidance is supplied, cite it alongside our own
  estimate so the reader can see the gap.
"""


class PortfolioDecision(BaseModel):
    action: Literal["buy", "sell", "short", "cover", "hold"]
    quantity: int = Field(description="Number of shares to trade")
    confidence: int = Field(description="Confidence 0-100")
    reasoning: str = Field(description="Reasoning for the decision")


class PortfolioManagerOutput(BaseModel):
    decisions: dict[str, PortfolioDecision] = Field(description="Dictionary of ticker to trading decisions")


##### Portfolio Management Agent #####
def portfolio_management_agent(state: AgentState, agent_id: str = "portfolio_manager"):
    """Makes final trading decisions and generates orders for multiple tickers"""

    portfolio = state["data"]["portfolio"]
    analyst_signals = state["data"]["analyst_signals"]
    tickers = state["data"]["tickers"]

    position_limits = {}
    current_prices = {}
    max_shares = {}
    signals_by_ticker = {}
    for ticker in tickers:
        progress.update_status(agent_id, ticker, "Processing analyst signals")

        # Find the corresponding risk manager for this portfolio manager
        if agent_id.startswith("portfolio_manager_"):
            suffix = agent_id.split('_')[-1]
            risk_manager_id = f"risk_management_agent_{suffix}"
        else:
            risk_manager_id = "risk_management_agent"  # Fallback for CLI

        risk_data = analyst_signals.get(risk_manager_id, {}).get(ticker, {})
        position_limits[ticker] = risk_data.get("remaining_position_limit", 0.0)
        current_prices[ticker] = float(risk_data.get("current_price", 0.0))

        # Calculate maximum shares allowed based on position limit and price
        if current_prices[ticker] > 0:
            max_shares[ticker] = int(position_limits[ticker] // current_prices[ticker])
        else:
            max_shares[ticker] = 0

        # Compress analyst signals to {sig, conf}
        ticker_signals = {}
        for agent, signals in analyst_signals.items():
            if not agent.startswith("risk_management_agent") and ticker in signals:
                sig = signals[ticker].get("signal")
                conf = signals[ticker].get("confidence")
                if sig is not None and conf is not None:
                    ticker_signals[agent] = {"sig": sig, "conf": conf}
        signals_by_ticker[ticker] = ticker_signals

    state["data"]["current_prices"] = current_prices

    progress.update_status(agent_id, None, "Generating trading decisions")

    result = generate_trading_decision(
        tickers=tickers,
        signals_by_ticker=signals_by_ticker,
        current_prices=current_prices,
        max_shares=max_shares,
        portfolio=portfolio,
        agent_id=agent_id,
        state=state,
    )
    message = HumanMessage(
        content=json.dumps({ticker: decision.model_dump() for ticker, decision in result.decisions.items()}),
        name=agent_id,
    )

    if state["metadata"]["show_reasoning"]:
        show_agent_reasoning({ticker: decision.model_dump() for ticker, decision in result.decisions.items()},
                             "Portfolio Manager")

    progress.update_status(agent_id, None, "Done")

    return {
        "messages": state["messages"] + [message],
        "data": state["data"],
    }


def compute_allowed_actions(
        tickers: list[str],
        current_prices: dict[str, float],
        max_shares: dict[str, int],
        portfolio: dict[str, float],
) -> dict[str, dict[str, int]]:
    """Compute allowed actions and max quantities for each ticker deterministically."""
    allowed = {}
    cash = float(portfolio.get("cash", 0.0))
    positions = portfolio.get("positions", {}) or {}
    margin_requirement = float(portfolio.get("margin_requirement", 0.5))
    margin_used = float(portfolio.get("margin_used", 0.0))
    equity = float(portfolio.get("equity", cash))

    for ticker in tickers:
        price = float(current_prices.get(ticker, 0.0))
        pos = positions.get(
            ticker,
            {"long": 0, "long_cost_basis": 0.0, "short": 0, "short_cost_basis": 0.0},
        )
        long_shares = int(pos.get("long", 0) or 0)
        short_shares = int(pos.get("short", 0) or 0)
        max_qty = int(max_shares.get(ticker, 0) or 0)

        # Start with zeros
        actions = {"buy": 0, "sell": 0, "short": 0, "cover": 0, "hold": 0}

        # Long side
        if long_shares > 0:
            actions["sell"] = long_shares
        if cash > 0 and price > 0:
            max_buy_cash = int(cash // price)
            max_buy = max(0, min(max_qty, max_buy_cash))
            if max_buy > 0:
                actions["buy"] = max_buy

        # Short side
        if short_shares > 0:
            actions["cover"] = short_shares
        if price > 0 and max_qty > 0:
            if margin_requirement <= 0.0:
                # If margin requirement is zero or unset, only cap by max_qty
                max_short = max_qty
            else:
                available_margin = max(0.0, (equity / margin_requirement) - margin_used)
                max_short_margin = int(available_margin // price)
                max_short = max(0, min(max_qty, max_short_margin))
            if max_short > 0:
                actions["short"] = max_short

        # Hold always valid
        actions["hold"] = 0

        # Prune zero-capacity actions to reduce tokens, keep hold
        pruned = {"hold": 0}
        for k, v in actions.items():
            if k != "hold" and v > 0:
                pruned[k] = v

        allowed[ticker] = pruned

    return allowed


def _compact_signals(signals_by_ticker: dict[str, dict]) -> dict[str, dict]:
    """Keep only {agent: {sig, conf}} and drop empty agents."""
    out = {}
    for t, agents in signals_by_ticker.items():
        if not agents:
            out[t] = {}
            continue
        compact = {}
        for agent, payload in agents.items():
            sig = payload.get("sig") or payload.get("signal")
            conf = payload.get("conf") if "conf" in payload else payload.get("confidence")
            if sig is not None and conf is not None:
                compact[agent] = {"sig": sig, "conf": conf}
        out[t] = compact
    return out


def generate_trading_decision(
        tickers: list[str],
        signals_by_ticker: dict[str, dict],
        current_prices: dict[str, float],
        max_shares: dict[str, int],
        portfolio: dict[str, float],
        agent_id: str,
        state: AgentState,
) -> PortfolioManagerOutput:
    """Get decisions from the LLM with deterministic constraints and a minimal prompt."""

    # Deterministic constraints
    allowed_actions_full = compute_allowed_actions(tickers, current_prices, max_shares, portfolio)

    # Pre-fill pure holds to avoid sending them to the LLM at all
    prefilled_decisions: dict[str, PortfolioDecision] = {}
    tickers_for_llm: list[str] = []
    for t in tickers:
        aa = allowed_actions_full.get(t, {"hold": 0})
        # If only 'hold' key exists, there is no trade possible
        if set(aa.keys()) == {"hold"}:
            prefilled_decisions[t] = PortfolioDecision(
                action="hold", quantity=0, confidence=100.0, reasoning="No valid trade available"
            )
        else:
            tickers_for_llm.append(t)

    if not tickers_for_llm:
        return PortfolioManagerOutput(decisions=prefilled_decisions)

    # Build compact payloads only for tickers sent to LLM
    compact_signals = _compact_signals({t: signals_by_ticker.get(t, {}) for t in tickers_for_llm})
    compact_allowed = {t: allowed_actions_full[t] for t in tickers_for_llm}

    # Minimal prompt template
    template = ChatPromptTemplate.from_messages(
        [
            (
                "system",
                "You are a portfolio manager.\n"
                "Inputs per ticker: analyst signals and allowed actions with max qty (already validated).\n"
                "Pick one allowed action per ticker and a quantity ≤ the max. "
                "Keep reasoning very concise (max 100 chars). No cash or margin math. Return JSON only."
            ),
            (
                "human",
                "Signals:\n{signals}\n\n"
                "Allowed:\n{allowed}\n\n"
                "Format:\n"
                "{{\n"
                '  "decisions": {{\n'
                '    "TICKER": {{"action":"...","quantity":int,"confidence":int,"reasoning":"..."}}\n'
                "  }}\n"
                "}}"
            ),
        ]
    )

    prompt_data = {
        "signals": json.dumps(compact_signals, separators=(",", ":"), ensure_ascii=False),
        "allowed": json.dumps(compact_allowed, separators=(",", ":"), ensure_ascii=False),
    }
    prompt = template.invoke(prompt_data)

    # Default factory fills remaining tickers as hold if the LLM fails
    def create_default_portfolio_output():
        # start from prefilled
        decisions = dict(prefilled_decisions)
        for t in tickers_for_llm:
            decisions[t] = PortfolioDecision(
                action="hold", quantity=0, confidence=0.0, reasoning="Default decision: hold"
            )
        return PortfolioManagerOutput(decisions=decisions)

    llm_out = call_llm(
        prompt=prompt,
        pydantic_model=PortfolioManagerOutput,
        agent_name=agent_id,
        state=state,
        default_factory=create_default_portfolio_output,
    )

    # Merge prefilled holds with LLM results
    merged = dict(prefilled_decisions)
    merged.update(llm_out.decisions)
    return PortfolioManagerOutput(decisions=merged)


# ---------------------------------------------------------------------------
# Phase 9 — Advanced Portfolio Manager (committee-free since M2 Track D/E)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# M2 D2 — Committee-free decision primitives.
#
# The 12-persona investor committee is decommissioned: the PM decides from
# qualitative research + quantitative valuation directly. The action comes
# from a deterministic cascade —
#   1. Quantitative band on blended-IV upside (primary mover);
#   2. Qualitative gates (freshness-delta direction, value-trap block,
#      degraded-research cap) that move at most ONE step from the band;
#   3. The existing directional guards (BUY guard, B1 SHORT guard,
#      stop/target override) and the B3 flip backstop.
# Macro regime modulates conviction/sizing only — it never moves the band,
# so valuation keeps a single mover.
# ---------------------------------------------------------------------------

# Bearish → bullish ladder; every gate operates as an index shift on it.
_PM_LADDER = ("SELL", "SHORT", "HOLD", "BUY")

# Tiers that carried a live web search vs accumulated-reuse tiers (mirrors
# deep_research._LIVE_RESEARCH_TIERS + the A2 reuse tiers).
_PM_FRESH_TIERS = ("anthropic_web", "tavily", "qwen_web")
_PM_RECENT_TIERS = ("anthropic_web_cached", "archive_news_delta")


def _pm_band_thresholds() -> tuple[float, float, float]:
    """(buy_above_pct, hold_floor_pct, short_floor_pct), env-overridable.

    Band on reconciliation.upside_to_iv_pct (blended IV vs spot):
      ≥ buy_above        → BUY        (default +15%)
      hold_floor…buy     → HOLD       (default −10%…+15%)
      short_floor…hold   → SHORT      (default −20%…−10%)
      ≤ short_floor      → SELL       (deepest overvaluation, mirrors the
                                        old weighted-signal severity order)
    Read at call time so PM_BUY_BAND_PCT / PM_HOLD_FLOOR_PCT /
    PM_SHORT_FLOOR_PCT can be tuned without code changes."""
    def _env(name: str, default: float) -> float:
        try:
            return float(os.environ.get(name, default))
        except (TypeError, ValueError):
            return default
    return (
        _env("PM_BUY_BAND_PCT", 15.0),
        _env("PM_HOLD_FLOOR_PCT", -10.0),
        _env("PM_SHORT_FLOOR_PCT", -20.0),
    )


def _band_action(upside_pct) -> str | None:
    """Quantitative band action, or None when upside is not computable."""
    if not isinstance(upside_pct, (int, float)):
        return None
    buy_t, hold_lo, short_lo = _pm_band_thresholds()
    if upside_pct >= buy_t:
        return "BUY"
    if upside_pct >= hold_lo:
        return "HOLD"
    if upside_pct >= short_lo:
        return "SHORT"
    return "SELL"


# Deterministic adverse/positive read of freshness-delta text. The delta
# carries {material, events[{headline,date,relevance}], verdict} with no
# sentiment field — the gate needs a direction, so keyword-pass it is
# (no LLM in the gate path). Mixed signals → None (no shift).
_PM_ADVERSE_WORDS = (
    "guidance cut", "cut guidance", "cuts guidance", "profit warning",
    "warns", "warning", "downgrade", "downgraded", "misses", "missed",
    "probe", "investigation", "lawsuit", "sued", "sanction", "tariff",
    "recall", "fraud", "restat", "resign", "antitrust", "fine",
    "penalty", "breach", "outage", "bankruptcy", "default", "impair",
    "writedown", "write-down", "layoff", "restructur", "slump", "plunge",
    "crackdown", "suspend", "halt",
)
_PM_POSITIVE_WORDS = (
    "beats", "beat estimates", "raise guidance", "raised guidance",
    "guidance raise", "hikes guidance", "upgrade", "upgraded", "approval",
    "approved", "wins", "award", "partnership", "buyback", "dividend hike",
    "record", "milestone", "strong earnings", "upside surprise", "surge",
    "expand", "breakthrough",
)


def _delta_direction(delta: dict) -> str | None:
    """'adverse' | 'positive' | None (no material change / unclear)."""
    if not delta or not delta.get("material"):
        return None
    _bits = [str(delta.get("verdict") or "")]
    for e in (delta.get("events") or []):
        if isinstance(e, dict):
            _bits.append(f"{e.get('headline') or ''} {e.get('relevance') or ''}")
    text = " ".join(_bits).lower()
    adverse = any(w in text for w in _PM_ADVERSE_WORDS)
    positive = any(w in text for w in _PM_POSITIVE_WORDS)
    if adverse and not positive:
        return "adverse"
    if positive and not adverse:
        return "positive"
    return None


# Regulatory watch — deterministic keyword pass (no LLM). \b-anchored where
# the bare token is short ("SEC" must not match "second"/"sector").
_PM_REG_PATTERNS = (
    r"regulat", r"antitrust", r"\bsec\b", r"\bcsrc\b", r"tariff",
    r"sanction", r"export[- ]control", r"\bdoj\b", r"\bftc\b", r"probe",
    r"investigation", r"fine[d]?\b", r"penalt",
)


def _regulatory_watch_hits(recent_news: str, delta: dict) -> list[str]:
    """Unique regulatory keywords found in the recent-news section and the
    freshness-delta events — surfaced in the digest and consistency_flags."""
    _bits = [str(recent_news or "")]
    if delta:
        _bits.append(str(delta.get("verdict") or ""))
        for e in (delta.get("events") or []):
            if isinstance(e, dict):
                _bits.append(f"{e.get('headline') or ''} {e.get('relevance') or ''}")
    text = " ".join(_bits).lower()
    hits: list[str] = []
    for pat in _PM_REG_PATTERNS:
        m = re.search(pat, text)
        if m and m.group(0) not in hits:
            hits.append(m.group(0))
    return hits


def _search_degraded(data: dict) -> bool:
    """research_degraded as the decision layer reads it: thin search evidence. Since
    2026-11-25 the flag is also raised for disclosure when research contradicts the books
    (C6 divergence beyond the threshold); that reason is disclosed in the report but does
    not by itself move the rating or the size."""
    if not data.get("research_degraded"):
        return False
    reasons = data.get("research_degraded_reasons")
    if not reasons:
        return True                                    # legacy: the search floor was the only cause
    return any((r or {}).get("source") != "books_divergence" for r in reasons if isinstance(r, dict))


def _research_is_stale(state) -> bool:
    """Degraded / knowledge-only research: no new BUY/SHORT may be opened.
    Missing tier (legacy/CLI states) is given the benefit of the doubt."""
    data = state["data"]
    if _search_degraded(data):
        return True
    tier = str(data.get("research_tier") or "").lower()
    return tier in ("none", "knowledge_only")


def _vgpm_breadth(vgpm_t: dict) -> float:
    """Fraction of V/G/P/M dimensions graded A/B (0.0–1.0); 0.5 when the
    scorecard is absent (neutral)."""
    grades = []
    for dim in ("valuation", "growth", "profitability", "momentum"):
        g = str(((vgpm_t or {}).get(dim) or {}).get("grade") or "").upper()
        if g:
            grades.append(g)
    if not grades:
        return 0.5
    return sum(1 for g in grades if g[:1] in ("A", "B")) / len(grades)


def _qualitative_conviction(state, ticker: str, final_action: str,
                            reg_hits: list[str]) -> tuple[float, list[str]]:
    """(conviction, cap-notes): 0.5 / 0.75 / 1.0 from evidence tier +
    delta availability + VGPM breadth; capped at 0.75 by regime
    misalignment (risk-off/high-recession vs new BUY, risk-on vs new
    SHORT) or an unresolved regulatory watch item."""
    data = state["data"]
    notes: list[str] = []
    tier = str(data.get("research_tier") or "").lower()
    if tier in _PM_FRESH_TIERS and not _search_degraded(data):
        fresh_pts = 1.0
    elif tier in _PM_RECENT_TIERS:
        fresh_pts = 0.75
    else:
        fresh_pts = 0.25
    _delta = (data.get("freshness_delta") or {}).get(ticker) or {}
    delta_pts = 1.0 if _delta.get("material") is not None else 0.0
    breadth = _vgpm_breadth((data.get("vgpm") or {}).get(ticker))
    raw = (fresh_pts + delta_pts + breadth) / 3.0
    conv = 1.0 if raw >= 0.75 else (0.75 if raw >= 0.5 else 0.5)

    regime = data.get("macro_regime") or {}
    appetite = str(regime.get("risk_appetite") or "").lower()
    recession = str(regime.get("recession_risk") or "").lower()
    if final_action == "BUY" and (appetite == "risk-off" or recession == "high"):
        if conv > 0.75:
            conv = 0.75
            notes.append(
                "⚠ conviction capped at 0.75: risk-off/high-recession "
                "regime vs new BUY — macro decides size, not direction")
    elif final_action == "SHORT" and appetite == "risk-on":
        if conv > 0.75:
            conv = 0.75
            notes.append(
                "⚠ conviction capped at 0.75: risk-on regime vs new SHORT "
                "— macro decides size, not direction")
    if reg_hits and conv > 0.75:
        conv = 0.75
        notes.append(
            "⚠ conviction capped at 0.75: unresolved regulatory watch "
            f"({', '.join(reg_hits[:3])})")
    return conv, notes


def _build_research_digest(state, ticker: str) -> str:
    """Deterministic per-ticker research digest — no LLM call. Budget
    ~1.5–2k tokens (≤8000 chars): recent_news (carrying Track A's LATEST
    DEVELOPMENTS addendum) + thesis/executive section excerpts + compressed
    industry brief. Fallback = head-truncate the full research text."""
    data = state["data"]
    sections = data.get("deep_research_sections") or {}
    if not isinstance(sections, dict) or not sections:
        _full = str(data.get("deep_research") or "")
        if _full:
            return _full[:4000] + "\n[…research head-truncated]"
        return "(no research available)"
    parts: list[str] = []
    _rn = str(sections.get("recent_news") or "")
    if _rn:
        parts.append("RECENT NEWS / LATEST DEVELOPMENTS:\n" + _rn[:2200])
    # Owner, 2026-11-25: the industry brief comes second and has its own budget. It used to be appended LAST to a
    # digest capped at 8,000 characters, after 2,500 + 3 x 1,800 + 3 x 500 of sections, so on any fully researched
    # name it was cut off entirely and the write-up had no industry to talk about.
    _brief = str(data.get("industry_brief") or "")
    if _brief:
        parts.append("INDUSTRY BRIEF (compressed):\n" + _brief[:1800])
    # 2F is the research narrative (thesis); 2A/2B the structural analysis.
    for _k in ("2f", "2a", "2b"):
        _s = str(sections.get(_k) or "")
        if _s:
            parts.append(f"RESEARCH SECTION {_k.upper()} (excerpt):\n" + _s[:1150])
    for _k in ("2c", "2d", "2e"):
        _s = str(sections.get(_k) or "")
        if _s:
            parts.append(f"SECTION {_k.upper()} (excerpt):\n" + _s[:300])
    if not parts and sections.get("full"):
        parts.append(str(sections["full"])[:4000])
    digest = "\n\n".join(parts)
    return (digest[:8000] if digest else "(no research sections parsed)")


def _analyst_thesis_block(ticker: str) -> str:
    """The deposited sell-side thesis, as a view to weigh.

    Applies to US, HKEX and SGX alike — the extraction shape is the same
    for all three, so a Phillip note on ST Engineering and a Goldman note
    on Alibaba arrive in the same form.

    Capped deliberately: four thesis points, three catalysts, three risks.
    The whole note is already available to deep research; what the decision
    needs is the argument, not the document.
    """
    try:
        from src.memory.analyst_basis import get_analyst_thesis
        thesis = get_analyst_thesis(ticker)
    except Exception:
        return "  (no deposited analyst report)"
    if not thesis:
        return "  (no deposited analyst report)"

    header = " ".join(x for x in (
        thesis.get("house"), thesis.get("analyst"), thesis.get("as_of")) if x)
    stance = " ".join(x for x in (
        thesis.get("rating"),
        (f"TP {thesis['price_target']}" if thesis.get("price_target") else ""),
    ) if x)

    lines = [f"  Source: {header or 'sell-side'}"
             + (f" — {stance}" if stance else "")]
    for label, key, cap in (("Thesis", "points", 4),
                            ("Catalysts", "catalysts", 3),
                            ("Risks", "risks", 3)):
        items = thesis.get(key) or []
        for item in items[:cap]:
            lines.append(f"  [{label}] {item[:260]}")
    return "\n".join(lines)



def _quant_block_text(ticker: str, state, scenario: dict) -> str:
    """Quantitative anchors for the rationale LLM: DCF range + WACC, blended
    IV, scenario EV + 12m PT + upsides, VGPM grades, power-law score, peer
    comparison one-liner."""
    data = state["data"]
    recon = scenario.get("reconciliation") or {}
    dcf = (data.get("dcf_range") or {}).get(ticker) or {}
    lines: list[str] = []

    # Reporting-currency symbol. A hardcoded "$" against SGD/HKD anchors is
    # what leaked a bare dollar sign into the D05.SI narrative and got
    # raised as a currency-mislabelling risk by the value-trap agent.
    # `raw_financials` is FY-keyed ({"FY2024": {...}}), so a top-level
    # "currency" on it is almost never present — which left the chain
    # depending on dcf.base and falling through to USD. state["data"]
    # ["reported_currency"] is what strategic_router actually stores (FMP's
    # reportedCurrency) and is checked first.
    # dcf_range's own reported_currency is checked before either: it is the
    # currency the engine OUTPUT its per-share figures in (HKD for 09988.HK),
    # whereas state's is the statement currency (CNY) -- labelling HKD targets
    # "RMB" is exactly the mislabel the currency rule forbids.
    _ccy = (dcf.get("reported_currency")
            or data.get("reported_currency")
            or (data.get("raw_financials") or {}).get("currency")
            or (dcf.get("base") or {}).get("reported_currency") or "USD")
    _sym = {"USD": "$", "SGD": "S$", "HKD": "HK$", "CNY": "RMB", "EUR": "€",
            "GBP": "£", "JPY": "¥", "AUD": "A$",
            "INR": "₹"}.get(str(_ccy).upper(), str(_ccy).upper() + " ")

    # ── Analyst valuation basis ──────────────────────────────────────────
    # The sell-side method and its published parameters, so the thesis can
    # state what the street assumed and where we differ. Benchmark only —
    # the engine's own profile and method still govern the numbers above.
    try:
        from src.memory.analyst_basis import get_analyst_basis as _gab
        _ab = _gab(ticker) or {}
    except Exception:
        _ab = {}
    if _ab.get("method"):
        _ap = [f"method {_ab['method']}"]
        # Analyst review 2026-12-09 (one WACC per report): the broker's rates are labelled as the broker's, so the
        # writer cannot print them as ours beside the valuation's own WACC below.
        for _k, _l in (("wacc", "the broker's WACC (not ours)"), ("cost_of_equity", "the broker's cost of equity"),
                       ("terminal_growth", "the broker's terminal g"),
                       ("holdco_discount", "holdco discount")):
            if _ab.get(_k) is not None:
                _ap.append(f"{_l} {_ab[_k] * 100:.2f}%")
        if _ab.get("target_multiple"):
            _ap.append(f"{_ab['target_multiple']:g}x "
                       f"{_ab.get('multiple_basis') or ''}".strip())
        if _ab.get("price_target"):
            _ap.append(f"street TP {_ab['price_target']}")
        if _ab.get("rating"):
            _ap.append(str(_ab["rating"]))
        lines.append(
            f"Analyst basis ({_ab.get('house') or 'sell-side'} "
            f"{_ab.get('as_of') or ''}): " + ", ".join(_ap))
    # Spot price. This block gave the LLM intrinsic values, a WACC, a 12-month
    # target and upside percentages but never the price the stock actually
    # trades at — so any sentence about where it trades, and the entry range it
    # is asked to emit, were guesswork. On a live MU run that produced
    # "trades near US$96" and an entry range of 94.5-98.5 against an actual
    # US$932.86, printed alongside a US$1,026 stop.
    _spot = recon.get("current_price") or scenario.get("current_price")
    if isinstance(_spot, (int, float)) and _spot > 0:
        lines.append(f"Spot price {_sym}{_spot:,.2f} (current market price)")

    _wacc = dcf.get("wacc")
    if isinstance(_wacc, (int, float)) and _wacc > 0:
        lines.append((f"WACC {_wacc * 100:.1f}%" if _wacc <= 1 else f"WACC {_wacc:.1f}%")
                     + " (the valuation's discount rate: the only WACC to cite as ours)")
    for _case in ("bear", "base", "bull"):
        _iv = (dcf.get(_case) or {}).get("intrinsic_value")
        if isinstance(_iv, (int, float)) and _iv > 0:
            lines.append(f"DCF {_case} IV {_sym}{_iv:,.2f}")
    if recon.get("blended_iv"):
        lines.append(f"Blended IV {_sym}{recon['blended_iv']:,.2f}")
    if scenario.get("expected_value"):
        lines.append(
            f"Scenario EV {_sym}{scenario['expected_value']:,.2f} "
            f"({scenario.get('upside_pct') or 0:+.1f}%)")
    if scenario.get("12m_price_target"):
        lines.append(f"12m PT {_sym}{scenario['12m_price_target']:,.2f}")
    _uiv = recon.get("upside_to_iv_pct")
    if isinstance(_uiv, (int, float)):
        lines.append(f"Upside to blended IV {_uiv:+.1f}%")
    _vg = (data.get("vgpm") or {}).get(ticker) or {}
    _grades = "/".join(
        str((_vg.get(d) or {}).get("grade") or "–")
        for d in ("valuation", "growth", "profitability", "momentum"))
    if any(g != "–" for g in _grades.split("/")):
        lines.append(f"VGPM grades V/G/P/M: {_grades}")
    _pl = (data.get("power_law_analysis") or {}).get(ticker) or {}
    if _pl.get("total_score") is not None:
        lines.append(f"Power Law {_pl['total_score']}/10")
    _pc = (data.get("peer_comparison") or {}).get(ticker) or {}
    if _pc:
        lines.append("Peer comparison: " + str(_pc)[:280].replace("\n", " "))
    lines.extend(_anchor_and_risk_reward_lines(ticker, state, scenario, _sym))
    return "\n".join(f"  {l}" for l in lines) or "  (valuation data unavailable)"


def _round_for_prose(v, sym: str) -> str:
    """Whole currency units; one decimal below 20 (owner, 2026-10-03: no penny targets)."""
    try:
        f = float(v)
    except (TypeError, ValueError):
        return "n/a"
    return f"{sym}{f:,.1f}" if abs(f) < 20 else f"{sym}{f:,.0f}"


def _anchor_and_risk_reward_lines(ticker: str, state, scenario: dict, sym: str) -> list[str]:
    """The one price the thesis argues, its cross-check, the stressed downside and the skew,
    and the rounded figures the prose should use (owner, 2026-10-03). Every number is read
    from the scenario and the valuation record; nothing is estimated here."""
    data = state["data"]
    dcf = (data.get("dcf_range") or {}).get(ticker) or {}
    recon = scenario.get("reconciliation") or {}
    out: list[str] = []
    spot = recon.get("current_price") or scenario.get("current_price")
    pt = scenario.get("12m_price_target")
    method = scenario.get("12m_pt_method") or dcf.get("12m_pt_method")
    iv = recon.get("blended_iv")
    by = scenario.get("12m_targets_by_scenario") or {}
    bear = by.get("bear") if isinstance(by.get("bear"), (int, float)) else ((dcf.get("bear") or {}).get("intrinsic_value"))
    bull = by.get("bull") if isinstance(by.get("bull"), (int, float)) else ((dcf.get("bull") or {}).get("intrinsic_value"))
    base = by.get("base") if isinstance(by.get("base"), (int, float)) else ((dcf.get("base") or {}).get("intrinsic_value"))
    if isinstance(pt, (int, float)) and pt > 0:
        out.append(f"PRIMARY ANCHOR: 12m price target {_round_for_prose(pt, sym)}"
                   + (f" on {method}" if method else "") + " — the one price the thesis argues")
    if isinstance(iv, (int, float)) and iv > 0:
        out.append(f"CROSS-CHECK ONLY: intrinsic value about {_round_for_prose(iv, sym)} (cite once, as a sanity boundary)")
    if isinstance(spot, (int, float)) and spot > 0:
        rr = []
        if isinstance(pt, (int, float)) and pt > 0:
            rr.append(f"upside to target {((pt / spot) - 1) * 100:+.0f}%")
        if isinstance(bear, (int, float)) and bear > 0:
            rr.append(f"bear case {_round_for_prose(bear, sym)} ({((bear / spot) - 1) * 100:+.0f}% from spot)")
        if isinstance(bull, (int, float)) and bull > 0:
            rr.append(f"bull case {_round_for_prose(bull, sym)} ({((bull / spot) - 1) * 100:+.0f}%)")
        if isinstance(pt, (int, float)) and pt > spot and isinstance(bear, (int, float)) and 0 < bear < spot:
            skew = (pt - spot) / (spot - bear)
            rr.append(f"skew about {skew:.1f}:1 upside to downside")
        elif isinstance(pt, (int, float)) and isinstance(bear, (int, float)) and bear >= spot and pt > 0:
            rr.append("bear case at or above spot: the downside has not been modelled below the current price")
        if rr:
            out.append("RISK-REWARD: " + "; ".join(rr))
        if isinstance(bear, (int, float)) and isinstance(base, (int, float)) and base > 0 and bear > 0:
            gap = (base - bear) / base
            if gap < 0.10:
                out.append(f"BEAR CASE UNDER-STRESSED: the bear case sits only {gap * 100:.0f}% below the base — "
                           "treat the published downside as an untested floor")
    rounded = [f"spot {_round_for_prose(spot, sym)}" if isinstance(spot, (int, float)) and spot > 0 else None,
               f"12m target {_round_for_prose(pt, sym)}" if isinstance(pt, (int, float)) and pt > 0 else None,
               f"intrinsic value {_round_for_prose(iv, sym)}" if isinstance(iv, (int, float)) and iv > 0 else None,
               f"bear {_round_for_prose(bear, sym)}" if isinstance(bear, (int, float)) and bear > 0 else None,
               f"bull {_round_for_prose(bull, sym)}" if isinstance(bull, (int, float)) and bull > 0 else None]
    rounded = [r for r in rounded if r]
    if rounded:
        out.append("Rounded for prose: " + ", ".join(rounded))
    return out


def _forward_estimates_block(ticker: str, state) -> str:
    """Management guidance → the house estimates, for the writer (owner, 2026-10-03).

    Reads dcf_range[ticker].guidance_estimates (deep research 2G → the
    guidance_estimates extractor → the DCF's guidance channel). Falls back to
    the regex-parsed management_guidance. Every figure here is already in the
    valuation record, so the number guard accepts it."""
    data = state["data"]
    dcf = (data.get("dcf_range") or {}).get(ticker) or {}
    ge = dcf.get("guidance_estimates") or {}
    _ccy = dcf.get("reported_currency") or data.get("reported_currency") or "USD"
    _sym = {"USD": "$", "SGD": "S$", "HKD": "HK$", "CNY": "RMB", "EUR": "€", "GBP": "£", "JPY": "¥",
            "AUD": "A$", "INR": "₹"}.get(str(_ccy).upper(), str(_ccy).upper() + " ")

    def _p(v):
        return f"{float(v):+.1%}" if isinstance(v, (int, float)) else None

    def _m(v):
        return f"{float(v):.1%}" if isinstance(v, (int, float)) else None

    def _rng(r, fmt):
        if not isinstance(r, dict):
            return None
        lo, mid, hi = r.get("low"), r.get("mid"), r.get("high")
        if lo is None and mid is None and hi is None:
            return None
        if lo is not None and hi is not None and lo != hi:
            return f"{fmt(lo)} to {fmt(hi)}" + (f" (midpoint {fmt(mid)})" if mid is not None else "")
        return fmt(mid if mid is not None else (lo if lo is not None else hi))

    lines: list[str] = []
    if ge and isinstance(ge.get("estimates"), dict):
        g = ge.get("guidance") or {}
        c = ge.get("consensus") or {}
        fy1 = ge.get("fiscal_year_1") or "FY+1"
        fy2 = ge.get("fiscal_year_2") or "FY+2"
        src_bits = [b for b in (g.get("source"), ge.get("as_of")) if b]
        status = g.get("status")
        head = f"Management guidance for {fy1}"
        if status and status != "none":
            head += f" ({status})"
        head += (" — " + ", ".join(str(b) for b in src_bits)) if src_bits else ""
        g_bits = []
        if _rng(g.get("revenue_growth"), _p):
            g_bits.append(f"revenue growth {_rng(g.get('revenue_growth'), _p)}")
        rv = g.get("revenue") or {}
        if isinstance(rv, dict) and any(rv.get(k) is not None for k in ("low", "mid", "high")):
            unit = " ".join(str(x) for x in (rv.get("currency"), rv.get("scale")) if x)
            g_bits.append("revenue " + _rng(rv, lambda v: f"{float(v):,.1f}") + (f" {unit}" if unit else ""))
        if _rng(g.get("ebitda_margin"), _m):
            g_bits.append(f"EBITDA / operating margin {_rng(g.get('ebitda_margin'), _m)}")
        ep = g.get("eps") or {}
        if isinstance(ep, dict) and any(ep.get(k) is not None for k in ("low", "mid", "high")):
            g_bits.append("EPS " + _rng(ep, lambda v: f"{(ep.get('currency') or _ccy)} {float(v):.2f}"))
        lines.append(head + ": " + ("; ".join(g_bits) if g_bits else "no quantitative guidance given"))
        if g.get("quote"):
            lines.append(f'Management, verbatim: "{str(g["quote"])[:200]}"')
        c_bits = []
        if _p(c.get("revenue_growth_fy1")):
            c_bits.append(f"revenue growth {_p(c.get('revenue_growth_fy1'))}")
        if isinstance(c.get("eps_fy1"), (int, float)):
            c_bits.append(f"EPS {_ccy} {float(c['eps_fy1']):.2f}")
        if c_bits:
            lines.append(f"Consensus {fy1}" + (f" (as of {c.get('as_of')})" if c.get("as_of") else "") + ": " + "; ".join(c_bits))
        if _p(ge.get("guidance_vs_consensus_pct")):
            lines.append(f"Guidance midpoint vs consensus: {_p(ge.get('guidance_vs_consensus_pct'))}")
        est = ge.get("estimates") or {}
        for label, f, fmt in ((f"revenue growth {fy1}", "revenue_growth_fy1", _p), (f"revenue growth {fy2}", "revenue_growth_fy2", _p),
                              (f"EBITDA margin {fy1}", "ebitda_margin_fy1", _m), (f"EBITDA margin {fy2}", "ebitda_margin_fy2", _m),
                              (f"EPS {fy1}", "eps_fy1", lambda v: f"{_ccy} {float(v):.2f}"), (f"EPS {fy2}", "eps_fy2", lambda v: f"{_ccy} {float(v):.2f}")):
            vals = [(est.get(sc) or {}).get(f) for sc in ("bear", "base", "bull")]
            if all(v is None for v in vals):
                continue
            lines.append(f"Our estimate, {label}: " + " / ".join(
                f"{sc} {fmt(v) if isinstance(v, (int, float)) else 'n/a'}" for sc, v in zip(("bear", "base", "bull"), vals)))
        if ge.get("track_record"):
            lines.append(f"Guidance track record: {str(ge['track_record'])[:160]}")
        if ge.get("rationale"):
            lines.append(f"Estimate rationale: {str(ge['rationale'])[:300]}")
        lines.append("Estimates confidence: " + str(ge.get("confidence") or "n/a")
                     + ("; the DCF's first two years run on these estimates" if ge.get("applied")
                        else f"; the DCF did not use them ({ge.get('not_applied_reason') or 'not applied'})"))
        # Owner, 2026-10-03 (five principles): the forecast the DCF ran on, in operating terms.
        gfc = dcf.get("guidance_forecast") or {}
        if gfc.get("rows"):
            _t = gfc.get("target") or {}
            _rows = gfc["rows"]
            _T = int(gfc.get("horizon_years") or 0)
            _rT = _rows[_T - 1] if 0 < _T <= len(_rows) else _rows[-1]
            lines.append(f"Forecast path ({gfc.get('archetype_name')}): {_T} years to "
                         + (f"the {_t.get('target_year')} {_t.get('metric')} target of {_t.get('value')}" if _t else "the FY+2 estimate")
                         + f"; EBIT margin {float(gfc.get('margin_start') or 0):.1%} → {float(gfc.get('margin_target') or 0):.1%} ({gfc.get('margin_source')}); "
                         f"year-{_T} revenue {_sym}{_rT['revenue'] / 1e9:,.1f}bn, EPS {_sym}{(_rT.get('eps') or 0):,.2f}, "
                         f"FCF margin {float(_rT.get('fcf_margin') or 0):.1%}; then a {gfc.get('fade_years')}-year fade to the terminal rate")
            _bad = [i for i in (gfc.get("invariants") or []) if i.get("ok") is False]
            if _bad:
                lines.append("Forecast checks that FAILED: " + "; ".join(f"{i['name']}: {i['detail']}" for i in _bad)[:400])
            for f in (gfc.get("flags") or [])[:2]:
                lines.append(f"Forecast flag: {f}")
        # Self-learning loop 7: the profile's prior misses, one line; the numbers are unchanged.
        try:
            from src.memory.agent_lessons import retrieve_prior_misses as _rpm
            from src.memory.valuation_outcomes import market_of as _market_of
            _pm_misses = _rpm(dcf.get("profile"), _market_of(ticker)) if dcf.get("profile") else []
        except Exception:
            _pm_misses = []
        if _pm_misses:
            lines.append("Prior misses in this profile (matured targets of our own runs): " + "; ".join(_pm_misses))
        # Owner, 2026-10-03 ("rationale should be captured"): the forward multiples price on the
        # guidance-derived FY+1 estimates; the writer says so once, with consensus beside ours.
        _legs = ((dcf.get("base") or {}).get("leg_inputs") or {})
        _basis = []
        for _ln, _tr in _legs.items():
            if not isinstance(_tr, dict) or _tr.get("consensus_value") is None or "guidance" not in str(_tr.get("metric") or ""):
                continue
            _mv, _cv = _tr.get("metric_value"), _tr.get("consensus_value")
            if isinstance(_mv, (int, float)) and isinstance(_cv, (int, float)) and _cv:
                _per_share = _tr.get("kind") == "equity_multiple"
                _f = (lambda v: f"{_sym}{float(v):,.2f}") if _per_share else (lambda v: f"{_sym}{float(v) / 1e9:,.2f}bn")
                _basis.append(f"{_ln} prices FY+1 {str(_tr.get('metric')).split(' (')[0]} {_f(_mv)} (guidance-derived) vs consensus {_f(_cv)} ({(float(_mv) / float(_cv) - 1.0):+.0%})")
        if _basis:
            lines.append("Forward multiples basis: " + "; ".join(_basis) + ". Say so once in the estimates theme.")
        _carried = dcf.get("estimate_override_carried") or {}
        if _carried:
            lines.append(f"User estimate override carried from run {str(_carried.get('run_id') or '')[:8]} ({str(_carried.get('created_at') or '')[:10]}): "
                         + ", ".join(_carried.get("fields") or []) + (f" — {_carried.get('note')}" if _carried.get("note") else "")
                         + ". These are the house's estimates for this run; name them as the user's where they differ from the research.")
    else:
        mg = (data.get("management_guidance") or {}).get(ticker) or {}
        bits = []
        if isinstance(mg.get("revenue_growth_pct"), (int, float)):
            bits.append(f"revenue growth {float(mg['revenue_growth_pct']):.1f}%")
        if isinstance(mg.get("revenue_guidance_mid"), (int, float)):
            bits.append(f"revenue {_sym}{float(mg['revenue_guidance_mid']) / 1e9:,.2f}bn (midpoint)")
        if isinstance(mg.get("ebitda_guidance_mid"), (int, float)):
            bits.append(f"EBITDA {_sym}{float(mg['ebitda_guidance_mid']) / 1e9:,.2f}bn (midpoint)")
        if mg.get("margin_direction") and mg.get("margin_direction") != "stable":
            bits.append(f"margin {mg['margin_direction']}")
        if bits:
            lines.append("Management guidance (parsed from the research, next fiscal year): " + "; ".join(bits))
        else:
            lines.append("Management gives no quantitative forward guidance in the research supplied; "
                         "anchor the estimates theme on consensus.")
    return "\n".join(f"  {l}" for l in lines)


def _macro_one_liner(state) -> str:
    """risk_appetite / volatility / recession risk + regime_notes — the PM
    cites this in one line when a regime conviction cap applies."""
    regime = state["data"].get("macro_regime") or {}
    if not regime:
        return "Macro regime: unavailable."
    _bits = [b for b in (
        regime.get("risk_appetite"),
        (f"{regime.get('volatility_regime')} vol"
         if regime.get("volatility_regime") else None),
        (f"recession risk {regime.get('recession_risk')}"
         if regime.get("recession_risk") else None),
    ) if b]
    _line = "Macro regime: " + (" / ".join(_bits) if _bits else "unclassified")
    _notes = str(regime.get("regime_notes") or "")[:200]
    return _line + (f" — {_notes}" if _notes else "")


def _unreconciled_for(ticker: str, dcf: dict) -> dict | None:
    """The base scenario's leg dispersion when it caps the rating (src.decisions.ratings.unreconciled_legs)."""
    from src.decisions.ratings import unreconciled_legs
    return unreconciled_legs(((dcf or {}).get("base") or {}).get("leg_dispersion"), ticker)


def _material_unreflected(state, ticker: str, delta: dict) -> dict | None:
    """Owner, 2026-11-27: material fresh news that this run's research did NOT
    fold into the estimates (reused, degraded or failed research). None when
    there is no material news or it was amended in / researched fresh."""
    if not (delta and delta.get("material") is True):
        return None
    mu = ((state["data"].get("material_update") or {}).get(ticker)) or {}
    if mu.get("status") in ("amended", "fresh") and not _research_is_stale(state):
        return None
    if mu.get("events"):
        return mu
    return {"status": mu.get("status") or "not_reflected",
            "events": [{"date": str(e.get("date") or "")[:10], "headline": str(e.get("headline") or "")[:160]}
                       for e in (delta.get("events") or []) if isinstance(e, dict) and e.get("headline")][:5]}


def _rating_cause(view: dict | None) -> str | None:
    """The rule that set this run's rating, when one did (owner, 2026-11-27)."""
    if not view:
        return None
    vu = view.get("valuation_unreconciled")
    if vu:
        try:
            return (f"the Neutral cap while the valuation is unreconciled ({vu.get('hi_leg')} value "
                    f"{float(vu.get('ratio')):.1f}x the {vu.get('lo_leg')} value)")
        except (TypeError, ValueError):
            return "the Neutral cap while the valuation is unreconciled"
    if view.get("under_review"):
        return "the rating being placed under review"
    return None


def _news_shift(state, ticker: str, delta: dict) -> tuple[str | None, str | None]:
    """(direction, note) for the one-step material-news shift on the band path.
    Owner, 2026-11-27: news already folded into the valuation (amended or fresh
    research) is not counted a second time; the keyword shift is only the
    fallback for news the valuation does not carry."""
    d = _delta_direction(delta)
    status = (((state["data"].get("material_update") or {}).get(ticker)) or {}).get("status")
    if d and status in ("amended", "fresh"):
        return None, "material news already in the valuation (no extra one-step shift)"
    return d, None


def _material_update_for_report(state, ticker: str, delta: dict) -> dict | None:
    """The record the report discloses: the research's own record, or the
    unreflected fallback when news was material but the research has none."""
    unref = _material_unreflected(state, ticker, delta)
    if unref:
        return {**unref, "status": "not_reflected"}
    if not (delta and delta.get("material") is True):
        return None
    return ((state["data"].get("material_update") or {}).get(ticker)) or None


def _research_view_for(ticker: str, state, scenario: dict,
                       delta: dict) -> dict | None:
    """The research rating for this ticker, or None without a 12-month target.

    Everything is in the listing currency: the 12m target and spot come from
    the scenario, dividends per share and the SOTP per-share value from
    dcf_range after its FX block."""
    from src.decisions.ratings import build_research_view, build_unrated_view

    data = state["data"]
    pt = scenario.get("12m_price_target")
    price = scenario.get("current_price") or 0.0
    # Unrated first: it has no target by construction, and returning None here
    # would make it indistinguishable from a run that predates the rating layer
    # -- and would hand the decision to the intrinsic-value band and the legacy
    # directional guards, both of which can manufacture a target.
    _rs = ((data.get("dcf_range") or {}).get(ticker) or {}).get("rating_state") or {}
    if _rs.get("state") == "unrated":
        return build_unrated_view(_rs, price=price or None, price_as_of=scenario.get("price_as_of"))
    if not (isinstance(pt, (int, float)) and pt > 0 and price > 0):
        return None
    dcf = (data.get("dcf_range") or {}).get(ticker) or {}
    recon = scenario.get("reconciliation") or {}
    sector = (data.get("sectors") or {}).get(ticker) or data.get("sector") or ""

    catalyst = None
    if delta and delta.get("material"):
        heads = "; ".join((e.get("headline") or "")[:100]
                          for e in (delta.get("events") or [])[:2]
                          if e.get("headline"))
        if heads:
            catalyst = f"material news since the last report ({heads})"
    method = dcf.get("12m_pt_method")
    gap = (f"the 12-month target prices the stock on {method}, while intrinsic "
           f"value blends long-run cash-flow and multiple methods"
           if method else
           "the 12-month target is a forward-multiple view, while intrinsic "
           "value is a long-run blend")

    if "next_earnings" in data:
        next_earnings = (data.get("next_earnings") or {}).get(ticker)
    else:
        try:
            from src.tools.earnings_calendar import next_earnings_date
            next_earnings = next_earnings_date(ticker)
        except Exception:
            next_earnings = None

    try:
        _view = build_research_view(
            ticker=ticker, sector=sector, price=float(price),
            price_as_of=data.get("end_date"), target_12m=float(pt),
            intrinsic_value=recon.get("blended_iv") or scenario.get("expected_value"),
            dps=dcf.get("dividends_per_share"),
            near_term_catalyst=catalyst, methodology_gap=gap,
            material_unreflected=_material_unreflected(state, ticker, delta),
            next_earnings=next_earnings,
            sotp_per_share=(dcf.get("sotp_breakdown") or {}).get("per_share_reporting"),
            unreconciled=_unreconciled_for(ticker, dcf),
            # Owner, 2026-11-27 (D1): the benchmark on the valuation's own CAPM inputs (firm CAPM, else the
            # market CAPM a bank / holdco run records), and the target's price-path carry for the structural test.
            capm=((dcf.get("wacc_build") or {}).get("firm_capm") or (dcf.get("wacc_build") or {}).get("market_capm")),
            carry=((dcf.get("pt_bridge") or {}).get("carry") or {}).get("factor"),
            # Owner, 2026-11-28: a reader-raised development (market question) is disclosed, and a target move past
            # the review threshold is held Under Review until a regular run confirms it.
            user_development=(delta or {}).get("user_development"),
            user_development_review=_user_dev_review(state, ticker, delta, pt),
        )
        if _view is not None:
            _view["provenance"] = _research_provenance(state, delta)
            _view["publication"] = _publication(scenario, _unreconciled_for(ticker, dcf))
            try:
                from src.data.coverage import coverage as _coverage
                _view["coverage"] = _coverage(ticker)          # D8: tuned | limited, labelled on the report
            except Exception:                                  # noqa: BLE001
                pass
        return _view
    except Exception:
        return None


def _publication(scenario: dict, unreconciled: dict | None) -> dict:
    """D3 (owner, 2026-11-28): how the valuation is published. When the weighted methods disagree by more than the
    dispersion cap (and the owner has not reviewed it), no single figure is headlined -- the bear-to-bull 12-month
    target range is, and the run's credit is returned. Otherwise a point target."""
    if not unreconciled:
        return {"mode": "point"}
    try:                                                   # 2026-11-28 bridge: a range only above the publication ratio
        from src.decisions.ratings import range_publication_ratio
        if float(unreconciled.get("ratio") or 0) <= range_publication_ratio():
            return {"mode": "point"}
    except (TypeError, ValueError):
        pass
    by = scenario.get("12m_targets_by_scenario") or {}
    lo, hi = by.get("bear"), by.get("bull")
    try:
        lo, hi = float(lo), float(hi)
    except (TypeError, ValueError):
        return {"mode": "point"}
    if not (lo > 0 and hi > 0):
        return {"mode": "point"}
    lo, hi = min(lo, hi), max(lo, hi)
    return {"mode": "range", "low": round(lo, 4), "high": round(hi, 4),
            "reason": (f"our valuation methods disagree ({unreconciled.get('hi_leg')} is "
                       f"{float(unreconciled.get('ratio') or 0):.1f}x {unreconciled.get('lo_leg')}), so we publish a "
                       f"range rather than a single target")}


def _research_provenance(state, delta: dict | None) -> dict:
    """D2 (owner, 2026-11-28): what the report stands on -- the core research date and the span the news check
    covered -- disclosed beside the rating."""
    d = state["data"]
    fd = delta or {}
    return {
        "research_as_of": str(d.get("research_as_of") or "")[:10] or None,
        "research_tier": d.get("research_tier"),
        "news_from": str(fd.get("since") or "")[:10] or None,
        "news_to": str(fd.get("checked_to") or d.get("end_date") or "")[:10] or None,
        "earnings_since_prior": fd.get("earnings_since_prior"),
    }


def _user_dev_review(state, ticker: str, delta: dict, new_target) -> dict | None:
    try:
        from src.memory import user_development as _ud
        prior = ((state["data"].get("prior_recap") or {}).get(ticker) or {})
        prior_pt = (prior.get("recap_json") or {}).get("price_target")
        return _ud.review_needed(delta, prior_pt, new_target)
    except Exception:                                      # noqa: BLE001
        return None


def _gate_rated_action(view: dict, trap_verdict: str,
                       stale: bool) -> tuple[str, list[str]]:
    """Trade action from the rating, after the absolute eligibility gates.

    The gates only ever cap an Overweight: a value-trap verdict or stale
    research means no new long, whatever the return arithmetic says. They
    never upgrade -- a rating above what its TSR supports would contradict
    the published rating definition. When a gate bites, the view is rewritten
    to Neutral so the report header and the trade agree."""
    action = view["trade_action"]
    notes: list[str] = []
    if action == "BUY" and trap_verdict == "TRAP RISK HIGH":
        notes.append("TRAP RISK HIGH blocked BUY: Overweight capped to Neutral "
                     "(value-trap gate)")
    elif action == "BUY" and stale:
        notes.append("degraded research capped Overweight to Neutral "
                     "(no new positions on stale research)")
    if notes:
        action = "HOLD"
        view["research_rating"] = "NEUTRAL"
        if not view.get("under_review"):
            view["rating_label"] = "Neutral"
        view["trade_action"] = "HOLD"
        view["compliance"]["notes"].append(notes[0])
    return action, notes


def _callout_in_points(view: dict) -> str:
    """The rating callout for the writer with the excess return as a pre-rounded
    percentage-point gap (owner, 2026-11-25: prod NEM printed "2,180 points" from a bps
    figure). The basis-point figure is not passed to the writer at all."""
    callout = re.sub(r"\s*\([+\-\u2212]?[\d,]+ bps\)", "", str(view.get("callout") or ""))
    tsr = view.get("tsr_12m")
    exp = (view.get("benchmark") or {}).get("expected_return")
    if isinstance(tsr, (int, float)) and isinstance(exp, (int, float)):
        gap = (tsr - exp) * 100
        side = "ahead of" if gap >= 0 else "behind"
        callout += (f" Gap to the benchmark: about {abs(gap):.0f} percentage points {side} it "
                    f"(write it as \"about {abs(gap):.0f} percentage points\").")
    return callout


def _rating_block_text(view: dict | None) -> str:
    if view and view.get("research_rating") == "UNRATED":
        return (f"Research rating: {view['rating_label']}. {view['callout']} Do NOT state or imply a "
                "fair value, a price target, an upside or a recommendation anywhere in the rationale; "
                "explain what would have to become measurable for the company to be rated.")
    if not view:
        return ("Research rating: not available (no 12-month target); the "
                "action comes from the intrinsic-value band.")
    lines = [
        f"Research rating: {view['rating_label']} vs {view['benchmark']['name']} "
        f"(trade action {view['trade_action']})",
        _callout_in_points(view),
    ]
    if view.get("structural_rating"):
        lines.append(f"Structural (intrinsic value) view: {view['structural_rating'].title()}; "
                     f"tactical 12-month view: {view['tactical_rating'].title()}")
    for n in view["compliance"]["notes"]:
        lines.append(f"Disclosure: {n}")
    return "\n".join(lines)


def run_advanced_portfolio_manager(state) -> dict:
    """
    Phase 9: committee-free final decision (M2 D2).

    Action — deterministic cascade: quantitative band on blended-IV upside
    (≥ +15% BUY, −10…+15% HOLD, −20…−10% SHORT, ≤ −20% SELL) adjusted by
    qualitative gates that move at most ONE step (material freshness-delta
    direction, TRAP RISK HIGH blocks BUY, degraded research caps at
    HOLD/SELL), then the directional guards. Missing valuation → HOLD,
    size 0, flagged.

    Position Size = approved_size × ev_factor × power_factor ×
    qualitative_conviction (0.5/0.75/1.0 from evidence tier + delta +
    VGPM breadth; capped at 0.75 by regime misalignment or an unresolved
    regulatory watch item). Halved if Value Trap verdict is HIGH.

    The LLM writes the numbered-thesis rationale over a quantitative anchor
    block + a deterministic research digest; Python stays the authority for
    action / size / stop / target.
    """
    import json
    from langchain_core.messages import HumanMessage
    from src.data.models import AdvancedPortfolioDecision
    from src.utils.llm import call_llm
    from langchain_core.prompts import ChatPromptTemplate
    from src.utils.progress import progress

    agent_id = "advanced_portfolio_manager"
    tickers = state["data"]["tickers"]

    decisions: dict[str, dict] = {}

    for ticker in tickers:
        progress.update_status(agent_id, ticker, "Computing valuation-anchored decision")

        # ── Inputs ─────────────────────────────────────────────────────────
        risk_data = state["data"].get("analyst_signals", {}).get(
            "advanced_risk_manager", {}
        ).get(ticker, {})
        approved_size_pct = risk_data.get("approved_size_pct", 0.05)

        scenario = state["data"].get("scenario_analysis", {}).get(ticker, {})
        ev_upside = scenario.get("upside_pct", 0.0)
        current_price = scenario.get("current_price", 0.0)
        expected_value = scenario.get("expected_value", 0.0)
        recon = scenario.get("reconciliation", {})

        power_law = state["data"].get("power_law_analysis", {}).get(ticker, {})
        power_score = power_law.get("total_score", 5)

        trap = state["data"].get("value_trap_analysis", {}).get(ticker, {})
        trap_verdict = trap.get("overall_verdict", "TRAP RISK LOW")

        _prior_recap = (state["data"].get("prior_recap") or {}).get(ticker) or {}
        _delta = (state["data"].get("freshness_delta") or {}).get(ticker) or {}
        _sections = state["data"].get("deep_research_sections") or {}
        _recent_news_txt = str(_sections.get("recent_news") or "") if isinstance(_sections, dict) else ""

        # ── M2 D2 step 1: quantitative band on blended-IV upside ──────────
        # Blended IV is the primary anchor; fall back to scenario EV upside
        # when the reconciliation block is absent (no DCF blend).
        _upside_iv = recon.get("upside_to_iv_pct")
        if _upside_iv is None and (expected_value or 0) > 0 and current_price > 0:
            _upside_iv = (expected_value - current_price) / current_price * 100.0

        _band_flag = ""
        _gate_notes: list[str] = []
        _band = None
        _size_zero = False
        if _upside_iv is None:
            # No blended IV nor EV — nothing to anchor a direction on.
            action = "HOLD"
            _size_zero = True
            _band_flag = (
                "⚠ no blended IV / EV available — valuation missing; "
                "defaulting to HOLD (size 0)")
        else:
            _band = _band_action(_upside_iv)
            _band_idx = _PM_LADDER.index(_band)
            _idx = _band_idx
            # Gate 1 — material freshness delta: ONE-step adjustment with a
            # deterministic direction read (no LLM in the gate path).
            _dir, _nudge_note = _news_shift(state, ticker, _delta)
            if _nudge_note:
                _gate_notes.append(_nudge_note)
            if _dir == "adverse" and _idx > 0:
                _idx -= 1
                _gate_notes.append(
                    f"material-adverse fresh news shifted {_band} → {_PM_LADDER[_idx]} (one step)")
            elif _dir == "positive" and _idx < len(_PM_LADDER) - 1:
                _idx += 1
                _gate_notes.append(
                    f"material-positive fresh news shifted {_band} → {_PM_LADDER[_idx]} (one step)")
            # Gate 2 — TRAP RISK HIGH blocks BUY outright.
            if trap_verdict == "TRAP RISK HIGH" and _PM_LADDER[_idx] == "BUY":
                _idx = _PM_LADDER.index("HOLD")
                _gate_notes.append("TRAP RISK HIGH blocked BUY (value-trap gate)")
            # Delta + trap never stack beyond ONE step from the band.
            _idx = max(_band_idx - 1, min(_band_idx + 1, _idx))
            # Gate 3 — degraded / knowledge-only research: no new BUY/SHORT
            # opened on stale research (absolute eligibility rule).
            if _research_is_stale(state) and _PM_LADDER[_idx] in ("BUY", "SHORT"):
                _from = _PM_LADDER[_idx]
                _idx = _PM_LADDER.index("HOLD" if _from == "BUY" else "SELL")
                _gate_notes.append(
                    f"degraded research capped {_from} → {_PM_LADDER[_idx]} "
                    "(no new positions on stale research)")
            action = _PM_LADDER[_idx]

        # ── Research rating: 12-month TSR vs benchmark decides the action ──
        # The IV band above measures long-run value; a published rating
        # promises a 12-month total return relative to a benchmark. When a
        # 12-month target exists the rating governs, the band stays on record
        # as the structural reference, and the one-step news shift is carried
        # as the catalyst that explains any gap rather than moving the rating
        # away from its own definition. Without a target the ladder stands.
        research_view = _research_view_for(ticker, state, scenario, _delta)
        if research_view is not None and research_view.get("research_rating") == "UNRATED":
            # No rating to gate. HOLD at zero weight, as the no-valuation path.
            action, _size_zero = "HOLD", True
            _band_flag = f"{research_view['rating_label']}: no valuation published; HOLD at zero weight"
        elif research_view is not None:
            action, _gate_notes = _gate_rated_action(
                research_view, trap_verdict, _research_is_stale(state))
            if research_view.get("material_unreflected"):
                # Under Review on unreflected news: no position until the estimates catch up.
                action, _size_zero = "HOLD", True
                _band_flag = "Under Review: material news not yet in the estimates; HOLD at zero weight"
        # No 12-month target (band path): nothing is published to put under review;
        # the one-step news shift above is the fallback for unreflected news.

        # ── M2 D2 step 2: qualitative conviction (sizing multiplier) ──────
        _reg_hits = _regulatory_watch_hits(_recent_news_txt, _delta)
        conviction, _conv_notes = _qualitative_conviction(
            state, ticker, action, _reg_hits)

        # Core formula — three normalised factors, each in [0, 1]:
        # 1. EV upside: cap at ±50% so LLM-optimistic upsides don't saturate formula
        ev_factor = min(abs(ev_upside), 50.0) / 50.0
        # 2. Power Law score: already 1-10, normalise to [0.1, 1.0]
        power_factor = power_score / 10.0
        # 3. Qualitative conviction replaces the committee's signal_factor
        #    (evidence tier + delta availability + VGPM breadth, capped by
        #    regime misalignment / regulatory watch).

        if ev_upside > 0 and action == "BUY":
            size_pct = approved_size_pct * ev_factor * power_factor * conviction
        elif action in ("SELL", "SHORT"):
            # Fix 1b: size driven by signal + power law even when scenario EV is flat.
            # Previously: ev_upside=0 → ev_factor=0 → size_pct=0 (silent zero).
            # Now: if no measurable downside use 0.5 as a neutral ev proxy so
            # conviction and power law score still produce a non-zero size.
            _sell_ev = min(abs(ev_upside), 50.0) / 50.0 if ev_upside < 0 else 0.5
            size_pct = approved_size_pct * _sell_ev * power_factor * conviction
            # Minimum floor: actionable SELL/SHORT must always show ≥20% of approved
            size_pct = max(size_pct, approved_size_pct * 0.20)
        else:
            # HOLD or misaligned signal — scale down but keep conviction/power influence
            # Bug 2 fix: when EV upside is large (>50%) even a HOLD warrants more than
            # the flat 0.5 haircut — use ev_factor at 75% cap rather than discarding it
            if ev_upside > 50.0:
                hold_factor = min(ev_factor * 0.75, 0.75)
                size_pct = approved_size_pct * hold_factor * power_factor * conviction
            else:
                size_pct = approved_size_pct * 0.5 * power_factor * conviction

        if _size_zero:
            size_pct = 0.0

        if trap_verdict == "TRAP RISK HIGH":
            size_pct *= 0.5

        # Cap at approved_size_pct (already incorporates sector caps and macro regime cap
        # from Phase 8 risk manager — never exceed what risk approved)
        size_pct = min(size_pct, approved_size_pct)
        size_pct = max(size_pct, 0.0)

        # HOLD with 0% size means "no new position" — keep as HOLD (no position opened).
        # PASS is not a valid AdvancedPortfolioDecision action; HOLD covers this case.

        # ── M2 D2 step 3: cascade flags → consistency_flags ───────────────
        _pm_flag_bits: list[str] = []
        if _band_flag:
            _pm_flag_bits.append(_band_flag)
        _pm_flag_bits.extend(_gate_notes)
        if _reg_hits:
            _pm_flag_bits.append(
                "⚠ regulatory watch: "
                + ", ".join(_reg_hits[:4])
                + " mentioned in fresh research — unresolved")
        _pm_flag_bits.extend(_conv_notes)
        if _pm_flag_bits:
            _existing_flag = state["data"].setdefault(
                "consistency_flags", {}).get(ticker, "")
            state["data"]["consistency_flags"][ticker] = (
                (_existing_flag + " | " if _existing_flag else "")
                + " | ".join(_pm_flag_bits)
            )

        # Stop loss: 10% below current for longs/holds, 10% above for shorts/sells
        stop_loss = current_price * 0.90 if action in ("BUY", "HOLD") else current_price * 1.10

        # ── §7/§11 Framework: use forward-multiple 12m price target when available ──
        # This separates market pricing (§7 forward multiples) from intrinsic value (§6 DCF/blend).
        # Fallback chain: 12m_price_target → scenario EV → bull/bear fair value
        _12m_pt = scenario.get("12m_price_target")
        bear_fv = scenario.get("bear", {}).get("fair_value", expected_value)
        bull_fv = scenario.get("bull", {}).get("fair_value", expected_value)
        if action in ("SELL", "SHORT"):
            # Fix 1a: guard against 0.0 bear_fv masking as falsy in `or` chain.
            # Use explicit truthiness check so a genuine non-zero bear target is kept.
            _bear_anchor = (
                bear_fv if (isinstance(bear_fv, (int, float)) and bear_fv > 0)
                else (current_price * 0.80 if current_price > 0 else None)
            )
            price_target = (
                _12m_pt if (isinstance(_12m_pt, (int, float)) and _12m_pt > 0)
                else _bear_anchor
            )
        else:
            price_target = _12m_pt or expected_value

        # ── §11 Directional consistency check (CHECK #1 logic gap) ───────────────
        # Problem: the action can be BUY even when the forward PT < current price
        # (the band keys off blended IV, a long-horizon anchor, while the PT is
        # 12m forward-multiple based).
        # Resolution:
        #   (a) If 12m PT AND blended IV are both below current price → BUY is inconsistent → HOLD
        #   (b) If only EV < current but bull case exceeds it → keep BUY, use bull target
        #   (c) Add a flag so the PDF/editor agents can explain the gap (§8 Reconciliation)
        _blended_iv = recon.get("blended_iv") or expected_value
        _directional_flag: str = ""
        # These three guards swap in an intrinsic value (bull, bear or EV) as
        # the target. Under a research rating the target IS the 12-month
        # target -- 09988.HK published its HK$288 bull IV beside a HK$89.57
        # 12m target -- so they run only on the no-target legacy path.
        _legacy_guards = research_view is None
        if action == "BUY" and current_price > 0 and _legacy_guards:
            if (price_target or 0) < current_price * 0.95:
                if bull_fv and bull_fv > current_price:
                    # Bull case still above current — use bull target, keep BUY
                    price_target = bull_fv
                    _directional_flag = (
                        f"⚠ 12m PT (${(_12m_pt or expected_value):.2f}) below current price "
                        f"(${current_price:.2f}); using bull-case IV (${bull_fv:.2f}) as target. "
                        "Upside is conditional on bull-scenario realisation."
                    )
                else:
                    # Neither 12m PT nor bull case exceeds current price → downgrade to HOLD
                    action = "HOLD"
                    _directional_flag = (
                        f"⚠ BUY downgraded to HOLD: 12m PT (${(price_target or 0):.2f}) and "
                        f"bull-case IV (${bull_fv:.2f}) both below current price (${current_price:.2f}). "
                        "Valuation band is bullish but near-term targets do not support entry."
                    )
                    # Use bear case as stop-loss reference, keep target at bull (downside-risk frame)
                    price_target = expected_value

        # ── B1: SHORT-side directional consistency (mirror of the BUY guard) ──
        # Problem: a bearish action can carry a price target ABOVE current
        # price — the 12m forward-multiple PT can exceed spot, or the fallback
        # chain can land the anchor above entry. A short whose target is above
        # entry can never profit (prod BABA 08-19: SHORT with PT $134.76 vs
        # spot $127.48).
        # Resolution:
        #   (a) Neither the 12m PT nor the bear-case fair value is below
        #       current price → the bearish action is inconsistent → HOLD
        #   (b) PT at/above current but bear case below it → keep the action,
        #       clamp PT to the bear anchor
        if action in ("SELL", "SHORT") and current_price > 0 and _legacy_guards:
            if (price_target or 0) >= current_price:
                # Same anchor the PT fallback chain uses (Fix 1a shape):
                # bear fair value when positive, else 0.80 × current.
                _bear_anchor_g = (
                    bear_fv if (isinstance(bear_fv, (int, float)) and bear_fv > 0)
                    else current_price * 0.80
                )
                if 0 < _bear_anchor_g < current_price:
                    # Downside anchor still below current — clamp target, keep action
                    _orig_pt = price_target or 0.0
                    price_target = round(_bear_anchor_g, 2)
                    _directional_flag = (
                        (_directional_flag + " | " if _directional_flag else "")
                        + f"⚠ {action} target clamped to downside anchor "
                        f"(${_bear_anchor_g:.2f}): initial PT (${_orig_pt:.2f}) was "
                        f"at/above current price (${current_price:.2f}). "
                        "Downside thesis anchored to the bear scenario."
                    )
                else:
                    # Neither 12m PT nor bear case below current price → downgrade
                    action = "HOLD"
                    # HOLD uses the long-side stop (was computed short-side at 1.10)
                    stop_loss = current_price * 0.90
                    _directional_flag = (
                        (_directional_flag + " | " if _directional_flag else "")
                        + f"⚠ SELL/SHORT downgraded to HOLD: 12m PT (${(_12m_pt or 0):.2f}) "
                        f"and bear-case IV (${(bear_fv or 0):.2f}) both at/above current "
                        f"price (${current_price:.2f}). Bearish view exists but near-term "
                        "valuation does not support a short entry."
                    )
                    # Neutral reference target (mirrors the BUY-downgrade path)
                    price_target = expected_value

        # ── Bug 1 fix: Stop/Target directional guard ─────────────────────────
        # For long positions (BUY/HOLD), price_target must always exceed stop_loss.
        # The 12m forward-multiple PT can legitimately be below current price (multiple
        # compression), but using it as the price_target while the stop is 10% below
        # entry creates an inverted trade that can never reach target.
        # Resolution: if 12m PT < stop_loss, override target with long-term EV (DCF).
        if (action in ("BUY", "HOLD") and current_price > 0 and stop_loss > 0
                and _legacy_guards):
            if (price_target or 0) <= stop_loss:
                _pt_override = expected_value if (expected_value or 0) > current_price else (bull_fv or expected_value or current_price * 1.10)
                _pt_override = _pt_override or current_price * 1.10
                _directional_flag = (
                    (_directional_flag + " | " if _directional_flag else "")
                    + f"⚠ 12m fwd-multiple PT (${(_12m_pt or price_target or 0):.2f}) ≤ stop-loss "
                    f"(${stop_loss:.2f}); target overridden to DCF intrinsic EV (${_pt_override:.2f}). "
                    "Near-term multiples compressing but long-term DCF supports upside."
                )
                price_target = round(_pt_override, 2)

        # Store flag in scenario dict for downstream agents (editor, auditor, PDF)
        if _directional_flag:
            scenario["directional_consistency_flag"] = _directional_flag
            _existing_flag = state["data"].setdefault(
                "consistency_flags", {}).get(ticker, "")
            state["data"]["consistency_flags"][ticker] = (
                (_existing_flag + " | " if _existing_flag else "")
                + _directional_flag
            )

        progress.update_status(agent_id, ticker, "Generating rationale via LLM")

        # ── Build narrative context for the rationale LLM ─────────────────
        # M2 D2: with the committee gone the PM internalizes the research
        # directly — a deterministic digest (no new LLM call) of the thesis
        # sections + recent news + industry brief, plus the quantitative
        # anchor block and the macro-regime one-liner.
        _base_assumptions = str(
            scenario.get("base", {}).get("assumptions", "")
        )[:300]
        _bull_assumptions = str(
            scenario.get("bull", {}).get("assumptions", "")
        )[:200]

        _digest = _build_research_digest(state, ticker)
        _quant_block = _quant_block_text(ticker, state, scenario)
        # Owner, 2026-09-27: the desk's talking points, computed from the valuation
        # record with their numbers, so the writer narrates measured figures.
        try:
            from src.data.report_families import report_family_for as _rff2
            from src.agents.pm.industry_pm import family_checklist as _fam_check, checklist_block as _fam_block
            _dr_for_check = (state["data"].get("dcf_range") or {}).get(ticker) or {}
            _fam_for_check = _rff2((state["data"].get("profile_names") or {}).get(ticker)
                                   or state["data"].get("profile_name") or _dr_for_check.get("profile"))
            _ccy_for_check = _dr_for_check.get("reported_currency") or state["data"].get("reported_currency") or "USD"
            _sym_for_check = {"USD": "$", "SGD": "S$", "HKD": "HK$", "CNY": "RMB", "EUR": "€", "GBP": "£"}.get(str(_ccy_for_check).upper(), str(_ccy_for_check).upper() + " ")
            _quant_block = _quant_block + "\n" + _fam_block(
                _fam_for_check, _fam_check(_fam_for_check, _dr_for_check, scenario,
                                           state["data"].get("sector_kpis") or {}, _sym_for_check))
        except Exception:                                  # noqa: BLE001
            pass
        _macro_line = _macro_one_liner(state)

        # Catalyst continuity: this run's bull-case catalyst alongside the
        # prior report's watched catalysts (recap_json["catalysts"], ≤8).
        _prior_catalysts = ((_prior_recap.get("recap_json") or {})
                            .get("catalysts") or [])
        _catalyst_bits: list[str] = []
        if _bull_assumptions:
            _catalyst_bits.append(
                f"This run's bull-case catalyst: {_bull_assumptions}")
        if _prior_catalysts:
            _catalyst_bits.append(
                "Prior report's watched catalysts: "
                + "; ".join(str(c)[:120] for c in _prior_catalysts[:8]))
        _catalyst_block = "\n".join(_catalyst_bits) or "No catalyst context."

        # Research↔books divergence flags (C6 checks incl. B2 currency
        # mislabel) — structured signals the rationale must not contradict.
        _divs = (state["data"].get("research_financial_divergences") or {}).get(ticker) or {}
        _div_lines: list[str] = []
        if isinstance(_divs, dict):
            for _k, _v in list(_divs.items())[:6]:
                if isinstance(_v, dict):
                    _div_lines.append(f"{_k}: {_v.get('note') or _v}")
                else:
                    _div_lines.append(f"{_k}: {_v}")
        _div_block = ("\n".join(_div_lines)[:800]
                      if _div_lines else "No research↔books divergences flagged.")

        # ── M1 recency: prior report recap + freshness delta ────────────────
        # Continuity with the last report on this ticker (if any) so the PM
        # can explicitly upgrade/downgrade vs the prior call instead of
        # deciding from amnesia. Absent on first-ever runs.
        if _prior_recap:
            _pr_bits = [
                f"Prior report ({str(_prior_recap.get('run_at') or '')[:10]}, "
                f"{_prior_recap.get('age_days', 0):.1f}d old): "
                f"{_prior_recap.get('final_action') or 'N/A'}"
            ]
            _pr_json = _prior_recap.get("recap_json") or {}
            if _pr_json.get("price_target"):
                _pr_bits.append(f"| prior PT {_pr_json['price_target']}")
            if _prior_recap.get("price_at_run"):
                _pr_bits.append(f"@ ${_prior_recap['price_at_run']}")
            _prior_block = " ".join(_pr_bits)
            _thesis = (_prior_recap.get("recap_text") or "").strip()
            if _thesis:
                _prior_block += f"\nPrior thesis: {_thesis[:400]}"
            if _delta:
                _mat = _delta.get("material")
                if _mat is None:
                    _prior_block += "\nSince then: freshness check unavailable."
                elif _mat:
                    _evs = "; ".join(
                        (e.get("headline") or "")[:80]
                        for e in (_delta.get("events") or [])[:3]
                    )
                    _prior_block += (
                        f"\nSince then: MATERIAL change — {_evs}. "
                        f"{(_delta.get('verdict') or '')[:200]}"
                    )
                else:
                    _prior_block += (
                        "\nSince then: no material change — prior report "
                        "still current."
                    )
        else:
            _prior_block = "No prior report on this ticker (first run)."

        # ── B3: flip-justification backstop ──────────────────────────────────
        # Reversing the prior report's direction must cite material new
        # evidence. The LLM is told to justify any flip; the deterministic
        # backstop appends a visible flag when a flip happens WITHOUT a
        # material freshness delta (material None = check unavailable and
        # material False = no material change both flag). No sizing change —
        # the flag is the disclosure.
        _prior_action = str(_prior_recap.get("final_action") or "").upper()
        _is_flip = (
            (_prior_action == "BUY" and action in ("SELL", "SHORT"))
            or (_prior_action in ("SELL", "SHORT") and action == "BUY")
        )
        _flip_flag = ""
        if _is_flip:
            _prior_block += (
                "\nNOTE: This action REVERSES the prior report's call. Your "
                "rationale MUST cite the material new evidence that justifies "
                "the flip."
            )
            if (_delta.get("material") if _delta else None) is not True:
                _flip_flag = (
                    f"⚠ flipped from {_prior_action} without material fresh news"
                )
                _existing_flag = state["data"].setdefault(
                    "consistency_flags", {}).get(ticker, "")
                state["data"]["consistency_flags"][ticker] = (
                    (_existing_flag + " | " if _existing_flag else "")
                    + _flip_flag
                )

        # Owner, 2026-11-25: the change since the prior report, decomposed on the target
        # rule. It is the only explanation of a change the writer may give, and the
        # post-check below holds the published prose to it.
        _dr_t = (state["data"].get("dcf_range") or {}).get(ticker) or {}
        _bridge_t = _dr_t.get("pt_bridge") or {}
        _sym_ca = {"USD": "US$", "SGD": "S$", "HKD": "HK$", "CNY": "RMB", "EUR": "€", "GBP": "£",
                   "JPY": "¥", "AUD": "A$", "INR": "₹"}.get(
            str(_dr_t.get("reported_currency") or state["data"].get("reported_currency") or "USD").upper(), "$")
        try:
            from src.agents.pm.reader_text import build_change_attribution as _bca
            _change_attr = _bca(
                _prior_recap, spot=current_price, blended_iv=recon.get("blended_iv"),
                capture=_bridge_t.get("capture"), target=price_target,
                rating_label=(research_view or {}).get("rating_label") or action,
                capture_reason=str(_bridge_t.get("capture_reason") or ""), sym=_sym_ca,
                material_update=_material_update_for_report(state, ticker, _delta),
                rating_cause=_rating_cause(research_view),
                carry=(_bridge_t.get("carry") or {}).get("factor"))
        except Exception:                                  # noqa: BLE001
            _change_attr = None
        # Owner, 2026-11-27: the material-news sentence is shown with the rating (web,
        # mobile and PDF) and is a disclosure the writer sees.
        from src.agents.pm.reader_text import material_update_sentence as _mus
        _mu_sentence = _mus(_material_update_for_report(state, ticker, _delta), _sym_ca)
        if _mu_sentence and research_view is not None and research_view.get("research_rating") != "UNRATED":
            research_view["material_update"] = {
                "status": (_material_update_for_report(state, ticker, _delta) or {}).get("status"),
                "sentence": _mu_sentence}
            if not research_view.get("material_unreflected"):
                research_view["compliance"]["notes"].append(_mu_sentence)
        _change_block = (_change_attr or {}).get("prompt_block") or "Change since the prior report: not available."

        # LLM writes the rationale as numbered thesis themes (Tier 2.7
        # thesis-density rule — see _PM_RATIONALE_SYSTEM_PROMPT).
        _upside_str = (f"{_upside_iv:+.1f}%"
                       if isinstance(_upside_iv, (int, float)) else "n/a")
        # Bank names get the profile addendum appended to the house
        # rules, so the thesis is written in bank primitives rather
        # than the generic growth/margin frame.
        _profile_for_prompt = (
            (state["data"].get("profile_names") or {}).get(ticker)
            or state["data"].get("profile_name")
            or ""
        )
        # Owner, 2026-09-27: the write-up is industry-specific. The profile's report
        # family selects the desk rules and vocabulary (src/agents/pm/industry_pm.py);
        # the bank addendum that used to hang off "Bank" in the profile name is the
        # Banks family entry there. Every family carries the fidelity rule.
        _system_prompt = _PM_RATIONALE_SYSTEM_PROMPT
        try:
            from src.data.report_families import report_family_for as _rff
            from src.agents.pm.industry_pm import family_addendum as _fam_add
            _family = _rff(_profile_for_prompt)
            _system_prompt = _system_prompt + _fam_add(_family)
        except Exception:                                  # noqa: BLE001
            _family = None
            if ("Bank" in _profile_for_prompt
                    or _profile_for_prompt in {"Bank / Lending Institution", "Mortgage/GSE"}):
                _system_prompt = _system_prompt + _PM_BANK_RATIONALE_ADDENDUM

        template = ChatPromptTemplate.from_messages([
            ("system", _system_prompt),
            ("human", (
                "Ticker: {ticker} | Action: {action} | Size: {size_pct:.1%}\n"
                "IV-band upside: {upside_iv} | Qualitative conviction: {conviction:.2f} | Trap: {trap}\n"
                "{macro_line}\n"
                "{rating_block}\n"
                "Quantitative anchors:\n{quant_block}\n"
                "Forward estimates (management guidance, earnings release → house estimates):\n{forward_block}\n"
                "Catalyst continuity:\n{catalyst_block}\n"
                "Research vs books checks:\n{div_block}\n"
                "Base scenario: {base_assumptions}\n"
                "Deposited analyst thesis (a view to weigh, not to adopt):\n"
                "{analyst_thesis}\n"
                "Research digest (qualitative):\n{digest}\n"
                "Prior report context:\n{prior_block}\n"
                "{change_block}\n\n"
                "Output:\n"
                '{{\n'
                '  "action": "{action}",\n'
                '  "position_size_pct": {size_pct},\n'
                '  "entry_range": [float, float],\n'
                '  "stop_loss": {stop_loss},\n'
                '  "price_target": {price_target},\n'
                '  "time_horizon": "short"|"medium"|"long",\n'
                '  "headline": "<one line, at most 18 words, with a figure>",\n'
                '  "rationale": "1. ...\\n2. ...\\n3. ..."\n'
                "}}"
            )),
        ])

        prompt = template.invoke({
            "ticker": ticker,
            "action": action,
            "size_pct": size_pct,
            "upside_iv": _upside_str,
            "conviction": conviction,
            "trap": trap_verdict,
            "macro_line": _macro_line,
            "rating_block": _rating_block_text(research_view),
            "quant_block": _quant_block,
            "forward_block": _forward_estimates_block(ticker, state),
            "analyst_thesis": _analyst_thesis_block(ticker),
            "catalyst_block": _catalyst_block,
            "div_block": _div_block,
            "base_assumptions": _base_assumptions,
            "digest": _digest,
            "prior_block": _prior_block,
            "change_block": _change_block,
            "stop_loss": stop_loss,
            "price_target": price_target,
        })
        try:
            _inputs_text = "\n".join(str(getattr(m, "content", m)) for m in prompt.to_messages())
        except Exception:                                  # noqa: BLE001
            _inputs_text = ""

        decision: AdvancedPortfolioDecision = call_llm(
            prompt=prompt,
            pydantic_model=AdvancedPortfolioDecision,
            agent_name=agent_id,
            state=state,
            default_factory=lambda: AdvancedPortfolioDecision(
                action=action,
                position_size_pct=size_pct,
                entry_range=[current_price * 0.98, current_price * 1.02],
                stop_loss=stop_loss,
                price_target=price_target,
                time_horizon="medium",
                rationale="Default decision due to LLM failure.",
                headline="",
            ),
        )

        d = decision.model_dump()
        # Owner, 2026-09-27: every number in the thesis must be in the inputs the
        # writer was given. One retry naming the offenders, then the sentences
        # that still carry them are removed before publication. The verdict is
        # kept on the decision for the report and the ledger.
        try:
            from src.agents.pm.industry_pm import number_guard as _ng, strip_offending as _strip, retry_instruction as _retry_txt
            _verdict = _ng(d.get("rationale") or "", _inputs_text)
            _retried = False
            if not _verdict["ok"] and _inputs_text:
                from langchain_core.messages import HumanMessage as _HM
                _retried = True
                _decision2 = call_llm(
                    prompt=prompt.to_messages() + [_HM(content=_retry_txt(_verdict))],
                    pydantic_model=AdvancedPortfolioDecision, agent_name=agent_id, state=state,
                    default_factory=lambda: decision)
                _d2 = _decision2.model_dump()
                _v2 = _ng(_d2.get("rationale") or "", _inputs_text)
                if len(_v2["offending_numbers"]) <= len(_verdict["offending_numbers"]):
                    d, _verdict = _d2, _v2
            _removed = list(_verdict.get("offending_sentences") or [])
            if not _verdict["ok"]:
                d["rationale"] = _strip(d.get("rationale") or "", _verdict)
            d["rationale_fidelity"] = {"checked": _verdict.get("checked"), "offending_numbers": _verdict.get("offending_numbers"),
                                       "removed_sentences": _removed, "retried": _retried, "family": _family}
            from src.agents.pm.industry_pm import skeleton_check as _sk_check
            d["rationale_fidelity"]["skeleton"] = _sk_check(d.get("rationale") or "", _family)
        except Exception:                                  # noqa: BLE001
            pass
        # Owner, 2026-10-03: 300 words, and a quantified one-line headline of at most 18 words.
        try:
            d = _enforce_pm_length(d, _inputs_text)
        except Exception:                                  # noqa: BLE001
            d.setdefault("headline", "")
        # Owner, 2026-09-27: when the momentum signals run against the rating, say so in
        # one computed sentence; the reader sees which call the page is asking them to act on.
        try:
            from src.agents.pm.industry_pm import signals_reconciliation as _recon
            _sd = state["data"]
            d["signals_reconciliation"] = _recon(
                action, (research_view or {}).get("rating_label"),
                ((_sd.get("news_sentiment") or {}).get(ticker) or {}).get("signal"),
                ((_sd.get("analyst_revisions") or {}).get(ticker) or {}).get("revision_direction"),
                ((_sd.get("insider_activity") or {}).get(ticker) or {}).get("signal"))
        except Exception:                                  # noqa: BLE001
            d["signals_reconciliation"] = None
        # Pin deterministic values — the LLM sometimes misinterprets the
        # position_size_pct format (e.g. returns 7.5 instead of 0.075).
        # Python-computed values always win over LLM interpretation.
        d["action"] = action
        d["position_size_pct"] = size_pct
        d["stop_loss"] = stop_loss
        d["price_target"] = price_target
        # Reports lead with the rating; `action` stays the executable
        # instruction for everything that trades, logs or scores.
        d["research_rating"] = research_view["research_rating"] if research_view else None
        d["rating_label"] = research_view["rating_label"] if research_view else None
        d["research_view"] = research_view

        # ── Unrated / Pre-Revenue: the LAST word on this decision ─────────────
        # Owner, 2026-09-21. Applied here rather than threaded through the band,
        # the gates, the conviction multiplier and the target fallback chain,
        # because every one of those can still produce a number: the chain above
        # falls from the 12m target to the scenario's expected value to a
        # bull/bear fair value, and would print an LLM illustration as a target.
        _rs = ((state["data"].get("dcf_range") or {}).get(ticker) or {}).get("rating_state") or {}
        _is_unrated = _rs.get("state") == "unrated"
        if _is_unrated:
            from src.decisions.ratings import build_unrated_view
            research_view = build_unrated_view(_rs, price=current_price or None,
                                               price_as_of=scenario.get("price_as_of"))
            size_pct = 0.0
            d["action"] = "HOLD"
            d["position_size_pct"] = 0.0
            d["stop_loss"] = None
            d["price_target"] = None
            d["entry_range"] = None
            d["research_rating"] = research_view["research_rating"]
            d["rating_label"] = research_view["rating_label"]
            d["research_view"] = research_view

        # Entry range is the one actionable field still left to the LLM, and
        # it is emitted without the spot price being in the prompt at all
        # (now fixed in _quant_block_text). A live MU run returned
        # [94.5, 98.5] against a spot of US$932.86 — a tradeable instruction
        # off by an order of magnitude, shown next to a US$1,026 stop. Anything
        # implausibly far from spot is replaced with a band around spot rather
        # than published.
        try:
            _er = d.get("entry_range")
            _ok = (
                isinstance(_er, (list, tuple)) and len(_er) == 2
                and all(isinstance(x, (int, float)) and x > 0 for x in _er)
                and current_price and current_price > 0
                and 0.75 <= (min(_er) / current_price) <= 1.25
                and 0.75 <= (max(_er) / current_price) <= 1.25
            )
            if not _ok:
                d["entry_range"] = [
                    round(current_price * 0.98, 2), round(current_price * 1.02, 2),
                ]
                state["data"].setdefault("consistency_flags", {})[ticker] = (
                    (state["data"].get("consistency_flags", {}).get(ticker, "")
                     + " | " if state["data"].get("consistency_flags", {}).get(ticker) else "")
                    + f"entry_range {_er} implausible vs spot "
                      f"{current_price:.2f} — replaced with a band around spot"
                )
        except Exception:
            pass

        # ── Stage 2: restyle the prose ────────────────────────────────────
        # The call above reasons AND writes, and its own prompt mandates
        # numbered themes carrying two figures apiece — which is why the
        # rationale reads like a checklist however good the thinking is.
        # This pass rewrites the prose only, against register borrowed from
        # deposited notes on comparable companies. It cannot touch the
        # decision (already pinned above) and is rejected outright if it
        # introduces a figure the draft did not contain.
        try:
            from src.agents.pm_stylist import restyle_rationale
            _styled, _style_audit = restyle_rationale(
                ticker, d.get("rationale") or "", state, agent_id,
                note_type="estimate-revision" if _prior_block.strip() else None,
            )
            d["rationale"] = _styled
            state["data"].setdefault("style_audit", {})[ticker] = _style_audit
            # Owner, 2026-10-03: the stylist rewrites the prose, so the 300-word cap is held
            # again on what it returned (prod MOH 2026-10-03: 297 words in, 439 out).
            try:
                d = _enforce_pm_length(d, _inputs_text)
            except Exception:                              # noqa: BLE001
                pass
        except Exception as _exc:
            state["data"].setdefault("style_audit", {})[ticker] = (
                f"stylist skipped ({type(_exc).__name__})"
            )

        # Owner, 2026-11-25 (CFA audit): the published prose is held to the computed change
        # attribution, the unit rules and the banned-words list; the risks to the rating
        # are computed and published as their own field.
        try:
            d = _finalise_reader_text(d, _change_attr, _inputs_text)
        except Exception:                                  # noqa: BLE001
            pass
        try:
            from src.agents.pm.reader_text import build_risks_to_rating as _brr
            d["risks_to_rating"] = _brr(
                rating_label=(research_view or {}).get("rating_label"), spot=current_price,
                target=d.get("price_target"), view=research_view, pt_bridge=_bridge_t,
                scenario=scenario, trap=trap, sym=_sym_ca,
                balance_sheet_line=((state["data"].get("risk_metrics") or {}).get(ticker) or {}).get("risk_line"),
            ) if not _is_unrated else []
        except Exception:                                  # noqa: BLE001
            d["risks_to_rating"] = []
        try:
            from src.utils.llm import get_agent_model_config as _gamc
            d["writer_model"] = _gamc(state, agent_id)[0]
        except Exception:                                  # noqa: BLE001
            d["writer_model"] = None

        # ── M2 D3 payload: what the decision was made from ─────────────────
        # Rendered by the frontend "Decision inputs" card (both render
        # paths) and persisted through web_runs.full_result_json.
        _vgpm_t = (state["data"].get("vgpm") or {}).get(ticker) or {}
        # Analyst review 2026-12-09 (rating vs bands): the report showed two "long-run" calls on two rules -- the
        # research view's structural rating (intrinsic value x carry, TSR vs the benchmark +/-500 bps) and this
        # card's band (upside to blended IV, +15% / -10% / -20%). They disagreed (03690.HK: band SHORT, structural
        # Underweight, both labelled the long-run view; MELI: band BUY at +134% beside a structural rating that
        # need not match). One rule now: when a rating is published the card's band IS the structural rating,
        # mapped to its action. The IV ladder still decides the action only on the no-target path, and its
        # reading is kept on record as `iv_ladder_action`.
        _band_shown, _band_canonical = _band, False
        if isinstance(research_view, dict) and research_view.get("structural_rating") and not _is_unrated:
            try:
                from src.decisions.ratings import to_action as _to_action
                _band_shown, _band_canonical = _to_action(research_view["structural_rating"]).value, True
            except (KeyError, ValueError):
                _band_shown = _band
        d["decision_inputs"] = {
            "quantitative": {
                "band_action": _band_shown,
                "band_rule": ("structural rating: intrinsic value carried 12 months, TSR vs the benchmark +/-500 bps"
                              if _band_canonical else "upside to blended intrinsic value: +15% / -10% / -20%"),
                "iv_ladder_action": _band,
                # The executed decision and its rating, beside the band. The
                # card showed only the band, so 09988.HK read "BUY" above a
                # SELL decision (band on IV, decision on 12m TSR).
                "trade_action": (research_view or {}).get("trade_action")
                                if isinstance(research_view, dict) else None,
                "research_rating": (research_view or {}).get("rating_label")
                                   if isinstance(research_view, dict) else None,
                "rating_basis": ("unrated" if _is_unrated
                                 else "tsr_vs_benchmark" if research_view
                                 else "intrinsic_value_band"),
                # An unrated name has no anchor: the LLM scenario's expected value
                # is an illustration, and publishing it here would put a number
                # back beside a rating that says there is none.
                "upside_to_iv_pct": None if _is_unrated else _upside_iv,
                "blended_iv": None if _is_unrated else recon.get("blended_iv"),
                "expected_value": None if _is_unrated else (expected_value or None),
                "price_target_12m": None if _is_unrated else scenario.get("12m_price_target"),
                "ev_upside_pct": None if _is_unrated else ev_upside,
                "vgpm_grades": {
                    dim: (_vgpm_t.get(dim) or {}).get("grade")
                    for dim in ("valuation", "growth", "profitability", "momentum")
                },
                "power_law_score": power_score,
                "trap_verdict": trap_verdict,
            },
            "qualitative": {
                "research_tier": state["data"].get("research_tier"),
                "digest_chars": len(_digest),
                "delta_material": _delta.get("material") if _delta else None,
                "regulatory_watch": _reg_hits,
                "prior_catalysts": [str(c)[:120] for c in _prior_catalysts[:8]],
            },
            "gates": (_gate_notes + ([_band_flag] if _band_flag else [])),
            "conviction": {"value": conviction, "notes": _conv_notes},
        }

        # B3: make the flip backstop visible in the report itself — append the
        # flag to the rationale so it renders wherever the rationale renders.
        if _flip_flag:
            d["rationale"] = ((d.get("rationale") or "").rstrip()
                              + f"\n{_flip_flag}")
        # Anchor-citation enforcement (lightweight): a rationale with no
        # numbers at all cites no quantitative anchor — flag it.
        if not any(ch.isdigit() for ch in (d.get("rationale") or "")):
            _existing_flag = state["data"].setdefault(
                "consistency_flags", {}).get(ticker, "")
            state["data"]["consistency_flags"][ticker] = (
                (_existing_flag + " | " if _existing_flag else "")
                + "⚠ rationale cites no quantitative anchor")
        # Compatibility shims so print_trading_output() works with either pipeline
        d.setdefault("confidence", round(size_pct * 100, 1))
        d.setdefault("reasoning", d.get("rationale", ""))
        d.setdefault("quantity", 0)
        decisions[ticker] = d

    message = HumanMessage(
        content=json.dumps(decisions),
        name=agent_id,
    )

    return {
        "messages": state["messages"] + [message],
        "data": state["data"],
        "decisions": decisions,
    }
