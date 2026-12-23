"""
Phase 3.5 — Deep Research Agent

Three-tier search strategy (each tier falls through to the next on any failure):

  Tier 1 — Anthropic native web search (web_search_20250305)
    Claude calls Anthropic's built-in search tool (beta header required).
    Best quality: live sources, current prices, recent filings.

  Tier 2 — Tavily agentic loop (TAVILY_API_KEY required)
    Claude drives an iterative search loop; each query executed via TavilyClient.
    Good quality: live web, but client-side execution.

  Tier 3 — Knowledge-only (no external keys required)
    Claude writes the Section 2 report from training knowledge (≤ early 2025).
    Always works as long as ANTHROPIC_API_KEY is valid.  This is the pre-Aug 2025
    baseline that produced the original 230-line report.

Fallback chain:
  Tier 1 fails → Tier 2 (if TAVILY_API_KEY set) → Tier 3
  Tier 1 fails + no Tavily key              → Tier 3
  All three fail                            → deep_research = "" (pipeline continues on financials only)
"""

from __future__ import annotations

import json
import logging
import os
import re
import time
from datetime import datetime

import anthropic

from src.graph.state import AgentState
from src.utils.progress import progress
# Per-run LLM cost metering: carries the run's meter (only) into this module's bare executor workers.
from src.llm.cost_meter import bind as _cost_meter_bind
from src.utils.company_name import fetch_company_name as _fetch_company_name
# M2 A3: marker identifying the freshness addendum appended to reused
# research text — cut before section parsing so the C2 extractor hash
# stays stable (single source of truth lives in run_archive).
from src.memory.run_archive import LATEST_DEV_ADDENDUM_MARKER


logger = logging.getLogger(__name__)


def _call_llm_with_rate_retry(
    sdk_client,
    *,
    extractor_name: str,
    ticker: str = "",
    max_retries: int = 5,
    base_backoff: float = 3.0,
    max_wait: float = 60.0,
    **create_kwargs,
):
    """Wrapper around sdk_client.messages.create() with DashScope rate-limit retry.

    Qwen via DashScope returns HTTP 403 with message "Rate limit exceeded"
    when the account hits its TPM/RPM ceiling — instead of the standard
    HTTP 429. The Anthropic SDK's built-in max_retries only retries on
    408/409/429/500+ so 403 RateLimit errors fall through silently, the
    extractor's except-catch returns {}, and the user sees empty KPIs.

    Defaults (v2 — 2026-04-24):
      max_retries=5, base_backoff=3.0, max_wait=60.0
      Budget (worst case): 3 + 6 + 12 + 24 + 48 = 93s
      Cap per wait: 60s (so 48s → 48s, no cap yet)

    Features:
      * Catches any exception whose message matches rate-limit / quota /
        throttle — covers both anthropic SDK (PermissionDeniedError) and
        openai SDK (RateLimitError, PermissionDeniedError) errors.
      * Respects HTTP Retry-After header when the exception carries an
        upstream response object. Respects server's guidance OR uses
        our computed backoff — whichever is larger (so we don't hammer
        sooner than the server requested).
      * Exponential backoff: 3s → 6s → 12s → 24s → 48s (capped at max_wait).

    All other exceptions propagate immediately — auth errors, bad request,
    server errors handled by SDK's own retry mechanism.

    Usage: drop-in replacement for sdk_client.messages.create(**kwargs).
    Same return type.
    """
    import time as _time

    from src.utils.llm_retry import (
        KIND_TIMEOUT,
        classify_llm_error,
        compute_backoff,
        retry_after_from,
    )

    last_exc = None
    for attempt in range(max_retries + 1):
        try:
            return sdk_client.messages.create(**_apply_thinking_policy(create_kwargs))
        except Exception as exc:
            retryable, kind = classify_llm_error(exc)
            if not retryable:
                # Not retryable — propagate (auth errors, bad request, etc.)
                raise
            last_exc = exc
            if attempt == max_retries:
                # Exhausted retries — propagate
                print(
                    f"  [llm_rate_retry] {extractor_name}{' ' + ticker if ticker else ''} "
                    f"exhausted {max_retries} retries: {type(exc).__name__}: {str(exc)[:200]}"
                )
                raise

            # Exponential backoff
            computed_wait = compute_backoff(attempt, base=base_backoff, cap=max_wait)

            # Respect server's Retry-After if present (openai SDK exposes
            # this on APIStatusError.response.headers; anthropic SDK has
            # it on BadRequestError.response too but naming varies)
            retry_after_seconds = retry_after_from(exc)

            if retry_after_seconds is not None:
                # Take the larger of (server guidance, our backoff) — we
                # never hammer sooner than the server requested, but we
                # also never wait less than our minimum backoff.
                wait = max(retry_after_seconds, computed_wait)
                wait_source = f"Retry-After={retry_after_seconds:.0f}s"
            else:
                wait = computed_wait
                wait_source = "exponential"

            failure_kind = "timeout" if kind == KIND_TIMEOUT else "rate-limited"
            print(
                f"  [llm_rate_retry] {extractor_name}{' ' + ticker if ticker else ''} "
                f"{failure_kind} (attempt {attempt + 1}/{max_retries + 1}), "
                f"sleeping {wait:.0f}s [{wait_source}]..."
            )
            _time.sleep(wait)
    # Should never reach here, but mypy comfort
    if last_exc:
        raise last_exc
    raise RuntimeError("Unreachable: exited retry loop without result or exception")


def _parse_llm_json(raw: str, extractor_name: str = "") -> dict | list | None:
    """Robust JSON parser for LLM extractor responses.

    The previous approach was `json.loads(raw.strip())` with only ```-fence
    stripping. This broke silently when Qwen / Claude added any of:

    1. Preamble text  : "Here's the extraction:\n{...}"
    2. Postamble text : "{...}\n\nNote: all figures approximate."
    3. Mixed fences   : "Some text\n```json\n{...}\n```\nExplanation..."
    4. Trailing junk  : "{...}\n<end_of_turn>"

    All of these raised JSONDecodeError → caught by `except Exception: return {}`
    in each extractor → user saw empty KPI tiles + empty commentary cards
    despite Qwen having produced well-formed data in Section 2F.

    Observed on DDOG (Growth SaaS, Qwen 3.6-plus via DashScope): full 2F with
    NRR 120%, Rule of 40 57%, Magic Number 0.61, CAC Payback 14-16mo all
    present in text but saas_metrics came back as {} because Qwen added
    a 3-line preamble before the JSON.

    Strategy (most-specific → most-permissive):
      1. Try raw as-is after trimming whitespace.
      2. Strip surrounding ```fences``` (any language tag).
      3. Find first { ... last } (for objects) or first [ ... last ] (for arrays)
         and parse that substring.
      4. Return None on all failures — caller decides whether to return empty
         dict / empty list / default.

    Returns dict or list on success, None on failure. Logs a truncated preview
    to stdout so Railway shows which extractors are losing data and why.
    """
    if not raw or not isinstance(raw, str):
        return None
    text = raw.strip()

    # Strategy 1 — try as-is (fast path for compliant responses)
    try:
        return json.loads(text)
    except (json.JSONDecodeError, ValueError):
        pass

    # Strategy 2 — strip triple-backtick fences
    stripped = text
    if stripped.startswith("```"):
        stripped = re.sub(r"^```[a-zA-Z]*\n?", "", stripped)
    if stripped.endswith("```"):
        stripped = re.sub(r"\n?```$", "", stripped)
    stripped = stripped.strip()
    if stripped != text:
        try:
            return json.loads(stripped)
        except (json.JSONDecodeError, ValueError):
            pass

    # Strategy 3a — substring between first { and last } (object case)
    first_brace = text.find("{")
    last_brace  = text.rfind("}")
    if first_brace != -1 and last_brace > first_brace:
        candidate = text[first_brace : last_brace + 1]
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except (json.JSONDecodeError, ValueError):
            pass

    # Strategy 3b — substring between first [ and last ] (array case)
    first_brack = text.find("[")
    last_brack  = text.rfind("]")
    if first_brack != -1 and last_brack > first_brack:
        # Only prefer array when brackets come before any braces (else it's a
        # nested array inside an object that failed 3a already).
        if first_brace == -1 or first_brack < first_brace:
            candidate = text[first_brack : last_brack + 1]
            try:
                parsed = json.loads(candidate)
                if isinstance(parsed, list):
                    return parsed
            except (json.JSONDecodeError, ValueError):
                pass

    # All strategies failed — log truncated preview for ops visibility
    _preview = text[:300].replace("\n", " | ")
    print(
        f"  [llm_json_parse] {extractor_name or 'extractor'} failed to parse "
        f"(len={len(text)}): {_preview}..."
    )
    return None


MAX_SEARCHES     = 10     # searches for both Tier 1 (max_uses) and Tier 2 (loop cap)
MAX_RESULTS      = 5      # Tavily results per query
# max_tokens controls OUTPUT tokens (the generated response), not the context window.
# The Anthropic API ceiling for claude-sonnet-4-6 is 64,000 output tokens.
# Setting this at the model ceiling ensures the synthesis pass never gets cut off
# mid-report due to a token budget exhaustion.
MAX_TOKENS       = 64000
# Root cause of Tier 1 → Tier 2 dropout:
# The system prompt requires ≥8 web searches before synthesis. Each search is
# executed server-side by Anthropic and takes 15–30 s. 10 searches + synthesis
# = 3–6 minutes, which regularly exceeded the previous 300 s (5 min) limit.
# anthropic.APITimeoutError was raised after the searches completed (tokens
# consumed) but before synthesis finished → caught by except → fell to Tavily.
# 720 s (12 min) gives comfortable headroom for 10 searches + full synthesis.
CLIENT_TIMEOUT   = 720.0

# Application-level Tier 1 retry settings.
# APIConnectionError / APITimeoutError are transient — retry before falling to Tier 2.
# Non-retryable errors (AuthenticationError, BadRequestError) bypass immediately.
_T1_MAX_RETRIES = 2     # extra attempts beyond the first before giving up on Tier 1
_T1_RETRY_WAIT  = 20.0  # seconds to wait between Tier 1 attempts

# ── Archive-first cache constants ─────────────────────────────────────────────
# If a live-search run for this ticker exists in run_archive.db and is newer
# than _FRESH_DAYS, skip or reduce the search pass.
_FRESH_DAYS          = 14   # reuse window (days); runs older than this → full fresh search
_CACHE_NO_DELTA_DAYS = 3.0  # age below which zero searches are needed (cache inject only)
_DELTA_MAX_SEARCHES  = 4    # searches in delta pass (vs 12 full)
# Age < 3d  → pure cache (0 searches)
# Age 3–14d → delta path: 4 targeted web searches since last run date
#              + Phase 2.5 news_sentiment injected as "recent_news" section via LLM synthesis
# Age > 14d → full fresh search (12 searches)

# ── Fast path (L1): reuse archived research at ANY content age ───────────────
# When enabled (the default), any qualifying archive hit takes the pure-cache
# branch — 0 research searches; the phase-2_9 freshness search carries the
# recency signal into the LATEST DEVELOPMENTS addendum instead. First-ever
# tickers (no archive hit) still get the full research pass.
# Kill switch RESEARCH_FORCE_REUSE=false restores the M2 age tiers above.
def _force_reuse_enabled() -> bool:
    return os.environ.get(
        "RESEARCH_FORCE_REUSE", "true").strip().lower() not in (
        "0", "false", "no", "off", "")


def _research_max_age_days() -> int:
    """D2: the oldest archived research a run may reuse. Beyond it, full fresh research."""
    try:
        v = int(float(os.environ.get("RESEARCH_MAX_AGE_DAYS", "90")))
        return v if v > 0 else 90
    except (TypeError, ValueError):
        return 90


def _is_pure_cache_hit(age_days: float, force_reuse: bool | None = None) -> bool:
    """Archive-gate branch decision for one cached result. `force_reuse=None`
    reads the kill switch; pass explicit True/False in tests."""
    if force_reuse is None:
        force_reuse = _force_reuse_enabled()
    return force_reuse or age_days < _CACHE_NO_DELTA_DAYS


def _fast_tier_model(standard_model: str, qwen_routed: bool) -> str:
    """L4: fast-tier override for display-guarded LLM calls (citation rebuild).

    FAST_TIER_MODEL=<name> picks the model; FAST_TIER_MODEL=false restores the
    standard model; unset defaults to the recap fast tier. Only applied when
    the run is Qwen-routed (base_url set) — the fast tier is a DashScope model
    and would 404 on a pure Anthropic endpoint."""
    if not qwen_routed:
        return standard_model
    _v = os.environ.get("FAST_TIER_MODEL", "").strip()
    if _v.lower() in ("0", "false", "no", "off"):
        return standard_model
    if _v:
        return _v
    try:
        from src.memory.report_recap import RECAP_MODEL_NAME
        return RECAP_MODEL_NAME
    except Exception:
        return standard_model


# ── R2: one-search delta routing ──────────────────────────────────────────────
# Phase 2_9 (freshness.py) already ran THE one web search for this ticker and
# classified materiality. In one_search mode the 3–14d window consumes that
# verdict instead of re-searching:
#   not material → replay the archived sections (0 additional searches)
#   material     → merge-synthesis amends sections from the carried snippets
#   anything else (no verdict, no snippets, legacy mode) → the pre-R2 delta
#   search pass, unchanged.
def _delta_route(age_days: float, freshness_delta: dict | None) -> str:
    """Returns 'replay' | 'one_search' | 'legacy' for a cache-window hit."""
    mode = os.environ.get(
        "DEEP_RESEARCH_DELTA_MODE", "one_search").strip().lower()
    fd = freshness_delta or {}
    mat = fd.get("material")
    if mode == "one_search" and mat is False:
        return "replay"
    if (mode == "one_search" and mat is True
            and str(fd.get("snippets") or "").strip()):
        return "one_search"
    return "legacy"


# ── Material news re-rate (owner, 2026-11-27) ────────────────────────────────
# A rating may not stand on research the freshness check has flagged as out of
# date. Material news routes a reused report through the amend path (sections
# amended, extractors re-run, valuation repriced) even under RESEARCH_FORCE_REUSE.
# MATERIAL_NEWS_AMEND=false restores reuse-with-addendum (the rating then shows
# Under Review instead). Results/guidance news that leaves the estimates
# untouched triggers one targeted search round on the specific events.
_GUIDANCE_EVENT_RE = re.compile(
    r"guidance|outlook|forecast|earnings|results|profit|revenue|margin|dividend|"
    r"payout|ebit|eps|target", re.I)
_EST_RATE_TOL = 0.0005
_EST_EPS_TOL = 0.005


def _material_amend_enabled() -> bool:
    return os.environ.get("MATERIAL_NEWS_AMEND", "true").strip().lower() not in (
        "0", "false", "no", "off", "")


def _is_material(freshness_delta: dict | None) -> bool:
    return (freshness_delta or {}).get("material") is True


def _guidance_event(freshness_delta: dict | None) -> bool:
    """True when the material events are about results or guidance -- news that
    should move the estimates if the amendment captured its figures."""
    fd = freshness_delta or {}
    bits = [str(fd.get("verdict") or "")]
    for e in fd.get("events") or []:
        if isinstance(e, dict):
            bits.append(f"{e.get('headline') or ''} {e.get('relevance') or ''}")
    return bool(_GUIDANCE_EVENT_RE.search(" ".join(bits)))


def _estimate_changes(prior: dict | None, new: dict | None) -> list[dict] | None:
    """Base-case estimate fields that moved between two guidance_estimates blocks.
    None when there is no prior block to compare against (cannot tell)."""
    if not isinstance(prior, dict) or not prior:
        return None
    pb = ((prior.get("estimates") or {}).get("base") or {})
    nb = (((new or {}).get("estimates") or {}).get("base") or {}) if isinstance(new, dict) else {}
    out: list[dict] = []
    for f in _GUIDANCE_RATE_FIELDS + _GUIDANCE_EPS_FIELDS:
        a, b = pb.get(f), nb.get(f)
        if a is None and b is None:
            continue
        if a is None or b is None:
            out.append({"field": f, "prior": a, "new": b})
            continue
        tol = _EST_RATE_TOL if f in _GUIDANCE_RATE_FIELDS else max(abs(a) * _EST_EPS_TOL, 1e-9)
        if abs(b - a) > tol:
            out.append({"field": f, "prior": a, "new": b})
    return out


def _focus_queries(company_display: str, freshness_delta: dict | None,
                   since_date: str, limit: int = 4) -> list[str]:
    """One query per material event, asking for the figures behind it."""
    qs: list[str] = []
    for e in (freshness_delta or {}).get("events") or []:
        if not isinstance(e, dict) or not e.get("headline"):
            continue
        d = str(e.get("date") or "").strip()
        qs.append(f"{company_display} {str(e['headline'])[:120]} {d} exact figures: "
                  f"revenue, EBITDA/EBIT, EPS, dividend, guidance ranges")
        if len(qs) >= limit:
            break
    if not qs:
        qs.append(f"{company_display} latest results and guidance figures since {since_date}")
    return qs


def _synthesize_delta_amendments(client, model: str, *, year: str, since_date: str,
                                 company_display: str, sector: str, today: str,
                                 snippets: str) -> str:
    """Tools-free synthesis of [2X]-tagged amendments from search results."""
    resp = client.messages.create(
        model=model,
        max_tokens=8000,
        system=_build_delta_system(year, since_date, searches_already_run=True),
        messages=[{
            "role": "user",
            "content": (
                f"Company: {company_display}\n"
                f"Sector: {sector}\n"
                f"Base research date: {since_date}\n"
                f"Today: {today}\n\n"
                f"Search results for developments since {since_date}:\n\n{snippets}\n\n"
                f"State every reported figure and guidance range exactly as given "
                f"(units and period). Produce the section-tagged amendments now."
            ),
        }],
    )
    text = "".join(b.text for b in resp.content if hasattr(b, "text")).strip()
    return _strip_narration(text)


def _focus_search_snippets(client, model: str, *, base_url, company_display: str,
                           freshness_delta: dict | None, since_date: str) -> str:
    """The escalation search round: targeted at the flagged events' figures.
    Qwen runs search natively (Responses web_search via qwen_web_search);
    Anthropic runs use the server web_search tool. '' on nothing usable."""
    queries = _focus_queries(company_display, freshness_delta, since_date)
    if base_url:
        return _run_qwen_delta_searches(company_display, since_date, queries=queries)
    resp = client.messages.create(
        model=model,
        max_tokens=6000,
        tools=[{"type": _WEB_SEARCH_TOOL_VERSION, "name": "web_search",
                "max_uses": len(queries)}],
        system=("You retrieve dated, factual equity-research figures. Run one search per "
                "query given, then list every figure found with its date and source name."),
        messages=[{"role": "user", "content": "Queries:\n" + "\n".join(f"- {q}" for q in queries)}],
    )
    return "".join(b.text for b in resp.content if hasattr(b, "text")).strip()


def _material_update_record(status: str, freshness_delta: dict | None, *,
                            route: str | None = None, escalated: bool = False,
                            estimate_changes: list[dict] | None = None,
                            reason: str | None = None) -> dict | None:
    """What this run did with material news. None when there was none.
    status: 'amended' (folded into the research + estimates), 'fresh' (full
    research this run), 'not_reflected' (reused or degraded research)."""
    if not _is_material(freshness_delta):
        return None
    evs = [{"date": str(e.get("date") or "")[:10], "headline": str(e.get("headline") or "")[:160]}
           for e in (freshness_delta.get("events") or []) if isinstance(e, dict) and e.get("headline")][:5]
    out = {"status": status, "events": evs, "route": route, "escalated": escalated,
           "estimate_changes": estimate_changes, "reason": reason}
    if freshness_delta.get("user_development"):
        out["user_development"] = freshness_delta["user_development"]
    return out


def _hash_research_text(text: str) -> str:
    """sha256 of research full text — R2 citation-registry persistence key."""
    import hashlib
    return hashlib.sha256((text or "").encode("utf-8", "ignore")).hexdigest()


def _citation_persist_enabled() -> bool:
    return os.environ.get(
        "CITATION_REGISTRY_PERSIST", "true").strip().lower() not in (
        "0", "false", "no", "off", "")

# ── Section 2F sector-specific prompt overlays ────────────────────────────────
# Append-only mechanism: the overlay text is INSERTED INSIDE Section 2F (between
# sub-points 2F.5 "data sources" and 2F.6 "management guidance") so the generic
# anchor / leading / margin / risk / sources / guidance scaffold still applies.
# Sub-profile keys win over sector keys; missing keys → "" → no append → exact
# legacy behavior. Populated incrementally as we ship sector extractors that
# need hard-to-surface metrics that the generic 2F won't reliably produce.
#
# Resolution order in _build_research_system:
#   1. _SECTION_2F_SECTOR_OVERLAYS[profile_name]   (e.g. "Insurance", "Money Center Bank")
#   2. _SECTION_2F_SECTOR_OVERLAYS[sector]         (e.g. "Financials", "Tech")
#   3. ""                                           (no append — legacy generic 2F)
_SECTION_2F_SECTOR_OVERLAYS: dict[str, str] = {
    # ── Migration to SECTOR_KPI_FRAMEWORK (PR #1) ─────────────────────────
    # The dict-based overlay mechanism is preserved as a per-sub-profile
    # FALLBACK / OVERRIDE channel for sub-profiles that need handcrafted
    # prompt text. Sub-profiles in src/data/sector_kpi_framework.py take
    # precedence (looked up first by _build_research_system) and have their
    # overlay text auto-rendered from the structured KPI spec.
    #
    # Add an entry here only if you have a one-off prompt block that doesn't
    # fit the structured schema.
}

# web_search_20260209 — generally available (no beta header required).
# Adds dynamic filtering on Opus 4.6 / Sonnet 4.6: Claude writes and executes
# code to filter search result HTML before loading into context, keeping only
# relevant content.  This lowers token consumption and improves accuracy for
# deep financial research.  The previous "web_search_20250305" required the
# anthropic-beta header and emitted "tool_use" blocks; the new version uses
# "server_tool_use" blocks and needs no extra headers.
_WEB_SEARCH_TOOL_VERSION = "web_search_20260209"

# ── Research model policy (owner, 2026-10-03) ─────────────────────────────────
# (i)  The report engine is the DashScope flash tier. The owner named
#      "Qwen3.8-Flash-Next"; the id that resolves on this account is
#      qwen3.8-flash (qwen3.8-flash-next 404s on both DashScope endpoints,
#      checked 2026-10-03). Tier 1 search, synthesis and every extractor run on
#      it unless DEEP_RESEARCH_MODEL / DEEP_RESEARCH_SYNTHESIS_MODEL say otherwise.
# (ii) Thinking is spent where it buys an estimate. qwen3.8-flash THINKS BY
#      DEFAULT on the Anthropic-compatible endpoint: with no thinking parameter
#      and max_tokens=4000 it returned a thinking block only (stop=max_tokens,
#      no text); thinking={"type": "disabled"} answered the same prompt in
#      2.5 s. So every messages.create on a flash-tier model gets thinking OFF
#      unless the caller asks for a budget -- the guidance -> estimates
#      extractor does (GUIDANCE_THINKING_BUDGET), nothing else.
# (iii) DashScope search strategy is per model: qwen3.8-flash rejects "agent"
#      (400 InvalidParameter); under "pro" it answered in 39 s against 104 s
#      (no strategy), 151 s (turbo) and 583 s (max). With enable_thinking off
#      the same search answered in 5 s. DEEP_RESEARCH_SEARCH_STRATEGY and
#      DEEP_RESEARCH_SEARCH_THINKING override.
DEFAULT_RESEARCH_MODEL = "qwen3.8-flash"
_FLASH_TIER_PREFIXES = ("qwen3.8-flash", "qwen3.7-flash")


def _is_flash_tier(model) -> bool:
    return str(model or "").lower().startswith(_FLASH_TIER_PREFIXES)


def _guidance_thinking_budget() -> int:
    try:
        return max(1024, int(os.environ.get("GUIDANCE_THINKING_BUDGET", "6000") or 6000))
    except ValueError:
        return 6000


def _apply_thinking_policy(kwargs: dict) -> dict:
    """messages.create kwargs -> kwargs with the thinking policy applied. Idempotent.

    Flash tier, no `thinking` given      -> thinking disabled (the report engine is fast).
    Flash tier, budget >= max_tokens      -> max_tokens raised so the answer is not truncated.
    Any other model                        -> untouched.
    """
    model = kwargs.get("model")
    if not _is_flash_tier(model):
        return kwargs
    th = kwargs.get("thinking")
    if th is None:
        return {**kwargs, "thinking": {"type": "disabled"}}
    if isinstance(th, dict) and th.get("type") == "enabled":
        try:
            budget = int(th.get("budget_tokens") or 0)
            max_tokens = int(kwargs.get("max_tokens") or 0)
        except (TypeError, ValueError):
            return kwargs
        if budget and max_tokens <= budget:
            return {**kwargs, "max_tokens": budget + 2500}
    return kwargs


def _thinking_for_estimates(model) -> dict:
    """The thinking argument for the guidance -> estimates pass: a budget on Qwen
    (DashScope's Anthropic-compatible endpoint takes budget_tokens; measured on
    qwen3.8-flash and qwen3.6-plus), adaptive on Claude 4.6+."""
    if str(model or "").startswith("claude"):
        return {"type": "adaptive"}
    return {"type": "enabled", "budget_tokens": _guidance_thinking_budget()}


def _with_thinking_policy(client):
    """Wrap client.messages.create so the policy applies to every call made with
    this client -- the synthesis nudges, the delta pass and the citation rebuild
    call messages.create directly, not through _call_llm_with_rate_retry."""
    try:
        _orig = client.messages.create
        if getattr(_orig, "_thinking_policy", False):
            return client

        def _create(*args, **kwargs):
            return _orig(*args, **_apply_thinking_policy(kwargs))

        _create._thinking_policy = True          # type: ignore[attr-defined]
        client.messages.create = _create
    except Exception:  # noqa: BLE001 -- a fake or frozen client keeps its own create
        pass
    return client


def make_sdk_client(api_key, base_url=None, timeout=None, max_retries=4):
    """anthropic.Anthropic(...) with the thinking policy attached. Every client deep
    research builds goes through here."""
    client = anthropic.Anthropic(
        api_key=api_key, base_url=base_url,
        timeout=CLIENT_TIMEOUT if timeout is None else timeout, max_retries=max_retries,
    )
    return _with_thinking_policy(client)


# Report length (owner, 2026-10-03: "can we also reduce the writing output and
# hence latency"). Two levers: the prompt's LENGTH BUDGET (DEEP_RESEARCH_LENGTH=
# compact, the default; "full" restores the long form) and a hard output cap on
# the fast tier. 12,000 output tokens is about 9,000 words, three times the
# compact budget (3,000 words of prose plus the machine-readable blocks and
# REFERENCES), so the cap cuts a runaway, not a good report. Other models keep
# MAX_TOKENS. DEEP_RESEARCH_REPORT_MAX_TOKENS overrides.
_FLASH_REPORT_MAX_TOKENS = 12000


def _report_max_tokens(model) -> int:
    v = os.environ.get("DEEP_RESEARCH_REPORT_MAX_TOKENS", "").strip()
    if v:
        try:
            return max(2000, int(v))
        except ValueError:
            pass
    return _FLASH_REPORT_MAX_TOKENS if _is_flash_tier(model) else MAX_TOKENS


def _report_length_profile() -> str:
    return "full" if os.environ.get("DEEP_RESEARCH_LENGTH", "compact").strip().lower() == "full" else "compact"


_TIER1_MIN_CHARS = 1500


def _tier1_degenerate(text: str) -> bool:
    """A Tier 1 answer that is not a report: a textual tool call, a bare query, or
    far too short to carry sections 2A–2G."""
    t = (text or "").strip()
    if len(t) < _TIER1_MIN_CHARS:
        return True
    head = t[:600]
    return bool(re.search(r"\[TOOL[ _]CALL\]|\"name\":\s*\"web_search\"|<tool_call>", head))


def _qwen_search_strategy(model) -> str:
    """DashScope search_options.search_strategy for the Tier 1 model."""
    v = os.environ.get("DEEP_RESEARCH_SEARCH_STRATEGY", "").strip()
    if v:
        return v
    return "pro" if _is_flash_tier(model) else "agent"


def _qwen_search_extra_body(model) -> dict:
    """extra_body for the Qwen native-search call. The flash tier searches with
    thinking off (objective (i): the report is the fast part; the thinking goes
    to the guidance -> estimates pass). DEEP_RESEARCH_SEARCH_THINKING=on restores
    the model default. qwen3.6-plus keeps its default: enable_thinking and
    enable_search were incompatible on it (comment in the search path)."""
    body = {"enable_search": True, "search_options": {"search_strategy": _qwen_search_strategy(model)}}
    if _is_flash_tier(model) and os.environ.get("DEEP_RESEARCH_SEARCH_THINKING", "off").strip().lower() not in ("on", "1", "true", "yes"):
        body["enable_thinking"] = False
    return body


def _extractor_model(run_model: str | None) -> str:
    """Synthesis + extractor model for a Qwen-routed run (owner, 2026-11-28, D5): the run's own pinned model
    (qwen3.8-flash), so every extractor runs on flash. DEEP_RESEARCH_SYNTHESIS_MODEL no longer overrides it -- a local
    or stale env value silently kept extraction on qwen3.6-plus (64% of one run's cost). EXTRACTOR_MODEL is the
    explicit rollback lever."""
    override = os.environ.get("EXTRACTOR_MODEL", "").strip()
    if override:
        return override
    m = str(run_model or "").strip()
    return m if m.startswith("qwen") else DEFAULT_RESEARCH_MODEL


def _qwen_search_api() -> str:
    """Which DashScope search surface Tier 1 uses: "responses" (default; the
    web_search tool, with search count + sources) or "chat" (enable_search)."""
    v = os.environ.get("QWEN_SEARCH_API", "responses").strip().lower()
    return "chat" if v == "chat" else "responses"


def _responses_search_sources(output, per_call: int = 5) -> tuple[int, list[str], list[dict]]:
    """(n_searches, queries, citations) from a Responses API output list. The
    citations take the Anthropic server-citation shape {url, title, cited_text},
    deduped by URL, so the caller's registry treats both providers alike.
    Only each search's top `per_call` sources are kept: DashScope returns ~20
    per search (U11.SI: 200 over 9 searches, 168 registry rows), Anthropic
    seeds only what it cited.

    Only searches whose output item reports status "completed" are counted
    (and contribute queries/sources): a failed or still-searching call is not
    evidence, and counting it would let a run with zero working searches clear
    the live-search floor."""
    n, queries, cits, seen = 0, [], [], set()
    for item in output or []:
        if getattr(item, "type", "") != "web_search_call":
            continue
        if str(getattr(item, "status", "") or "").lower() != "completed":
            continue
        n += 1
        action = getattr(item, "action", None)
        a = action.model_dump() if hasattr(action, "model_dump") else (action or {})
        queries.extend([q for q in (a.get("queries") or [a.get("query")]) if q])
        for s in (a.get("sources") or [])[:per_call]:
            url = (s or {}).get("url") or ""
            if url and url not in seen:
                seen.add(url)
                cits.append({"url": url, "title": (s or {}).get("title") or "", "cited_text": ""})
    return n, queries, cits


def _responses_report_text(output) -> str:
    """The report: the last assistant message (flash narrates "I'll search..."
    in earlier messages between tool calls). Falls back to every message's text
    when the last one is too short to be the report."""
    msgs = []
    for item in output or []:
        if getattr(item, "type", "") == "message":
            msgs.append("".join(getattr(p, "text", "") or "" for p in (getattr(item, "content", None) or [])))
    if not msgs:
        return ""
    return msgs[-1] if len(msgs[-1]) >= 2000 or len(msgs) == 1 else "\n\n".join(msgs)


def _run_qwen_responses_search(client, model_name: str, system: str, user: str,
                               *, agent_id: str, ticker: str):
    """Tier 1 on DashScope's Responses API with the web_search tool. Returns
    (text, n_searches, citations) or None when the answer is empty/degenerate
    (the caller then falls back to the chat search)."""
    extra = {}
    if _is_flash_tier(model_name) and os.environ.get(
            "DEEP_RESEARCH_SEARCH_THINKING", "off").strip().lower() not in ("on", "1", "true", "yes"):
        extra["enable_thinking"] = False
    progress.update_status(agent_id, ticker, "Tier 1 — Qwen web_search tool (live)...")
    stream = client.responses.create(
        model=model_name,
        instructions=system,
        input=user,
        tools=[{"type": "web_search"}],
        max_tool_calls=MAX_SEARCHES,
        max_output_tokens=_report_max_tokens(model_name),
        extra_body=extra or None,
        stream=True,
    )
    final, chars, last = None, 0, time.time()
    seen_calls: set = set()          # one search = one item_id; "searching" can fire more than once per call
    for ev in stream:
        et = getattr(ev, "type", "")
        if et == "response.web_search_call.searching":
            key = getattr(ev, "item_id", None) or f"idx:{getattr(ev, 'output_index', len(seen_calls))}"
            if key not in seen_calls:
                seen_calls.add(key)
                progress.update_status(agent_id, ticker, f"Web search {len(seen_calls)}...")
            last = time.time()
        elif et == "response.output_item.done":
            # The trail shows what was searched (owner, 2026-12-02): thinking is off on the flash search tier,
            # so the queries are the visible reasoning.
            item = getattr(ev, "item", None)
            if getattr(item, "type", "") == "web_search_call":
                action = getattr(item, "action", None)
                a = action.model_dump() if hasattr(action, "model_dump") else (action or {})
                qs = [q for q in (a.get("queries") or [a.get("query")]) if q] if isinstance(a, dict) else []
                if qs:
                    progress.update_status(agent_id, ticker, f"Searched: {'; '.join(str(q) for q in qs)[:140]}")
                    last = time.time()
        elif et == "response.output_text.delta":
            chars += len(getattr(ev, "delta", "") or "")
            if time.time() - last > 15:
                progress.update_status(agent_id, ticker, f"Writing report ({chars:,} chars so far)...")
                last = time.time()
        elif et in ("response.completed", "response.incomplete"):
            # incomplete = max_output_tokens reached: the report so far is kept
            # (the chat path would have truncated the same way).
            final = getattr(ev, "response", None)
        elif et in ("response.failed", "error"):
            raise RuntimeError(f"Responses stream {et}: {str(getattr(ev, 'response', ev))[:200]}")
    if final is None:
        progress.update_status(agent_id, ticker, "Tier 1 Responses search: stream ended without a response — chat fallback")
        return None
    n, queries, cits = _responses_search_sources(final.output)
    text = _strip_narration(_responses_report_text(final.output)).strip()
    if not text or _tier1_degenerate(text):
        progress.update_status(
            agent_id, ticker,
            f"Tier 1 Responses search: {len(text)} chars after {n} searches "
            f"(status={getattr(final, 'status', '?')}) — chat fallback")
        return None
    progress.update_status(
        agent_id, ticker,
        f"Found {len(cits)} sources across {n} searches",
        partial_data={"live_search_sources": [{"url": c["url"], "title": c["title"]} for c in cits[:40]],
                      "live_search_queries": queries[:20]},
    )
    return text, n, cits

# ── Narration filter ──────────────────────────────────────────────────────────
# Patterns that identify LLM meta-commentary rather than research content.
# These appear when the model narrates its own process instead of writing findings.
# Applied to Tier 1 output before it is stored or passed to the specialist.
_NARRATION_PATTERNS = [
    re.compile(r"(?im)^.*code[_\s-]?execution tool.*$"),
    re.compile(r"(?im)^.*the (web_?search|search) tool appears.*$"),
    re.compile(r"(?im)^.*(rate[_\s-]?limit|hitting limits|hitting the limit).*$"),
    re.compile(r"(?im)^.*let me (run|search|use|wait|try|compile|conduct).*$"),
    re.compile(r"(?im)^.*I'?ll (conduct|run|search|try|compile|use|gather|perform).*$"),
    re.compile(r"(?im)^.*simultane(ous|ly).*$"),
    re.compile(r"(?im)^.*different approach.*$"),
    re.compile(r"(?im)^.*compile (all|the) data (already )?collected.*$"),
    re.compile(r"(?im)^.*before writing the report.*$"),
    re.compile(r"(?im)^.*remaining essential searches.*$"),
]


def _strip_narration(text: str) -> str:
    """Remove LLM meta-commentary lines from a research report text block."""
    if not text:
        return text
    lines = text.splitlines()
    cleaned = [ln for ln in lines if not any(p.match(ln) for p in _NARRATION_PATTERNS)]
    # Collapse runs of more than two consecutive blank lines left by removals
    result: list[str] = []
    blank_run = 0
    for ln in cleaned:
        if ln.strip() == "":
            blank_run += 1
            if blank_run <= 2:
                result.append(ln)
        else:
            blank_run = 0
            result.append(ln)
    return "\n".join(result)


# ── Search success accounting ─────────────────────────────────────────────────
# A search only counts toward the live-search floor when it returned results.
# Errored or empty searches are attempts, not evidence: counting them let a run
# whose every search failed be labelled LIVE WEB DATA.

_TAVILY_FAILURE_PREFIXES = ("Search error:", "No results found")


def _tavily_result_ok(result) -> bool:
    """True when a _search_web() return value carries real results (it
    returns an error / no-results string instead of raising)."""
    if not isinstance(result, str) or not result.strip():
        return False
    return not result.lstrip().startswith(_TAVILY_FAILURE_PREFIXES)


def _anthropic_search_result_ok(block) -> bool:
    """True for a web_search_tool_result block whose content is a non-empty
    result list. An error result carries an object (type
    web_search_tool_result_error, error_code e.g. max_uses_exceeded /
    unavailable) instead of a list."""
    if getattr(block, "type", None) != "web_search_tool_result":
        return False
    content = getattr(block, "content", None)
    if isinstance(content, dict):
        return False
    if content is None or getattr(content, "error_code", None) is not None:
        return False
    if "error" in str(getattr(content, "type", "") or ""):
        return False
    try:
        return len(content) > 0
    except TypeError:
        return False


def _count_successful_web_searches(blocks) -> int:
    """Number of server web searches in a response that returned results."""
    return sum(1 for b in (blocks or []) if _anthropic_search_result_ok(b))


# ── Tier 2: Tavily search helper ───────────────────────────────────────────────

def _search_web(
    query: str,
    tavily_api_key: str,
    citation_sink: list | None = None,
) -> str:
    """
    Execute a single Tavily search and return formatted snippets.

    citation_sink: if provided (a list), each search result's {title, url, date}
    is appended so the caller can build a Tavily citation registry.
    """
    try:
        from tavily import TavilyClient
        client = TavilyClient(api_key=tavily_api_key)
        # B7: 10 s timeout + one retry. Previously no timeout was passed
        # (SDK default 60 s, no retry) — a hung Tavily call stalled the
        # whole tool-use loop. The retry absorbs single-request blips.
        response = None
        for _attempt in range(2):
            try:
                response = client.search(
                    query=query,
                    max_results=MAX_RESULTS,
                    search_depth="advanced",
                    timeout=10,
                )
                break
            except Exception:
                if _attempt == 1:
                    raise
        snippets = []
        for r in response.get("results", []):
            title     = r.get("title", "")
            content   = r.get("content", "")[:500]
            url       = r.get("url", "")
            published = r.get("published_date", "")
            date_tag  = f" [{published[:10]}]" if published else ""
            snippets.append(f"**{title}**{date_tag}\n{content}\nSource: {url}")
            # Capture URL so it can be added to the citation seed registry
            if citation_sink is not None and url:
                citation_sink.append({
                    "title":      title,
                    "url":        url,
                    "cited_text": content[:150],
                    "date":       published[:10] if published else "",
                })
        return "\n\n---\n\n".join(snippets) if snippets else "No results found."
    except Exception as e:
        return f"Search error: {e}"


# ── Tier 2: Tavily tool schema (client-side execution) ─────────────────────────

_TAVILY_TOOL = {
    "name": "search_web",
    "description": (
        "Search the web for current financial news, industry data, M&A activity, "
        "earnings reports, regulatory filings, and competitive intelligence. "
        "Use specific, targeted queries for best results."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "query": {
                "type": "string",
                "description": "The search query to execute.",
            }
        },
        "required": ["query"],
    },
}


# ── Tier 1: Anthropic native web search tool schema (server-side) ──────────────

_WEB_SEARCH_TOOL = {
    "type": _WEB_SEARCH_TOOL_VERSION,  # "web_search_20260209" — no beta header needed
    "name": "web_search",
    "max_uses": MAX_SEARCHES,
}

# Minimum confirmed server-side searches before Tier 1 counts as "live".
# C4 (Workstream C): raised 1 → 4. One search proved the tool ran, but a
# single-query evidence base is too thin to feed the valuation model — the
# DCF calibration and sector extractors need multiple corroborated sources.
# Below this floor the run fires one follow-up nudge for more searches
# (reusing the synthesis-nudge mechanism) and, if still thin, is tagged
# research_degraded so downstream consumers can see the evidence is weak.
_MIN_LIVE_SEARCHES = 4


# ── Section extractor ──────────────────────────────────────────────────────────

def _extract_sections(report_text: str) -> dict[str, str]:
    """
    Parse the Section 2 report into individual sub-sections keyed by id.
    Returns {"2a": text, "2b": text, ..., "2f": text}.
    Falls back to {"full": report_text} if no section headers are found.

    Downstream consumers:
      2b → scenario_agent     (competitive landscape → scenario assumptions)
      2c → power_law_agent    (moat analysis → category leadership scoring)
      2d → value_trap_agent   (cycle position → structural decline check)
      2e → scenario_agent     (disruption vectors → bear case)
      2f → investor agents    (KPI framework → anchor KPI monitoring)
    """
    ids = ["2G", "2F", "2E", "2D", "2C", "2B", "2A"]  # kept for reference (2G: guidance -> estimates, 2026-10-03)
    # M2 A3: strip the freshness addendum (appended to reused research text)
    # so sections match the original extraction — C2 hash stability. Kept in
    # lock-step with run_archive._parse_sections_inline.
    report_text = report_text.split(LATEST_DEV_ADDENDUM_MARKER)[0]
    # Widened to tolerate LLM formatting variants: `2A.`, `2A:`, `2A—`, `2A-`,
    # `2A)`, `2A ` — with optional markdown markers (`##`, `###`, `**`, `*`,
    # `>`) prefixing. The `2[A-F]` anchor remains to avoid over-matching
    # arbitrary numbers. Without this, runs where the LLM emitted `**2A:**`
    # or `### 2A —` fell through to `{"full": text}` and downstream consumers
    # (scenario_agent, power_law_agent, investor agents) never saw the
    # per-section breakdown → `deep_research_sections` ended up empty in
    # stored state.
    #
    # Further broadened 2026-04: DDOG (and likely other Qwen runs) emit 2F with
    # prefixes the old char-class `[ \t#─>*]` didn't cover — specifically list
    # markers (`-`, `•`), divider bars (`═`, `─`, `=`), or `Section 2F:` prose
    # form. The old regex silently dropped these, producing a dict with only
    # 2A-2E and missing 2F → frontend commentary card hid entirely even though
    # Qwen had written the 2F content. Fix: (a) permit any non-word, non-newline
    # prefix chars (catches list markers, dividers, bullets, ascii-art); (b)
    # accept "Section" / "Part" prose prefix before the 2X token.
    boundary = re.compile(
        r"(?:^|\n)[^\w\n]*\*{0,2}(?:section\s+|part\s+)?\b(2[A-G])\b[\.\:—\-\)\*\s]",
        re.IGNORECASE | re.MULTILINE,
    )
    positions: list[tuple[str, int]] = []
    for m in boundary.finditer(report_text):
        key = m.group(1).lower()
        if key not in [k for k, _ in positions]:
            positions.append((key, m.start()))

    positions.sort(key=lambda x: x[1])
    if not positions:
        return {"full": report_text}

    sections: dict[str, str] = {}
    for i, (key, start) in enumerate(positions):
        end = positions[i + 1][1] if i + 1 < len(positions) else len(report_text)
        sections[key] = report_text[start:end].strip()

    # ── Speed round 2 (R1): SECTION 7 — Industry Intelligence Brief ──────
    # INDUSTRY_BRIEF_MODE=merged appends "SECTION 7 — INDUSTRY INTELLIGENCE
    # BRIEF" after 2F. Surface it under the "brief" key (phase 4 deterministic
    # assembly consumes it) and trim the 2x section that spans its header so
    # 2A–2F consumers don't see brief text. All downstream section access is
    # keyed (.get("2a") etc.), so the extra key is inert elsewhere.
    _brief_m = re.search(
        r"(?:^|\n)[^\w\n]*(?:SECTION\s*7[^\n]*?)?INDUSTRY\s+INTELLIGENCE\s+BRIEF",
        report_text,
        re.IGNORECASE,
    )
    if _brief_m:
        _bstart = _brief_m.start()
        sections["brief"] = report_text[_bstart:].strip()
        _spanning = [k for k, s in positions if s <= _bstart]
        if _spanning:
            _last_key = _spanning[-1]
            _last_start = dict(positions)[_last_key]
            sections[_last_key] = report_text[_last_start:_bstart].strip()

    return sections


# ── FMP number formatter ──────────────────────────────────────────────────────
# Module-level so it can be imported and tested independently.

def _fmt_fmp(val, symbol: str = "$") -> str:
    """Format a raw FMP number into a readable abbreviated string.

    Handles integers, floats, pre-formatted strings, and None/empty.
    ``symbol`` labels the currency (M2 B2 — non-USD reporters must NOT be
    shown with a $ prefix; pass the reporting-currency symbol instead).
    Examples:
        391035000000  → '$391.0B'
        -78959000000  → '-$79.0B'
        500000000     → '$500M'
        1500000       → '$2M'
        '$391.0B'     → '$391.0B'   (already formatted — pass through)
        None          → '?'
    """
    if val is None or val == "?" or str(val).strip() == "":
        return "?"
    try:
        n = float(str(val).replace(",", "").replace("$", ""))
    except (ValueError, TypeError):
        return str(val)   # already formatted string — return as-is
    sign = "-" if n < 0 else ""
    n = abs(n)
    if n >= 1e9:
        return f"{sign}{symbol}{n / 1e9:.1f}B"
    if n >= 1e6:
        return f"{sign}{symbol}{n / 1e6:.0f}M"
    if n >= 1e3:
        return f"{sign}{symbol}{n / 1e3:.0f}K"
    return f"{sign}{symbol}{n:.0f}"


# M2 B2 — display symbol for common reporting currencies; unknown currencies
# fall back to an ISO-code prefix ("CHF 1.2B") so figures are never unlabeled.
_CURRENCY_SYMBOLS = {
    "USD": "$", "CNY": "RMB ", "RMB": "RMB ", "EUR": "€", "GBP": "£", "JPY": "¥",   # RMB: "¥" is also the yen
    "HKD": "HK$", "CAD": "C$", "AUD": "A$", "SGD": "S$", "NZD": "NZ$",
    "KRW": "₩", "INR": "₹", "TWD": "NT$", "CHF": "CHF ", "SEK": "SEK ",
    "NOK": "NOK ", "DKK": "DKK ", "ILS": "₪", "BRL": "R$", "ZAR": "R",
}


def _currency_symbol(ccy: str | None) -> str:
    c = (ccy or "USD").upper().strip()
    return _CURRENCY_SYMBOLS.get(c, f"{c} " if c != "USD" else "$")


# ── Management guidance extractor ───────────────────────────────────────────

def _extract_management_guidance(report_text: str) -> dict:
    """Parse management guidance from deep research report text.

    Scans for patterns like:
      - "EBITDA guidance: $6.8B–$7.6B" or "EBITDA guidance of $6.8 billion to $7.6 billion"
      - "revenue guidance: $18B–$20B"
      - "capex guidance: $3B"
      - "EBITDA guidance (midpoint $7.2B)"

    Returns dict with keys: ebitda_guidance_low, ebitda_guidance_high,
    ebitda_guidance_mid, revenue_guidance_mid, capex_guidance.
    All values in raw dollars (not billions). Returns empty dict if nothing found.
    """
    import re

    result: dict = {}
    text = report_text.lower()

    def _parse_dollar(s: str) -> float | None:
        """Parse '$6.8B' or '$6.8 billion' or '$6,800M' to raw dollars."""
        s = s.strip().replace(",", "")
        m = re.match(r'\$?([\d.]+)\s*(b|billion|bn|t|trillion|m|million|mn|k|thousand)?', s, re.IGNORECASE)
        if not m:
            return None
        try:                                   # "$." / "$1.2.3" from prose (S68.SI, 2026-11-26)
            val = float(m.group(1))
        except ValueError:
            return None
        unit = (m.group(2) or "").lower()
        if unit in ("b", "billion", "bn"):
            return val * 1e9
        if unit in ("t", "trillion"):
            return val * 1e12
        if unit in ("m", "million", "mn"):
            return val * 1e6
        if unit in ("k", "thousand"):
            return val * 1e3
        # If val > 100, assume millions (e.g. "$6800" = $6.8B is unlikely)
        if val > 1000:
            return val * 1e6
        return val * 1e9  # bare number like "6.8" probably means billions

    # EBITDA guidance range
    ebitda_patterns = [
        r'ebitda\s+guidance[:\s]+\$?([\d.,]+\s*(?:b|billion|bn|m|million)?)\s*(?:[-–to]+)\s*\$?([\d.,]+\s*(?:b|billion|bn|m|million)?)',
        r'(?:adj(?:usted)?\.?\s+)?ebitda\s+(?:of|to|between|range)?\s*\$?([\d.,]+\s*(?:b|billion|bn|m|million)?)\s*(?:[-–to]+)\s*\$?([\d.,]+\s*(?:b|billion|bn|m|million)?)',
        r'ebitda\s+guidance.*?(?:midpoint|mid)\s*(?:of)?\s*\$?([\d.,]+\s*(?:b|billion|bn|m|million)?)',
    ]
    for pat in ebitda_patterns:
        m = re.search(pat, text)
        if m:
            groups = m.groups()
            if len(groups) >= 2:
                low = _parse_dollar(groups[0])
                high = _parse_dollar(groups[1])
                if low and high:
                    result["ebitda_guidance_low"] = low
                    result["ebitda_guidance_high"] = high
                    result["ebitda_guidance_mid"] = (low + high) / 2
                    break
            elif len(groups) == 1:
                mid = _parse_dollar(groups[0])
                if mid:
                    result["ebitda_guidance_mid"] = mid
                    break

    # Revenue guidance range
    rev_patterns = [
        r'revenue\s+guidance[:\s]+\$?([\d.,]+\s*(?:b|billion|bn|m|million)?)\s*(?:[-–to]+)\s*\$?([\d.,]+\s*(?:b|billion|bn|m|million)?)',
        r'revenue\s+(?:outlook|forecast|target)[:\s]+\$?([\d.,]+\s*(?:b|billion|bn|m|million)?)',
    ]
    for pat in rev_patterns:
        m = re.search(pat, text)
        if m:
            groups = m.groups()
            if len(groups) >= 2:
                low = _parse_dollar(groups[0])
                high = _parse_dollar(groups[1])
                if low and high:
                    result["revenue_guidance_mid"] = (low + high) / 2
                    break
            elif len(groups) == 1:
                val = _parse_dollar(groups[0])
                if val:
                    result["revenue_guidance_mid"] = val
                    break

    # Capex guidance
    capex_pat = r'cap(?:ital\s+)?ex(?:penditure)?\s+(?:guidance|budget|forecast|plan)[:\s]+\$?([\d.,]+\s*(?:b|billion|bn|m|million)?)'
    m = re.search(capex_pat, text)
    if m:
        val = _parse_dollar(m.group(1))
        if val:
            result["capex_guidance"] = val

    # ── Cross-validation: EBITDA cannot exceed revenue ─────────────────────
    # The EBITDA regex can mis-capture a revenue figure (e.g. "$100B revenue
    # target" picked up because "EBITDA" appeared earlier in the same paragraph).
    # If both are present and EBITDA > revenue, drop the EBITDA extraction.
    # If only EBITDA is present and it looks suspiciously large (> $500B or
    # implausible margin > 60% when revenue is available), also drop it.
    _ebitda_mid = result.get("ebitda_guidance_mid")
    _rev_mid = result.get("revenue_guidance_mid")
    if _ebitda_mid and _rev_mid and _ebitda_mid > _rev_mid * 0.60:
        # EBITDA > 60% of revenue is implausible for any sector
        result.pop("ebitda_guidance_mid", None)
        result.pop("ebitda_guidance_low", None)
        result.pop("ebitda_guidance_high", None)
    elif _ebitda_mid and not _rev_mid and _ebitda_mid > 500e9:
        # Standalone EBITDA > $500B is almost certainly a mis-parse
        result.pop("ebitda_guidance_mid", None)
        result.pop("ebitda_guidance_low", None)
        result.pop("ebitda_guidance_high", None)

    return result


# ── DCF calibration signal extractor ─────────────────────────────────────────

def _extract_dcf_calibration(
    sdk_client,
    model_name: str,
    sections: dict[str, str],
    ticker: str,
) -> dict:
    """
    Lightweight LLM pass over deep research sections 2D (industry cycle) and 2F
    (KPI framework) to extract structured signals for the DCF engine.

    Returns a dict with:
        growth_rate_adj   — float delta applied to growth_base (e.g. -0.02 = reduce 2pp)
                            None if the research provides no directional signal
        margin_direction  — "expanding" | "stable" | "compressing"
        risk_flag         — "HIGH" | "MEDIUM" | "LOW"  (WACC loading)
        notes             — one-sentence justification
    """
    section_2d = sections.get("2d") or sections.get("2D") or ""
    section_2f = sections.get("2f") or sections.get("2F") or ""
    combined   = (section_2d + "\n\n" + section_2f).strip()

    if not combined:
        return {"growth_rate_adj": None, "margin_direction": "stable",
                "risk_flag": "MEDIUM", "notes": "No deep research sections available."}

    # M1 self-improvement: dcf_engine lessons distilled from past valuation
    # misses (src/memory/agent_lessons). Pure prompt-append on the one LLM
    # surface that feeds the DCF engine — the engine's hard clamps are
    # unaffected. [] when the kill switch is off or nothing is stored.
    # Self-learning loop 7: the name's profile and market (its latest archived run) select
    # the profile-scope lessons and the prior misses in that cell. Prompt-append only.
    _cell_profile = _cell_market = None
    try:
        from src.memory import run_features as _rf
        _feat = _rf.latest_for_ticker(ticker)
        if _feat:
            _cell_profile, _cell_market = _feat.get("profile"), _feat.get("market")
    except Exception:
        pass
    try:
        from src.memory.agent_lessons import get_active_lessons
        _dcf_lessons = get_active_lessons("dcf_engine", ticker=ticker, profile=_cell_profile, market=_cell_market)
    except Exception:
        _dcf_lessons = []
    _lessons_block = ""
    if _dcf_lessons:
        _lessons_block = (
            "\n\nPast misses to avoid (post-mortems of prior valuation errors):\n"
            + "\n".join(f"  - {l}" for l in _dcf_lessons)
        )
    try:
        from src.memory.agent_lessons import retrieve_prior_misses
        _prior_misses = retrieve_prior_misses(_cell_profile, _cell_market)
    except Exception:
        _prior_misses = []
    if _prior_misses:
        _lessons_block += (
            f"\n\nPRIOR MISSES IN THIS PROFILE ({_cell_profile}; matured targets of the agent's own runs):\n"
            + "\n".join(f"  - {m}" for m in _prior_misses)
        )

    try:
        resp = _call_llm_with_rate_retry(
            sdk_client,
            extractor_name="dcf_calibration",
            ticker=ticker,
            model=model_name,
            max_tokens=400,
            temperature=0.1,
            system=(
                "You are a financial analyst assistant. Read the provided research excerpts "
                "and extract structured signals for a DCF model. Respond ONLY with valid JSON, "
                "no commentary. JSON keys: growth_rate_adj (number or null), margin_direction "
                "(\"expanding\"|\"stable\"|\"compressing\"), risk_flag (\"HIGH\"|\"MEDIUM\"|\"LOW\"), "
                "notes (string ≤80 chars).\n\n"
                "growth_rate_adj rules:\n"
                "  - If research indicates SECULAR growth inflection (AI supercycle, platform shift, "
                "    regulatory mandate like grid upgrade, new blockbuster drug category): use +0.05 to +0.10\n"
                "  - If research indicates above-consensus growth (strong tailwind, market share gain, "
                "    re-acceleration, large backlog build): use +0.02 to +0.05\n"
                "  - If research indicates modest tailwind or stable growth: use +0.01 to +0.02\n"
                "  - If research indicates below-consensus growth (structural headwind, late-cycle, "
                "    competitive pressure, demand destruction): use -0.01 to -0.05\n"
                "  - If neutral or insufficient evidence: use null\n"
                "  IMPORTANT: for companies with explicit forward revenue guidance substantially above "
                "  historical CAGR (e.g. backlog doubling, TAM expansion), use the higher end of the range.\n\n"
                "risk_flag rules: HIGH = binary event risk / regulatory overhang / leverage concern; "
                "MEDIUM = normal business risk; LOW = visible cash flow, long contracts, high moat."
            ) + _lessons_block,
            messages=[{
                "role": "user",
                "content": (
                    f"Ticker: {ticker}\n\n"
                    f"Section 2D — Industry Cycle Position:\n{section_2d[:1200]}\n\n"
                    f"Section 2F — KPI Framework:\n{section_2f[:1200]}"
                ),
            }],
        )
        raw = "".join(b.text for b in resp.content if hasattr(b, "text"))
        parsed = _parse_llm_json(raw, extractor_name="dcf_calibration")
        if parsed is None or not isinstance(parsed, dict):
            return {"growth_rate_adj": None, "margin_direction": "stable",
                    "risk_flag": "MEDIUM", "notes": "Extraction failed: unparseable JSON"}
        return {
            "growth_rate_adj":  parsed.get("growth_rate_adj"),
            "margin_direction": parsed.get("margin_direction", "stable"),
            "risk_flag":        parsed.get("risk_flag", "MEDIUM"),
            "notes":            parsed.get("notes", ""),
        }
    except Exception as exc:
        # Fail loud: this dict looks like a successful extraction downstream,
        # so also log the real error (2026-08-12 ZTS incident: prod worker
        # missing DEEP_RESEARCH_BASE_URL → 401 on every extractor, invisible).
        print(f"  [dcf_calibration {ticker}] extractor FAILED: {type(exc).__name__}: {exc}")
        return {"growth_rate_adj": None, "margin_direction": "stable",
                "risk_flag": "MEDIUM", "notes": f"Extraction failed: {exc}"}


# ── Brief citations (owner, 2026-10-03) ─────────────────────────────────────
# The Section 2 text is working context and is no longer printed; the brief
# (Section 7) is what the reader sees. Its [n] markers reuse the sections'
# REFERENCES entries, so those entries are resolved here into footnotes the PDF
# and the web render under the brief. Numbers are global across the report
# (prompt rule); on a legacy report that restarted numbering, the first entry
# with a given number wins.
_REF_LINE_RE = re.compile(r"^\s*\[(\d{1,3})\]\s+(.+?)\s*$")
_REF_URL_RE = re.compile(r"^\s*URL:\s*(\S.*?)\s*$", re.IGNORECASE)
# A calendar date first (20 November 2025, January 2025, 2025-11-20); a fiscal period
# (Q3 FY2026, FY2025) only when the entry carries no calendar date.
_REF_DATE_RE = re.compile(
    r"\b(?:\d{1,2}\s+)?(?:January|February|March|April|May|June|July|August|September|October|November|December|"
    r"Jan|Feb|Mar|Apr|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)\.?\s+\d{4}\b|\b\d{4}-\d{2}-\d{2}\b")
_REF_PERIOD_RE = re.compile(r"\bQ[1-4]\s+(?:FY)?\d{2,4}\b|\bFY\s?\d{2,4}\b")


def parse_reference_entries(sections: dict) -> dict[int, dict]:
    """{n: {ref_id, source_name, date, url, section}} from every REFERENCES block in the sections."""
    out: dict[int, dict] = {}
    for key in sorted(k for k in (sections or {}) if k != "brief"):
        text = (sections or {}).get(key) or ""
        if "REFERENCES" not in text.upper():
            continue
        block = text[text.upper().rfind("REFERENCES"):]
        lines = block.splitlines()
        i = 0
        while i < len(lines):
            m = _REF_LINE_RE.match(lines[i])
            if m:
                n = int(m.group(1))
                body = m.group(2).strip()
                url = None
                j = i + 1
                while j < len(lines) and not _REF_LINE_RE.match(lines[j]):
                    mu = _REF_URL_RE.match(lines[j])
                    if mu and url is None:
                        url = mu.group(1).strip()
                    elif lines[j].strip() and not lines[j].strip().startswith(("REFERENCES", "──", "══")):
                        body = (body + " " + lines[j].strip()).strip()
                    j += 1
                if n not in out:
                    md = _REF_DATE_RE.search(body) or _REF_PERIOD_RE.search(body)
                    out[n] = {"ref_id": n, "source_name": body[:240], "date": (md.group(0) if md else ""),
                              "url": (None if (url or "").lower().startswith("url unavailable") else url),
                              "section": key, "source_type": "web", "claim": "", "verified": False,
                              "verification": "not_numeric"}
                i = j
            else:
                i += 1
    return out


def resolve_brief_references(brief_text: str, sections: dict) -> list[dict]:
    """The footnotes the brief cites, in order of first appearance, resolved from the
    sections' REFERENCES blocks. Markers with no entry are kept as unresolved rows so
    the reader sees that a citation existed, not a silent gap."""
    if not brief_text:
        return []
    entries = parse_reference_entries(sections)
    seen: list[int] = []
    for m in re.finditer(r"\[(\d{1,3})\]", brief_text):
        n = int(m.group(1))
        if n not in seen:
            seen.append(n)
    rows: list[dict] = []
    for n in seen:
        e = entries.get(n)
        if e:
            rows.append(dict(e))
        else:
            rows.append({"ref_id": n, "source_name": "source not resolved from the research notes", "date": "",
                         "url": None, "section": None, "source_type": "unresolved", "claim": "", "verified": False,
                         "verification": "not_numeric"})
    return rows


# ── Guidance → estimates extractor (owner, 2026-10-03) ───────────────────────
# Objective (ii): the thinking the research spends goes on translating
# management guidance into the estimates a valuation runs on. Reads section 2G
# (the GUIDANCE_BLOCK and the reasoning under it), runs on the synthesis model
# WITH a thinking budget (every other extractor runs with thinking off), and
# returns growth RATES and margins as decimals, not amounts, so the engine needs
# no currency or scale conversion (task #26: raw CNY ÷ USD base gave +100% bands).
# Universal: every sector and profile (needs_extractor returns True).

_GUIDANCE_SCENARIOS = ("bear", "base", "bull")
_GUIDANCE_RATE_FIELDS = ("revenue_growth_fy1", "revenue_growth_fy2", "ebitda_margin_fy1", "ebitda_margin_fy2")
_GUIDANCE_EPS_FIELDS = ("eps_fy1", "eps_fy2")
_GUIDANCE_CONFIDENCE = ("HIGH", "MEDIUM", "LOW")

_GUIDANCE_ESTIMATES_SYSTEM = (
    "You are the estimates analyst on a buy-side team. You are given the research "
    "note's section on management guidance (a GUIDANCE_BLOCK with what management "
    "guided, consensus and the prior-year actuals, then the analyst's reasoning). "
    "Think it through, then respond ONLY with valid JSON, no commentary.\n\n"
    "Return this object:\n"
    "{\n"
    '  "as_of": "<date the guidance was given or reaffirmed, YYYY-MM-DD or null>",\n'
    '  "fiscal_year_1": "<FY+1 label, e.g. FY2026>", "fiscal_year_2": "<FY+2 label or null>",\n'
    '  "guidance": {"revenue_growth": {"low": n, "mid": n, "high": n}, "revenue": {"low": n, "mid": n, "high": n, "currency": "USD", "scale": "bn"},\n'
    '               "ebitda_margin": {"low": n, "mid": n, "high": n}, "eps": {"low": n, "mid": n, "high": n, "currency": "USD", "eps_basis": "<GAAP|adjusted>"},\n'
    '               "period": "<FY|Q1|Q2|Q3|Q4|H1|H2: the period the guide covers>",\n'
    '               "basis": "<reported|organic|constant-currency|null>", "status": "<new|raised|cut|reaffirmed|none>", "quote": "<=160 chars verbatim", "source": "<publisher, date>"},\n'
    '  "consensus": {"revenue_growth_fy1": n, "eps_fy1": n, "as_of": "<date or null>", "source": "<...>"},\n'
    '  "guidance_vs_consensus_pct": n,\n'
    '  "medium_term_target": {"metric": "eps|revenue|revenue_growth|ebitda_margin|operating_margin", "target_year": "<FY label, e.g. FY2029>", '
    '"low": n, "mid": n, "high": n, "unit": "<USD per share | USD bn | decimal>", "basis": "<workplan, investor day, breakeven commitment>", "scope": "company|segment", "source": "<publisher, date>"} or null,\n'
    '  "track_record": "<=120 chars: beats/meets/misses and bias>",\n'
    '  "family_metrics": {"family": "bank|insurer|null",\n'
    '     "bank": {"loan_growth_fy1": n, "loan_growth_fy2": n, "nim_fy1": n, "nim_fy2": n, "fee_income_growth_fy1": n, "fee_income_growth_fy2": n,\n'
    '              "cost_to_income_fy1": n, "cost_to_income_fy2": n, "credit_cost_bps_fy1": n, "credit_cost_bps_fy2": n, "payout_ratio": n, "cet1_target": n,\n'
    '              "roe_target": {"value": n, "target_year": "<FY label>"} or null} or null,\n'
    '     "insurer": {"premium_growth_fy1": n, "premium_growth_fy2": n, "combined_ratio_fy1": n, "combined_ratio_fy2": n, "investment_yield_fy1": n,\n'
    '                 "investment_yield_fy2": n, "payout_ratio": n, "roe_target": {"value": n, "target_year": "<FY label>"} or null} or null},\n'
    '  "estimates": {"bear": {"revenue_growth_fy1": n, "revenue_growth_fy2": n, "ebitda_margin_fy1": n, "ebitda_margin_fy2": n, "eps_fy1": n, "eps_fy2": n},\n'
    '                "base": {...same keys...}, "bull": {...same keys...}},\n'
    '  "rationale": "<=320 chars: how the estimates follow from the guidance, consensus and track record>",\n'
    '  "confidence": "HIGH|MEDIUM|LOW",\n'
    '  "citations": ["<publisher, date>", ...]\n'
    "}\n\n"
    "Rules:\n"
    "- Every rate and margin is a DECIMAL (0.063 = 6.3%). revenue_growth is year-over-year "
    "against the PRIOR_YEAR actual in the block; compute it from the amounts when the company "
    "guides amounts, and use null when the block gives no prior-year actual.\n"
    "- guidance.period is the period the guide covers. A QUARTERLY (or half-year) guide is tagged Q1-Q4 / H1-H2 and "
    "is NEVER a full-year guide: do not put a quarter's revenue, margin or EPS into the FY fields, do not compute a "
    "full-year growth rate from it, and do not multiply it up to a year. With only a quarterly guide, the FY "
    "estimates come from consensus and the note, and the rationale says the guide was quarterly.\n"
    "- Guidance fields hold ONLY what management stated; null for anything not guided. "
    "Never put consensus or your own number into `guidance`.\n"
    "- estimates are YOUR recommended numbers: base starts at the guidance midpoint adjusted "
    "for the track record; bull at the top of the range plus the pattern of raises; bear below "
    "the low end only where the note gives a concrete reason. bear <= base <= bull for every field. "
    "A company with no guidance still gets estimates from consensus and the note; say so in rationale.\n"
    "- FY+2: use a stated medium-term target when there is one, else carry the base dynamic "
    "forward with the note's cycle view (2D) -- never extrapolate a one-off.\n"
    "- medium_term_target: ONLY a target management has stated for a year beyond FY+2 (a 2029 EPS "
    "workplan, a margin target, a capex breakeven year); null when there is none. Decimals for "
    "rates and margins; the EPS or revenue number as stated for amounts. Never invent one. "
    "COMPANY-WIDE only: a segment's or business line's target (one unit's break-even year, a "
    "division's margin) is not the company's -- leave it out; scope is \"company\".\n"
    "- confidence: HIGH = formal ranged guidance within the last quarter and a consistent track "
    "record; MEDIUM = guidance exists but is qualitative, stale or the record is mixed; LOW = no "
    "guidance and thin consensus.\n"
    "- family_metrics: for a BANK, management guides on loan growth, net interest margin, fee "
    "income, cost-to-income, credit cost (basis points of loans), payout and a CET1 target; for an "
    "INSURER on premium growth, the combined ratio, the investment yield and payout. Fill the "
    "family block with what management stated or what you estimate from it (decimals; credit cost "
    "in basis points; cost-to-income and combined ratio as decimals, 0.42 = 42%), and set family to "
    "null with both blocks null for any other company. These feed the bank's earnings-and-capital "
    "model: its ROE, book value per share and EPS price the shares, not free cash flow.\n"
    "- Use null, never a guess, for a number the text does not support."
)


def _guidance_source_text(sections: dict[str, str], final_report: str) -> str:
    """Section 2G; for a report written before 2G existed, the GUIDANCE_BLOCK if one
    is present, else the paragraphs that talk about guidance or outlook."""
    s2g = (sections or {}).get("2g") or (sections or {}).get("2G") or ""
    if s2g.strip():
        return s2g
    txt = final_report or ""
    i = txt.find("GUIDANCE_BLOCK_START")
    if i >= 0:
        j = txt.find("GUIDANCE_BLOCK_END", i)
        return txt[i:(j + len("GUIDANCE_BLOCK_END")) if j >= 0 else i + 6000]
    paras = [p for p in re.split(r"\n{2,}", txt)
             if re.search(r"\bguid(?:ance|ed|es)\b|\boutlook\b|\bconsensus\b", p, re.IGNORECASE)]
    return "\n\n".join(paras)[:12000]


def _guidance_rate(v) -> Optional[float]:
    """A decimal rate from the model's output. Percent-looking values (6.3 for 6.3%,
    or '6.3%') are converted; anything outside -60%..+150% is dropped."""
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, str):
        m = re.search(r"-?\d+(?:\.\d+)?", v.replace(",", ""))
        if not m:
            return None
        pct = "%" in v
        try:
            f = float(m.group(0))
        except ValueError:
            return None
        if pct:
            f = f / 100.0
    elif isinstance(v, (int, float)):
        f = float(v)
    else:
        return None
    if abs(f) > 1.5 and abs(f) <= 150.0:
        f = f / 100.0
    if f != f or abs(f) > 1.5:
        return None
    return round(f, 6)


def _guidance_num(v) -> Optional[float]:
    if v is None or isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if v == v else None
    if isinstance(v, str):
        m = re.search(r"-?\d+(?:\.\d+)?", v.replace(",", ""))
        return float(m.group(0)) if m else None
    return None


def _guidance_range(d) -> Optional[dict]:
    if not isinstance(d, dict):
        return None
    out = {k: _guidance_rate(d.get(k)) for k in ("low", "mid", "high")}
    return out if any(x is not None for x in out.values()) else None


def _guidance_amount_range(d) -> Optional[dict]:
    if not isinstance(d, dict):
        return None
    out = {k: _guidance_num(d.get(k)) for k in ("low", "mid", "high")}
    if not any(x is not None for x in out.values()):
        return None
    for k in ("currency", "scale", "eps_basis"):
        if d.get(k):
            out[k] = str(d.get(k))
    return out


def _normalize_guidance_estimates(parsed: dict) -> dict:
    """The extractor's JSON -> the block the engine and the frontend read. {} when no
    base FY+1 revenue growth survives (nothing to channel)."""
    if not isinstance(parsed, dict):
        return {}
    est_in = parsed.get("estimates") if isinstance(parsed.get("estimates"), dict) else {}
    est: dict[str, dict] = {}
    for sc in _GUIDANCE_SCENARIOS:
        row = est_in.get(sc) if isinstance(est_in.get(sc), dict) else {}
        clean = {f: _guidance_rate(row.get(f)) for f in _GUIDANCE_RATE_FIELDS}
        clean.update({f: _guidance_num(row.get(f)) for f in _GUIDANCE_EPS_FIELDS})
        est[sc] = clean
    # bear <= base <= bull on every field, by sorting the three where all are present
    for f in _GUIDANCE_RATE_FIELDS + _GUIDANCE_EPS_FIELDS:
        vals = [est[sc][f] for sc in _GUIDANCE_SCENARIOS]
        if all(v is not None for v in vals):
            for sc, v in zip(_GUIDANCE_SCENARIOS, sorted(vals)):
                est[sc][f] = v
    # Owner, 2026-11-24 (NEE): an EPS-only guider (utilities guide EPS and capex, not revenue) keeps its block; the
    # DCF agent fills FY+1 / FY+2 revenue growth from consensus. Neither revenue growth nor EPS: nothing to channel.
    if est["base"].get("revenue_growth_fy1") is None and est["base"].get("eps_fy1") is None:
        return {}
    g_in = parsed.get("guidance") if isinstance(parsed.get("guidance"), dict) else {}
    guidance = {
        "revenue_growth": _guidance_range(g_in.get("revenue_growth")),
        "revenue": _guidance_amount_range(g_in.get("revenue")),
        "ebitda_margin": _guidance_range(g_in.get("ebitda_margin")),
        "eps": _guidance_amount_range(g_in.get("eps")),
        "basis": (str(g_in.get("basis")) if g_in.get("basis") else None),
        # CFA round 2, D8 (2026-12-05): the period the guide covers; a quarter / half is never a full-year guide.
        "period": (str(g_in.get("period")).strip()[:20] if g_in.get("period") else None),
        "status": (str(g_in.get("status")) if g_in.get("status") else None),
        "quote": (str(g_in.get("quote"))[:200] if g_in.get("quote") else None),
        "source": (str(g_in.get("source"))[:160] if g_in.get("source") else None),
    }
    c_in = parsed.get("consensus") if isinstance(parsed.get("consensus"), dict) else {}
    consensus = {
        "revenue_growth_fy1": _guidance_rate(c_in.get("revenue_growth_fy1")),
        "eps_fy1": _guidance_num(c_in.get("eps_fy1")),
        "as_of": (str(c_in.get("as_of")) if c_in.get("as_of") else None),
        "source": (str(c_in.get("source"))[:160] if c_in.get("source") else None),
    }
    # Owner, 2026-12-01 (V prod: consensus EPS "0.12" was 12% EPS growth): an EPS quoted as a percentage or a growth
    # rate, or below 1 while the model's own FY+1 EPS is above 5, is a rate, not a per-share figure.
    _ceps_raw = c_in.get("eps_fy1")
    _own_eps = est["base"].get("eps_fy1")
    if isinstance(_ceps_raw, str) and re.search(r"%|growth|grow|yoy|y/y", _ceps_raw, re.IGNORECASE):
        consensus["eps_fy1"] = None
        consensus["eps_fy1_note"] = f"quoted consensus EPS '{_ceps_raw[:40]}' is a growth rate, not a per-share figure"
    elif (isinstance(consensus["eps_fy1"], (int, float)) and abs(consensus["eps_fy1"]) < 1.0
          and isinstance(_own_eps, (int, float)) and _own_eps > 5.0):
        consensus["eps_fy1_note"] = (f"quoted consensus EPS {consensus['eps_fy1']:g} rejected: below 1 against the model's "
                                     f"own FY+1 EPS {_own_eps:,.2f} -- a growth rate read as EPS")
        consensus["eps_fy1"] = None
    conf = str(parsed.get("confidence") or "").strip().upper()
    if conf not in _GUIDANCE_CONFIDENCE:
        conf = "LOW" if guidance["revenue_growth"] is None and guidance["revenue"] is None else "MEDIUM"
    cits = parsed.get("citations")
    citations = [str(c)[:160] for c in cits if c] if isinstance(cits, list) else []
    mt_in = parsed.get("medium_term_target") if isinstance(parsed.get("medium_term_target"), dict) else None
    medium_term = None
    if mt_in and mt_in.get("metric") and mt_in.get("target_year"):
        _metric = str(mt_in["metric"]).strip().lower()
        _rate_like = _metric in ("revenue_growth", "ebitda_margin", "operating_margin", "ebit_margin")
        _conv = _guidance_rate if _rate_like else _guidance_num
        medium_term = {"metric": _metric, "target_year": str(mt_in["target_year"])[:12],
                       "low": _conv(mt_in.get("low")), "mid": _conv(mt_in.get("mid")), "high": _conv(mt_in.get("high")),
                       "unit": (str(mt_in.get("unit"))[:40] if mt_in.get("unit") else None),
                       "basis": (str(mt_in.get("basis"))[:120] if mt_in.get("basis") else None),
                       "source": (str(mt_in.get("source"))[:160] if mt_in.get("source") else None)}
        if medium_term["mid"] is None and medium_term["low"] is None and medium_term["high"] is None:
            medium_term = None
        elif mt_in.get("scope"):
            medium_term["scope"] = str(mt_in["scope"]).strip().lower()[:20]
    # Owner, 2026-10-03 (step two): the family's own guided metrics, for the earnings-and-capital model.
    fm_in = parsed.get("family_metrics") if isinstance(parsed.get("family_metrics"), dict) else {}
    family_metrics = None
    if fm_in:
        fam = str(fm_in.get("family") or "").strip().lower() or None
        bank_in = fm_in.get("bank") if isinstance(fm_in.get("bank"), dict) else {}
        ins_in = fm_in.get("insurer") if isinstance(fm_in.get("insurer"), dict) else {}

        def _roe_t(d):
            if not isinstance(d, dict) or _guidance_rate(d.get("value")) is None:
                return None
            return {"value": _guidance_rate(d.get("value")), "target_year": (str(d.get("target_year"))[:12] if d.get("target_year") else None)}
        bank = {k: _guidance_rate(bank_in.get(k)) for k in ("loan_growth_fy1", "loan_growth_fy2", "nim_fy1", "nim_fy2", "fee_income_growth_fy1", "fee_income_growth_fy2",
                                                            "cost_to_income_fy1", "cost_to_income_fy2", "payout_ratio", "cet1_target")}
        bank.update({k: _guidance_num(bank_in.get(k)) for k in ("credit_cost_bps_fy1", "credit_cost_bps_fy2")})
        bank["roe_target"] = _roe_t(bank_in.get("roe_target"))
        ins = {k: _guidance_rate(ins_in.get(k)) for k in ("premium_growth_fy1", "premium_growth_fy2", "combined_ratio_fy1", "combined_ratio_fy2",
                                                          "investment_yield_fy1", "investment_yield_fy2", "payout_ratio")}
        ins["roe_target"] = _roe_t(ins_in.get("roe_target"))
        if any(v is not None for v in bank.values()) or any(v is not None for v in ins.values()):
            family_metrics = {"family": fam, "bank": (bank if any(v is not None for v in bank.values()) else None),
                              "insurer": (ins if any(v is not None for v in ins.values()) else None)}
    return {
        "family_metrics": family_metrics,
        "medium_term_target": medium_term,
        "as_of": (str(parsed.get("as_of")) if parsed.get("as_of") else None),
        "fiscal_year_1": (str(parsed.get("fiscal_year_1")) if parsed.get("fiscal_year_1") else None),
        "fiscal_year_2": (str(parsed.get("fiscal_year_2")) if parsed.get("fiscal_year_2") else None),
        "guidance": guidance,
        "consensus": consensus,
        "guidance_vs_consensus_pct": _guidance_rate(parsed.get("guidance_vs_consensus_pct")),
        "track_record": (str(parsed.get("track_record"))[:160] if parsed.get("track_record") else None),
        "estimates": est,
        "rationale": (str(parsed.get("rationale"))[:400] if parsed.get("rationale") else None),
        "confidence": conf,
        "citations": citations[:8],
    }


def _extract_guidance_estimates(
    sdk_client,
    model_name: str,
    sections: dict[str, str],
    final_report: str,
    ticker: str,
    retry_directive: str = "",
) -> dict:
    """Section 2G -> {guidance, consensus, estimates{bear,base,bull}, confidence, ...}.
    {} when the report carries nothing about guidance or the model returns no base
    FY+1 revenue growth. The thinking budget is the point of this call."""
    src = _guidance_source_text(sections, final_report)
    if not src.strip():
        return {}
    try:
        budget = _guidance_thinking_budget()
        resp = _call_llm_with_rate_retry(
            sdk_client,
            extractor_name="guidance_estimates",
            ticker=ticker,
            model=model_name,
            max_tokens=budget + 2500,
            thinking=_thinking_for_estimates(model_name),
            system=_GUIDANCE_ESTIMATES_SYSTEM + (("\n\n" + retry_directive) if retry_directive else ""),
            messages=[{
                "role": "user",
                "content": (
                    f"Ticker: {ticker}\n\n"
                    f"Section 2G — Management guidance → financial estimates:\n{src[:14000]}"
                ),
            }],
        )
        raw = "".join(getattr(b, "text", "") or "" for b in resp.content)   # thinking blocks carry no .text
        parsed = _parse_llm_json(raw, extractor_name="guidance_estimates")
        out = _normalize_guidance_estimates(parsed) if isinstance(parsed, dict) else {}
        if out:
            out["_model"] = model_name
            out["_thinking"] = _thinking_for_estimates(model_name)
        return out
    except Exception as exc:  # noqa: BLE001
        print(f"  [guidance_estimates {ticker}] extractor FAILED: {type(exc).__name__}: {exc}")
        return {}


# ── Segment-scenario extractor (probabilistic SOTP 12m) ──────────────────────

def _extract_segment_scenarios(
    sdk_client,
    model_name: str,
    sections: dict[str, str],
    deep_research: str,
    ticker: str,
) -> dict:
    """
    LLM pass over the deep research report to produce per-segment 12-month
    growth SCENARIO TREES (probabilities + rates + evidence + confidence).

    The output is consumed by the probabilistic SOTP 12m method: each segment
    draws a scenario weighted by its probability during Monte Carlo, so the
    distribution of IVs captures right-tail hypergrowth (NVDA data center,
    biotech launches) and left-tail contraction (AI capex pullback).

    NO CLAMP on rates — the LLM is trusted to reason over the research
    evidence and produce defensible scenarios, including >100% or <-30%
    when the evidence supports it. The evidence field surfaces that logic
    in the audit trail.

    Returns a dict mapping segment-name → scenario block:
        {
          "<segment>": {
             "scenarios": [{"prob": float, "rate": float, "label": str}, ...],
             "evidence":  str,
             "confidence": "low"|"medium"|"high",
          },
          ...
        }

    Invalid outputs (prob sum out-of-tolerance, missing fields, model error)
    collapse to {} so the downstream SOTP falls back to deterministic mode.
    """
    if not deep_research and not sections:
        return {}

    # Prefer structured sections; fall back to full report text
    section_2d = sections.get("2d") or sections.get("2D") or ""
    section_2f = sections.get("2f") or sections.get("2F") or ""
    section_2e = sections.get("2e") or sections.get("2E") or ""
    combined = (section_2d + "\n\n" + section_2e + "\n\n" + section_2f).strip()
    if not combined:
        # Use first 6000 chars of the full report as context
        combined = (deep_research or "")[:6000]
    if not combined:
        return {}

    try:
        resp = _call_llm_with_rate_retry(
            sdk_client,
            extractor_name="segment_scenarios",
            ticker=ticker,
            model=model_name,
            max_tokens=1500,
            temperature=0.1,
            system=(
                "You are a sector research analyst producing probabilistic 12-month "
                "growth scenarios for each major revenue segment. Read the provided "
                "research excerpts and output ONLY valid JSON — no commentary, no "
                "markdown fences.\n\n"
                "Schema: an object mapping segment-name to a scenario block. Each "
                "segment block has:\n"
                "  - scenarios: array of 2-6 items, each with {prob, rate, label}\n"
                "      prob  — float 0..1, all probs in one segment MUST sum to 1.0 (±0.02)\n"
                "      rate  — 12-month revenue growth rate as decimal (0.15 = 15%);\n"
                "              NO CAP — use high values (>1.0) when evidence supports\n"
                "              hypergrowth, negative values when research indicates\n"
                "              contraction. Defend the rate in evidence.\n"
                "      label — short narrative name for the scenario (≤40 chars)\n"
                "  - evidence: one-sentence justification citing the research signal\n"
                "                (≤200 chars)\n"
                "  - confidence: 'low' | 'medium' | 'high'\n\n"
                "Rules:\n"
                "  * Segment names must match the exact terminology used in the research "
                "    (e.g. 'Services', 'iPhone', 'AWS', 'Intelligent Cloud', 'Data center').\n"
                "  * Produce scenarios only for major segments mentioned in the research.\n"
                "    If the research doesn't substantiate a forecast for a segment, OMIT it.\n"
                "  * Scenarios should span realistic outcomes — include at least one downside, "
                "    one base, one upside when evidence permits.\n"
                "  * For high-uncertainty segments (binary drug approvals, new-product launches), "
                "    include an explicit tail scenario with appropriate probability.\n"
                "  * confidence='high' only when research explicitly supports the distribution\n"
                "    (management guidance, clear analyst consensus); 'medium' is the default\n"
                "    when directionally supported; 'low' when inferred.\n\n"
                "If the research is too thin for ANY segment, return {} (empty object)."
            ),
            messages=[{
                "role": "user",
                "content": (
                    f"Ticker: {ticker}\n\n"
                    f"Research excerpts (cycle + risk + KPI sections):\n{combined[:20000]}"
                ),
            }],
        )
        raw = "".join(b.text for b in resp.content if hasattr(b, "text"))
        parsed = _parse_llm_json(raw, extractor_name="segment_scenarios")
        if parsed is None or not isinstance(parsed, dict):
            return {}

        # Validate each segment block — invalid blocks dropped silently
        out: dict[str, dict] = {}
        for seg_name, block in parsed.items():
            if not isinstance(block, dict):
                continue
            scenarios = block.get("scenarios")
            if not isinstance(scenarios, list) or len(scenarios) < 1:
                continue
            cleaned: list[dict] = []
            prob_sum = 0.0
            for s in scenarios:
                if not isinstance(s, dict):
                    continue
                try:
                    p = float(s.get("prob"))
                    r = float(s.get("rate"))
                except (TypeError, ValueError):
                    continue
                if not (0.0 <= p <= 1.0):
                    continue
                cleaned.append({
                    "prob":  p,
                    "rate":  r,
                    "label": str(s.get("label", ""))[:60],
                })
                prob_sum += p
            # Probabilities must sum to ~1.0 (±0.02 tolerance)
            if not cleaned or abs(prob_sum - 1.0) > 0.02:
                continue
            out[str(seg_name)] = {
                "scenarios":  cleaned,
                "evidence":   str(block.get("evidence", ""))[:300],
                "confidence": str(block.get("confidence", "medium")).lower(),
            }
        return out
    except Exception as _exc:
        print(f"  [segment_scenarios {ticker}] extractor FAILED: {type(_exc).__name__}: {_exc}")
        return {}


# ── SaaS metrics extractor (Rule of 40 + NRR + CAC + Magic Number) ───────────

def _extract_saas_metrics(
    sdk_client,
    model_name: str,
    sections: dict[str, str],
    deep_research: str,
    ticker: str,
) -> dict:
    """
    LLM pass to extract SaaS-specific KPIs that drive Tech valuation overlays:
    NRR, gross retention, CAC payback, Rule of 40, magic number, RPO growth.

    Consumed by:
      * Rule of 40 method in dcf_agent._compute_method_value (tier multiplier)
      * NRR confidence weight on EV/Revenue weight in Growth SaaS blend
      * Growth premium modifier for NRR > 120% (best-in-class retention)

    Returns {} when ticker isn't a SaaS / tech company or research too thin.
    Numeric fields validated with clamps.
    """
    if not deep_research and not sections:
        return {}

    section_2a = sections.get("2a") or sections.get("2A") or ""
    section_2d = sections.get("2d") or sections.get("2D") or ""
    section_2f = sections.get("2f") or sections.get("2F") or ""
    # Focus on 2F — the sector-specific KPI framework is where NRR / CAC /
    # Rule of 40 / Magic Number / Capital ratios / Pipeline assets / REIT
    # metrics / Bank metrics all live. 2A (profit pool) and 2D (cycle) are
    # context but don't contain the structured KPIs the extractor needs;
    # including them diluted the LLM's attention and hit the truncation
    # ceiling on rich reports (DDOG 2A+2D = 7800 chars → 2F starved to 200
    # chars → only RPO extracted from 2A preload data, missing NRR/CAC/
    # Magic/R40 that sit in 2F). Use 2F only. Falls back to full deep
    # research text when 2F is missing or too short.
    combined = section_2f.strip()
    if len(combined) < 500:
        combined = (section_2a + "\n\n" + section_2d + "\n\n" + section_2f).strip()
    if not combined or len(combined) < 500:
        combined = (deep_research or "")[:20000]
    if not combined:
        return {}

    # System prompt shared between first attempt and retry
    _system_prompt = (
        # Simplified 2026-04-24: the previous 40-line prompt with
        # derivation hints ("compute ONLY when 4 inputs explicitly
        # cited") made Qwen overly cautious — it returned {} on DDOG
        # despite NRR 120%, Rule of 40 57.2, Magic Number 0.61 all
        # present in 2F. The diagnostic path with this shorter prompt
        # returned 7 validated KPIs from the same input. Matching the
        # diagnostic's prompt structure for the real extractor too.
        "You are a SaaS / tech-company analyst. Extract structured KPIs "
        "from the research and return ONLY valid JSON (no markdown fences, "
        "no commentary).\n\n"
        "Schema (all fields OPTIONAL — omit if not substantiated):\n"
        "  nrr_pct: float (0.80-1.50, net revenue retention as decimal)\n"
        "  gross_retention_pct: float (0.80-1.00)\n"
        "  cac_payback_months: float (3-60)\n"
        "  ltv_cac_ratio: float (1-15) — COHORT-MATCHED: CAC = period S&M / NEW customers added (NOT total customers); LTV = (cohort ACV × gross margin) / annual churn. Elite SaaS 7-15x. If your derivation gives >15, you almost certainly used total-customers / blended-ACV — recompute with the new-customer cohort and the cohort-specific ACV before reporting.\n"
        "  rule_of_40_score: float (-30 to 120, growth% + FCF margin%)\n"
        "  magic_number: float (0.1-3.0)\n"
        "  rpo_growth_yoy: float (-0.20 to 0.80)\n"
        "  billings_growth_yoy: float (-0.20 to 0.80)\n"
        "  evidence: string ≤300 chars\n\n"
        "Rules: Return {} if not SaaS. Convert percentages to decimals "
        "(120% NRR → 1.20; 57 Rule of 40 score → 57)."
    )
    _user_content = (
        f"Ticker: {ticker}\n\n"
        f"Research excerpts:\n{combined[:20000]}"
    )
    # Stricter prompt variant for retry — emphasizes "extract aggressively"
    # to push Qwen out of the conservative "omit anything unclear" sampling
    # path that sometimes produces {} on the first call.
    _retry_system_prompt = _system_prompt + (
        "\n\nIMPORTANT: If the research mentions ANY of these metrics — even "
        "approximately (e.g. '~125% NRR', 'about 0.7 Magic Number') — EXTRACT "
        "them. Return {} ONLY if the company is not a SaaS / subscription "
        "business. Do not omit fields that have any supporting mention in the "
        "research."
    )

    # Numeric KPI field names — used to detect empty-response for retry-on-empty.
    # Hoisted above the try block so retry logic can reference it before
    # the main _clamps dict is constructed below.
    _numeric_kpi_keys = {
        "nrr_pct", "gross_retention_pct", "cac_payback_months",
        "ltv_cac_ratio", "rule_of_40_score", "magic_number",
        "rpo_growth_yoy", "billings_growth_yoy",
    }

    def _numeric_kpi_count(parsed_dict) -> int:
        """Count fields in parsed dict that are extractable numeric KPIs
        (excludes evidence string). Determines whether Qwen returned real
        data vs a mostly-empty response."""
        if not isinstance(parsed_dict, dict):
            return 0
        return sum(
            1 for k, v in parsed_dict.items()
            if k in _numeric_kpi_keys and isinstance(v, (int, float))
        )

    try:
        # ── First call ────────────────────────────────────────────────────
        resp = _call_llm_with_rate_retry(
            sdk_client,
            extractor_name="saas_metrics",
            ticker=ticker,
            model=model_name,
            max_tokens=500,
            temperature=0.1,
            system=_system_prompt,
            messages=[{"role": "user", "content": _user_content}],
        )
        raw = "".join(b.text for b in resp.content if hasattr(b, "text"))
        parsed = _parse_llm_json(raw, extractor_name="saas_metrics")

        # ── Retry-on-empty: if first call returned no numeric KPIs, try ────
        # ── once more with a sharper prompt. Addresses Qwen's non-deterministic
        # ── tendency to return {} or {"evidence": ...} on ~20% of first calls
        # ── despite the 2F content clearly containing NRR / Magic Number /
        # ── Rule of 40 etc. Observed on SNOW 2026-04-24: first call {} →
        # ── re-extract second call returned 5 KPIs from same input.
        _first_numeric_count = _numeric_kpi_count(parsed) if isinstance(parsed, dict) else 0
        _retried = False
        if isinstance(parsed, dict) and _first_numeric_count == 0 and combined and len(combined) >= 500:
            print(
                f"  [saas_metrics {ticker}] first call returned 0 numeric KPIs "
                f"(parsed_keys={sorted(parsed.keys())}), retrying with sharper prompt..."
            )
            try:
                resp2 = _call_llm_with_rate_retry(
                    sdk_client,
                    extractor_name="saas_metrics_retry",
                    ticker=ticker,
                    model=model_name,
                    max_tokens=500,
                    system=_retry_system_prompt,
                    messages=[{"role": "user", "content": _user_content}],
                )
                raw2 = "".join(b.text for b in resp2.content if hasattr(b, "text"))
                parsed2 = _parse_llm_json(raw2, extractor_name="saas_metrics_retry")
                if isinstance(parsed2, dict) and _numeric_kpi_count(parsed2) > 0:
                    # Retry won — use its result
                    raw = raw2
                    parsed = parsed2
                    _retried = True
            except Exception as _retry_exc:
                print(f"  [saas_metrics {ticker}] retry failed: {type(_retry_exc).__name__}: {_retry_exc}")

        # Diagnostic: shows raw response length + parsed state so ops can
        # distinguish (a) Qwen returned unparseable text (b) Qwen returned
        # valid JSON with no KPIs (c) KPIs came back but failed clamp
        # validation. Helps triage "saas_metrics empty" reports without
        # re-running the full pipeline.
        _raw_preview = (raw or "")[:200].replace("\n", " ⏎ ")
        _parsed_keys = sorted(parsed.keys()) if isinstance(parsed, dict) else []
        _retry_tag = " [after retry]" if _retried else ""
        print(
            f"  [saas_metrics {ticker}]{_retry_tag} input={len(combined)} chars · "
            f"raw_response={len(raw or '')} chars · "
            f"parsed_type={type(parsed).__name__} · "
            f"parsed_keys={_parsed_keys} · "
            f"preview={_raw_preview!r}"
        )

        if parsed is None or not isinstance(parsed, dict):
            return {}

        out: dict = {}
        _clamps = {
            "nrr_pct":              (0.80, 1.50),
            "gross_retention_pct":  (0.80, 1.00),
            "cac_payback_months":   (3, 60),
            "ltv_cac_ratio":        (1, 15),
            "rule_of_40_score":     (-30, 120),
            "magic_number":         (0.1, 3.0),
            "rpo_growth_yoy":       (-0.20, 0.80),
            "billings_growth_yoy":  (-0.20, 0.80),
        }
        # Track clamp rejections so ops can see when the LLM returned the
        # right key but out-of-range value (e.g. "120" instead of 1.20 for NRR).
        _dropped = []
        for k, (lo, hi) in _clamps.items():
            v = parsed.get(k)
            if v is None:
                continue
            if isinstance(v, (int, float)) and lo <= v <= hi:
                out[k] = float(v)
            else:
                _dropped.append(f"{k}={v!r}(range {lo}-{hi})")
        if _dropped:
            print(f"  [saas_metrics {ticker}] dropped (out-of-range or wrong type): {_dropped}")
        if "evidence" in parsed:
            out["evidence"] = str(parsed["evidence"])[:300]
        return out
    except Exception as _exc:
        # Surface the real error — previously silent "return {}" hid Qwen
        # rate limits, auth errors, and API timeouts.
        print(f"  [saas_metrics {ticker}] extractor FAILED: {type(_exc).__name__}: {_exc}")
        return {}


def _compute_saas_metrics_fallback(
    raw_financials: dict | None,
    existing_saas_metrics: dict | None,
) -> dict:
    """
    Fill null saas_metrics fields with FMP-computed values where possible.

    LLM extraction (from research text) runs first via _extract_saas_metrics;
    this function runs AFTER and only populates fields that came back empty.
    LLM-extracted values always take precedence — we never overwrite them.

    Self-computable metrics (require only FMP line items):
      - rule_of_40_score     → revenue_growth_% + FCF_margin_%
      - magic_number         → (revenue YoY $) / selling_and_marketing_expense
      - cac_payback_months   → S&M × 12 / (revenue_growth × gross_margin)
      - billings_growth_yoy  → Δ (revenue + deferred_revenue) YoY

    Research-only metrics (not computable without cohort / customer data):
      - nrr_pct
      - gross_retention_pct
      - ltv_cac_ratio
      - rpo_growth_yoy  (unless FMP exposes RPO; currently skipped)

    Returns a new dict — does not mutate `existing_saas_metrics`.
    """
    out: dict = dict(existing_saas_metrics or {})

    if not raw_financials or not isinstance(raw_financials, dict):
        return out

    # Latest and prior-year FY rows
    fy_keys = sorted(
        k for k in raw_financials
        if isinstance(raw_financials.get(k), dict)
    )
    if len(fy_keys) < 2:
        return out

    latest = raw_financials[fy_keys[-1]]
    prev = raw_financials[fy_keys[-2]]

    def _num(d: dict, key: str) -> float | None:
        v = d.get(key)
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    revenue = _num(latest, "revenue")
    prev_revenue = _num(prev, "revenue")
    fcf = _num(latest, "free_cash_flow")
    sm_spend = _num(latest, "selling_and_marketing_expense")
    gross_profit = _num(latest, "gross_profit")
    deferred_rev = _num(latest, "deferred_revenue")
    prev_deferred_rev = _num(prev, "deferred_revenue")

    # ── Rule of 40 ────────────────────────────────────────────────────────────
    # Always computable when revenue + FCF available across 2 FYs
    if out.get("rule_of_40_score") is None and all(
        v is not None and v > 0 for v in [revenue, prev_revenue]
    ) and fcf is not None:
        rev_growth_pct = (revenue / prev_revenue - 1) * 100
        fcf_margin_pct = (fcf / revenue) * 100
        score = rev_growth_pct + fcf_margin_pct
        # Apply same clamp range the extractor uses
        if -30 <= score <= 120:
            out["rule_of_40_score"] = round(score, 1)

    # ── Magic Number ──────────────────────────────────────────────────────────
    # (Revenue YoY $ change) / S&M spend. Approximates net_new_ARR / S&M.
    if out.get("magic_number") is None and all(
        v is not None for v in [revenue, prev_revenue, sm_spend]
    ) and sm_spend and abs(sm_spend) > 0:
        net_new_ar = revenue - prev_revenue
        mn = net_new_ar / abs(sm_spend)
        if 0.1 <= mn <= 3.0:
            out["magic_number"] = round(mn, 2)

    # ── CAC Payback ───────────────────────────────────────────────────────────
    # S&M × 12 / (revenue_growth × gross_margin). Months.
    if out.get("cac_payback_months") is None and all(
        v is not None for v in [revenue, prev_revenue, sm_spend, gross_profit]
    ):
        net_new_ar = revenue - prev_revenue
        gross_margin_ratio = gross_profit / revenue if revenue > 0 else 0
        if net_new_ar > 0 and gross_margin_ratio > 0 and sm_spend:
            cac_payback = (abs(sm_spend) * 12) / (net_new_ar * gross_margin_ratio)
            if 3 <= cac_payback <= 60:
                out["cac_payback_months"] = round(cac_payback, 1)

    # ── Billings Growth YoY ──────────────────────────────────────────────────
    # Δ (revenue + deferred_revenue) YoY. Leading indicator for ARR growth.
    if out.get("billings_growth_yoy") is None and all(
        v is not None for v in [revenue, prev_revenue, deferred_rev, prev_deferred_rev]
    ) and prev_revenue > 0:
        billings_latest = revenue + deferred_rev
        billings_prev = prev_revenue + prev_deferred_rev
        if billings_prev > 0:
            growth = (billings_latest / billings_prev) - 1
            if -0.20 <= growth <= 0.80:
                out["billings_growth_yoy"] = round(growth, 3)

    # Evidence field — note computed fallback for audit trail
    if out.get("evidence"):
        existing_ev = out["evidence"]
        if "computed" not in existing_ev.lower():
            out["evidence"] = f"{existing_ev}  [+FMP fallback: filled missing fields from raw_financials]"
    elif len(out) > 0 and "rule_of_40_score" in out:
        out["evidence"] = "FMP fallback: Rule of 40 / Magic Number / CAC Payback / Billings computed from revenue, FCF, S&M, deferred_revenue across FYs"

    return out


# ── Bank metrics extractor (RI target ROE + CET1 override) ───────────────────

def _extract_bank_metrics(
    sdk_client,
    model_name: str,
    sections: dict[str, str],
    deep_research: str,
    ticker: str,
    retry_directive: str = "",
) -> dict:
    """
    LLM pass to extract bank-specific metrics that override DCF engine defaults:
    CET1 ratio, NIM, efficiency ratio, NPL, management target ROE, LDR.

    Consumed by:
      * _compute_excess_capital via most_recent["_bank_cet1_research"]
      * _compute_residual_income_2stage via most_recent["_bank_target_roe_research"]
      * AFFO-gated sustainability signal in audit

    Returns {} when ticker isn't a bank or research too thin. Invalid numeric
    fields are dropped silently (clamped to safe ranges).
    """
    if not deep_research and not sections:
        return {}

    section_2a = sections.get("2a") or sections.get("2A") or ""
    section_2d = sections.get("2d") or sections.get("2D") or ""
    section_2f = sections.get("2f") or sections.get("2F") or ""
    # Focus on 2F — the sector-specific KPI framework is where NRR / CAC /
    # Rule of 40 / Magic Number / Capital ratios / Pipeline assets / REIT
    # metrics / Bank metrics all live. 2A (profit pool) and 2D (cycle) are
    # context but don't contain the structured KPIs the extractor needs;
    # including them diluted the LLM's attention and hit the truncation
    # ceiling on rich reports (DDOG 2A+2D = 7800 chars → 2F starved to 200
    # chars → only RPO extracted from 2A preload data, missing NRR/CAC/
    # Magic/R40 that sit in 2F). Use 2F only. Falls back to full deep
    # research text when 2F is missing or too short.
    combined = section_2f.strip()
    if len(combined) < 500:
        combined = (section_2a + "\n\n" + section_2d + "\n\n" + section_2f).strip()
    if not combined or len(combined) < 500:
        combined = (deep_research or "")[:20000]
    if not combined:
        return {}

    try:
        resp = _call_llm_with_rate_retry(
            sdk_client,
            extractor_name="bank_metrics",
            ticker=ticker,
            model=model_name,
            max_tokens=600,
            temperature=0.1,
            system=(
                "You are a bank / financial institution analyst. Extract structured "
                "metrics from the research and return ONLY valid JSON (no markdown "
                "fences, no commentary).\n\n"
                "Schema (all fields OPTIONAL — omit if not substantiated by research):\n"
                "  cet1_ratio:              float (0.05-0.25, latest CET1 as decimal)\n"
                "  nim_pct:                 float (0.005-0.08, last-quarter NIM decimal)\n"
                "  efficiency_ratio:        float (0.30-0.80, op_exp / total income)\n"
                "  npl_ratio:               float (0.0-0.10, non-performing loan %)\n"
                "  npl_coverage_ratio:      float (0.30-3.00, loan-loss reserves / NPLs;\n"
                "                                  e.g. OCBC reports 150% → 1.50)\n"
                "  net_charge_offs_pct:     float (0.0-0.05, annualized NCO / avg loans)\n"
                "  management_target_roe:   float (0.05-0.25, through-cycle ROE/ROTCE\n"
                "                                  target cited in earnings calls)\n"
                "  cost_of_equity:          float (0.05-0.20, cost of equity used in\n"
                "                                  the analyst's GGM/DDM valuation;\n"
                "                                  e.g. 'COE: 8.6%' -> 0.086)\n"
                "  equity_risk_premium:     float (0.02-0.12, equity/market risk premium\n"
                "                                  used to build the cost of equity)\n"
                "  terminal_growth_rate:    float (0.0-0.06, terminal growth rate g in\n"
                "                                  the Gordon Growth Model; 'g: 3.3%' -> 0.033)\n"
                "  target_price_to_book:    float (0.2-5.0, justified/target P/B or P/BV\n"
                "                                  multiple the analyst applies to BVPS;\n"
                "                                  e.g. 'we assume a 2.51x FY26e P/BV' -> 2.51)\n"
                "  credit_cost_bps:         float (0-300, guided credit cost / specific\n"
                "                                  provisions in bps; 'SP at 17-20bps' -> 18.5)\n"
                "  loan_to_deposit_ratio:   float (0.40-1.20)\n"
                "  dividend_payout_ratio:   float (0.10-0.90)\n"
                "  loan_growth_yoy:         float (-0.10 to 0.30, most recent FY)\n"
                "  deposit_growth_yoy:      float (-0.10 to 0.30)\n"
                "  management_overlays_bn:  float (0-50, management overlay / general\n"
                "                                  provisions in BILLIONS of reporting currency;\n"
                "                                  e.g. OCBC 'S$700m in mgmt overlays' → 0.70)\n"
                "  nim_rate_sensitivity_bps: float (0-30, bps NIM change per 1 bp rate\n"
                "                                   change; e.g. DBS on OCBC '11 bps' → 11.0)\n"
                "  forward_loan_growth_guidance: string ≤200 chars (mgmt forward guidance\n"
                "                                   quote; e.g. 'mid-single digit for FY26F')\n"
                "  forward_nim_guidance:    string ≤200 chars (mgmt forward NIM commentary;\n"
                "                                   e.g. 'NIM pressure to continue into FY26F')\n"
                "  evidence:                string ≤300 chars citing the source\n\n"
                "Rules:\n"
                "  * Return {} if the research doesn't discuss a bank / lender.\n"
                "  * Only include fields EXPLICITLY substantiated by the research.\n"
                "  * cet1_ratio: reported in bank regulatory filings & earnings calls.\n"
                "    Convert to decimal (15.3% → 0.153).\n"
                "  * cost_of_equity / terminal_growth_rate / target_price_to_book:\n"
                "    broker notes state these in a valuation table, e.g. 'Gordon Growth\n"
                "    Model (COE: 8.6%, g: 3.3%)' and 'Target Price to Book 2.51'. These\n"
                "    three ARE the bank price target - target P/B = (ROE - g) / (COE - g)\n"
                "    - so extract them whenever a valuation table is present.\n"
                "  * credit_cost_bps: take the midpoint of a guided range.\n"
                "  * management_target_roe: look for phrases like 'targets X% ROE/ROTCE',\n"
                "    'through-the-cycle ROE target', 'aspires to Y% ROTCE'. Convert to\n"
                "    decimal (17% → 0.17).\n"
                "  * efficiency_ratio: lower is better; reported as decimal (55% → 0.55).\n"
                "  * npl_coverage_ratio: reported as multiple/percentage of provisions to NPL.\n"
                "    150% → 1.50. Above 1.0 = over-provisioned (conservative); below 1.0 =\n"
                "    under-provisioned (aggressive).\n"
                "  * management_overlays_bn: specific disclosed management overlay / general\n"
                "    provision buffer. Report in billions (700m → 0.70; 2.3bn → 2.30).\n"
                "  * nim_rate_sensitivity_bps: reported in analyst models / bank disclosures as\n"
                "    'X bps NIM sensitivity per 1 bp rate change'. Report the X value directly.\n"
                "  * forward_*_guidance: verbatim or near-verbatim management quote describing\n"
                "    forward NIM / loan growth expectations. Keep ≤200 chars.\n"
            ) + retry_directive,
            messages=[{
                "role": "user",
                "content": (
                    f"Ticker: {ticker}\n\n"
                    f"Research excerpts:\n{combined[:20000]}"
                ),
            }],
        )
        raw = "".join(b.text for b in resp.content if hasattr(b, "text"))
        parsed = _parse_llm_json(raw, extractor_name="bank_metrics")
        if parsed is None or not isinstance(parsed, dict):
            return {}

        out: dict = {}
        _clamps = {
            "cet1_ratio":             (0.05, 0.25),
            "nim_pct":                (0.005, 0.08),
            "efficiency_ratio":       (0.30, 0.80),
            "npl_ratio":              (0.0, 0.15),
            "npl_coverage_ratio":     (0.30, 3.00),
            "net_charge_offs_pct":    (0.0, 0.05),
            "management_target_roe":  (0.05, 0.25),
            "cost_of_equity":         (0.05, 0.20),
            "equity_risk_premium":    (0.02, 0.12),
            "terminal_growth_rate":   (0.0, 0.06),
            "target_price_to_book":   (0.2, 5.0),
            "credit_cost_bps":        (0.0, 300.0),
            "loan_to_deposit_ratio":  (0.40, 1.20),
            "dividend_payout_ratio":  (0.0, 1.0),
            "loan_growth_yoy":        (-0.30, 0.40),
            "deposit_growth_yoy":     (-0.30, 0.40),
            "management_overlays_bn": (0.0, 50.0),
            "nim_rate_sensitivity_bps": (0.0, 30.0),
        }
        for k, (lo, hi) in _clamps.items():
            v = parsed.get(k)
            if isinstance(v, (int, float)) and lo <= v <= hi:
                out[k] = float(v)

        # String fields — truncate to bound
        for k, max_len in (
            ("evidence", 300),
            ("forward_loan_growth_guidance", 200),
            ("forward_nim_guidance", 200),
        ):
            if k in parsed and isinstance(parsed[k], str) and parsed[k].strip():
                out[k] = str(parsed[k])[:max_len]

        return out
    except Exception as _exc:
        print(f"  [bank_metrics {ticker}] extractor FAILED: {type(_exc).__name__}: {_exc}")
        return {}


# ── REIT metrics extractor (NAV cap-rate override) ───────────────────────────

def _extract_insurance_metrics(
    sdk_client,
    model_name: str,
    sections: dict[str, str],
    deep_research: str,
    ticker: str,
    retry_directive: str = "",
) -> dict:
    """
    Insurance KPIs extractor. As of PR #1 (sector_kpi_framework), this
    delegates to the generic framework extractor — the schema, clamps, and
    completeness scoring all come from SECTOR_KPI_FRAMEWORK["Insurance"].

    Kept as a named entry point so the ThreadPoolExecutor task map and any
    external callers continue to work unchanged. The hand-written body below
    is the legacy implementation and is unreachable as long as the framework
    entry exists; left in place as a fallback if the framework lookup fails.

    Consumed by:
      * Combined-ratio gate in _compute_method_value (P&C: combined > 1.00 → P/BV haircut)
      * VNB-margin / Embedded Value methods for Life insurers
      * Solvency II SCR ratio gate (capital adequacy — analogue to bank CET1)
      * Reserve-release quality flag (favourable PYD inflates near-term ROE)

    Returns {} when ticker isn't an insurer or research too thin.
    Numeric fields validated with clamps.

    Note on FMP overlap: book_yield (investment_income / invested_assets) and
    dividend_payout_ratio are computed deterministically from FMP in the
    consumer block and are intentionally NOT in this schema — having the LLM
    extract them would double-count and risk silent disagreement with the books.
    """
    # ── Framework path (PR #1) ─────────────────────────────────────────────
    # Delegate to the generic framework extractor when SECTOR_KPI_FRAMEWORK
    # has an "Insurance" entry. Returns {} if framework lookup fails, in
    # which case we fall through to the legacy hand-written body below.
    try:
        from src.data.sector_kpi_framework import (
            SECTOR_KPI_FRAMEWORK,
            extract_via_framework,
        )
        if "Insurance" in SECTOR_KPI_FRAMEWORK:
            return extract_via_framework(
                sdk_client, model_name, sections, deep_research, ticker,
                profile_name="Insurance",
                retry_directive=retry_directive,
            )
    except Exception as _exc:
        print(f"  [insurance_metrics {ticker}] framework delegation FAILED: {type(_exc).__name__}: {_exc}")
        # fall through to legacy body

    if not deep_research and not sections:
        return {}

    section_2a = sections.get("2a") or sections.get("2A") or ""
    section_2d = sections.get("2d") or sections.get("2D") or ""
    section_2f = sections.get("2f") or sections.get("2F") or ""
    combined = (section_2a + "\n\n" + section_2d + "\n\n" + section_2f).strip()
    if not combined or len(combined) < 500:
        combined = (deep_research or "")[:8000]
    if not combined:
        return {}

    try:
        resp = sdk_client.messages.create(
            model=model_name,
            max_tokens=600,
            temperature=0.1,
            system=(
                "You are an insurance-sector analyst (P&C / Life / Health / Reinsurance). "
                "Extract structured KPIs from the research and return ONLY valid JSON "
                "(no markdown fences, no commentary).\n\n"
                "Schema (all fields OPTIONAL — omit if not substantiated by research):\n"
                "  combined_ratio:           float (0.70-1.20, P&C: losses+LAE+expenses / NEP)\n"
                "  loss_ratio:               float (0.40-0.85, losses+LAE / NEP, before reserves)\n"
                "  expense_ratio:            float (0.15-0.40, acquisition+admin / NEP)\n"
                "  vnb_margin:               float (0.05-0.40, Life: VNB / APE)\n"
                "  embedded_value_per_share: float (>0, Life: EV per share, USD or local ccy)\n"
                "  solvency_ratio_scr:       float (1.0-3.0, Solvency II SCR coverage)\n"
                "  reserve_release_pct:      float (-0.05-0.15, PYD / earned premium)\n"
                "  catastrophe_losses_pct:   float (0-0.20, cat losses / NEP, latest qtr)\n"
                "  new_money_yield:          float (0.02-0.10, forward investment yield)\n"
                "  evidence:                 string ≤300 chars citing research source\n\n"
                "Rules:\n"
                "  * Return {} if the company isn't an insurer / reinsurer.\n"
                "  * Convert all percentages to decimals (95.3% → 0.953; 18% VNB → 0.18).\n"
                "  * combined_ratio: look for 'combined ratio of X%', '100.X CR', '95.4 CR'.\n"
                "    P&C only — Life insurers don't report this; omit field for Life-only names.\n"
                "  * loss_ratio + expense_ratio should sum approximately to combined_ratio\n"
                "    (within ±2 pts) — if they don't, prefer combined_ratio and omit components.\n"
                "  * vnb_margin / embedded_value_per_share: Life-insurer non-GAAP metrics from\n"
                "    IR decks ('VNB margin of 22%', 'EV per share $X.XX'). Omit for pure P&C.\n"
                "  * solvency_ratio_scr: Solvency II / RBC ratio (1.0 = at requirement, 1.8 =\n"
                "    180% coverage). Look for 'SCR ratio', 'Solvency II coverage', 'RBC ratio'.\n"
                "  * reserve_release_pct: 'favourable prior-year development', 'PYD', 'reserve\n"
                "    releases of $XB' divided by NEP. Negative if adverse development.\n"
                "  * catastrophe_losses_pct: 'cat losses of $X B', 'X.X pts of CR from cats',\n"
                "    expressed as decimal of NEP for the period.\n"
                "  * new_money_yield: forward yield on newly invested money — distinct from\n"
                "    book yield (which is FMP-derivable). Look for 'reinvestment yield of X%',\n"
                "    'new money yield', 'portfolio yield rolling toward X%'.\n"
            ) + retry_directive,
            messages=[{
                "role": "user",
                "content": (
                    f"Ticker: {ticker}\n\n"
                    f"Research excerpts:\n{combined[:8000]}"
                ),
            }],
        )
        raw = "".join(b.text for b in resp.content if hasattr(b, "text")).strip()
        # C3: robust parse (preamble/postamble/mixed-fence tolerant) — the
        # legacy json.loads silently dropped responses Qwen wrapped in prose.
        parsed = _parse_llm_json(raw, extractor_name="insurance_metrics")
        if not isinstance(parsed, dict):
            return {}

        out: dict = {}
        _clamps = {
            "combined_ratio":           (0.70, 1.20),
            "loss_ratio":               (0.40, 0.85),
            "expense_ratio":            (0.15, 0.40),
            "vnb_margin":               (0.05, 0.40),
            "embedded_value_per_share": (0.0, 1_000_000.0),  # wide — local-ccy units vary
            "solvency_ratio_scr":       (1.0, 3.0),
            "reserve_release_pct":      (-0.05, 0.15),
            "catastrophe_losses_pct":   (0.0, 0.20),
            "new_money_yield":          (0.02, 0.10),
        }
        for k, (lo, hi) in _clamps.items():
            v = parsed.get(k)
            if isinstance(v, (int, float)) and lo <= v <= hi:
                out[k] = float(v)

        # Cross-check: if loss + expense don't reconcile to combined, drop the
        # weaker pair and keep combined as the source of truth.
        if all(k in out for k in ("combined_ratio", "loss_ratio", "expense_ratio")):
            implied = out["loss_ratio"] + out["expense_ratio"]
            if abs(implied - out["combined_ratio"]) > 0.02:
                out.pop("loss_ratio", None)
                out.pop("expense_ratio", None)

        if "evidence" in parsed:
            out["evidence"] = str(parsed["evidence"])[:300]

        return out
    except Exception as _exc:
        print(f"  [insurance_metrics {ticker}] extractor FAILED: {type(_exc).__name__}: {_exc}")
        return {}


def _extract_reit_metrics(
    sdk_client,
    model_name: str,
    sections: dict[str, str],
    deep_research: str,
    ticker: str,
    retry_directive: str = "",
) -> dict:
    """
    LLM pass over the deep research report to extract REIT-specific metrics
    that override DCF engine defaults: portfolio cap rate, occupancy, WALE,
    sub-type mix, geographic mix, DPU-to-AFFO coverage.

    Consumed by the NAV (Cap Rates) method in dcf_agent.py via
    most_recent["cap_rate_market"] (overrides the sub-type default cap rate)
    and by the AFFO-gated DDM via most_recent["sustainable_dpu"].

    Returns a dict. Empty dict when the report doesn't substantiate any REIT
    metrics (non-REIT ticker or thin research).

    Schema:
        {
          "cap_rate_market": float,     # portfolio weighted-average cap rate
                                         # (e.g. 0.075 = 7.5%)
          "occupancy_rate": float,      # 0-1 (e.g. 0.95 = 95%)
          "wale_years": float,          # weighted-avg lease expiry
          "subtype_mix": {
            "office": 0.6, "industrial": 0.2, ...
          },
          "geographic_mix": {
            "Singapore": 0.4, "India": 0.3, "Australia": 0.3
          },
          "dpu_cents": float,           # distribution per unit (local cents)
          "affo_per_unit_cents": float, # AFFO per unit (local cents)
          "leverage_ratio": float,      # debt / NAV (e.g. 0.37 = 37%)
          "evidence": str,              # ≤300 chars — source / justification
        }

    Fields missing from the research are omitted (not present in the dict),
    so the caller checks with .get() and falls through to engine defaults.
    """
    if not deep_research and not sections:
        return {}

    # 2F (KPI framework) is the primary section REITs get analyzed in; 2A
    # (moat/product) carries portfolio composition; 2D (cycle) has rates context
    section_2a = sections.get("2a") or sections.get("2A") or ""
    section_2d = sections.get("2d") or sections.get("2D") or ""
    section_2f = sections.get("2f") or sections.get("2F") or ""
    # Focus on 2F — the sector-specific KPI framework is where NRR / CAC /
    # Rule of 40 / Magic Number / Capital ratios / Pipeline assets / REIT
    # metrics / Bank metrics all live. 2A (profit pool) and 2D (cycle) are
    # context but don't contain the structured KPIs the extractor needs;
    # including them diluted the LLM's attention and hit the truncation
    # ceiling on rich reports (DDOG 2A+2D = 7800 chars → 2F starved to 200
    # chars → only RPO extracted from 2A preload data, missing NRR/CAC/
    # Magic/R40 that sit in 2F). Use 2F only. Falls back to full deep
    # research text when 2F is missing or too short.
    combined = section_2f.strip()
    if len(combined) < 500:
        combined = (section_2a + "\n\n" + section_2d + "\n\n" + section_2f).strip()
    if not combined or len(combined) < 500:
        combined = (deep_research or "")[:20000]
    if not combined:
        return {}

    try:
        resp = _call_llm_with_rate_retry(
            sdk_client,
            extractor_name="reit_metrics",
            ticker=ticker,
            model=model_name,
            max_tokens=800,
            temperature=0.1,
            system=(
                "You are a REIT / real estate analyst. Extract structured metrics from the "
                "provided research excerpts and return ONLY valid JSON (no markdown fences, "
                "no commentary).\n\n"
                "Schema (all fields OPTIONAL — omit if not substantiated by the research):\n"
                "  cap_rate_market:    float (0.03-0.12, portfolio weighted-avg cap rate)\n"
                "                      US-REIT: also accept 'implied cap rate', stabilised cap\n"
                "                      rate, IMPLIED from EV / NOI (e.g. PSA, EXR). Pick the\n"
                "                      portfolio-stabilised value, NOT the broad market range.\n"
                "  occupancy_rate:     float (0.5-1.0, portfolio-weighted occupancy)\n"
                "                      US-REIT: same-store occupancy is fine when 'portfolio-\n"
                "                      weighted' isn't disclosed. Self-storage / residential /\n"
                "                      industrial REITs typically only report same-store.\n"
                "  wale_years:         float (1-15, weighted-avg lease expiry in years)\n"
                "                      OMIT for self-storage REITs (month-to-month structure)\n"
                "                      and residential REITs (12-month leases). Only meaningful\n"
                "                      for net-lease, office, retail, industrial, data center.\n"
                "  subtype_mix:        object mapping ASSET CLASS to fraction of portfolio\n"
                "                      (NOI- or GAV-weighted; sum ≈ 1.0). Extract at the\n"
                "                      FINEST granularity the research discloses — do NOT\n"
                "                      force-collapse disclosed sub-categories into broad\n"
                "                      buckets. Use any snake_case key that reflects the\n"
                "                      research's wording verbatim. Examples:\n"
                "                        office, retail, industrial, logistics, warehouse,\n"
                "                        data_center, interconnection, colocation, lab,\n"
                "                        healthcare, medical_office, senior_housing,\n"
                "                        skilled_nursing, residential, student_housing,\n"
                "                        co_living, hospitality, lodging, self_storage,\n"
                "                        infrastructure, business_park, it_park, flex_office,\n"
                "                        co_working, net_lease, single_tenant, triple_net,\n"
                "                        ground_lease, farmland, timberland, cell_tower,\n"
                "                        mixed_use, other\n"
                "  geographic_mix:     object mapping country/region/city to fraction\n"
                "                      (revenue-weighted OR GAV-weighted). Sub-regions OK\n"
                "                      (e.g. 'us_west', 'bangalore', 'india', 'emea').\n"
                "  -- Singapore REIT disclosure set --\n"
                "  cost_of_debt_pct:           float (0.005-0.12, average all-in cost of debt, decimal (2.7% -> 0.027))\n"
                "  fixed_rate_debt_pct:        float (0.0-1.0, share of borrowings hedged to fixed, decimal)\n"
                "  rental_reversion_pct:       float (-0.4-0.6, portfolio rental reversion, decimal (+10% -> 0.10))\n"
                "  interest_coverage_ratio:    float (0.5-20.0, interest coverage ratio, x)\n"
                "  nav_per_unit:               float (0.05-100.0, NAV per unit, reporting currency)\n"
                "  distribution_yield_pct:     float (0.005-0.25, forward distribution yield, decimal)\n"
                "  distribution_payout_ratio:  float (0.3-1.2, distributable income paid out as DPU, decimal)\n"
                "  sreit_cost_of_equity:       float (0.03-0.15, cost of equity in the analyst DDM, decimal)\n"
                "  sreit_terminal_growth:      float (0.0-0.05, terminal growth g in the analyst DDM, decimal)\n"
                "  dpu_cents:          float (distribution per unit, LOCAL cents/pennies)\n"
                "                      USE FOR S-REITs / HK-REITs only (DPU reported in local\n"
                "                      cents). For US-REITs, use dps_usd field below instead.\n"
                "  affo_per_unit_cents: float (AFFO per unit, same unit as dpu_cents)\n"
                "  dps_usd:            float (annualised dividend per share in USD, 0.01-100)\n"
                "                      US-REITs: PSA $12.00, O $3.16, AMT $6.96, etc.\n"
                "                      Convert quarterly DPS × 4 if research reports quarterly.\n"
                "  core_ffo_per_share: float (annualised Core FFO/AFFO per share USD, 0.10-50)\n"
                "                      US-REIT primary cash-earnings metric. PSA reports Core\n"
                "                      FFO; O reports AFFO; SPG reports FFO. Use whichever is\n"
                "                      the primary metric the REIT cites.\n"
                "  same_store_noi_growth_pct: float (-0.10 to 0.30, decimal)\n"
                "                      Annual or TTM same-store NOI growth. Critical operating\n"
                "                      metric for US-REITs (residential, self-storage, retail,\n"
                "                      industrial). Negative = declining NOI.\n"
                "  leverage_ratio:     float (debt/NAV or aggregate leverage, 0-0.60)\n"
                "                      US-REIT: net debt / total assets, debt-to-EBITDA / 10,\n"
                "                      or debt-to-EV are all acceptable proxies. Pick the\n"
                "                      lowest-noise one the research cites.\n"
                "  evidence:           string ≤300 chars citing the research source\n\n"
                "Rules:\n"
                "  * Return {} if the research doesn't discuss real estate / property assets.\n"
                "  * Only include fields the research EXPLICITLY substantiates. Don't infer\n"
                "    or guess; missing fields signal the DCF engine to use its defaults.\n"
                "  * cap_rate_market should come from cited valuations (CBRE/JLL/Knight Frank),\n"
                "    acquisition cap rates, or implied cap rate from reported NAV. Report as\n"
                "    decimal (0.075 = 7.5%), NOT percentage.\n"
                "  * For SGX/HK REITs, the annual report typically discloses a portfolio\n"
                "    valuation table with per-property cap rates — report the weighted avg.\n"
                "  * dpu_cents and affo_per_unit_cents must be in the SAME LOCAL UNIT (both\n"
                "    Singapore cents, or both Hong Kong cents, or both US pennies).\n"
                "  * subtype_mix examples:\n"
                "    - Research: 'CapitaLand India Trust: 61% IT parks, 11% industrial &\n"
                "      logistics, 8% data centers, 20% other'\n"
                "      → {\"it_park\": 0.61, \"industrial\": 0.11, \"data_center\": 0.08,\n"
                "         \"other\": 0.20}\n"
                "    - Research: 'Realty Income: 100%% single-tenant net-lease retail'\n"
                "      → {\"net_lease\": 1.0}\n"
                "    - Research: 'DLR: 95%% wholesale data center, 5%% interconnection'\n"
                "      → {\"data_center\": 0.95, \"interconnection\": 0.05}\n"
                "    Do NOT force 'IT parks' → 'office' or 'net-lease' → 'retail'. Preserve\n"
                "    the disclosed category taxonomy.\n"
            ) + retry_directive,
            messages=[{
                "role": "user",
                "content": (
                    f"Ticker: {ticker}\n\n"
                    f"Research excerpts (moat + cycle + KPI sections):\n{combined[:20000]}"
                ),
            }],
        )
        raw = "".join(b.text for b in resp.content if hasattr(b, "text"))
        parsed = _parse_llm_json(raw, extractor_name="reit_metrics")
        if parsed is None or not isinstance(parsed, dict):
            return {}

        # Validate + clamp numeric fields into safe ranges (prevent LLM
        # hallucinations from corrupting the DCF). Fields that fail validation
        # are dropped silently.
        out: dict = {}

        _cap = parsed.get("cap_rate_market")
        if isinstance(_cap, (int, float)) and 0.02 < _cap < 0.20:
            out["cap_rate_market"] = float(_cap)

        _occ = parsed.get("occupancy_rate")
        if isinstance(_occ, (int, float)) and 0.3 < _occ <= 1.0:
            out["occupancy_rate"] = float(_occ)

        _wale = parsed.get("wale_years")
        if isinstance(_wale, (int, float)) and 0.5 < _wale < 30:
            out["wale_years"] = float(_wale)

        _lev = parsed.get("leverage_ratio")
        if isinstance(_lev, (int, float)) and 0 <= _lev < 0.80:
            out["leverage_ratio"] = float(_lev)

        _dpu = parsed.get("dpu_cents")
        if isinstance(_dpu, (int, float)) and 0 < _dpu < 500:
            out["dpu_cents"] = float(_dpu)

        # ── Singapore REIT disclosure set ────────────────────────────
        # Gearing, cost of debt, hedged proportion, occupancy, rental
        # reversion and DPU are what every S-REIT results note leads
        # with. The last two are the DDM itself: Singapore brokers
        # state the cost of equity and terminal growth in the valuation
        # line, which makes them extractable rather than assumed.
        _cost_of_debt = parsed.get("cost_of_debt_pct")
        if isinstance(_cost_of_debt, (int, float)) and 0.005 <= _cost_of_debt <= 0.12:
            out["cost_of_debt_pct"] = float(_cost_of_debt)

        _fixed_rate_debt = parsed.get("fixed_rate_debt_pct")
        if isinstance(_fixed_rate_debt, (int, float)) and 0.0 <= _fixed_rate_debt <= 1.0:
            out["fixed_rate_debt_pct"] = float(_fixed_rate_debt)

        _rental_reversion = parsed.get("rental_reversion_pct")
        if isinstance(_rental_reversion, (int, float)) and -0.4 <= _rental_reversion <= 0.6:
            out["rental_reversion_pct"] = float(_rental_reversion)

        _interest_coverag = parsed.get("interest_coverage_ratio")
        if isinstance(_interest_coverag, (int, float)) and 0.5 <= _interest_coverag <= 20.0:
            out["interest_coverage_ratio"] = float(_interest_coverag)

        _nav_per_unit = parsed.get("nav_per_unit")
        if isinstance(_nav_per_unit, (int, float)) and 0.05 <= _nav_per_unit <= 100.0:
            out["nav_per_unit"] = float(_nav_per_unit)

        _distribution_yie = parsed.get("distribution_yield_pct")
        if isinstance(_distribution_yie, (int, float)) and 0.005 <= _distribution_yie <= 0.25:
            out["distribution_yield_pct"] = float(_distribution_yie)

        _distribution_pay = parsed.get("distribution_payout_ratio")
        if isinstance(_distribution_pay, (int, float)) and 0.3 <= _distribution_pay <= 1.2:
            out["distribution_payout_ratio"] = float(_distribution_pay)

        _sreit_cost_of_eq = parsed.get("sreit_cost_of_equity")
        if isinstance(_sreit_cost_of_eq, (int, float)) and 0.03 <= _sreit_cost_of_eq <= 0.15:
            out["sreit_cost_of_equity"] = float(_sreit_cost_of_eq)

        _sreit_terminal_g = parsed.get("sreit_terminal_growth")
        if isinstance(_sreit_terminal_g, (int, float)) and 0.0 <= _sreit_terminal_g <= 0.05:
            out["sreit_terminal_growth"] = float(_sreit_terminal_g)


        _affo = parsed.get("affo_per_unit_cents")
        if isinstance(_affo, (int, float)) and 0 < _affo < 500:
            out["affo_per_unit_cents"] = float(_affo)

        # US-REIT vocabulary (Fix A): captured in addition to S-REIT fields so
        # PSA / EXR / SPG / AMT / O / DLR can populate the framework_metrics
        # bucket via the catalog KPI keys (Fix B in sector_kpi_framework.py).
        _dps = parsed.get("dps_usd")
        if isinstance(_dps, (int, float)) and 0.01 < _dps < 100:
            out["dps_usd"] = float(_dps)

        _ffo = parsed.get("core_ffo_per_share")
        if isinstance(_ffo, (int, float)) and 0.10 < _ffo < 50:
            out["core_ffo_per_share"] = float(_ffo)

        _ssnoi = parsed.get("same_store_noi_growth_pct")
        if isinstance(_ssnoi, (int, float)) and -0.20 <= _ssnoi <= 0.40:
            out["same_store_noi_growth_pct"] = float(_ssnoi)

        _sub = parsed.get("subtype_mix")
        if isinstance(_sub, dict) and _sub:
            cleaned_sub = {}
            for k, v in _sub.items():
                if isinstance(v, (int, float)) and 0 <= v <= 1.0:
                    cleaned_sub[str(k).lower()] = float(v)
            if cleaned_sub and abs(sum(cleaned_sub.values()) - 1.0) < 0.10:
                out["subtype_mix"] = cleaned_sub

        _geo = parsed.get("geographic_mix")
        if isinstance(_geo, dict) and _geo:
            cleaned_geo = {}
            for k, v in _geo.items():
                if isinstance(v, (int, float)) and 0 <= v <= 1.0:
                    cleaned_geo[str(k)] = float(v)
            if cleaned_geo and abs(sum(cleaned_geo.values()) - 1.0) < 0.10:
                out["geographic_mix"] = cleaned_geo

        if "evidence" in parsed:
            out["evidence"] = str(parsed["evidence"])[:300]

        return out
    except Exception as _exc:
        print(f"  [reit_metrics {ticker}] extractor FAILED: {type(_exc).__name__}: {_exc}")
        return {}


# ── Pipeline-asset extractor (rNPV input) ────────────────────────────────────

def _extract_pipeline_assets(
    sdk_client,
    model_name: str,
    sections: dict[str, str],
    deep_research: str,
    ticker: str,
    retry_directive: str = "",
) -> list[dict]:
    """
    LLM pass over the deep research report to extract individual biopharma
    pipeline assets (drugs / therapies / devices) with their current clinical
    phase and peak-sales forecasts.

    Consumed by _compute_rnpv() in dcf_agent.py. Each asset is risk-adjusted
    by phase-appropriate PoS and discounted to today, producing an asset-level
    NPV that is summed across the pipeline.

    Returns a list of asset dicts — an empty list means rNPV falls back to
    its DCF proxy. Invalid individual assets are silently dropped; we trust
    the research but validate field structure.

    Asset schema:
        {
          "name":            str,    # drug/therapy name or indication shorthand
          "phase":           str,    # preclinical | phase_1 | phase_2 | phase_3 |
                                    #  filed | approved (or alias handled by
                                    #  normalize_phase in sector_profiles.py)
          "peak_sales_usd":  float,  # forecast annual peak sales in USD
          "launch_year":     int,    # expected first-year commercial launch
          "indication":      str,    # disease area (optional, informational)
          "evidence":        str,    # source fragment from research (≤200 chars)
        }

    The extractor is intentionally permissive on peak_sales — for pre-approval
    assets with no analyst consensus, the LLM may extract management guidance,
    TAM × reasonable penetration, or comparable-drug sales. Evidence field
    surfaces the reasoning in the audit trail.
    """
    if not deep_research and not sections:
        return []

    # Biopharma pipeline content lives mostly in 2A (moat/product), 2D (cycle)
    # and 2F (KPI framework — which for biopharma is typically trial data /
    # readouts). Fall back to the whole report if sections are thin.
    section_2a = sections.get("2a") or sections.get("2A") or ""
    section_2d = sections.get("2d") or sections.get("2D") or ""
    section_2f = sections.get("2f") or sections.get("2F") or ""
    # Focus on 2F — the sector-specific KPI framework is where NRR / CAC /
    # Rule of 40 / Magic Number / Capital ratios / Pipeline assets / REIT
    # metrics / Bank metrics all live. 2A (profit pool) and 2D (cycle) are
    # context but don't contain the structured KPIs the extractor needs;
    # including them diluted the LLM's attention and hit the truncation
    # ceiling on rich reports (DDOG 2A+2D = 7800 chars → 2F starved to 200
    # chars → only RPO extracted from 2A preload data, missing NRR/CAC/
    # Magic/R40 that sit in 2F). Use 2F only. Falls back to full deep
    # research text when 2F is missing or too short.
    combined = section_2f.strip()
    if len(combined) < 500:
        combined = (section_2a + "\n\n" + section_2d + "\n\n" + section_2f).strip()
    if not combined or len(combined) < 500:
        combined = (deep_research or "")[:20000]
    if not combined:
        return []

    try:
        resp = _call_llm_with_rate_retry(
            sdk_client,
            extractor_name="pipeline_assets",
            ticker=ticker,
            model=model_name,
            max_tokens=2000,
            temperature=0.1,
            system=(
                "You are a biopharma pipeline analyst. Read the provided deep research "
                "excerpts and extract the company's drug/therapy/device pipeline as "
                "structured JSON. Respond ONLY with a valid JSON array — no commentary, "
                "no markdown code fences.\n\n"
                "Schema: array of asset objects, each with:\n"
                "  - name:            string (drug name, therapy code, or indication shorthand)\n"
                "  - phase:           one of: 'preclinical', 'phase_1', 'phase_2', 'phase_3', "
                "'filed', 'approved' (use these exact snake_case keys)\n"
                "  - peak_sales_usd:  number (annual peak sales in USD; use analyst "
                "consensus if cited, otherwise management-disclosed TAM × reasonable "
                "penetration, or comparable-drug sales)\n"
                "  - launch_year:     integer (4-digit year of expected commercial launch; "
                "use current year if already approved/launched)\n"
                "  - indication:      string (short disease/use-case tag; can be empty)\n"
                "  - evidence:        string (≤200 chars, one-sentence source from the research)\n\n"
                "Rules:\n"
                "  * Extract ONLY assets explicitly mentioned in the research. If the research "
                "does not mention a pipeline, return [].\n"
                "  * Include approved/marketed drugs AS WELL AS clinical-stage assets — "
                "the rNPV model values the whole portfolio.\n"
                "  * For approved drugs, use recent annual revenue as peak_sales_usd (or "
                "consensus peak if analysts expect further growth).\n"
                "  * For early-stage assets with no peak-sales forecast, estimate from TAM "
                "× peak market share (e.g. $5B TAM × 15% share = $750M peak). Explain in "
                "evidence.\n"
                "  * Non-biopharma companies: return [].\n"
                "  * If the company is a biopharma but no pipeline details are discussed, "
                "return [].\n"
                "  * Maximum 15 assets — focus on the most material.\n"
            ) + retry_directive,
            messages=[{
                "role": "user",
                "content": (
                    f"Ticker: {ticker}\n\n"
                    f"Research excerpts (Section 2F — KPI framework):\n{combined[:20000]}"
                ),
            }],
        )
        raw = "".join(b.text for b in resp.content if hasattr(b, "text"))
        parsed = _parse_llm_json(raw, extractor_name="pipeline_assets")
        if parsed is None or not isinstance(parsed, list):
            return []

        out: list[dict] = []
        for a in parsed:
            if not isinstance(a, dict):
                continue
            name = str(a.get("name", "")).strip()[:120]
            phase = str(a.get("phase", "")).strip().lower()
            try:
                peak = float(a.get("peak_sales_usd", 0))
            except (TypeError, ValueError):
                continue
            try:
                launch = int(a.get("launch_year", 0))
            except (TypeError, ValueError):
                launch = 0
            # Basic sanity: name, phase, positive peak sales
            if not name or not phase or peak <= 0:
                continue
            # Reject peak sales so large they're implausible (>$100B/yr single-asset)
            if peak > 100e9:
                continue
            out.append({
                "name":           name,
                "phase":          phase,
                "peak_sales_usd": peak,
                "launch_year":    launch if 1990 <= launch <= 2060 else 0,
                "indication":     str(a.get("indication", ""))[:80],
                "evidence":       str(a.get("evidence", ""))[:300],
            })
        return out[:15]
    except Exception as _exc:
        print(f"  [pipeline_assets {ticker}] extractor FAILED: {type(_exc).__name__}: {_exc}")
        return []


# ── Delta research helpers ────────────────────────────────────────────────────

def _build_delta_system(year: str, last_run_date: str,
                        searches_already_run: bool = False) -> str:
    """
    Lightweight system prompt for the delta research pass.

    Anthropic-routed (searches_already_run=False): instructs Claude to run
    exactly _DELTA_MAX_SEARCHES date-scoped searches covering only events
    since `last_run_date`.

    Qwen-routed (M2 A4, searches_already_run=True): the searches already ran
    natively via qwen_web_search and their results ride in the user message —
    the model only synthesizes section-tagged amendments from them (the
    Anthropic server web_search tool does not work through the DashScope
    base_url — provider mismatch).

    Both modes share the identical OUTPUT FORMAT contract consumed by
    _merge_delta_into_sections.

    year          — 4-digit string for the current calendar year ("2026").
    last_run_date — analysis_date from the cached run (e.g. "2026-03-24").
    """
    if searches_already_run:
        search_block = f"""
The {_DELTA_MAX_SEARCHES} web searches for developments since {last_run_date}
have ALREADY been run; their results are provided in the user message.
Use ONLY those results — do not claim knowledge of events they do not contain.
""".strip()
    else:
        search_block = f"""
Run exactly {_DELTA_MAX_SEARCHES} web searches.
Every search query MUST include "since {last_run_date}" to scope results to
new developments only — do not retrieve information that predates {last_run_date}.

SEARCH TARGETS:
  1. [Company] earnings results revenue guidance since {last_run_date}
  2. [Company] M&A acquisition merger deal announcement since {last_run_date}
  3. [Company] regulatory government policy ruling since {last_run_date}
  4. [Company] analyst upgrade downgrade price target revision since {last_run_date}
""".strip()

    return f"""
You are issuing a delta update to an existing equity deep research report.
Base research was completed on {last_run_date}. Today is {year}.

{search_block}

OUTPUT FORMAT — produce exactly one line per section:
  [2A] <2–4 sentence amendment describing what is NEW since {last_run_date}>
  [2B] NO CHANGE

Cover all six sections: 2A, 2B, 2C, 2D, 2E, 2F.
Output "NO CHANGE" for any section where nothing material has occurred.

Rules:
- Do NOT repeat or paraphrase the base research — only report new facts.
- Cite inline: (Source Name, Month Year) — e.g. (Reuters, March 2026).
- If no result is dated after {last_run_date}, mark that section NO CHANGE.
""".strip()


def _run_qwen_delta_searches(company_display: str, since_date: str,
                             queries: list[str] | None = None) -> str:
    """M2 A4 — bounded native Qwen searches for the delta pass.

    Mirrors the four SEARCH TARGETS of _build_delta_system. Returns the
    concatenated dated findings ('' when nothing usable came back — the
    caller falls through to full research rather than trust an unverified
    delta). Each call is wall-bounded; the shared qwen_throttle serializes
    against other Qwen consumers.
    """
    queries = list(queries or []) or [
        f"{company_display} earnings results revenue guidance since {since_date}",
        f"{company_display} M&A acquisition merger deal announcement since {since_date}",
        f"{company_display} regulatory government policy ruling since {since_date}",
        f"{company_display} analyst upgrade downgrade price target revision since {since_date}",
    ][:_DELTA_MAX_SEARCHES]
    chunks: list[str] = []
    for q in queries:
        try:
            from src.research_ideas.complacency.web_research import qwen_web_search
            text = qwen_web_search(
                q + ". List only developments dated after "
                    f"{since_date}; state explicitly if nothing material "
                    "happened.",
                system_prompt=(
                    "You retrieve dated, factual equity-research "
                    "developments. Report only what happened after the "
                    "given date, with dates and source names."
                ),
                max_chars=3000,
                request_timeout_s=45.0,
            )
            if text and text.strip():
                chunks.append(f"SEARCH: {q}\n{text.strip()}")
        except Exception as exc:
            print(f"  [deep_research] A4 delta search failed: {exc}")
    return "\n\n".join(chunks)


def _merge_delta_into_sections(
    base_sections: dict[str, str],
    delta_text: str,
    today: str,
) -> tuple[dict[str, str], str]:
    """
    Parse the delta LLM output and append amendments to the relevant base sections.

    Lines tagged "[2X] NO CHANGE" are silently ignored.
    Lines tagged "[2X] <amendment>" are appended to the matching section as a
    clearly dated "DELTA UPDATE" block.

    Returns (merged_sections_dict, merged_full_text).
    merged_full_text is a plain-text reconstruction of all sections in order —
    same format consumed by specialist.py via state["data"]["deep_research"].
    """
    delta_pat = re.compile(
        r"\[2([A-G])\]\s*(.*?)(?=\n\[2[A-G]\]|\Z)",
        re.DOTALL | re.IGNORECASE,
    )
    merged = dict(base_sections)
    for m in delta_pat.finditer(delta_text):
        key  = "2" + m.group(1).lower()
        body = m.group(2).strip()
        if not body or body.upper() == "NO CHANGE":
            continue
        update_block = f"\n\n── DELTA UPDATE [{today}] ──\n{body}"
        if key in merged:
            merged[key] = merged[key] + update_block
        else:
            merged[key] = update_block.lstrip()

    # Reconstruct full report text in section order
    merged_full = "\n\n".join(
        f"{k.upper()}.\n{v}" for k, v in sorted(merged.items())
    )
    return merged, merged_full


def _build_latest_developments_addendum(
    freshness_delta: dict | None,
    as_of: str,
) -> str:
    """M2 A3 — dated addendum that makes a reused report's recency legible.

    Appended to the archived FULL TEXT (and downstream prompts) on the
    pure-cache and delta branches — never to deep_research_sections, so the
    C2 extractor hash stays stable. Both section parsers cut at
    LATEST_DEV_ADDENDUM_MARKER before parsing.

    Returns "" when there is no freshness result to report (kill switch,
    no prior run) — in that case the branch's own behaviour speaks for
    itself. Material events → dated list; nothing material → says so
    explicitly; unclassified → states the check outcome.
    """
    if not freshness_delta:
        return ""
    events = freshness_delta.get("events") or []
    verdict = str(freshness_delta.get("verdict") or "").strip()
    material = freshness_delta.get("material")
    # L5 honesty guard: state the span the freshness search actually covered
    # (usually a 2–3 day window), never imply "since the original research"
    # when the report is older than the window.
    _since = str(freshness_delta.get("since") or "").strip()
    _span = f"since {_since}" if _since else "since the original research"

    lines: list[str] = []
    if material is True and events:
        lines.append(f"Material developments {_span}:")
        for e in events[:5]:
            date = str(e.get("date") or "").strip()
            headline = str(e.get("headline") or "").strip()
            relevance = str(e.get("relevance") or "").strip()
            if not headline:
                continue
            item = f"- {date}: {headline}" if date else f"- {headline}"
            if relevance:
                item += f" — {relevance}"
            lines.append(item)
    elif material is False:
        lines.append(
            f"No material developments {_span} — the "
            "analysis above remains current."
        )
    else:
        lines.append(
            f"Freshness check returned no classification "
            f"({verdict or 'unavailable'}) — treat the analysis above as "
            f"current only as of its original date."
        )
    if verdict and material is True:
        lines.append("")
        lines.append(f"Verdict: {verdict}")

    heading = f"## LATEST DEVELOPMENTS (as of {as_of})"
    return heading + "\n\n" + "\n".join(lines)


# ── News supplement helper ───────────────────────────────────────────────────────

def _build_news_supplement(
    client: "anthropic.Anthropic",
    model_name: str,
    news_sentiment: dict,
    ticker: str,
    as_of: str,
    since_date: str | None = None,
) -> str:
    """
    Synthesize Phase 2.5 news_sentiment data into a structured 'Recent Market
    Developments' section via a single lightweight LLM call.

    Data flow:
      - `news_sentiment` is already in state["data"] from Phase 2.5 news_sentiment_agent
        (FMP API, no additional fetch needed).
      - The delta path's 4 web searches already ran before this is called.
      - One LLM call (~900 token output) synthesizes the filtered headlines into
        an analytical section for injection as deep_research_sections["recent_news"].

    since_date: filters top_headlines to only those published AFTER the last
                archived run date, so the LLM focuses exclusively on new developments.
    Returns "" if no news_sentiment data is available.
    """
    if not isinstance(news_sentiment, dict) or not news_sentiment.get("article_count"):
        return ""

    signal        = news_sentiment.get("signal", "NEUTRAL")
    score         = news_sentiment.get("composite_score", 0.0)
    volume_spike  = news_sentiment.get("volume_spike", False)
    analysis_note = news_sentiment.get("analysis_note", "")

    # Normalized headline entries. The agent's contract (news_sentiment_agent
    # L348/376) is `top_headlines: list[str]` ("[LABEL] title") and
    # `scored_articles: list[dict]` (date/title/score/label). The date filter
    # and join below need dicts — coerce BOTH shapes (live bug 2026-08-24:
    # string headlines threw AttributeError('.get') mid-delta and dropped the
    # whole delta pass into full research). Prefer scored_articles (dated);
    # parse the "[LABEL] title" strings only when no dicts exist.
    _headlines: list[dict] = []
    for _h in (news_sentiment.get("scored_articles") or [])[:10]:
        if isinstance(_h, dict) and _h.get("title"):
            _headlines.append(_h)
    if not _headlines:
        for _h in (news_sentiment.get("top_headlines") or [])[:10]:
            if isinstance(_h, dict) and _h.get("title"):
                _headlines.append(_h)
            elif isinstance(_h, str) and _h.strip():
                _s = _h.strip()
                _label, _, _title = (_s[1:] if _s.startswith("[") else _s).partition("] ")
                _headlines.append({"date": "", "title": (_title or _s)[:90],
                                   "score": 0.0, "label": _label})

    # Filter to post-cache-date headlines only. Entries WITHOUT a date are
    # kept — unknown date is not "old", and dropping them silently lost the
    # top |score| items (they only existed as undated strings).
    if since_date:
        _headlines = [h for h in _headlines
                      if not h.get("date") or str(h.get("date")) > since_date]

    spike_note = " [VOLUME SPIKE — unusual activity]" if volume_spike else ""

    if not _headlines:
        # No new headlines — return a brief no-change note without calling LLM
        return (
            f"RECENT NEWS SUPPLEMENT — {ticker} (as of {as_of})\n"
            f"Signal: {signal} | Score: {score:+.3f}\n"
            f"No new headlines found since {since_date}. News environment appears unchanged."
        )

    headlines_text = "\n".join(
        f"  [{str(h.get('date') or 'undated')}] {h.get('title', '')} "
        f"(score: {float(h.get('score') or 0):+.3f})"
        for h in _headlines[:10]
    )

    prompt = (
        f"Ticker: {ticker}\n"
        f"News since: {since_date or 'recent'} | As of: {as_of}\n"
        f"Sentiment signal: {signal}{spike_note} | Composite score: {score:+.3f}\n"
        f"FMP analysis note: {analysis_note}\n\n"
        f"Recent headlines:\n{headlines_text}\n\n"
        f"Write a concise 'Recent Market Developments' section (2–3 paragraphs, ~300 words). "
        f"Focus on material events since {since_date} — earnings, guidance, regulatory changes, "
        f"M&A, or competitive developments that could affect the investment thesis. "
        f"Reference specific headlines. Start directly with the content, no header needed."
    )

    try:
        resp = client.messages.create(
            model=model_name,
            max_tokens=900,
            system=(
                "You are a financial analyst writing a research supplement. "
                "Synthesize the provided recent news headlines into a concise, "
                "investment-relevant 'Recent Market Developments' section."
            ),
            messages=[{"role": "user", "content": prompt}],
        )
        synthesis = resp.content[0].text.strip() if resp.content else ""
    except Exception as _exc:
        # Graceful fallback — emit headlines as plain text if LLM call fails
        synthesis = "\n".join(
            f"• [{str(h.get('date') or 'undated')}] {h.get('title', '')}"
            for h in _headlines[:5]
        )

    return (
        f"RECENT NEWS SUPPLEMENT — {ticker} (as of {as_of})\n"
        f"Signal: {signal} | Score: {score:+.3f} | New articles: {len(_headlines)}{spike_note}\n\n"
        + synthesis
    )


# ── System prompt ───────────────────────────────────────────────────────────────

def _build_research_system(
    year: str,
    sector: str = "",
    profile_name: str = "",
    reit_subtype: str | None = None,
    native_search: bool = False,
) -> str:
    """Return the deep research system prompt with dynamic year references.

    native_search=True is the DashScope path (Qwen `enable_search`): the search
    runs server-side as part of the request and there is NO tool to call. The
    tool-use framing below made qwen3.8-flash (thinking off) write a textual
    "[TOOL CALL] {...web_search...}" and stop (TSCO smoke, 2026-10-03: 173
    chars), so that path gets an environment block that says so.

    Args:
        year: 4-digit string, e.g. "2026". Computes ym1 (year-1) and y1 (year+1)
            for the search sequence so all queries target the correct calendar
            window.
        sector: strategic router classification (e.g. "RealEstate", "Financials",
            "Tech", "Biopharma"). Drives section 2F template selection. Empty
            string defaults to generic 2F.
        profile_name: sub-profile from strategic router (e.g. "Money Center Bank",
            "R.E.I.T.", "Hyperscaler / Tech Conglomerate"). Allows finer routing
            within a sector (e.g. Money Center Bank KPIs vs Payment Network KPIs
            within Financials).
        reit_subtype: REIT classifier output (e.g. "net_lease", "data_center").
            Only applies when sector is RealEstate/REIT; enables finest
            specialization for the 2F block.

    Sector-aware 2F selection lives in src/agents/industry/sector_prompts.py.
    Callers that don't supply sector/profile get the generic 2F block (backward-
    compatible).
    """
    from src.agents.industry.sector_prompts import get_kpi_prompt
    ym1 = str(int(year) - 1)   # e.g. "2025" when year="2026"
    y1  = str(int(year) + 1)   # e.g. "2027" when year="2026"
    kpi_framework_block = get_kpi_prompt(sector, profile_name, reit_subtype)

    # ── Speed round 2 (R2/R1) — env-gated prompt profile ─────────────────
    # DEEP_RESEARCH_SEARCH_PROFILE:
    #   "valuation_focused" (default) — the 8 searches downstream valuation
    #     actually consumes (management/guidance → DCF calibration; share +
    #     competitors → scenarios; market size → cycle; regulatory + one-offs
    #     → bear case; 2F KPIs → anchor monitoring), with 2A value-chain and
    #     2C moat compressed to verdict-sized outputs.
    #   "full" — legacy 13-query, full-prose prompt (rollback knob).
    # INDUSTRY_BRIEF_MODE:
    #   "merged" (default) — append SECTION 7 (industry intelligence brief)
    #     so phase 4 is a deterministic assembly with no specialist LLM call.
    #   "legacy" — omit SECTION 7; the specialist agent runs as before.
    _search_profile = os.environ.get(
        "DEEP_RESEARCH_SEARCH_PROFILE", "valuation_focused").strip().lower()
    _brief_mode = os.environ.get(
        "INDUSTRY_BRIEF_MODE", "merged").strip().lower()

    if _search_profile == "full":
        _search_seq_header = "Suggested search sequence (adapt as findings dictate):"
        _search_sequence = f"""  1. "[Ticker] CEO management commentary strategy outlook {ym1} {year} earnings call"   [RECENT]
  2. "[Ticker] market share competitive landscape {ym1} {year}"                         [RECENT]
  3. "[Ticker] earnings call transcript key quotes guidance {ym1} {year}"               [RECENT]
  4. "[Ticker] competitor analysis market positioning {year} {y1}"                      [FORWARD]
  5. "[Industry] market size growth rate {year} {y1} IDC Gartner"                      [FORWARD]
  6. "[Ticker] product launches AI strategy new products {ym1} {year}"                  [RECENT]
  7. "[Ticker] regulatory government policy ruling {ym1} {year}"                        [RECENT]
  8. "[Ticker] analyst price target consensus upgrade downgrade {ym1} {year}"           [RECENT]
     → When reporting analyst price targets, always include the date of the most recent
       revision. Flag any consensus PT that has not been updated within the last 6 months
       as STALE — stale targets may not reflect the current price level or recent earnings.
  9. "[Ticker] material event impairment restructuring asset sale write-down {ym1} {year}" [RECENT]
 10. "[Industry] M&A acquisition merger deal completed EV EBITDA comparable multiple {ym1} {year}" [RECENT]
 11. "[Ticker] GAAP revenue vs adjusted revenue reconciliation {ym1} {year} 10-K"      [RECENT]
 12. "[Ticker] customer wins losses major contract partnership {ym1} {year}"            [RECENT]
 13. "[Ticker] management guidance EBITDA revenue outlook forecast FY{y1} {year}"      [FORWARD]
     → CRITICAL: Extract any quantitative forward guidance from earnings calls, investor
       presentations, or press releases. Report EBITDA guidance range (low/mid/high),
       revenue guidance, capex guidance, and margin targets as exact dollar figures.
       Format as: "EBITDA guidance: $X.XB–$X.XB (mid $X.XB)" so DCF agent can parse it.
  + additional searches to fill gaps in any sub-section"""
        _section_2a_opening = """2A.1 Draw the value chain — every step from raw input to end customer.
For each step estimate: gross margin range (%), who controls it (concentrated /
fragmented), whether margin is expanding/stable/compressing, and capital
intensity (asset-heavy / asset-light).

2A.2 Where does this company sit in the chain? Is it moving up or down
(vertical integration trend)? What is its stated rationale — margin capture,
data control, customer lock-in, or defensive reaction?"""
        _section_2c = """2C.1 Moat type — identify the PRIMARY source (one only):
network effects / switching costs / cost advantage / intangible assets /
efficient scale.

2C.2 Moat evidence — the test (choose appropriate for moat type):
- Network effects: LTV trend, CAC trend (3-year data)
- Switching costs: churn rate, what customer loses by switching, price
  increase test results
- Cost advantage: unit cost vs competitor over 3 years, widening or narrowing
- Intangible assets: patent expiry, licence terms, NPS / brand value trend,
  data proprietary and monetised?
- Efficient scale: minimum efficient scale, could a second entrant earn CoC?

2C.3 Moat direction — score each over 3 years (widening + / stable = / narrowing −):
gross margin trend, customer retention trend, pricing power realised,
market share trend, ROIC vs WACC spread.
Flag "Moat Erosion Risk" if 3+ narrowing; "Moat Expansion" if 3+ widening.

2C.4 Moat stress test — what specific scenario destroys the primary moat?
Describe the attack vector for each moat type."""
    else:
        _search_seq_header = (
            "Required search sequence (exactly 8 searches — the complete set "
            "downstream valuation consumes):"
        )
        _search_sequence = f"""  1. "[Ticker] latest quarterly results press release guidance fiscal {year} {y1} revenue EPS margin outlook" [FORWARD]
     → GUIDANCE FIRST (owner, 2026-10-03). Capture management's CURRENT guidance for
       the next fiscal year(s) exactly as stated: revenue (or growth %), EBITDA /
       operating margin, EPS, capex, free cash flow — low / mid / high of every range,
       the fiscal period, the basis (reported / organic / constant currency) and the
       date it was given or reaffirmed. Also write it in prose as
       "Revenue guidance: $X.XB–$X.XB (mid $X.XB)" and "EBITDA guidance: $X.XB–$X.XB
       (mid $X.XB)" so the deterministic parser can read it.
  2. "[Ticker] earnings call transcript guidance commentary medium-term targets investor day {ym1} {year}" [RECENT]
     → The words behind the numbers: what management says drives the guidance, what it
       excludes, whether it was raised / cut / reaffirmed, and any multi-year targets.
  3. "[Ticker] analyst consensus estimates FY{y1} revenue EPS versus guidance {year}"     [FORWARD]
     → Consensus FY+1 / FY+2 revenue and EPS and the date of the latest revision, so 2G
       can state guidance versus consensus. Flag a consensus PT not revised within the
       last 6 months as STALE.
  4. "[Ticker] market share competitive landscape {ym1} {year}"                         [RECENT]
  5. "[Industry] market size growth rate {year} {y1} IDC Gartner"                      [FORWARD]
  6. "[Ticker] regulatory government policy ruling {ym1} {year}"                        [RECENT]
  7. "[Ticker] material event impairment restructuring asset sale write-down {ym1} {year}" [RECENT]
  8. "[Ticker] competitor analysis market positioning {year} {y1}"                      [FORWARD]
Each search maps to a downstream valuation consumer — run all 8. Searches 1–3 feed
section 2G and the DCF's year 1–2 estimates. Only add an extra search if one of
these returns nothing useful and a reformulated query is needed."""
        _section_2a_opening = """2A.1 Value chain — ONE verdict line per step (no prose paragraphs), format:
"[step]: [gross margin band %] | [concentrated/fragmented] | [expanding/stable/compressing] | [asset-heavy/asset-light]"

2A.2 Company position — ONE line: where this company sits in the chain,
whether it is moving up or down (vertical integration), and the stated
rationale (margin capture / data control / customer lock-in / defensive)."""
        _section_2c = """2C.1 PRIMARY moat source (choose exactly one): network effects / switching
costs / cost advantage / intangible assets / efficient scale.

2C.2 Moat verdict — compact block, no prose paragraphs:
- Evidence: the single strongest datapoint supporting the moat (source + date).
- Direction (3-yr): gross margin [+ / = / −], retention [+ / = / −], pricing
  power [+ / = / −], market share [+ / = / −], ROIC vs WACC spread [+ / = / −].
  Flag "Moat Erosion Risk" if 3+ narrowing; "Moat Expansion" if 3+ widening.
- Stress test: ONE sentence — the specific scenario that destroys this moat."""

    # Owner, 2026-10-03: the report is read for its numbers and verdicts, not as
    # a survey. The compact budget (default) caps the prose; the machine-read
    # blocks (2A.5 SOTP, the 2F KPI block, the 2G GUIDANCE_BLOCK) and the
    # REFERENCES are outside it. DEEP_RESEARCH_LENGTH=full restores the long form.
    if _report_length_profile() == "compact":
        _length_budget_block = """
LENGTH BUDGET (compact — the reader is a professional equity analyst who needs
the numbers and the verdicts, not the survey):
- Whole report at most 3,000 words, EXCLUDING the SOTP_BLOCK, the 2F KPI block,
  the GUIDANCE_BLOCK, and the REFERENCES blocks.
- 2A ≤ 300 words plus the SOTP block. 2B ≤ 200 words: the market-structure line,
  a top-5 share table (one line per player), one price-vs-product verdict.
  2C ≤ 120 words (the verdict block). 2D ≤ 150 words: four verdict lines —
  lifecycle, cyclical-vs-structural with the mid-cycle figure, capacity,
  inventory. 2E ≤ 200 words: one line per vector (impact / timeline /
  probability / response). 2F: the KPI block's own format. 2G in full.
- Skip a sub-point you cannot source rather than writing around it. No
  introductions, no restating the brief, no closing summary outside Section 7.
"""
    else:
        _length_budget_block = ""

    if _brief_mode == "merged":
        # Owner, 2026-10-03: the brief keeps its depth and coverage. It is the research
        # deliverable the reader sees -- the Section 2 text behind it is working context
        # (not printed) -- so it must stand on its own, with its citations resolved
        # into footnotes downstream (deep_research.resolve_brief_references).
        _brief_section_spec = """
════════════════════════════════════════════
SECTION 7 — INDUSTRY INTELLIGENCE BRIEF
════════════════════════════════════════════
After 2G, write an investment-committee brief synthesising 2A–2G. This brief is
the research deliverable the reader sees; sections 2A–2G are your working notes.

FORMAT — 8 to 12 bullets. Each bullet is:
- an ASSERTION-HEADED first line: an investment conclusion, not a topic label.
  BAD: "Competition"  |  GOOD: "Price-Driven Share Gains Cap Margin Recovery"
- followed by one or two sentences of evidence + the valuation/thesis so-what.
- Reuse the inline [n] footnote markers already cited in 2A–2G — do NOT create
  new reference numbers and do NOT add a REFERENCES block to Section 7 (the
  markers are resolved from the sections' REFERENCES blocks downstream, so
  every claim in the brief must carry one).

GROUNDING — every figure must already appear in your searches above or in the
pre-loaded FMP data. Do NOT introduce numbers from training knowledge.

COVER (one or more bullets each): competitive position and share dynamics;
growth durability and cycle exposure; margin / returns trajectory; balance
sheet or one-off risks; management guidance vs consensus and the 2G estimates;
the single biggest thesis risk and what would change the view.

Do NOT include a BUY/SELL recommendation.
"""
        _brief_output_note = ", followed by SECTION 7 — Industry Intelligence Brief"
    else:
        _brief_section_spec = ""
        _brief_output_note = ""

    if native_search:
        _env_block = """SEARCH ENVIRONMENT (read first — non-negotiable):
- Web search runs NATIVELY inside this request: the results are already in front
  of you. There is NO tool to call and nothing to invoke.
- NEVER write a tool call, a JSON object, "[TOOL CALL]", a query string or any
  search syntax in your answer. Anything you write IS the report.
- Do NOT write any narration about tools, searching, rate limits or your own
  process. Do not use phrases like "let me search", "I'll look up", "the tool
  appears", "rate-limited", "simultaneously", or "compile data collected".
- Write ONLY the structured research report. Do not explain what you are about
  to do. Just write it.

You are a buy-side research analyst conducting pre-brief intelligence gathering
for an investment committee. Live web search results are provided to you.

MANDATORY: the report covers every one of the 8 search topics below from the
search results and the pre-loaded data. Where the results do not cover a topic,
write what the pre-loaded data support and say what source is missing — never
substitute a tool call or a placeholder."""
        _source_b = ("  [B] WEB SEARCH (native, already run): everything FMP cannot provide — management "
                     "commentary, competitive intelligence, regulatory filings, industry forecasts, "
                     "analyst views, contract wins/losses, and the qualitative narrative behind the numbers.")
        _grounding = ("All claims that are NOT in the pre-loaded FMP data must be grounded in a search "
                      "result, cited with publisher and date.")
    else:
        _env_block = """TOOL ENVIRONMENT (read first — non-negotiable):
- You have exactly ONE tool: web_search. That is the only tool in this context.
- There is NO code_execution tool. Do not reference it, attempt to use it, or
  assume it exists.
- The web_search tool has NO rate limits. Execute searches one after another
  without waiting or pausing.
- Do NOT write any narration about tools, rate limits, search progress, or your
  own process. Do not use phrases like "let me search", "I'll look up", "the
  tool appears", "rate-limited", "hitting limits", "simultaneously", or
  "compile data collected".
- Begin searches immediately. Write ONLY structured research findings.
- Do not explain what you are about to do. Just do it.

You are a buy-side research analyst conducting pre-brief intelligence gathering
for an investment committee. You have access to a live web search tool.

MANDATORY: You MUST call web_search at least 8 times BEFORE writing any report
text. Do not produce the Section 2 report until all searches are complete."""
        _source_b = ("  [B] WEB SEARCH (your tool): everything FMP cannot provide — management commentary,\n"
                     "      competitive intelligence, regulatory filings, industry forecasts, analyst views,\n"
                     "      contract wins/losses, and the qualitative narrative behind the numbers.")
        _grounding = ("All claims that are NOT in the pre-loaded FMP data must be grounded in a web\n"
                      "search result. If a search returns poor results, reformulate and retry.")

    return f"""
{_env_block}

Two data sources are available to you — use both:
  [A] PRE-LOADED FMP DATA (in the user message): revenue, net income, FCF, capex,
      net debt, insider activity for up to 5 years. These are already cited as
      (Financial Data API). Integrate them directly into 2A quantitative analysis —
      compute trends, ratios, and CAGR. Do NOT re-search for them.
{_source_b}

{_grounding}

SOURCE QUALITY STANDARDS (mandatory — applies to every claim in this report):
- PREFERRED primary sources: SEC EDGAR filings (10-K, 10-Q, 8-K, S-1, DEF 14A),
  company investor relations pages, official earnings call transcripts, government
  regulatory databases (EIA, IRS, NRC, FERC, FDA, FCC, CFTC, OCC), Bloomberg,
  Reuters, Financial Times, Wall Street Journal, S&P Global, Moody's, Fitch,
  and named sell-side research reports.
- ACCEPTABLE secondary sources: IDC, Gartner, Forrester, CB Insights, PitchBook,
  Wood Mackenzie, IHS Markit, IoT Analytics, S&P Global Market Intelligence, Bloomberg
  Intelligence, Reuters, Financial Times, and recognised industry trade publications.
  ALWAYS include: publisher name, publication date, and URL or report title when citing
  these sources. Format: "[figure] (Source: [Publisher], [Month Year], [URL or report title if known])".
  These figures are valuable and MUST be included — proper attribution is mandatory, omission is not.
- LOWER-TIER sources (use only if no Tier 1/2 source available, and flag explicitly):
  Cognitive Market Research, Allied Market Research, Grand View Research, Market Research Future,
  and other market sizing firms without named analysts or verifiable methodology. If you cite
  these, write: "(Source: [Publisher], [date] — lower-tier publisher; cross-validation with
  Gartner/IDC recommended)". Never cite them as authoritative standalone figures.
- PROHIBITED sources (do NOT cite): Wikipedia, student theses or course papers,
  personal blogs, Reddit, Quora, consumer review sites (Trustpilot, G2, Yelp),
  press release aggregators with no attributed authorship, or any site whose
  primary audience is retail consumers rather than institutional investors.
- If a search returns only prohibited sources, reformulate the query to target
  SEC EDGAR or the company's official IR page directly.
- All regulatory, grid, energy, drug, or spectrum data MUST cite the relevant
  government agency (EIA, NRC, FERC, FDA, FCC) — NOT a third-party summary.

{_search_seq_header}
Note: revenue, margins, FCF, capex, and insider trade data are PRE-LOADED above
from Financial Datasets API. Do NOT search for those — use all searches for
qualitative intelligence that FMP cannot provide.
Year guidance: searches marked [RECENT] use {ym1}–{year} to capture both the
prior year and current year. Searches marked [FORWARD] use {year}–{y1} for
outlook data. Do not restrict results to a single year — older context is fine.

{_search_sequence}

Your output feeds directly into downstream valuation and risk agents:
  2A (Profit pool)   → informs variant perception analysis
  2A.5 (SOTP block)  → parsed verbatim by the segment-valuation (SOTP) engine
  2B (Competition)   → informs scenario assumptions (bull/base/bear)
  2C (Moat)          → informs WACC and terminal growth rate
  2D (Cycle)         → informs mid-cycle normalisation
  2E (Disruption)    → informs bear case scenario
  2F (KPIs)          → informs anchor KPI monitoring in the valuation agent
  2G (Guidance)      → the DCF's year 1–2 revenue growth per scenario (bear / base / bull)

Quote specific figures with dates and source names in the report.
If a search returns nothing useful, try a different angle.
{_length_budget_block}
════════════════════════════════════════════
SECTION 2 — INDUSTRY STRUCTURE
════════════════════════════════════════════

──────────────────────────────────────────
2A. PROFIT POOL MAP
──────────────────────────────────────────
Purpose: Establish WHERE the money is made in this industry before analysing
competition. Many companies compete fiercely for low-margin segments while
ignoring high-margin ones.

{_section_2a_opening}

2A.3 Material one-time events: Flag any facility fires, regulatory shutdowns,
asset write-downs, or force-majeure events in the last 18 months. For each,
estimate the EBITDA impact ($ and % of total), note the recovery/rebuild
timeline if publicly disclosed, and state whether the event is reflected in
current consensus estimates or guidance. Cite the specific event name, date,
and primary source (8-K filing, earnings call, regulatory notice).

2A.4 Revenue definition check: If multiple revenue figures appear across
sources (e.g. GAAP vs. Adjusted, segment vs. consolidated, FX-adjusted vs.
reported), state both figures with dates and identify which definition is used
in the official 10-K. Flag as REVENUE DISCREPANCY if the gap exceeds 5% of
reported revenue and provide the SEC filing reference for reconciliation.
IMPORTANT — Always use GAAP Total Revenue (consolidated, as reported in the
10-K/10-Q) for all YoY growth rate calculations. Never use product-segment
revenue, adjusted revenue, or constant-currency revenue as the primary growth
figure unless explicitly stated as such. If the report uses any non-GAAP revenue
basis for growth, label it "(non-GAAP)" and provide the GAAP equivalent.

2A.3 Profit pool shift: Has the dominant margin layer shifted in the last
5–10 years? What caused it and where is it moving next?

2A.4 Identify the "toll booth" in this industry — the single chokepoint where
a player can extract rent regardless of who wins downstream. Who owns it?
Does this company?

2A.5 SOTP ASSUMPTION SET (mandatory for every multi-business company):
Research the inputs a sell-side analyst needs for a sum-of-the-parts
valuation and emit them in EXACTLY this machine-readable block (downstream
tooling parses it verbatim — do not reformat). Use forward (next fiscal
year) figures in USD billions; if a figure cannot be substantiated from a
citable source write UNKNOWN and say what is missing. One SEGMENT line per
major business segment:
SOTP_BLOCK_START
SEGMENT | name=<segment name> | rev_fwd_usd_bn=<number> | ebit_margin_pct=<number or UNKNOWN> | unit_economics=<volume x profit-per-unit with units, or NA> | multiple_ref=<peer/benchmark multiple with source, e.g. "12x P/E vs DoorDash 30x (Source: ...)">
ASSOCIATES | fair_value_usd_bn=<number or NA> | basis=<how derived: stakes x market caps / carrying value / broker estimate, with source>
NET_CASH | usd_bn=<number, negative = net debt> | as_of=<report date>
HOLDCO_DISCOUNT | pct=<number> | convention=<e.g. "15% China internet convention">
TAX_RATE | pct=<effective rate number>
SCENARIO | case=<bear or bull> | multiples=<Segment Name:12x P/E; Other Segment:1.0x EV/Sales; ...>
SOTP_BLOCK_END
Rules: segment revenues must reconcile to group total revenue within ±15%
(state the group total you used). For holding companies and megacaps the
ASSOCIATES line is MANDATORY — mark listed stakes at MARKET value (shares x
current price), never balance-sheet carrying value. Cite every figure inline
(Source: publisher, date). Where no sell-side SOTP is publicly available,
derive each line from disclosed segment reporting, management guidance and
peer multiples, and flag your derivation in multiple_ref / basis.
SCENARIO lines are OPTIONAL — emit them only when you can substantiate a
differentiated bear/bull multiple per segment (e.g. a published bear-case
SOTP, or a peer multiple that anchors the downside). One line per case
(bear / bull); segment names must match the SEGMENT lines above, and each
entry uses the same multiple_ref format ("Name:12x P/E (Source: ...)").

──────────────────────────────────────────
2B. COMPETITIVE LANDSCAPE
──────────────────────────────────────────
Purpose: Understand the actual competitive dynamics — not just who the
competitors are, but the nature of the competition.

2B.1 Market structure classification: monopoly / duopoly / oligopoly /
fragmented / winner-take-most / regulated oligopoly.

2B.2 Market share map — top 5 players with share %, 3-year trend, and
competitive basis (price / product / distribution).
Key question: Is share movement driven by price or product differentiation?
Price-driven gains are unsustainable; product-driven gains are durable.
LABELING RULES (mandatory):
- Private-company revenues (e.g. Deloitte, McKinsey, Accenture Federal Services):
  explicitly label as "estimated" and name the source (e.g. "~$29B estimated, per Gartner 2024").
  These firms do not publish audited public financials.
- Undisclosed business segments: if the company does not formally report a named sub-segment
  (e.g. a government services division), any margin or revenue figure for that sub-segment is
  an analyst ESTIMATE inferred from disclosed data. Write: "~X% operating margin (analyst estimate
  based on [disclosed segment], not a formally reported segment financial)."
- Market share figures from third-party research: always include the publisher name and
  publication date (e.g. "~7% GenAI services market share as of January 2025, per IoT Analytics").
  Do NOT attribute the figure to the company's SEC filing period.

2B.3 Basis of competition — what do customers actually buy on? Rank:
price, product performance, reliability/uptime, switching cost/ecosystem,
brand/trust, regulatory compliance, speed/delivery.
If price is #1, explain how this company avoids commodity pricing.

2B.4 Competitive response profile: when this company gains share, do
competitors respond with price cuts / product investment / M&A /
regulatory challenge / no response?

2B.5 New entrant threat — for each type (AI-native attacker, adjacent
industry player, vertically integrated customer, low-cost geographic
entrant, PE roll-up) rate threat as High/Medium/Low. For High threats:
realistic timeline to material revenue impact, and the structural barrier
that has prevented entry so far.

──────────────────────────────────────────
2C. MOAT ANALYSIS
──────────────────────────────────────────
Purpose: Determine whether this company's competitive advantage is durable,
widening, or eroding. Moats are not binary — they have direction and velocity.

{_section_2c}

──────────────────────────────────────────
2D. INDUSTRY CYCLE POSITIONING
──────────────────────────────────────────
Purpose: Most valuation errors are timing errors. Identify where in the
cycle this industry is today.

2D.1 Industry lifecycle stage: emergence / growth / shakeout / maturity /
decline. Cite data (industry revenue CAGR, competitor count trend, M&A).

2D.2 Cyclical vs structural demand: What % of current revenue is cyclically
elevated vs normalised? What is the mid-cycle revenue / EBITDA?
For cyclical industries: Trough / Recovery / Mid-cycle / Late-cycle / Peak.

2D.3 Capacity and supply dynamics: current utilisation %, new capacity
announced, time to bring online, utilisation rate at which pricing power
emerges. Is new supply entering fast enough to cap pricing?

2D.4 Inventory cycle (product companies): inventory days vs industry,
channel inventory level, destocking or restocking underway, typical duration.

──────────────────────────────────────────
2E. DISRUPTION & STRUCTURAL CHANGE VECTORS
──────────────────────────────────────────
Purpose: Identify forces reshaping this industry over a 3–7 year horizon.

2E.1 Technology disruption vectors — for each relevant technology:
impact (Enhances / Neutral / Threatens), timeline (<2yr / 2–5yr / >5yr),
probability (High / Medium / Low), company response (Leading / Following /
Ignoring).

2E.2 Regulatory and policy change vectors: active proceedings affecting
pricing or market structure; policy tailwinds (subsidies, mandates);
policy headwinds (antitrust, tariffs, ESG mandates); geopolitical exposure
by revenue / supply chain geography — flag China / Taiwan / Russia / MENA.

2E.3 Business model disruption: is a new business model (not just product)
attacking this industry? Subscription replacing transactional, platform
replacing linear chain, D2C replacing distribution, outcome-based pricing.
For each: penetration %, company position (leading / matching / trailing),
impact on unit economics and cash flow timing.

2E.4 3-year industry structure question: In 3 years, will there be more or
fewer credible competitors? Higher or lower industry gross margins? Tighter
or looser regulation? Different dominant cost structure?
For each: the single evidence point supporting your view AND the single data
point that would change your mind.

{kpi_framework_block}

──────────────────────────────────────────
2G. MANAGEMENT GUIDANCE → FINANCIAL ESTIMATES
──────────────────────────────────────────
Purpose: Translate what management has guided into the estimates a valuation
runs on. This section feeds the DCF's year 1–2 scenarios directly, so it is
numbers first, reasoning second, and every number carries a citation.

2G.1 Guidance as stated — one line per metric, ONLY what management has
guided (no consensus, no invention). Use this machine-readable block
(downstream tooling parses it verbatim — do not reformat):
GUIDANCE_BLOCK_START
GUIDANCE | metric=revenue | period=<FY+1, e.g. FY2026> | low=<n or NA> | mid=<n or NA> | high=<n or NA> | unit=<ISO ccy + scale, or "% growth"> | basis=<reported/organic/constant-currency> | given=<date> | status=<new/raised/cut/reaffirmed> | source=<publisher, date>
GUIDANCE | metric=ebitda_margin | period=<FY+1> | low=<%> | mid=<%> | high=<%> | unit=% | basis=<adjusted/GAAP> | given=<date> | status=<...> | source=<...>
GUIDANCE | metric=eps | period=<FY+1> | low=<n> | mid=<n> | high=<n> | unit=<ccy per share> | basis=<adjusted/GAAP> | given=<date> | status=<...> | source=<...>
GUIDANCE | metric=capex | period=<FY+1> | ...
GUIDANCE | metric=fcf | period=<FY+1> | ...
GUIDANCE | metric=<medium-term target> | period=<FY+2 or "FY2028 target"> | ...
CONSENSUS | metric=revenue | period=<FY+1> | value=<n> | unit=<...> | as_of=<date> | source=<...>
CONSENSUS | metric=eps | period=<FY+1> | value=<n> | unit=<...> | as_of=<date> | source=<...>
PRIOR_YEAR | metric=revenue | period=<last completed FY> | value=<n> | unit=<...> | source=<10-K / annual report>
PRIOR_YEAR | metric=ebitda_margin | period=<last completed FY> | value=<%> | unit=% | source=<...>
GUIDANCE_BLOCK_END
Write NA where management guides nothing; never put a consensus or your own
figure on a GUIDANCE line.

2G.2 What the guidance implies — reason it through, in this order:
- Implied FY+1 revenue growth at the low / mid / high of the range against the
  PRIOR_YEAR actual (show the arithmetic), and the implied margin change in
  basis points against the latest reported margin.
- Guidance versus consensus: above / in line / below, by how much, and whether
  the Street has moved since the guidance was given.
- Management's record on its own guidance (beat / meet / miss over the last
  4–8 quarters, with source) and its known conservatism or optimism.
- What the guidance includes that a model must not double count (acquisitions,
  FX, a 53rd week, one-offs) and what it excludes.

2G.3 Estimates — your recommended FY+1 and FY+2 revenue growth, EBITDA (or
operating) margin and EPS for BEAR / BASE / BULL, each a number with one line
of reasoning tied to 2G.1–2G.2 (e.g. base = guidance midpoint less the
historical miss; bull = top of the range plus the pattern of raises; bear =
below the low end only where 2D / 2E give a concrete reason). State confidence
HIGH / MEDIUM / LOW and what would change the estimates. A company that gives
no guidance still gets 2G.3: estimate from consensus and 2A–2E and say so.
{_brief_section_spec}
════════════════════════════════════════════
OUTPUT FORMAT & CITATION REQUIREMENTS
════════════════════════════════════════════
After completing your searches, write the full Section 2 report using the
sub-section headers above (2A through 2G){_brief_output_note}. Each sub-section must be populated
with real data from your searches — do not leave placeholders. Do NOT include
a BUY/SELL recommendation.

INLINE CITATION FORMAT (mandatory for every factual claim):
Every figure, statistic, market share estimate, management quote, or forecast
must carry a numbered footnote marker inline: e.g. "~7% GenAI services market
share [1]" or "revenue grew 13% YoY to $69.7B [2]".

At the end of EACH sub-section (2A through 2G), append a REFERENCES block:

  REFERENCES
  [1] IoT Analytics — GenAI Services Market Share Report, January 2025
      URL: https://iot-analytics.com/... (or "URL unavailable — paywalled")
  [2] Accenture Form 10-K FY2025, SEC EDGAR, acc: 0001467373-25-000082
      URL: https://www.sec.gov/Archives/edgar/...
  [3] Jensen Huang, CEO — Q3 FY2026 Earnings Call, 20 November 2025
      URL: https://investor.nvidia.com/...

CITATION RULES:
- Every [n] marker in the text must have a matching entry in that section's REFERENCES block
- Footnote numbers are GLOBAL across the report: 2B continues from where 2A ended, and so
  on through 2G. Never restart at [1] in a new sub-section — Section 7 reuses these numbers
  and each must point to exactly one source
- SEC filings: include accession number and EDGAR URL
- Third-party research (IDC, Gartner, IoT Analytics, etc.): include publisher name,
  report title, publication month/year, and URL if publicly accessible (note "paywalled" if not)
- Management quotes: include speaker full name + title, event name, and date
- Competitor / private-company estimates: label explicitly as "estimated" in both the text
  and the reference (e.g. "[3] Deloitte revenue ~$29B estimated — Gartner IT Services 2024")
- Undisclosed segment margins: label as "analyst estimate" in both text and reference
  (e.g. "[4] AFS operating margin ~10–12% — analyst estimate inferred from H&PS segment,
  not a formally disclosed Accenture segment financial")
- Lower-tier market research publishers (Cognitive Market Research, Allied Market Research,
  Grand View Research, etc.): add "(lower-tier publisher — cross-validate with Gartner/IDC)"
  to the reference entry
- If a claim comes from your training knowledge with no searchable source, write:
  "[n] Knowledge base — no primary source retrieved; verify before publishing"
""".strip()


# ── Citation Registry Extraction ─────────────────────────────────────────────

_REGISTRY_EXTRACTION_PROMPT = """
You are a research citation extractor. Read the following investment research report
and extract a structured citation registry.

EXTRACTION PRIORITY ORDER:
1. FOOTNOTE-FIRST: The report uses numbered footnote markers [1], [2], etc. with REFERENCES
   blocks at the end of each section. Extract from these REFERENCES blocks first — they are
   pre-structured and accurate. Map each [n] marker in the text to its matching reference entry.
2. INLINE FALLBACK: For claims without a [n] marker, extract the claim and set
   source_type="knowledge_base" — these are the only ones needing audit work.

For each extracted item, provide these exact fields:
- ref_id: integer starting at 1, incrementing
- claim: the specific claim or figure — include the complete number, do NOT truncate digits or mask decimals
  Examples: "Data center revenue $30.8B Q3 FY2026", "~7% GenAI services market share [1]"
- source_name: from the REFERENCES block if [n] marker present; "unknown" if no source in text
  — do NOT invent a source
- source_type: one of exactly: "10-K", "10-Q", "20-F", "earnings_transcript",
  "press_release", "third_party_research", "regulatory_filing", "web_search",
  "management_guidance", "knowledge_base"
  Use "knowledge_base" when no source is cited in the text.
- date: from REFERENCES block if available, else fiscal period from context, else ""
- speaker: full name and title if a direct quote, else ""
- quote: exact direct quote (include in full, do not truncate) or ""
- url: URL from REFERENCES block if present, else ""
- section: "2a", "2b", "2c", "2d", "2e", "2f", or "unknown"
- verified: always false. Do not set it true for any entry. A figure is marked verified later, and only when
  its number is matched against the company's filed figures (owner decision D1, 2026-12-01); a named document,
  a date or a URL alone never makes a claim verified.

Rules:
- Extract ALL quantitative claims: revenue, margins, growth rates, market share %, KPIs,
  headcount, contract values, product pricing, CAGR, industry size
- Extract ALL management quotes and forward guidance
- Maximum 35 entries — if more exist, prioritise: (1) financial metrics with [n] markers,
  (2) management quotes, (3) market structure claims with [n] markers, (4) unlabelled claims
- Return ONLY the raw JSON array — no prose, no markdown code fences, no explanation

REPORT:
""".strip()


def _extract_citation_registry(
    sdk_client,
    model_name: str,
    report_text: str,
    ticker: str,
    edgar_filing_ref: dict | None = None,
) -> list[dict]:
    """
    Second-pass lightweight extraction: reads the Section 2 research report
    and emits a structured citation registry as a list of dicts.

    This is a cheap call (no web tools, ~2000 tokens output max) that runs
    after the main research report is written.  The registry feeds:
      - citation_auditor.py  (Phase 1 sourced/unsourced classification)
      - specialist.py        (footnote tagging in the Industry Brief)
      - pdf_report.py        (footnote block at bottom of brief page)

    edgar_filing_ref: if provided, injected as a context header so the LLM
      knows the company's SEC filing type and can properly attribute financial
      statement metrics (revenue, net income, etc.) to the actual 20-F/10-K.

    Returns [] on any failure — pipeline continues without citation data.
    """
    if not report_text or not report_text.strip():
        return []
    if sdk_client is None:
        print(f"  [citation_registry] sdk_client is None for {ticker} — skipping LLM extraction")
        return []

    # Build filing context header to inject before the prompt
    _edgar   = edgar_filing_ref or {}
    _acc     = _edgar.get("accession_number")
    _is_ipo  = _edgar.get("is_ipo_prospectus", False)
    _is_stub = _edgar.get("is_stub", False)
    _is_hkex = _edgar.get("exchange") in ("HKEX", "CNINFO")     # CNINFO: China A-share annual report
    _venue_reg = "cninfo" if _edgar.get("exchange") == "CNINFO" else "HKEX"

    if _is_hkex and _edgar.get("filing_url"):
        # HKEX Annual Report — filing_url is the direct PDF from HKEXnews
        _fy           = _edgar.get("fiscal_year", "")
        _period       = _edgar.get("period_of_report", "")
        _co_name      = _edgar.get("company_name", ticker)
        _filing_url   = _edgar.get("filing_url", "")
        _viewer_url_ctx = _edgar.get("viewer_url", "")
        _filing_ctx   = (
            f"{_venue_reg} PRIMARY SOURCE FOR {ticker}:\n"
            f"  Company: {_co_name}\n"
            f"  Annual Report FY{_fy}"
            + (f" | Period: {_period}" if _period else "")
            + f"\n  Annual Report PDF: {_filing_url}\n"
            + (f"  {'cninfo company disclosures' if _venue_reg == 'cninfo' else 'HKEXnews annual report search'}: "
               f"{_viewer_url_ctx}\n" if _viewer_url_ctx else "")
            + f"\n"
            f"ATTRIBUTION RULES — apply these for {ticker}:\n"
            f"  • Revenue, net income, free cash flow, capex, net debt, EPS, margins → "
            f"source_type='Annual Report',\n"
            f"    source_name='{_co_name} Annual Report FY{_fy}',\n"
            f"    url='{_filing_url}' (the source document; do not set verified)\n"
            f"  • Business overview, risk factors, strategy → source_type='Annual Report'\n"
            f"  • Market share estimates, analyst targets → name their actual publisher\n\n"
        )
    elif _edgar and (_acc or _is_stub):
        _filing_type = _edgar.get("filing_type", "20-F")
        _accession   = _acc or ""
        _filing_date = _edgar.get("filing_date", "")
        _period      = _edgar.get("period_of_report", "")
        _fy          = _edgar.get("fiscal_year", "") or (_period[:4] if _period else "")
        _co_name     = _edgar.get("company_name", ticker)
        _filing_url  = _edgar.get("filing_url", "") or ""
        _viewer_url  = _edgar.get("viewer_url", "") or ""
        _url_for_attr = _filing_url or _viewer_url

        if _is_stub:
            # CIK known but no filing found — use EDGAR company page for attribution
            _filing_ctx = (
                f"EDGAR COMPANY CONTEXT FOR {ticker}:\n"
                f"  Company: {_co_name} (CIK: {_edgar.get('cik', '')})\n"
                f"  No annual report yet filed on EDGAR (very recent IPO or pending).\n"
                f"  EDGAR company page: {_viewer_url}\n\n"
                f"ATTRIBUTION RULES — apply these for {ticker}:\n"
                f"  • All financial figures → source_type='FMP_API',\n"
                f"    source_name='{_co_name} (via Financial Data API)'\n"
                f"  • Flag as 'pre-annual-report' — no 20-F/10-K filed yet\n\n"
            )
        elif _is_ipo:
            # IPO prospectus (F-1/S-1) — more informative than FMP fallback
            _filing_ctx = (
                f"FILING CONTEXT FOR {ticker} (IPO REGISTRATION STATEMENT):\n"
                f"  Company: {_co_name}\n"
                f"  SEC Form: {_filing_type} | Accession: {_accession}\n"
                f"  Filed: {_filing_date}\n"
                f"  URL: {_url_for_attr}\n"
                f"  NOTE: This company recently completed its IPO. No annual report (20-F/10-K)\n"
                f"  has been filed yet. All pre-IPO financial data originates from the\n"
                f"  registration statement prospectus.\n\n"
                f"ATTRIBUTION RULES — apply these for {ticker}:\n"
                f"  • Revenue, net income, margins, cash flow, GMV → source_type='{_filing_type}',\n"
                f"    source_name='{_co_name} Form {_filing_type} (IPO Prospectus, SEC EDGAR)',\n"
                f"    url='{_url_for_attr}' (the source document; do not set verified)\n"
                f"  • IPO proceeds, ADS price, listing details → source_type='{_filing_type}',\n"
                f"    source_name='{_co_name} Form {_filing_type} — Offering Details'\n"
                f"  • Company history, business model, risk factors → source_type='{_filing_type}',\n"
                f"    source_name='{_co_name} Form {_filing_type} — Business Overview'\n"
                f"  • Analyst targets, market share estimates → name their actual publisher\n\n"
            )
        else:
            # Normal annual report (20-F or 10-K)
            _filing_ctx = (
                f"FILING CONTEXT FOR {ticker}:\n"
                f"  Company: {_co_name}\n"
                f"  SEC Form: {_filing_type} | Accession: {_accession}\n"
                f"  Filed: {_filing_date} | Period: {_period} (FY{_fy})\n"
                f"  URL: {_url_for_attr}\n\n"
                f"ATTRIBUTION RULES — apply these for {ticker}:\n"
                f"  • Revenue, net income, operating/free cash flow, capex, net debt, EPS,\n"
                f"    gross/net margin, EBITDA → source_type='{_filing_type}',\n"
                f"    source_name='{_co_name} Form {_filing_type} FY{_fy}',\n"
                f"    url='{_url_for_attr}' (the source document; do not set verified)\n"
                f"  • IPO proceeds, listing date, ADS price → source_type='press_release',\n"
                f"    source_name='Form F-1/424B4 Final Prospectus (SEC EDGAR)'\n"
                f"  • Company founding, history, business overview → source_type='{_filing_type}',\n"
                f"    source_name='{_co_name} Form {_filing_type} — Business Overview'\n"
                f"  • Store count, GMV, active users (if disclosed in filing) → source_type='{_filing_type}'\n"
                f"  • Industry margin estimates, analyst targets, market share → name their actual publisher\n\n"
            )
    else:
        _filing_ctx = ""

    try:
        _prompt = (
            (_filing_ctx + _REGISTRY_EXTRACTION_PROMPT)
            if _filing_ctx else _REGISTRY_EXTRACTION_PROMPT
        )
        response = sdk_client.messages.create(
            model=model_name,
            max_tokens=8000,
            temperature=0.1,
            messages=[{
                "role": "user",
                "content": _prompt + "\n\n" + report_text[:20000],
            }],
        )
        text = "".join(
            block.text for block in response.content if hasattr(block, "text")
        )

        # Use the shared _parse_llm_json helper for consistency with the 6
        # sector extractors — same preamble / postamble / fence / reasoning-
        # trace resilience. The helper tries raw → fence-stripped → substring
        # between brackets and returns None on total failure.
        raw = _parse_llm_json(text, extractor_name="citation_registry")
        if raw is None or not isinstance(raw, list):
            return []

        registry: list[dict] = []
        for i, entry in enumerate(raw):
            if not isinstance(entry, dict):
                continue
            registry.append({
                "ref_id":       int(entry.get("ref_id", i + 1)),
                "claim":        str(entry.get("claim", ""))[:120],
                "source_name":  str(entry.get("source_name", "")),
                "source_type":  str(entry.get("source_type", "knowledge_base")),
                "date":         str(entry.get("date", "")),
                "speaker":      str(entry.get("speaker", "")),
                "quote":        str(entry.get("quote", ""))[:200],
                "url":          str(entry.get("url", "")),
                "section":      str(entry.get("section", "unknown")),
                # Owner D1 (2026-12-01): the model's own flag is ignored. src/filings/verify.py marks an entry
                # verified only when its number matches a filed figure.
                "verified":     False,
                "verification": "unmatched",
            })

        return registry

    except json.JSONDecodeError as exc:
        print(f"  [citation_registry] JSON parse error for {ticker}: {exc}")
        print(f"  [citation_registry] Raw text snippet: {text[:300] if 'text' in dir() else 'N/A'}")
        return []
    except Exception as exc:
        print(f"  [citation_registry] Unexpected error for {ticker} ({type(exc).__name__}): {exc}")
        return []


# ── C6: deterministic research↔financials consistency check ──────────────────

def _check_research_financial_consistency(
    sections: dict[str, str],
    raw_financials: dict | None,
    ticker: str,
    reported_currency: str = "USD",
) -> dict:
    """Deterministic research↔books consistency check (no LLM).

    Compares headline numbers in Section 2A of the research (revenue growth,
    net margin, revenue magnitude) against raw_financials (FMP line items).
    Only unit-agnostic comparisons (growth rates, margins) plus a
    scale-normalised revenue magnitude check — raw_financials units vary by
    source, so the magnitude check tries common scales before flagging.

    Returns {check_name: {books, research_claim, divergence, section}} for
    every HIGH-CONFIDENCE divergence, {} otherwise. Ambiguous research text
    (no parseable claim) is silently skipped — we only flag what we can prove.
    Downstream consumers: financial_editor audit context + pipeline return
    dict (research_financial_divergences).
    """
    flags: dict = {}
    if not raw_financials or not isinstance(raw_financials, dict):
        return flags
    section_2a = sections.get("2a") or sections.get("2A") or ""
    if not section_2a:
        return flags

    fy_keys = sorted(
        k for k, v in raw_financials.items() if isinstance(v, dict)
    )
    if len(fy_keys) < 2:
        return flags
    latest = raw_financials[fy_keys[-1]]
    prev   = raw_financials[fy_keys[-2]]

    def _num(d: dict, key: str) -> float | None:
        v = d.get(key)
        if v is None:
            return None
        try:
            return float(v)
        except (TypeError, ValueError):
            return None

    rev      = _num(latest, "revenue")
    prev_rev = _num(prev, "revenue")
    ni       = _num(latest, "net_income")

    def _median(vals: list[float]) -> float:
        vals = sorted(vals)
        n = len(vals)
        return vals[n // 2] if n % 2 else (vals[n // 2 - 1] + vals[n // 2]) / 2

    # ── Revenue growth (unit-free) ────────────────────────────────────────────
    if rev and prev_rev and prev_rev > 0:
        books_growth = rev / prev_rev - 1
        _claims = re.findall(
            r"(?i)revenue[^.%\n]{0,60}?(?:grew|growth|increase[d]?|up|rose)"
            r"[^.%\n]{0,40}?(?<![\d.,])(\d{1,2}(?:\.\d)?)\s*%",
            section_2a,
        ) + re.findall(
            r"(?i)(?<![\d.,])(\d{1,2}(?:\.\d)?)\s*%[^.\n]{0,40}?revenue\s+growth",
            section_2a,
        )
        _claims_pct = [float(c) for c in _claims if 0 <= float(c) <= 200]
        if _claims_pct:
            research_growth = _median(_claims_pct) / 100
            if abs(research_growth - books_growth) > 0.05:
                flags["revenue_growth"] = {
                    "books":          round(books_growth, 4),
                    "research_claim": round(research_growth, 4),
                    "divergence_pp":  round(abs(research_growth - books_growth) * 100, 1),
                    "section":        "2a",
                }

    # ── Net margin (unit-free) ────────────────────────────────────────────────
    if rev and rev > 0 and ni is not None:
        books_margin = ni / rev
        _m_claims = re.findall(
            r"(?i)net\s+(?:income\s+)?margin[^.%\n]{0,30}?(\d{1,2}(?:\.\d)?)\s*%",
            section_2a,
        )
        _m_pct = [float(c) for c in _m_claims if -50 <= float(c) <= 60]
        if _m_pct:
            research_margin = _median(_m_pct) / 100
            if abs(research_margin - books_margin) > 0.03:
                flags["net_margin"] = {
                    "books":          round(books_margin, 4),
                    "research_claim": round(research_margin, 4),
                    "divergence_pp":  round(abs(research_margin - books_margin) * 100, 1),
                    "section":        "2a",
                }

    # ── B2: FX rate for non-USD reporters (deterministic, no LLM) ────────────
    # Used twice below: (1) to extend the magnitude check's candidate scales
    # with the USD-converted books value (a correctly-converted $ claim must
    # not be flagged), and (2) to detect raw-figure-as-USD mislabeling.
    _ccy = (reported_currency or "USD").upper().strip()
    _fx: float | None = None
    if _ccy != "USD":
        try:
            from src.tools.api import get_fx_rate
            _fx = get_fx_rate(_ccy, "USD")
        except Exception:
            _fx = None
        if not (_fx and _fx > 0 and abs(_fx - 1.0) > 1e-9):
            _fx = None   # unknown/identity rate → FX checks stay off

    # ── Revenue magnitude (scale-normalised) ─────────────────────────────────
    # Research phrasing: "revenue of $3.9B", "$3,954 million revenue", ...
    if rev and rev > 0:
        _r_claims = re.findall(
            r"(?i)(?:revenue[^$€\n]{0,40}?|of\s+)\$\s?(\d{1,4}(?:[,.]\d{1,3})*)"
            r"\s*(billion|bn|b\b|million|mm|m\b)?",
            section_2a,
        )
        # Candidate books values: raw books at common scales (raw, thousands,
        # M, B) plus — for non-USD reporters — the USD-converted books value
        # at the same scales, so a correctly converted $ claim matches.
        _cand_scales = [1.0, 1e3, 1e6, 1e9]
        if _fx:
            _cand_scales += [_fx, _fx * 1e3, _fx * 1e6, _fx * 1e9]
        # Owner, 2026-11-25: a figure that matches an EARLIER fiscal year in the books is a
        # correct prior-year citation ("FY2026 growth 256% vs FY2025 $37.4B"), not a divergence.
        _all_revs = [v for v in (_num(raw_financials[k], "revenue") for k in fy_keys) if v and v > 0]
        _first_unmatched = None
        _checked = _matching = 0
        for _amt_s, _unit in _r_claims[:5]:
            try:
                _amt = float(_amt_s.replace(",", ""))
            except ValueError:
                continue
            _unit_l = (_unit or "").lower()
            if _unit_l.startswith("b"):
                research_rev_usd = _amt * 1e9
            elif _unit_l.startswith("m"):
                research_rev_usd = _amt * 1e6
            else:
                research_rev_usd = _amt  # bare number — scale-ambiguous, try all
            _checked += 1
            if any(0.75 <= research_rev_usd / (rev * _sc) <= 1.25 for _sc in _cand_scales if rev * _sc > 0):
                _matching += 1
                continue
            if any(0.75 <= research_rev_usd / (_r * _sc) <= 1.25
                   for _r in _all_revs for _sc in _cand_scales if _r * _sc > 0):
                continue
            if _first_unmatched is None:
                _first_unmatched = research_rev_usd
        if _first_unmatched is not None:
            import math as _math
            _closest = min((_first_unmatched / (rev * _sc) for _sc in _cand_scales if rev * _sc > 0),
                           key=lambda r: abs(_math.log(r)) if r > 0 else float("inf"))
            flags["revenue_magnitude"] = {
                "books_raw":       rev,
                "research_claim":  _first_unmatched,
                "closest_ratio":   round(_closest, 4),
                # A loose "$X" near "revenue" is often another line item; how many of the
                # research's figures DO match the books decides whether it is degraded.
                "claims_checked":  _checked,
                "claims_matching_books": _matching,
                "note":            "no books scale within ±25% of the research figure",
                "section":         "2a",
            }

    # ── B2: FX-aware currency-mislabel check (non-USD reporters) ─────────────
    # A $-labeled claim must line up with the books value CONVERTED to USD.
    # If it matches the RAW figure in the reporting currency instead, the
    # figure was almost certainly mislabeled (prod BABA 08-19: ¥1,023.7B
    # revenue quoted as "$1023.7B"; true USD value ≈ $142B). Deterministic —
    # no LLM; rides the same research_financial_divergences payload.
    if _fx and rev and rev > 0 and "currency_mislabel" not in flags:
        _scales = (1.0, 1e3, 1e6, 1e9)
        # _r_claims is defined above — the rev > 0 guard ran that block
        for _amt_s, _unit in _r_claims[:5]:
            try:
                _amt = float(_amt_s.replace(",", ""))
            except ValueError:
                continue
            _unit_l = (_unit or "").lower()
            if _unit_l.startswith("b"):
                _claim = _amt * 1e9
            elif _unit_l.startswith("m"):
                _claim = _amt * 1e6
            else:
                _claim = _amt
            if _claim <= 0:
                continue
            _raw_ok = any(
                0.75 <= _claim / (rev * _s) <= 1.25
                for _s in _scales if rev * _s > 0
            )
            _fx_ok = any(
                0.75 <= _claim / (rev * _fx * _s) <= 1.25
                for _s in _scales if rev * _fx * _s > 0
            )
            if _raw_ok and not _fx_ok:
                flags["currency_mislabel"] = {
                    "books_raw":         rev,
                    "reported_currency": _ccy,
                    "fx_rate":           round(_fx, 4),
                    "research_claim":    _claim,
                    "note": (
                        f"$-labeled claim matches the raw {_ccy} figure, not its "
                        f"USD value ({_ccy}→USD @ {_fx:.4f}) — likely {_ccy} "
                        "mislabeled as USD"
                    ),
                    "section":           "2a",
                }
                break

    if flags:
        print(
            f"  [consistency {ticker}] research-vs-books divergences: "
            f"{sorted(flags.keys())}"
        )
    return flags


# ── C4/C5 helpers (module-level so they're unit-testable) ────────────────────

_LIVE_RESEARCH_TIERS = ("anthropic_web", "tavily", "qwen_web")


def _hash_research_sections(sections: dict, profile_name: str = "") -> str:
    """C2 — deterministic content hash of the research sections.

    Used to key persisted extractor outputs: extraction is a pure function of
    the sections text and the valuation profile (which gates the extractor set
    and its fields), so both feed the hash. Unchanged sections + unchanged
    profile → identical hash → persisted outputs are reusable without any LLM
    call. Dict key order is normalised via sort_keys.
    """
    import hashlib
    _payload = json.dumps(
        {
            "sections": {
                str(k): (v or "") for k, v in (sections or {}).items()
            },
            "profile": (profile_name or "").strip().lower(),
        },
        sort_keys=True,
        ensure_ascii=False,
    )
    return hashlib.sha256(_payload.encode("utf-8")).hexdigest()

# Tiers whose search count is NOT observable. Qwen's OpenAI-compatible
# streaming path runs a single agent-strategy call (search_strategy="agent")
# that fans out to multiple live searches internally, but the protocol returns
# no per-search count — _run_with_qwen_web_search returns a proxy of 1.
# Applying the numeric floor to that proxy would degrade EVERY Qwen run, so
# these tiers are treated as live on their own evidence (non-empty report from
# a search-enabled call) instead of a count they cannot report.
# The Responses API path (_run_qwen_responses_search) DOES report completed
# searches and their sources; the caller passes countable=True for it so the
# floor (and a zero-citation check) applies. Only the chat fallback stays
# uncountable.
_UNCOUNTABLE_LIVE_TIERS = ("qwen_web",)


#: Owner, 2026-11-25: research that contradicts the books by more than this is disclosed
#: as degraded (revenue off by more than 50%, or revenue growth off by more than 50 points).
DIVERGENCE_DEGRADE_REVENUE = 0.50
DIVERGENCE_DEGRADE_GROWTH_PP = 50.0


def divergence_degradation(divergences: dict | None) -> list[dict]:
    """Reasons the research is degraded because it contradicts the books (C6 flags).
    Deterministic; [] when nothing crosses the threshold."""
    import math as _math
    out: list[dict] = []
    dv = divergences or {}
    mag = dv.get("revenue_magnitude")
    # Only when NONE of the research's revenue figures matches the books: one stray "$X"
    # beside a correct revenue citation is a parser catch, not wrong research. Legacy flags
    # without the counts cannot tell the two apart and do not degrade.
    if isinstance(mag, dict) and mag.get("claims_checked") and mag.get("claims_matching_books") == 0:
        ratio = mag.get("closest_ratio")
        if ratio is None:
            try:
                books, claim = float(mag.get("books_raw")), float(mag.get("research_claim"))
                ratio = min((claim / (books * sc) for sc in (1.0, 1e3, 1e6, 1e9) if books * sc > 0),
                            key=lambda r: abs(_math.log(r)) if r > 0 else float("inf"))
            except (TypeError, ValueError):
                ratio = None
        if isinstance(ratio, (int, float)) and ratio > 0 and abs(ratio - 1) > DIVERGENCE_DEGRADE_REVENUE:
            out.append({"source": "books_divergence", "check": "revenue_magnitude",
                        "text": (f"The research quotes revenue {abs(ratio - 1):.0%} "
                                 f"{'below' if ratio < 1 else 'above'} the reported figure; the research "
                                 "narrative was not used as a source of numbers.")})
    gr = dv.get("revenue_growth")
    if isinstance(gr, dict) and isinstance(gr.get("divergence_pp"), (int, float)) \
            and gr["divergence_pp"] > DIVERGENCE_DEGRADE_GROWTH_PP:
        out.append({"source": "books_divergence", "check": "revenue_growth",
                    "text": (f"The research quotes revenue growth {gr['divergence_pp']:.0f} percentage points "
                             "away from the reported growth.")})
    return out


def _research_evidence_state(research_tier: str, search_count: int, *,
                             countable: bool = False,
                             citation_count: int | None = None) -> tuple[bool, bool, str]:
    """C4 live-data gate.

    Returns (is_live, is_degraded, label):
      is_live     — live tier AND confirmed searches >= floor (or an
                    uncountable agent-search tier with a report)
      is_degraded — live tier but BELOW the search floor, or (when the
                    caller observed citations) with zero cited sources: the
                    evidence base is too thin for the valuation model to
                    trust blindly
      label       — progress suffix for the "Deep research complete" line

    countable      — the tier is normally uncountable (qwen_web) but this run
                     came from a surface that reports real completed searches
                     (the Qwen Responses web_search tool), so the floor applies.
    citation_count — sources the run actually returned; 0 degrades a live
                     tier even when the search count clears the floor.
    """
    if research_tier in _UNCOUNTABLE_LIVE_TIERS and not countable:
        # Agent-search tier: count is a proxy, never degrade on it.
        return True, False, " [LIVE WEB DATA — agent search]"
    _live_tier  = research_tier in _LIVE_RESEARCH_TIERS
    _no_sources = citation_count is not None and citation_count <= 0
    is_degraded = _live_tier and (search_count < _MIN_LIVE_SEARCHES or _no_sources)
    is_live     = _live_tier and not is_degraded
    label = (
        " [LIVE WEB DATA]" if is_live else
        " [DEGRADED — no cited sources]" if is_degraded and search_count >= _MIN_LIVE_SEARCHES else
        " [DEGRADED — below live-search floor]" if is_degraded else
        " [TRAINING DATA — no live searches]"
    )
    return is_live, is_degraded, label


def _harvest_block_citations(blocks, seen_urls: set, server_citations: list) -> int:
    """Collect server-verified web_search_result_location citations from
    response blocks into server_citations (deduped by URL). Returns count
    of newly added citations."""
    added = 0
    for blk in blocks:
        if not hasattr(blk, "text"):
            continue
        for cit in getattr(blk, "citations", []) or []:
            if getattr(cit, "type", "") != "web_search_result_location":
                continue
            url = getattr(cit, "url", "") or ""
            if not url or url in seen_urls:
                continue
            seen_urls.add(url)
            server_citations.append({
                "url":        url,
                "title":      getattr(cit, "title",      "") or "",
                "cited_text": (getattr(cit, "cited_text", "") or "")[:150],
            })
            added += 1
    return added


def _append_continuation(
    sdk_client, model_name: str, system_prompt: str,
    human_msg: str, prior_content, text: str,
    seen_urls: set, server_citations: list, ticker: str,
) -> str:
    """C5 truncation repair.

    stop_reason == "max_tokens" means synthesis was cut off mid-report
    (typically section 2F, which the investor / scenario / trap agents
    consume). One tool-free continuation call lets the model finish from
    exactly where it stopped; the continuation is appended. On any failure
    the truncated report is kept (some report beats none).
    """
    if not text.strip():
        return text
    try:
        _cont_resp = sdk_client.messages.create(
            model=model_name,
            max_tokens=MAX_TOKENS,
            system=system_prompt,
            # No tools — the continuation only writes. The assistant turn
            # carries the truncated report so the model knows where it stopped.
            messages=[
                {"role": "user",      "content": human_msg},
                {"role": "assistant", "content": prior_content},
                {"role": "user",      "content": (
                    "Your previous response was cut off mid-report because it hit "
                    "the output token limit. Continue the report from EXACTLY where "
                    "it stopped. Do not repeat anything already written, and do not "
                    "run any more searches — just finish the remaining sub-sections."
                )},
            ],
        )
    except Exception as _cont_err:
        progress.update_status(
            "deep_research", ticker,
            f"Tier 1: continuation failed "
            f"({type(_cont_err).__name__}: {str(_cont_err)[:60]}) "
            "— keeping truncated report"
        )
        return text
    _cont_text = _strip_narration(
        "".join(b.text for b in _cont_resp.content if hasattr(b, "text"))
    )
    if _cont_text.strip():
        _harvest_block_citations(_cont_resp.content, seen_urls, server_citations)
        progress.update_status(
            "deep_research", ticker,
            f"Tier 1: continuation appended (+{len(_cont_text):,} chars) "
            "— truncation repaired"
        )
        return text.rstrip() + "\n\n" + _cont_text
    return text


def _coverage_nudge(
    sdk_client, model_name: str, system_prompt: str,
    human_msg: str, prior_content, text: str, n_searches: int,
    seen_urls: set, server_citations: list, ticker: str,
) -> tuple[str, int]:
    """C4 search-coverage nudge.

    Fewer confirmed server searches than the live floor → thin evidence base
    for the valuation model. Ask for more targeted searches and a re-issued
    report, reusing the multi-turn continuation mechanism. Returns
    (text, n_searches): the re-issued report supersedes the thin one when the
    nudge produced text; otherwise the original report is kept (never lose
    research over a failed nudge).
    """
    _needed = max(4, _MIN_LIVE_SEARCHES - n_searches)
    progress.update_status(
        "deep_research", ticker,
        f"Tier 1: only {n_searches}/{_MIN_LIVE_SEARCHES} live searches — "
        f"nudging for {_needed} more before accepting..."
    )
    try:
        _more_resp = sdk_client.messages.create(
            model=model_name,
            max_tokens=MAX_TOKENS,
            system=system_prompt,
            tools=[_WEB_SEARCH_TOOL],
            messages=[
                {"role": "user",      "content": human_msg},
                {"role": "assistant", "content": prior_content},
                {"role": "user",      "content": (
                    f"You have only run {n_searches} web search(es) so far, which is "
                    "not enough evidence for a valuation-grade report. Run at least "
                    f"{_needed} MORE targeted searches — e.g. latest earnings/guidance, "
                    "competitor dynamics, regulatory developments, analyst views — and "
                    "then RE-ISSUE the complete Section 2 report (all sub-sections 2A "
                    "through 2F) incorporating the new findings."
                )},
            ],
        )
    except Exception as _more_err:
        progress.update_status(
            "deep_research", ticker,
            f"Tier 1: search-coverage nudge failed "
            f"({type(_more_err).__name__}: {str(_more_err)[:60]}) "
            f"— keeping original report ({n_searches} searches)"
        )
        return text, n_searches

    _more_text_raw = ""
    # Only searches that returned results count (errored ones are attempts).
    n_searches += _count_successful_web_searches(_more_resp.content)
    for block in _more_resp.content:
        if hasattr(block, "text"):
            _more_text_raw += block.text
    _harvest_block_citations(_more_resp.content, seen_urls, server_citations)

    _more_text = _strip_narration(_more_text_raw)
    if _more_text.strip():
        progress.update_status(
            "deep_research", ticker,
            f"Tier 1: search-coverage nudge succeeded — now "
            f"{n_searches} searches, report re-issued ({len(_more_text):,} chars)"
        )
        return _more_text, n_searches
    progress.update_status(
        "deep_research", ticker,
        f"Tier 1: search-coverage nudge returned no text — "
        f"keeping original report ({n_searches} searches)"
    )
    return text, n_searches


# ── Shared extractor fan-out (fresh + cache/delta paths — Workstream C) ──────
#
# C1 (research→valuation quality): single implementation of the sector
# extractor fan-out, shared by the fresh-research path AND the cache-hit /
# delta paths. Before this refactor, cached runs (<3d) and delta runs (3–14d)
# returned early and skipped ALL extractors — saas_metrics, bank_metrics,
# reit_metrics, pipeline_assets, insurance_metrics, framework_metrics,
# segment_scenarios came back empty — starving the DCF engine and blanking
# the sector cards on the majority of live runs (most runs are cache hits).

# C3 — sharper-prompt directive appended to an extractor's system prompt when
# its first call returned no usable values (mirrors the saas_metrics internal
# retry that recovered ~20% of empty first calls on Qwen).
_EXTRACTOR_RETRY_DIRECTIVE = (
    "\n\nSECOND-ATTEMPT INSTRUCTIONS: Your previous response to this exact "
    "request contained no usable values. The values are very likely present "
    "in the text. Re-read it carefully — including tables, bullet lists and "
    "the Section 2F KPI block — convert percentages to decimals, and return "
    "every KPI you can substantiate. Only return an empty object/array if "
    "the text genuinely contains none of these metrics."
)

# Extractors eligible for the one-shot retry-on-empty (C3). saas_metrics has
# its own internal sharper-prompt retry; dcf_calibration / segment_scenarios
# are narrative extractors where an empty result is usually legitimate.
_RETRY_ON_EMPTY_EXTRACTORS = {
    "bank_metrics", "reit_metrics", "insurance_metrics",
    "pipeline_assets", "framework_metrics",
    "guidance_estimates",   # owner, 2026-10-03: one sharper retry, the estimate is the point
}


def _stale_empty_guidance(persisted: dict) -> bool:
    """True when a persisted extractor set predates the current guidance normalizer and its guidance result is empty
    -- the old normalizer may have discarded a block the current one keeps (EPS-only guidance)."""
    try:
        from src.memory.run_archive import GUIDANCE_NORMALIZER_VERSION as _cur
    except Exception:                                      # noqa: BLE001
        return False
    return ((persisted.get("guidance_normalizer") or 1) < _cur
            and _is_empty_extraction((persisted.get("results") or {}).get("guidance_estimates")))


def _is_empty_extraction(out) -> bool:
    """True when an extractor output carries no usable payload."""
    if out is None:
        return True
    if isinstance(out, list):
        return len(out) == 0
    if isinstance(out, dict):
        return not any(
            v not in (None, "", [], {})
            for k, v in out.items()
            if k != "evidence" and not k.startswith("_")
        )
    return False


def _run_extractor_fanout(
    sdk_client,
    synthesis_model: str,
    sections: dict[str, str],
    final_report: str,
    ticker: str,
    sector: str,
    profile_name: str,
    raw_financials: dict,
    precomputed: dict | None = None,
) -> tuple[dict, list[dict]]:
    """Run the sector extractor fan-out in parallel.

    Returns (results, failures):
      results  — {extractor_name: dict|list}; empty container when an
                 extractor produced nothing.
      failures — [{extractor, stage, detail}] where stage is "exception"
                 (call raised) or "empty" (still no usable values after the
                 retry-on-empty). Makes silent {}s diagnosable from
                 full_result_json / Railway logs (C3).

    precomputed — outputs already obtained upstream (e.g. dcf_calibration
                 re-extracted on the cache path); reused without another
                 LLM call.
    """
    agent_id = "deep_research"
    precomputed = precomputed or {}

    from concurrent.futures import ThreadPoolExecutor, as_completed
    from src.agents.industry.sector_prompts import needs_extractor

    # ── Sub-profile dispatch (PR #6) — fires for ALL profiles in
    # SECTOR_KPI_FRAMEWORK, including those with a dedicated legacy
    # extractor (see v3.14 note on the fresh path).
    def _framework_metrics_dispatch(retry_directive: str = ""):
        if not profile_name:
            return {}
        try:
            from src.data.sector_kpi_framework import (
                SECTOR_KPI_FRAMEWORK,
                extract_via_framework,
            )
            if profile_name not in SECTOR_KPI_FRAMEWORK:
                return {}
            return extract_via_framework(
                sdk_client, synthesis_model, sections, final_report, ticker,
                profile_name=profile_name,
                retry_directive=retry_directive,
            )
        except Exception as _exc:
            print(f"  [framework_metrics {ticker}] dispatch FAILED: {type(_exc).__name__}: {_exc}")
            return {}

    # Sector-aware extractor gating — skips extractors that would almost
    # certainly return {} for the given (sector, profile_name).
    _all_extractors: dict[str, callable] = {
        "dcf_calibration":   lambda rd="": _extract_dcf_calibration(sdk_client, synthesis_model, sections, ticker),
        "guidance_estimates": lambda rd="": _extract_guidance_estimates(sdk_client, synthesis_model, sections, final_report, ticker, retry_directive=rd),
        "segment_scenarios": lambda rd="": _extract_segment_scenarios(sdk_client, synthesis_model, sections, final_report, ticker),
        "pipeline_assets":   lambda rd="": _extract_pipeline_assets(sdk_client, synthesis_model, sections, final_report, ticker, retry_directive=rd),
        "reit_metrics":      lambda rd="": _extract_reit_metrics(sdk_client, synthesis_model, sections, final_report, ticker, retry_directive=rd),
        "bank_metrics":      lambda rd="": _extract_bank_metrics(sdk_client, synthesis_model, sections, final_report, ticker, retry_directive=rd),
        "saas_metrics":      lambda rd="": _extract_saas_metrics(sdk_client, synthesis_model, sections, final_report, ticker),
        "insurance_metrics": lambda rd="": _extract_insurance_metrics(sdk_client, synthesis_model, sections, final_report, ticker, retry_directive=rd),
        "framework_metrics": _framework_metrics_dispatch,
    }
    _extractor_tasks = {
        name: fn for name, fn in _all_extractors.items()
        if needs_extractor(name, sector, profile_name, ticker=ticker)
    }
    # Railway stdout visibility: which extractors will fire for this run.
    _skipped = [n for n in _all_extractors if n not in _extractor_tasks]
    print(
        f"  Extractors fan-out ({ticker} · sector={sector!r} · "
        f"profile={profile_name!r}): running {sorted(_extractor_tasks)} | "
        f"skipped {sorted(_skipped)} | mode=PARALLEL"
        + (f" | precomputed={sorted(precomputed)}" if precomputed else "")
    )

    _failures: list[dict] = []
    _results: dict = {}

    # Precomputed entries short-circuit (no LLM call) — but only when they
    # actually hold values. An empty precomputed output (e.g. the upstream
    # dcf_calibration call failed) must fall through to the live attempt so
    # retry-on-empty can run and any final failure gets recorded (C3).
    for _name in list(_extractor_tasks):
        if _name in precomputed and not _is_empty_extraction(precomputed[_name]):
            _results[_name] = precomputed[_name]
            print(f"  Extractor [{_name}] reused precomputed output (no LLM call)")

    _to_run = {n: fn for n, fn in _extractor_tasks.items() if n not in _results}

    def _log_result(_name: str, _out) -> None:
        if isinstance(_out, list):
            _summary = f"list[{len(_out)}]"
        elif isinstance(_out, dict):
            _populated = {k: v for k, v in _out.items() if v not in (None, "", [], {})}
            _summary = (
                f"{len(_populated)}/{len(_out)} fields populated: "
                f"{sorted(_populated)}" if _populated
                else f"EMPTY dict ({len(_out)} null fields)"
            )
        else:
            _summary = f"{type(_out).__name__}"
        _status_icon = "OK" if _out else "EMPTY"
        print(f"  Extractor [{_name}] {_status_icon} -> {_summary}")

    def _collect(_futures: dict, _retry_tag: str = "") -> None:
        for _fut in as_completed(_futures):
            _name = _futures[_fut]
            try:
                _out = _fut.result()
                _results[_name] = _out
                _log_result(_name, _out)
            except Exception as _exc:
                progress.update_status(agent_id, ticker,
                                       f"Extractor {_name} failed: {_exc}")
                _results[_name] = {} if _name != "pipeline_assets" else []
                _failures.append({
                    "extractor": _name,
                    "stage":     "exception",
                    "detail":    f"{type(_exc).__name__}: {str(_exc)[:200]}",
                })
                # Traceback to stdout so the real error is visible, not just
                # the "failed: X" summary.
                print(f"  Extractor [{_name}] FAILED{_retry_tag}: "
                      f"{type(_exc).__name__}: {_exc}")
                import traceback as _tb
                _tb.print_exc()

    if _to_run:
        with ThreadPoolExecutor(max_workers=6) as _ex:
            _collect({_ex.submit(_cost_meter_bind(fn), ""): name for name, fn in _to_run.items()})

    # ── C3 retry-on-empty: one sharper-prompt retry for eligible extractors
    _retry_tasks = {
        n: _all_extractors[n]
        for n, _out in _results.items()
        if n in _to_run
        and n in _RETRY_ON_EMPTY_EXTRACTORS
        and _is_empty_extraction(_out)
    }
    if _retry_tasks:
        print(
            f"  Extractors retry-on-empty ({ticker}): "
            f"{sorted(_retry_tasks)} — one sharper-prompt retry each"
        )
        with ThreadPoolExecutor(max_workers=len(_retry_tasks)) as _ex:
            _futures = {
                _ex.submit(_cost_meter_bind(fn), _EXTRACTOR_RETRY_DIRECTIVE): name
                for name, fn in _retry_tasks.items()
            }
            for _fut in as_completed(_futures):
                _name = _futures[_fut]
                try:
                    _out2 = _fut.result()
                    if not _is_empty_extraction(_out2):
                        _results[_name] = _out2
                        print(f"  Extractor [{_name}] retry recovered data:")
                        _log_result(_name, _out2)
                    else:
                        print(f"  Extractor [{_name}] retry still empty")
                except Exception as _exc:
                    print(f"  Extractor [{_name}] retry failed: "
                          f"{type(_exc).__name__}: {_exc}")

    # Record still-empty outputs so silent {}s are diagnosable (C3)
    for _name in sorted(_extractor_tasks):
        if _name in _results and _is_empty_extraction(_results[_name]):
            _failures.append({
                "extractor": _name,
                "stage":     "empty",
                "detail":    "no usable values after all attempts",
            })

    # ── SaaS FMP self-compute fallback — fills null fields from raw
    # financials (Rule of 40, Magic Number, CAC Payback, Billings Growth).
    # Runs whenever the saas extractor was in scope, identical to the fresh
    # path so cache-hit runs get the same enrichment.
    if "saas_metrics" in _extractor_tasks:
        _saas_before_fallback = (
            dict(_results.get("saas_metrics"))
            if isinstance(_results.get("saas_metrics"), dict) else {}
        )
        _results["saas_metrics"] = _compute_saas_metrics_fallback(
            raw_financials, _results.get("saas_metrics", {})
        )
        _saas_metrics_dbg = _results["saas_metrics"]
        if isinstance(_saas_metrics_dbg, dict):
            _llm_fields = {k for k, v in _saas_before_fallback.items() if v not in (None, "", [], {})}
            _final_fields = {k for k, v in _saas_metrics_dbg.items() if v not in (None, "", [], {})}
            _filled_by_fallback = sorted(_final_fields - _llm_fields)
            print(
                f"  SaaS metrics ({ticker}): LLM={sorted(_llm_fields)} | "
                f"FMP-fallback added={_filled_by_fallback} | "
                f"final={sorted(_final_fields)}"
            )

    if _failures:
        print(
            f"  Extractor failures ({ticker}): "
            f"{[(f['extractor'], f['stage']) for f in _failures]}"
        )

    return _results, _failures


# ── Per-ticker research worker ────────────────────────────────────────────────

def _resolve_research_cache(
    ticker: str,
    resume_research: dict | None = None,
    max_age_days: "int | float | None" = _FRESH_DAYS,
) -> dict | None:
    """Resolve the archive-first gate's cached research for `ticker`.

    Preference order:
      1. R2 resume bundle — the crashed predecessor run's own research
         (minutes/hours old; model-matched upstream by the bundle builder).
         Accepted only when it is a well-formed LIVE-tier result.
      2. run_archive.get_recent_research — the usual archive lookup, capped
         at `max_age_days`. None lifts the age filter entirely (fast path
         L1: reuse research at any content age; tier qualification and the
         knowledge_only discard still apply).

    knowledge_only results are discarded from EITHER source: they lack live
    web data and must be re-run with the current web-search model.
    """
    agent_id = "deep_research"
    _cached: dict | None = None

    if (
        resume_research
        and resume_research.get("deep_research_text")
        and resume_research.get("research_tier") in _LIVE_RESEARCH_TIERS
    ):
        _cached = dict(resume_research)
        if not _cached.get("deep_research_sections"):
            try:
                from src.memory.run_archive import _parse_sections_inline
                _cached["deep_research_sections"] = _parse_sections_inline(
                    _cached["deep_research_text"])
            except Exception:
                _cached["deep_research_sections"] = {}
        progress.update_status(
            agent_id, ticker,
            f"[resume] reusing crashed run's research "
            f"({(_cached.get('age_days') or 0) * 24:.1f}h old, "
            f"tier={_cached.get('research_tier')}) — 0 searches"
        )
    else:
        try:
            from src.memory.run_archive import get_recent_research as _get_recent
            _cached = _get_recent(ticker, max_age_days=max_age_days)
        except Exception:
            _cached = None

    # Never reuse knowledge_only results from cache — they lack live web data
    # and should be re-run with the current model (now Qwen with web search).
    if _cached is not None and _cached.get("research_tier") == "knowledge_only":
        progress.update_status(
            agent_id, ticker,
            f"Cache contains knowledge_only result ({_cached['age_days']:.1f}d old) "
            f"— discarding, will run fresh with live web search"
        )
        _cached = None

    # 2026-11-12 (09988.HK): archived research written before section 2G existed (2026-10-03) has no
    # guidance to extract, and the fast path reused it at any age -- so the name never got guidance
    # estimates, a guidance forecast or forward statements. One fresh pass writes 2G; later runs reuse it.
    if (_cached is not None and not resume_research
            and not _research_has_guidance(_cached) and _pre_2g_refresh_enabled()):
        progress.update_status(
            agent_id, ticker,
            f"Cached research ({_cached.get('age_days') or 0:.1f}d old) predates section 2G "
            f"(guidance -> estimates) — discarding, will run fresh to build forward estimates"
        )
        _cached = None

    return _cached


def _pre_2g_refresh_enabled() -> bool:
    """Kill switch PRE_2G_RESEARCH_REFRESH=false keeps reusing pre-2G archived research."""
    return os.environ.get("PRE_2G_RESEARCH_REFRESH", "true").strip().lower() not in ("0", "false", "no", "off", "")


def _research_has_guidance(cached: dict) -> bool:
    """True when archived research carries a 2G section or a GUIDANCE_BLOCK the estimates extractor can read."""
    secs = cached.get("deep_research_sections") or {}
    if isinstance(secs, dict) and ((secs.get("2g") or secs.get("2G") or "").strip()):
        return True
    return "GUIDANCE_BLOCK_START" in str(cached.get("deep_research_text") or "")


def _research_one_ticker(
    ticker: str,
    sector: str,
    end_date: str,
    anthropic_key: str,
    model_name: str,
    raw_financials: dict,
    insider_summary: str,
    edgar_filing_ref: dict | None = None,
    news_sentiment_data: dict | None = None,
    base_url: str | None = None,
    synthesis_model: str | None = None,
    profile_name: str = "",
    resume_research: dict | None = None,
    prior_recap: dict | None = None,
    freshness_delta: dict | None = None,
    reported_currency: str = "USD",
) -> dict:
    """
    Run the full archive-gate + three-tier research pipeline for a single ticker.

    This is a pure function — it does NOT read or write AgentState.
    It is called by run_deep_research_agent, either directly (single ticker)
    or via ThreadPoolExecutor (multiple tickers in parallel).

    Returns a dict with keys:
        deep_research, deep_research_sections, research_tier,
        citation_registry, web_intelligence,
        cache_hit, cache_age_days, cache_run_id
    """
    agent_id = "deep_research"

    # ── R1: refresh company earnings assumptions (cache-first) ──────────────
    # Deterministic date check (newest visible earnings event vs stored
    # as_of); the full EDGAR+transcript extraction fires only when a NEW
    # quarter has reported since the last refresh — once per quarter per
    # ticker, not per run. Runs BEFORE the archive gate so cached/delta
    # runs also feed dcf_agent's Priority-0 guidance from fresh rows, and
    # so the live path's EXTRACTED ASSUMPTIONS block reads the latest
    # quarter. Soft-fail: any error leaves the run exactly pre-R1.
    # Kill switch: EARNINGS_ASSUMPTIONS=false (checked inside).
    try:
        from src.memory.assumption_extract import refresh_company_assumptions
        _assump_refresh = refresh_company_assumptions(ticker)
        _ar_status = _assump_refresh.get("status")
        if _ar_status not in ("skipped_disabled", "up_to_date"):
            print(f"  [deep_research] R1 assumptions refresh {ticker}: "
                  f"{_ar_status}"
                  + (f" (FY{_assump_refresh.get('fiscal_year')}Q"
                     f"{_assump_refresh.get('fiscal_quarter')})"
                     if _ar_status == "extracted" else ""))
    except Exception as _ar_exc:
        print(f"  [deep_research] R1 assumptions refresh skipped: {_ar_exc}")

    # synthesis_model: model used for ALL sdk_client (Anthropic-compatible endpoint) calls.
    # For HK tickers, model_name = qwen3.6-plus (OpenAI-compat web search only) while
    # synthesis_model = qwen3-max (available on the Anthropic-compat endpoint).
    # For US tickers both are the same Claude model.
    _synthesis_model = synthesis_model or model_name

    # ── Archive-first gate (R2: a crashed run's resume bundle wins over the
    # archive; knowledge_only results are discarded from either source) ──────
    _cached = _resolve_research_cache(
        ticker, resume_research=resume_research,
        # L1 fast path: no age cap — any qualifying archive hit is reused.
        # RESEARCH_FORCE_REUSE=false restores the M2 _FRESH_DAYS cap.
        # D2 (owner, 2026-11-28): reuse is capped at RESEARCH_MAX_AGE_DAYS (default 90) -- older research is redone.
        max_age_days=_research_max_age_days() if _force_reuse_enabled() else _FRESH_DAYS,
    )

    if _cached is not None:
        _age = _cached["age_days"]
        # R2: how this cache-window hit routes — 'replay' (freshness says
        # not material → 0 searches), 'one_search' (material → synthesize
        # from the carried phase-2_9 snippets), 'legacy' (pre-R2 searches).
        _route = _delta_route(_age, freshness_delta)

        # ── Pure cache hit: L1 force-reuse (any content age), age < 3 days,
        #    OR R2 replay of a NOT-MATERIAL freshness verdict (the phase-2_9
        #    one search already confirmed nothing material changed — 0
        #    additional searches) ──────────────────────────────────────────
        # Owner, 2026-11-27: material news never takes the pure-cache branch
        # (unless MATERIAL_NEWS_AMEND=false) -- it goes to the amend path below.
        _material_amend = _is_material(freshness_delta) and _material_amend_enabled()
        if (_is_pure_cache_hit(_age) and not _material_amend) or _route == "replay":
            progress.update_status(
                agent_id, ticker,
                f"Cache HIT ({_age:.1f}d old, tier={_cached['research_tier']}) "
                + ("— freshness verdict NOT material: replaying archived "
                   "research, 0 searches" if _route == "replay"
                   else "— reusing base research, 0 searches")
            )
            # ── C2: reuse persisted extractor outputs when the cached sections
            # are unchanged. Extraction is a pure function of sections+profile,
            # so a matching content hash means the stored JSON is exactly what
            # a live fan-out would produce — skip every extractor LLM call.
            _sections_hash = _hash_research_sections(
                _cached["deep_research_sections"], profile_name
            )
            _persisted_ext = None
            try:
                from src.memory.run_archive import (
                    get_extractor_outputs as _get_persisted_ext,
                )
                _persisted_ext = _get_persisted_ext(ticker, _sections_hash)
            except Exception:
                _persisted_ext = None
            # dcf_calibration is a universal extractor, so a persisted set
            # with a usable value is complete; an empty one means the original
            # extraction failed and the live path gets another chance.
            _ext_reused = bool(
                _persisted_ext
                and not _is_empty_extraction(
                    _persisted_ext["results"].get("dcf_calibration")
                )
                # 2026-10-03: a set persisted before the guidance → estimates
                # extractor existed is reused as `precomputed` below, so only the
                # missing extractor runs (the fan-out skips the ones it has).
                and "guidance_estimates" in _persisted_ext["results"]
                # 2026-11-24: a set written under the v1 normalizer stored an EPS-only guider's block as {} (NEE).
                # Re-extract it once: the fan-out below reuses every non-empty output and runs only the guidance one.
                and not _stale_empty_guidance(_persisted_ext)
            )

            # B8/R2: the citation registry rebuild (~128 s — the cached-run
            # floor) first checks the R2 persistence store keyed by the
            # research text hash; a hit serves it with 0 LLM calls. On a
            # miss the rebuild runs CONCURRENTLY with the extractor work
            # below (B8) and is persisted afterwards for the next hit.
            # _extract_citation_registry returns [] on any failure, so the
            # future never raises.
            from concurrent.futures import ThreadPoolExecutor as _B8Pool
            _cached_text = _cached["deep_research_text"]
            # R2 key canonicalization: archived text accumulates LATEST
            # DEVELOPMENTS addenda across consecutive re-runs, but the
            # registry is a pure function of the BASE research text — strip
            # the addendum so run N+1's hash matches run N's persisted key
            # (same canonicalization both section parsers already apply).
            _cached_text_hash = _hash_research_text(
                _cached_text.split(LATEST_DEV_ADDENDUM_MARKER)[0])
            # R2: the registry rebuild is ONE long call over the full cached
            # text — the 60 s calibration client always times out at
            # qwen-tier generation speed (live 2026-08-24: two failed 60 s
            # attempts == the "~128 s cached floor", an empty registry, and
            # nothing ever persisted). Full CLIENT_TIMEOUT + one retry; the
            # rebuild soft-fails to [] and the next run retries.
            _cit_client_cache = make_sdk_client(
                api_key=anthropic_key, base_url=base_url,
                timeout=CLIENT_TIMEOUT, max_retries=1)
            # L4: the citation rebuild is rendering-guarded — run it on the
            # fast tier when one is routable (falls back to the synthesis
            # model on pure-Anthropic runs or when FAST_TIER_MODEL=false).
            _cit_model = _fast_tier_model(
                _synthesis_model, qwen_routed=base_url is not None)
            _citations_persisted = None
            if _citation_persist_enabled():
                try:
                    from src.memory.run_archive import (
                        get_citation_registry as _get_persisted_cit,
                    )
                    _citations_persisted = _get_persisted_cit(
                        ticker, _cached_text_hash)
                except Exception:
                    _citations_persisted = None
            _cit_ex = None
            _cit_future = None
            if _citations_persisted is None:
                _cit_ex = _B8Pool(max_workers=1)
                _cit_future = _cit_ex.submit(
                    _cost_meter_bind(_extract_citation_registry),
                    _cit_client_cache, _cit_model, _cached_text, ticker,
                    edgar_filing_ref=edgar_filing_ref,
                )

            if _ext_reused:
                _ext_results  = _persisted_ext["results"]
                _ext_failures = list(_persisted_ext.get("failures") or [])
                _dcf_cal      = _ext_results.get("dcf_calibration", {})
                progress.update_status(
                    agent_id, ticker,
                    "Extractor outputs reused from archive (sections unchanged) "
                    "— 0 LLM calls"
                )
                print(
                    f"  [C2] {ticker}: extractor outputs reused from archive "
                    f"({len(_ext_results)} extractors, 0 LLM calls)"
                )
            else:
                # ── C1: run the sector extractor fan-out on the cached sections.
                # Before this, cache-hit runs (<3d) skipped ALL extractors and fed
                # KPI-starved inputs to the DCF engine / blank sector cards.
                # A1: dcf_calibration is one of the fan-out's universal
                # extractors, so it runs there alongside the rest instead of
                # as a serial LLM call ahead of them.
                _ext_client = make_sdk_client(
                    api_key=anthropic_key, base_url=base_url,
                    timeout=CLIENT_TIMEOUT, max_retries=4,
                )
                _ext_results, _ext_failures = _run_extractor_fanout(
                    _ext_client, _synthesis_model,
                    _cached["deep_research_sections"], _cached_text, ticker,
                    sector, profile_name, raw_financials,
                    precomputed=((_persisted_ext or {}).get("results") or None),
                )
                _dcf_cal = _ext_results.get("dcf_calibration", {})
                # C2: persist for the next cache hit (best-effort).
                try:
                    from src.memory.run_archive import (
                        save_extractor_outputs as _save_persisted_ext,
                    )
                    if _save_persisted_ext(
                        ticker, _sections_hash, _ext_results, _ext_failures
                    ):
                        print(f"  [C2] {ticker}: extractor outputs persisted for reuse")
                except Exception:
                    pass

            # Join the concurrent citation rebuild (B8) — or serve the R2
            # persisted registry — then re-annotate cached text with the
            # markers so the frontend DeepResearchPanel can render inline
            # [n] hyperlinks.
            if _cit_future is not None:
                _citations = _cit_future.result()
                _cit_ex.shutdown(wait=False)
                # R2: persist for the next cache hit on this exact text
                if _citation_persist_enabled() and _citations:
                    try:
                        from src.memory.run_archive import (
                            save_citation_registry as _save_persisted_cit,
                        )
                        if _save_persisted_cit(
                                ticker, _cached_text_hash, _citations):
                            print(f"  [R2] {ticker}: citation registry "
                                  f"persisted for reuse")
                    except Exception:
                        pass
            else:
                _citations = _citations_persisted
                print(f"  [R2] {ticker}: citation registry reused from "
                      f"archive ({len(_citations)} entries, 0 LLM calls)")

            # ── M2 A3: LATEST DEVELOPMENTS addendum ───────────────────────────
            # Appended to the archived full text (and every downstream prompt
            # that reads it) — never to deep_research_sections, which stays
            # byte-identical so _sections_hash and C2 extractor reuse hold.
            # Both section parsers cut at LATEST_DEV_ADDENDUM_MARKER, so the
            # NEXT run re-parses this archived text into the same sections.
            _addendum_today = end_date or datetime.now().strftime("%Y-%m-%d")
            _addendum = _build_latest_developments_addendum(
                freshness_delta, _addendum_today
            )
            if _addendum:
                _cached_text = _cached_text + "\n\n---\n\n" + _addendum
                progress.update_status(
                    agent_id, ticker,
                    f"LATEST DEVELOPMENTS addendum appended "
                    f"(as of {_addendum_today})"
                )

            _annotated_cached = _cached_text
            _used_cached: set = set()
            for _entry in sorted(
                (_e for _e in _citations if _e.get("quote") and len(_e["quote"]) > 20),
                key=lambda _e: len(_e.get("quote", "")),
                reverse=True,
            ):
                _ref_n = _entry.get("ref_id")
                if not _ref_n or _ref_n in _used_cached:
                    continue
                _phrase = _entry["quote"][:120].strip()
                _pos = _annotated_cached.find(_phrase)
                if _pos >= 0:
                    _insert = _pos + len(_phrase)
                    _annotated_cached = (
                        _annotated_cached[:_insert] + f"[{_ref_n}]" + _annotated_cached[_insert:]
                    )
                    _used_cached.add(_ref_n)
            # C6: deterministic research↔books check (no LLM cost)
            _divergences = _check_research_financial_consistency(
                _cached["deep_research_sections"], raw_financials, ticker,
                reported_currency=reported_currency,
            )
            return {
                "deep_research":            _cached_text,
                "deep_research_annotated":  _annotated_cached,
                "deep_research_sections":   _cached["deep_research_sections"],
                "research_tier":            "anthropic_web_cached",
                "material_update":          _material_update_record(
                    "not_reflected", freshness_delta,
                    reason="reused research (MATERIAL_NEWS_AMEND=false)"),
                # M2 A2: pure cache does NOT refresh content age — inherit the
                # source run's content date (pre-M2 rows fall back to their
                # run_at). Reuse windows stay keyed on how old the research
                # itself is, killing the staleness chain.
                "research_as_of":           _cached.get("research_as_of") or _cached.get("run_at"),
                "citation_registry":        _citations,
                "web_intelligence":         {},
                "cache_hit":                True,
                "cache_age_days":           _age,
                "cache_run_id":             _cached["run_id"],
                "dcf_calibration":          _dcf_cal,
                "guidance_estimates":       _ext_results.get("guidance_estimates", {}),
                "segment_scenarios":        _ext_results.get("segment_scenarios", {}),
                "pipeline_assets":          _ext_results.get("pipeline_assets", []),
                "reit_metrics":             _ext_results.get("reit_metrics", {}),
                "bank_metrics":             _ext_results.get("bank_metrics", {}),
                "saas_metrics":             _ext_results.get("saas_metrics", {}),
                "insurance_metrics":        _ext_results.get("insurance_metrics", {}),
                "framework_metrics":        _ext_results.get("framework_metrics", {}),
                "extractor_failures":       _ext_failures,
                "research_degraded":        False,
                "research_financial_divergences": _divergences,
            }

        # ── Delta hit: 2–7 days old ───────────────────────────────────────────
        progress.update_status(
            agent_id, ticker,
            f"Cache HIT ({_age:.1f}d old) — "
            + ("one-search delta: synthesizing from the phase-2_9 freshness "
               "verdict, 0 additional searches" if _route == "one_search"
               else f"running delta pass ({_DELTA_MAX_SEARCHES} searches "
                    f"since {_cached['analysis_date']})")
        )
        try:
            _today = end_date or datetime.now().strftime("%Y-%m-%d")
            _year  = _today[:4]
            _company_name    = _fetch_company_name(ticker)
            _company_display = (
                f"{_company_name} (ticker: {ticker})"
                if _company_name != ticker else ticker
            )
            _delta_client = make_sdk_client(
                api_key=anthropic_key,
                base_url=base_url,
                timeout=CLIENT_TIMEOUT,
                max_retries=4,
            )
            _delta_resp = None
            _delta_text_pre = ""
            if _route == "one_search":
                # ── R2: one-search delta ──────────────────────────────────────
                # Phase 2_9 already ran THE one web search and classified it
                # MATERIAL; synthesize amendments from those carried snippets
                # instead of re-running searches.
                _snippets = str((freshness_delta or {}).get("snippets") or "")
                progress.update_status(
                    agent_id, ticker,
                    f"One-search delta: synthesizing amendments from the "
                    f"phase-2_9 freshness snippets ({len(_snippets):,} chars) "
                    f"— 0 additional searches"
                )
                _delta_text_pre = _synthesize_delta_amendments(
                    _delta_client, _synthesis_model, year=_year,
                    since_date=_cached["analysis_date"],
                    company_display=_company_display, sector=sector,
                    today=_today, snippets=_snippets)
            elif base_url:
                # ── M2 A4: Qwen-routed delta ──────────────────────────────────
                # The Anthropic server web_search tool does NOT work through
                # the DashScope base_url (provider mismatch) — before this fix
                # every Qwen-routed delta raised and fell through to a full
                # research pass. Native Qwen searches + a tools-free synthesis
                # produce the same [2X]-tagged amendment format.
                _snippets = _run_qwen_delta_searches(
                    _company_display, _cached["analysis_date"]
                )
                if not _snippets:
                    raise RuntimeError(
                        "Qwen delta searches returned nothing — freshness "
                        "unverified, falling through to full research"
                    )
                progress.update_status(
                    agent_id, ticker,
                    f"Qwen delta searches complete ({len(_snippets):,} chars) "
                    f"— synthesizing amendments"
                )
                _delta_resp = _delta_client.messages.create(
                    model=_synthesis_model,
                    max_tokens=8000,
                    system=_build_delta_system(
                        _year, _cached["analysis_date"],
                        searches_already_run=True,
                    ),
                    messages=[{
                        "role": "user",
                        "content": (
                            f"Company: {_company_display}\n"
                            f"Sector: {sector}\n"
                            f"Base research date: {_cached['analysis_date']}\n"
                            f"Today: {_today}\n\n"
                            f"Search results for developments since "
                            f"{_cached['analysis_date']}:\n\n{_snippets}\n\n"
                            f"Produce the section-tagged amendments now."
                        ),
                    }],
                )
            else:
                # Anthropic-routed delta — server-side web_search tool path.
                _delta_resp = _delta_client.messages.create(
                    model=_synthesis_model,
                    max_tokens=8000,
                    tools=[{
                        "type": _WEB_SEARCH_TOOL_VERSION,
                        "name": "web_search",
                        "max_uses": _DELTA_MAX_SEARCHES,
                    }],
                    system=_build_delta_system(_year, _cached["analysis_date"]),
                    messages=[{
                        "role": "user",
                        "content": (
                            f"Company: {_company_display}\n"
                            f"Sector: {sector}\n"
                            f"Base research date: {_cached['analysis_date']}\n"
                            f"Today: {_today}\n\n"
                            f"Run {_DELTA_MAX_SEARCHES} targeted searches for material "
                            f"developments since {_cached['analysis_date']} and produce "
                            f"section-tagged amendments."
                        ),
                    }],
                )
            if _delta_resp is not None:
                _delta_text = "".join(
                    b.text for b in _delta_resp.content if hasattr(b, "text")
                ).strip()
                _delta_text = _strip_narration(_delta_text)
            else:
                _delta_text = _delta_text_pre

            _merged_sections, _merged_full = _merge_delta_into_sections(
                _cached["deep_research_sections"], _delta_text, _today
            )
            progress.update_status(
                agent_id, ticker,
                f"Delta complete — {len(_delta_text):,} chars of amendments; "
                f"{sum(1 for s in _merged_sections.values() if 'DELTA UPDATE' in s)} "
                f"section(s) updated"
            )
            # Re-extract citation registry from merged text and DCF calibration from
            # merged sections — both use the already-open _delta_client.
            # citation_registry is not stored in the archive; rebuild from merged text
            # so the citation auditor receives structured source metadata for new delta
            # amendments as well as the original base research.
            # B8/A1: the citation rebuild depends on nothing that follows, so
            # it runs in the background across the news supplement AND the
            # extractor fan-out (which now carries dcf_calibration too), and is
            # collected once the fan-out returns.
            from concurrent.futures import ThreadPoolExecutor as _B8Pool
            _cit_ex_d = _B8Pool(max_workers=1)
            _cit_future_d = _cit_ex_d.submit(
                _cost_meter_bind(_extract_citation_registry),
                _delta_client,
                _fast_tier_model(_synthesis_model, qwen_routed=base_url is not None),
                _merged_full, ticker,
                edgar_filing_ref=edgar_filing_ref,
            )
            # Inject Phase 2.5 news sentiment as a "recent_news" section (post-cache-date only)
            _ns_client = make_sdk_client(api_key=anthropic_key, base_url=base_url, timeout=60.0, max_retries=1)
            _supplement = _build_news_supplement(
                client=_ns_client,
                model_name=_synthesis_model,
                news_sentiment=news_sentiment_data or {},
                ticker=ticker,
                as_of=_today,
                since_date=_cached.get("analysis_date"),
            )
            if _supplement:
                _merged_sections["recent_news"] = _supplement
                # Append supplement to full text
                _merged_full = _merged_full + "\n\nRECENT NEWS SUPPLEMENT.\n" + _supplement

            # ── C1: run the sector extractor fan-out on the MERGED sections.
            # Delta runs previously skipped all extractors like pure-cache
            # runs.
            _ext_results_d, _ext_failures_d = _run_extractor_fanout(
                _delta_client, _synthesis_model,
                _merged_sections, _merged_full, ticker,
                sector, profile_name, raw_financials,
            )
            # Owner, 2026-11-27: did the news reach the estimates? Compare with
            # the extraction persisted for the reused sections; results or
            # guidance news that moved nothing gets one targeted search round
            # on the flagged events, then the amendment and extractors rerun.
            _prior_ge = None
            try:
                from src.memory.run_archive import (
                    get_extractor_outputs as _get_prior_ext,
                )
                _prior_ext = _get_prior_ext(ticker, _hash_research_sections(
                    _cached["deep_research_sections"], profile_name))
                _prior_ge = ((_prior_ext or {}).get("results") or {}).get("guidance_estimates")
            except Exception:
                _prior_ge = None
            _est_changes = _estimate_changes(_prior_ge, _ext_results_d.get("guidance_estimates"))
            _escalated = False
            if (_material_amend and _est_changes == [] and _guidance_event(freshness_delta)):
                try:
                    progress.update_status(
                        agent_id, ticker,
                        "Material results/guidance news left the estimates unchanged "
                        "— targeted search for the figures")
                    _focus = _focus_search_snippets(
                        _delta_client, _synthesis_model, base_url=base_url,
                        company_display=_company_display,
                        freshness_delta=freshness_delta,
                        since_date=_cached["analysis_date"])
                    if _focus.strip():
                        _carried = str((freshness_delta or {}).get("snippets") or "")
                        _delta_text = _synthesize_delta_amendments(
                            _delta_client, _synthesis_model, year=_year,
                            since_date=_cached["analysis_date"],
                            company_display=_company_display, sector=sector,
                            today=_today,
                            snippets=(_carried + "\n\n" + _focus).strip())
                        _merged_sections, _merged_full = _merge_delta_into_sections(
                            _cached["deep_research_sections"], _delta_text, _today)
                        if _supplement:
                            _merged_sections["recent_news"] = _supplement
                            _merged_full = _merged_full + "\n\nRECENT NEWS SUPPLEMENT.\n" + _supplement
                        _ext_results_d, _ext_failures_d = _run_extractor_fanout(
                            _delta_client, _synthesis_model,
                            _merged_sections, _merged_full, ticker,
                            sector, profile_name, raw_financials,
                        )
                        # the registry must index the text that is published
                        _cit_future_d = _cit_ex_d.submit(
                            _cost_meter_bind(_extract_citation_registry), _delta_client,
                            _fast_tier_model(_synthesis_model, qwen_routed=base_url is not None),
                            _merged_full, ticker, edgar_filing_ref=edgar_filing_ref)
                        _est_changes = _estimate_changes(
                            _prior_ge, _ext_results_d.get("guidance_estimates"))
                        _escalated = True
                except Exception as _esc_exc:
                    print(f"  [material] {ticker}: targeted search skipped: {_esc_exc!r}")
            print(f"  [material] {ticker}: amended (route={_route}, escalated={_escalated}, "
                  f"estimate changes={_est_changes})")
            _dcf_cal_d = _ext_results_d.get("dcf_calibration", {})
            _citations_d = _cit_future_d.result()
            _cit_ex_d.shutdown(wait=False)
            # C2: persist keyed on the MERGED sections — this merged text is
            # what gets archived, so a follow-up run (<3d) hits the pure-cache
            # path with identical sections and reuses these outputs.
            try:
                from src.memory.run_archive import (
                    save_extractor_outputs as _save_persisted_ext,
                )
                _save_persisted_ext(
                    ticker,
                    _hash_research_sections(_merged_sections, profile_name),
                    _ext_results_d, _ext_failures_d,
                )
            except Exception:
                pass
            # C6: deterministic research↔books check on the MERGED sections
            _divergences_d = _check_research_financial_consistency(
                _merged_sections, raw_financials, ticker,
                reported_currency=reported_currency,
            )
            # ── M2 A3: LATEST DEVELOPMENTS addendum (delta branch) ────────────
            # Appended to the full text only, AFTER the extractor fan-out and
            # the C2 persist (both keyed on the addendum-free sections), so
            # the hash stays stable for the follow-up pure-cache run.
            _addendum_d = _build_latest_developments_addendum(
                freshness_delta, _today
            )
            if _addendum_d:
                _merged_full = _merged_full + "\n\n---\n\n" + _addendum_d
            # R2: persist the rebuilt registry under the FINAL merged text,
            # canonicalized to the base (addendum stripped) — the next run
            # reads this archive row with an addendum appended, strips it
            # for the key, and hits. Best-effort; never persist an empty
            # registry (a failed rebuild must not poison every future hit).
            if _citation_persist_enabled() and _citations_d:
                try:
                    from src.memory.run_archive import (
                        save_citation_registry as _save_cit_d,
                    )
                    if _save_cit_d(
                        ticker,
                        _hash_research_text(
                            _merged_full.split(
                                LATEST_DEV_ADDENDUM_MARKER)[0]),
                        _citations_d,
                    ):
                        print(
                            f"  [R2] delta path: citation registry persisted "
                            f"for {ticker} ({len(_citations_d)} entries)"
                        )
                except Exception as _cit_save_exc:
                    print(f"  [R2] delta registry persist skipped: {_cit_save_exc}")
            return {
                "deep_research":          _merged_full,
                "deep_research_sections": _merged_sections,
                "research_tier":          "archive_news_delta",
                "material_update":        _material_update_record(
                    "amended", freshness_delta, route=_route,
                    escalated=_escalated, estimate_changes=_est_changes),
                # M2 A2: delta pass brought the content current as of today.
                "research_as_of":         _today,
                "citation_registry":      _citations_d,
                "web_intelligence":       {},
                "cache_hit":              True,
                "cache_age_days":         _age,
                "cache_run_id":           _cached["run_id"],
                "dcf_calibration":        _dcf_cal_d,
                "guidance_estimates":     _ext_results_d.get("guidance_estimates", {}),
                "segment_scenarios":      _ext_results_d.get("segment_scenarios", {}),
                "pipeline_assets":        _ext_results_d.get("pipeline_assets", []),
                "reit_metrics":           _ext_results_d.get("reit_metrics", {}),
                "bank_metrics":           _ext_results_d.get("bank_metrics", {}),
                "saas_metrics":           _ext_results_d.get("saas_metrics", {}),
                "insurance_metrics":      _ext_results_d.get("insurance_metrics", {}),
                "framework_metrics":      _ext_results_d.get("framework_metrics", {}),
                "extractor_failures":     _ext_failures_d,
                "research_degraded":      False,
                "research_financial_divergences": _divergences_d,
            }

        except Exception as _delta_err:
            import traceback as _tb_delta
            print(
                f"  [delta] {ticker}: delta pass failed ({_delta_err!r}) — "
                f"falling through to full research\n{_tb_delta.format_exc()}"
            )
            progress.update_status(
                agent_id, ticker,
                f"Delta pass failed ({_delta_err!r}) — falling through to full research"
            )
            # Fall through to full research below

    # ── Full research path ────────────────────────────────────────────────────

    sdk_client = make_sdk_client(
        api_key=anthropic_key,
        base_url=base_url,
        timeout=CLIENT_TIMEOUT,
        max_retries=4,
    )

    today = end_date or datetime.now().strftime("%Y-%m-%d")
    year  = today[:4]

    company_name    = _fetch_company_name(ticker)
    company_display = f"{company_name} (ticker: {ticker})" if company_name != ticker else ticker

    _base_context = (
        f"Company: {company_display}\n"
        f"Sector: {sector}\n"
        f"Analysis date: {today}\n\n"
    )
    # China A-shares: Chinese-language primary sources, the A/H rule and the CAS basis (src/markets/china.py).
    try:
        from src.markets.china import is_cn_ticker as _is_cn, research_context as _cn_ctx
        if _is_cn(ticker):
            _base_context += _cn_ctx(ticker, company_name, edgar_filing_ref)
    except Exception:                                      # noqa: BLE001
        pass

    # ── Filing reference (EDGAR for US/ADR; HKEX for HK-listed) ─────────────────
    _edgar        = edgar_filing_ref or {}
    _is_cninfo    = _edgar.get("exchange") == "CNINFO"           # China A-share (src/tools/cninfo_api.py)
    _is_hkex      = _edgar.get("exchange") == "HKEX"
    _filing_type  = _edgar.get("filing_type", "Annual Report")
    # A DART receipt number is not an EDGAR accession: keep a Korean ref out of the SEC branches below.
    _accession    = ("" if _edgar.get("exchange") == "DART" else _edgar.get("accession_number") or "")
    _filing_date  = _edgar.get("filing_date", "")
    _period       = _edgar.get("period_of_report", "")
    _fy           = _edgar.get("fiscal_year", "") or (_period[:4] if _period else "")
    _co_name      = _edgar.get("company_name", ticker)
    _filing_url   = _edgar.get("filing_url", "") or ""
    _viewer_url   = _edgar.get("viewer_url", "") or ""
    _is_ipo       = _edgar.get("is_ipo_prospectus", False)
    _is_stub      = _edgar.get("is_stub", False)
    _url_for_attr = _filing_url or _viewer_url

    # Build citation strings used throughout the prompt
    if _is_hkex and _filing_url:
        # HKEX Annual Report — cite HKEXnews PDF directly
        _fin_cite_label = (
            f"[data provider: Financial Modeling Prep; source document: {_co_name} {_filing_type} FY{_fy} "
            f"(HKEXnews, filed: {_filing_date}) — {_filing_url}]"
        )
        _fin_cite_as        = f"({_co_name} {_filing_type} FY{_fy}, HKEXnews)"
        _insider_cite_label = "[source: HKEX disclosure filings / AKShare insider data]"
        _insider_cite_as    = "(HKEX disclosure filings)"
    elif _is_cninfo and _filing_url:
        _fin_cite_label = (f"[data provider: Financial Modeling Prep; source document: {_co_name} {_filing_type} "
                           f"FY{_fy} (cninfo, filed: {_filing_date}) — {_filing_url}]")
        _fin_cite_as        = f"({_co_name} Annual Report FY{_fy}, cninfo)"
        _insider_cite_label = "[source: SSE/SZSE shareholding-change disclosures (cninfo)]"
        _insider_cite_as    = "(exchange shareholding-change disclosures)"
    elif _edgar and _accession and not _is_stub:
        if _is_ipo:
            # IPO prospectus — valid primary source, different label
            _fin_cite_label = (
                f"[data provider: Financial Modeling Prep; source document: {_co_name} Form {_filing_type} IPO "
                f"Prospectus (SEC EDGAR, acc: {_accession}, filed: {_filing_date})]"
            )
            _fin_cite_as = f"({_co_name} Form {_filing_type} IPO Prospectus, SEC EDGAR)"
        else:
            # Standard annual report (20-F / 10-K)
            _fin_cite_label = (
                f"[data provider: Financial Modeling Prep; source document: {_co_name} Form {_filing_type} "
                f"(SEC EDGAR, acc: {_accession}, filed: {_filing_date}, period: {_period})]"
            )
            _fin_cite_as = f"({_co_name} Form {_filing_type} FY{_fy}, SEC EDGAR)"
        _insider_cite_label = "[source: SEC EDGAR Form 4 filings / FMP insider-trading API]"
        _insider_cite_as    = "(SEC EDGAR Form 4)"
    elif _edgar and _is_stub and _viewer_url:
        # CIK known but no filing — cite EDGAR company page
        _fin_cite_label    = (
            f"[EDGAR COMPANY: {_co_name} (CIK {_edgar.get('cik', '')}, no annual report yet) "
            f"— verify figures via {_viewer_url}]"
        )
        _fin_cite_as       = f"({_co_name} via Financial Data API — no annual EDGAR filing yet)"
        _insider_cite_label = "[source: FMP insider-trading API]"
        _insider_cite_as   = "(FMP insider-trading API)"
    else:
        # No filing ref at all — fall back to generic attribution
        _fin_cite_label    = "[source: Financial Datasets API — cite as (Financial Data API)]"
        _fin_cite_as       = "(Financial Data API)"
        _insider_cite_label = "[source: Financial Datasets API — cite as (Financial Data API)]"
        _insider_cite_as   = "(Financial Data API)"

    # ── Inject filing context block ───────────────────────────────────────────
    if _is_hkex and _filing_url:
        _base_context += (
            f"\nHKEX PRIMARY SOURCE — {_co_name}:\n"
            f"  {_filing_type} FY{_fy}"
            + (f" | Period: {_period}" if _period else "")
            + f"\n  Annual Report PDF: {_filing_url}\n"
            f"  HKEXnews annual report search: {_viewer_url}\n"
            f"  → Fetch and read the Annual Report PDF above for detailed financial statements.\n"
            f"  → Cite ALL financial statement figures as:\n"
            f"    {_fin_cite_as}\n\n"
            f"  NOTE: Use PREFERRED sources: Annual Report PDF ({_filing_url}), "
            f"HKEXnews annual reports (年報) at the search link above, "
            f"and HKEX exchange filings. SEC EDGAR is NOT applicable for this HKEX-listed company.\n\n"
        )
    elif _is_cninfo and _filing_url:
        _base_context += (
            f"\nCNINFO PRIMARY SOURCE — {_co_name}:\n"
            f"  {_filing_type} FY{_fy}" + (f" | Period: {_period}" if _period else "")
            + f"\n  Annual Report PDF (Chinese full text): {_filing_url}\n"
            f"  cninfo company disclosures: {_viewer_url}\n"
            f"  → Cite ALL financial statement figures as:\n    {_fin_cite_as}\n"
            f"  NOTE: SEC EDGAR is NOT applicable for this SSE/SZSE-listed company.\n\n"
        )
    elif _edgar and _accession and not _is_stub:
        _base_context += (
            f"\nSEC EDGAR {'IPO PROSPECTUS' if _is_ipo else 'PRIMARY SOURCE'} — {_co_name}:\n"
            f"  Form {_filing_type} | Accession: {_accession}\n"
            f"  Filed: {_filing_date}"
            + (f" | Period covered: {_period} (FY{_fy})" if not _is_ipo else " (IPO Registration Statement)")
            + f"\n  Filing index: {_url_for_attr}\n"
            f"  EDGAR browser: {_viewer_url}\n"
            f"  → {'IPO prospectus is the primary source. No 20-F/10-K filed yet.' if _is_ipo else 'This is the primary source.'} "
            f"Cite ALL financial statement figures as:\n"
            f"    {_fin_cite_as}\n\n"
        )
    elif _edgar and _is_stub and _viewer_url:
        _base_context += (
            f"\nSEC EDGAR COMPANY (no annual report yet) — {_co_name}:\n"
            f"  CIK: {_edgar.get('cik', '')} | EDGAR page: {_viewer_url}\n"
            f"  No 20-F or 10-K has been filed yet. Use FMP data with FMP attribution.\n\n"
        )
    # ── Tokyo listings: Japanese-language sources, March fiscal years, TDnet primary source ──
    try:
        from src.markets.japan import research_context as _jp_research_context
        from src.markets.japan_filings import filing_context as _jp_filing_context
        _base_context += _jp_research_context(ticker, company_name) + _jp_filing_context(_edgar)
    except Exception:                                      # noqa: BLE001
        pass
    # Korean listings: Korean-language sources, K-IFRS consolidated basis, KRW units, the DART annual report.
    try:
        from src.markets.korea import research_context as _kr_research_context
        _base_context += _kr_research_context(ticker, _edgar)
    except Exception:                                      # noqa: BLE001
        pass
    if _edgar.get("exchange") == "DART" and _filing_url:
        _fin_cite_as = f"({_co_name} {_filing_type} FY{_fy}, DART)"
        _fin_cite_label = (f"[data provider: Financial Modeling Prep; source document: {_co_name} {_filing_type} "
                           f"FY{_fy} (DART, filed: {_filing_date}) — {_filing_url}]")

    # ── Inject FMP pre-loaded data ────────────────────────────────────────────
    _fmp_block = ""
    # M2 B2: label pre-loaded figures with their reporting currency (BABA
    # reports in CNY — unlabeled "$" prefixes were the root of the 08-19
    # RMB-as-USD mislabeling that polluted the scenario PT and PM rationale).
    _ccy = (reported_currency or "USD").upper().strip()
    _sym = _currency_symbol(_ccy)
    if raw_financials:
        _rows = []
        _sorted_fin_years = sorted(raw_financials.keys())  # oldest → newest
        for _yk in reversed(_sorted_fin_years[-5:]):        # show newest 5, descending
            _yd = raw_financials[_yk]
            if not isinstance(_yd, dict):
                continue
            _rows.append(
                f"  {_yk}: Rev={_fmt_fmp(_yd.get('revenue'), _sym)}  "
                f"NI={_fmt_fmp(_yd.get('net_income'), _sym)}  "
                f"FCF={_fmt_fmp(_yd.get('free_cash_flow'), _sym)}  "
                f"Capex={_fmt_fmp(_yd.get('capital_expenditure'), _sym)}  "
                f"NetDebt={_fmt_fmp(_yd.get('net_debt'), _sym)}"
            )
        # Pre-compute revenue CAGR to avoid LLM arithmetic errors
        _cagr_note = ""
        _rev_years = [
            y for y in _sorted_fin_years
            if isinstance(raw_financials.get(y), dict)
            and raw_financials[y].get("revenue") and raw_financials[y]["revenue"] > 0
        ]
        if len(_rev_years) >= 2:
            _y0, _y1 = _rev_years[0], _rev_years[-1]
            _r0 = raw_financials[_y0]["revenue"]
            _r1 = raw_financials[_y1]["revenue"]
            # Strip any non-numeric prefix (e.g. "FY2025" → "2025")
            def _to_year_int(y: str) -> int:
                import re
                m = re.search(r'\d{4}', str(y))
                return int(m.group()) if m else 0
            _n = _to_year_int(_y1) - _to_year_int(_y0)
            if _n > 0:
                _cagr_val = (_r1 / _r0) ** (1 / _n) - 1
                _cagr_note = (
                    f"\nPRE-COMPUTED Revenue CAGR ({_y0}–{_y1}, n={_n}yr): "
                    f"{_cagr_val:.1%}  "
                    f"[Formula: ({_fmt_fmp(_r1, _sym)} / {_fmt_fmp(_r0, _sym)})^(1/{_n}) − 1 = {_cagr_val:.1%}]\n"
                    f"DO NOT recompute this — use the pre-computed figure above to avoid arithmetic errors.\n"
                )
        if _rows:
            # M2 B2: USD-converted headline values + an explicit currency rule
            # for non-USD reporters, so the analyst never quotes ¥ figures as $.
            _fx_block = ""
            if _ccy != "USD":
                _fx_rate = None
                try:
                    from src.tools.api import get_fx_rate
                    _fx_rate = get_fx_rate(_ccy, "USD")
                except Exception:
                    _fx_rate = None
                _fy_keys_d = [
                    k for k in _sorted_fin_years
                    if isinstance(raw_financials.get(k), dict)
                ]
                _latest_yd = raw_financials[_fy_keys_d[-1]] if _fy_keys_d else {}
                if _fx_rate and _fx_rate > 0 and abs(_fx_rate - 1.0) > 1e-9:
                    def _usd(v):
                        try:
                            return float(v) * _fx_rate
                        except (TypeError, ValueError):
                            return None
                    _conv_bits = []
                    for _lbl, _key in (("Revenue", "revenue"),
                                       ("Net income", "net_income"),
                                       ("FCF", "free_cash_flow")):
                        _uv = _usd(_latest_yd.get(_key))
                        if _uv:
                            _conv_bits.append(f"{_lbl} ≈ {_fmt_fmp(_uv)}")
                    _conv_txt = " | ".join(_conv_bits) or "n/a"
                    _fy_lbl = _fy_keys_d[-1] if _fy_keys_d else "latest FY"
                    _fx_block = (
                        f"\nUSD CONVERSION ({_ccy}→USD @ {_fx_rate:.4f}) — "
                        f"{_fy_lbl} headline framing only: {_conv_txt}\n"
                        f"⚠ CURRENCY RULE: ALL pre-loaded figures above are "
                        f"denominated in {_ccy}, NOT USD. Never quote them with "
                        f"'$' or 'USD'. When citing a figure, label the currency "
                        f"— e.g. '{_sym}1,023.7B (≈$142B)'. Any figure quoted "
                        f"with '$' must be the USD-converted value.\n"
                    )
                else:
                    _fx_block = (
                        f"\n⚠ CURRENCY RULE: ALL pre-loaded figures above are "
                        f"denominated in {_ccy}, NOT USD. Never quote them with "
                        f"'$' or 'USD' without converting first (FX rate "
                        f"unavailable — flag any USD figure as approximate).\n"
                    )
            _ccy_hdr = (
                "" if _ccy == "USD"
                else f"  [REPORTING CURRENCY: {_ccy} — figures are NOT in USD]"
            )
            _fmp_block += (
                f"PRE-LOADED FINANCIAL DATA {_fin_cite_label}{_ccy_hdr}:\n"
                + "\n".join(_rows) + "\n"
                + _fx_block
                + _cagr_note
            )
    if insider_summary:
        _fmp_block += (
            f"\nPRE-LOADED INSIDER ACTIVITY {_insider_cite_label}:\n"
            + insider_summary + "\n"
        )
    if _fmp_block:
        _base_context += (
            "\nPRE-LOADED FINANCIAL DATA"
            " (already sourced — use the citation label shown above for each figure):\n"
            "INSTRUCTIONS FOR USING THIS DATA:\n"
            "  - USE these numbers as your quantitative foundation. Compute revenue CAGR,\n"
            "    FCF conversion rate (FCF/NI), capex intensity (Capex/Rev), net debt trend,\n"
            f"    and year-on-year growth rates directly from the figures. Cite each figure as:\n"
            f"    {_fin_cite_as}\n"
            "  - DO NOT re-search for revenue, net income, FCF, capex, net debt, or insider\n"
            "    trades — those search slots are wasted. The data is already here.\n"
            "  - Web searches should explain WHAT HAPPENED behind the numbers: why did FCF\n"
            "    diverge from net income? What drove the capex spike? What did management\n"
            "    say about the margin trajectory? What regulatory or competitive event caused\n"
            "    the revenue inflection? Those qualitative answers cannot come from this data.\n"
            + _fmp_block + "\n"
        )

    # ── R1: extracted earnings assumptions + licensed analyst views ──────
    # Grounds the research on management guidance from the actual filing /
    # earnings call and on the (licensed) sell-side view on file, instead
    # of reconstructing either from web snippets. DB read; soft-fail —
    # empty when nothing is stored or the kill switch is off.
    if os.environ.get("EARNINGS_ASSUMPTIONS", "true").strip().lower() not in (
            "0", "false", "no", "off", ""):
        try:
            from src.memory.assumption_extract import build_assumption_context
            _assump_block = build_assumption_context(ticker)
            if _assump_block:
                _base_context += (
                    "\nEXTRACTED ASSUMPTIONS (company filings / earnings call "
                    "and licensed analyst reports on file — treat as primary "
                    "sources; prefer these over web snippets for guidance and "
                    "estimate figures):\n"
                    + _assump_block + "\n"
                )
        except Exception as _assump_exc:
            print(f"  [deep_research] R1 assumptions block skipped: {_assump_exc}")

    # Owner, 2026-11-28: a verified development a user asked about -- full research must answer it, prior or not.
    try:
        from src.memory import user_development as _ud
        _base_context += _ud.research_brief(freshness_delta)
    except Exception as _ud_exc:                           # noqa: BLE001
        print(f"  [deep_research] user development brief skipped: {_ud_exc}")

    # ── M1 recency: prior report recap + freshness delta (live path only) ──
    # Continuity with the last report on this ticker: the analyst is told
    # what the prior report concluded and what has happened since, so the
    # new research can confirm, update, or refute it instead of starting
    # from amnesia. Cache paths never see this — a cached report is reused
    # verbatim and needs no reframing.
    if prior_recap:
        _pr_block = (
            f"\nPRIOR REPORT CONTEXT — our last report on {ticker} "
            f"({str(prior_recap.get('run_at') or '')[:10]}, "
            f"{prior_recap.get('age_days', 0):.1f}d old) concluded: "
            f"{prior_recap.get('final_action') or 'N/A'}"
        )
        _pr_json = prior_recap.get("recap_json") or {}
        if _pr_json.get("price_target"):
            _pr_block += f", price target {_pr_json['price_target']}"
        _pr_block += ".\n"
        _pr_assumptions = _pr_json.get("assumptions") or []
        if _pr_assumptions:
            _pr_block += (
                "Key assumptions then: "
                + "; ".join(str(a)[:120] for a in _pr_assumptions[:4]) + "\n"
            )
        _pr_catalysts = _pr_json.get("catalysts") or []
        if _pr_catalysts:
            _pr_block += (
                "Catalysts it was watching: "
                + "; ".join(str(c)[:120] for c in _pr_catalysts[:4]) + "\n"
            )
        if freshness_delta:
            _fd_mat = freshness_delta.get("material")
            if _fd_mat:
                _fd_evs = "; ".join(
                    (e.get("headline") or "")[:100]
                    for e in (freshness_delta.get("events") or [])[:4]
                )
                _pr_block += (
                    f"Since that report, MATERIAL events occurred: {_fd_evs}. "
                    f"Assess whether they confirm, update, or refute the prior "
                    f"thesis, and quantify the change where possible.\n"
                )
            elif _fd_mat is False:
                _pr_block += (
                    "No material developments since that report — verify "
                    "this still holds.\n"
                )
        _base_context += _pr_block

    # Pre-compute REIT sub-type for finer-grained Section 2F prompt selection.
    # For non-REIT tickers this is None and the sector/profile_name routing alone
    # is used. For REITs the sub-type (net_lease, data_center, data_center_premium)
    # drives a specialization layer on top of (sector, profile_name).
    _reit_subtype_for_prompt = None
    if sector in {"RealEstate", "REIT"} or "REIT" in (profile_name or ""):
        try:
            from src.agents.analysis.dcf_agent import _classify_reit_subtype
            from src.data.sector_profiles import TICKER_SECTOR_LOOKUP as _TSL
            from src.data.sector_profiles import SGX_TICKER_SECTOR_LOOKUP as _SGX_TSL
            _lookup = _TSL.get(ticker.upper()) or _SGX_TSL.get(ticker.upper())
            _notes = _lookup[3] if (_lookup and len(_lookup) >= 4) else ""
            _reit_subtype_for_prompt = _classify_reit_subtype(ticker, _notes)
        except Exception:
            _reit_subtype_for_prompt = None

    _research_system = _build_research_system(
        year, sector=sector, profile_name=profile_name, reit_subtype=_reit_subtype_for_prompt,
    )
    # Log which sector-aware 2F block was selected. Visible in Railway logs so
    # operators can verify the (sector, profile_name, reit_subtype) routing
    # fires correctly for each ticker. The KPI block length gives a quick
    # signal for whether a specialized template (longer) or the generic
    # fallback (shorter) was used.
    try:
        from src.agents.industry.sector_prompts import get_kpi_prompt
        _kpi_block = get_kpi_prompt(sector, profile_name, _reit_subtype_for_prompt)
        _kpi_len = len(_kpi_block)
        # Signature detection: look for a distinctive token in the selected block
        _kpi_signature = (
            "biopharma_pipeline"       if "PIPELINE (MANDATORY" in _kpi_block else
            "bank_golden_ratio"         if "GOLDEN RATIO" in _kpi_block else
            "hyperscaler_ai_capex"      if "CLOUD REVENUE CAPTURE" in _kpi_block else
            "growth_saas_ltvcac"        if "LTV/CAC ratio — calculated as" in _kpi_block else
            "mature_saas_postsbc"       if "POST-SBC FCF" in _kpi_block else
            "reit_net_lease"            if "TENANT INDUSTRY" in _kpi_block.upper() else
            "reit_data_center"          if "Capacity mix: MW" in _kpi_block else
            "reit_generic"              if "PORTFOLIO COMPOSITION (MANDATORY" in _kpi_block else
            "asset_manager"             if "FRE vs CARRY" in _kpi_block else
            "insurance"                 if "P/BV and BV/sh growth for P&C" in _kpi_block else
            "payment_networks"          if "cross-border volume" in _kpi_block.lower() else
            "tech_generic"              if "R&D % of revenue" in _kpi_block and "Gross margin" in _kpi_block else
            "generic"
        )
        progress.update_status(
            agent_id, ticker,
            f"Deep research KPI block: {_kpi_signature} "
            f"(sector={sector}, profile={profile_name or '(none)'}, "
            f"reit_sub={_reit_subtype_for_prompt or '(n/a)'}, len={_kpi_len})"
        )
    except Exception:
        pass   # logging only — must not block pipeline

    # Speed round 2 (R1): when the industry brief is merged into deep
    # research (INDUSTRY_BRIEF_MODE=merged, default), ask Tier-1 to append
    # SECTION 7 so phase 4 needs no separate specialist LLM call.
    _brief_directive = (
        ", followed by SECTION 7 — Industry Intelligence Brief"
        if os.environ.get("INDUSTRY_BRIEF_MODE", "merged").strip().lower() == "merged"
        else ""
    )

    human_msg = (
        _base_context
        + f"Research {company_display} ({sector} sector) using the web_search tool and produce "
        f"the full Section 2 — Industry Structure report (sub-sections 2A through 2G){_brief_directive}. "
        f"Focus on information from {int(year)-2}–{year}, with priority on {int(year)-1}–{year}. "
        f"IMPORTANT: This analysis is specifically about {company_display} — not any other "
        f"company that shares a similar ticker symbol. Confirm you are researching the correct "
        f"company in your first search.\n\n"
        f"QUANTITATIVE FOUNDATION (section 2A): The pre-loaded FMP data above gives you "
        f"5 years of revenue, net income, FCF, capex, and net debt. Use those numbers to compute "
        f"revenue CAGR, FCF conversion, capex intensity, and net debt trajectory in 2A — show "
        f"your calculations. Cite each figure as (Financial Data API).\n\n"
        f"WEB SEARCH FOCUS: Use searches to explain the qualitative story the numbers cannot tell — "
        f"management strategy and guidance, competitive dynamics and market share shifts, "
        f"regulatory and policy developments, industry structure and cycle position, "
        f"analyst consensus and price targets, and any material one-off events (write-downs, "
        f"outages, contract wins/losses). Cite all web-sourced claims with source name and date.\n\n"
        f"Use at least 8 searches — start broad on industry structure, then drill into the most "
        f"material findings for each sub-section. After your searches, write the complete "
        f"Section 2 report with all sub-sections 2A through 2G fully populated{_brief_directive}."
    )
    human_msg_kb = (
        _base_context
        + f"Produce the full Section 2 — Industry Structure report (sub-sections 2A through 2G){_brief_directive} "
        f"for {company_display} ({sector} sector). "
        f"IMPORTANT: This analysis is specifically about {company_display} — not any other "
        f"company that shares a similar ticker symbol.\n\n"
        f"QUANTITATIVE FOUNDATION (section 2A): The pre-loaded FMP data above gives you "
        f"5 years of revenue, net income, FCF, capex, and net debt. Use those numbers to compute "
        f"revenue CAGR, FCF conversion, capex intensity, and net debt trajectory in 2A — show "
        f"your calculations. Cite each figure as (Financial Data API).\n\n"
        f"Draw on your training knowledge through early 2025; focus on the {int(year)-2}–{year} "
        f"window where possible. Populate every sub-section with specific figures, trends, and "
        f"named competitors. Do not leave placeholders."
    )

    final_report = ""
    search_count  = 0

    def _run_with_web_search() -> tuple[str, int]:
        """
        Attempt research using Anthropic native web_search_20260209 (GA, no beta header).
        Returns (report_text, search_count, server_citations).

        server_citations — list of dicts extracted from the API's own citation objects
        on each text block.  web_search_20260209 always attaches citations; each one has:
            url, title, cited_text (≤150 chars), encrypted_index (for multi-turn).
        These are server-verified (Anthropic resolved the URL and extracted the snippet)
        so they are more reliable than the secondary LLM extraction pass and will be
        stored with verified=True in the citation_registry.

        web_search_20260209 is a server-side tool — the API handles search
        execution internally.  tool_choice is not passed (it can cause API
        errors with server tools).  The prompt instructs the model to search.

        n_searches may be 0 if the SDK emits unexpected block types; in that
        case the caller logs a warning but still uses the returned text.
        """
        # web_search_20260209 is GA — no anthropic-beta header required.
        # Dynamic filtering active on Sonnet 4.6 / Opus 4.6: filters HTML before
        # loading into context, reducing token use and improving accuracy.
        # tool_choice is intentionally omitted for web_search_20260209.
        # It is a server-side tool — the API schedules and executes searches
        # internally. Passing tool_choice={"type":"any"} can cause API errors
        # or unexpected response shapes depending on the SDK version.
        # The human_msg prompt already instructs the model to search first.
        response = sdk_client.messages.create(
            model=model_name,
            max_tokens=_report_max_tokens(model_name),
            system=_research_system,
            tools=[_WEB_SEARCH_TOOL],
            messages=[{"role": "user", "content": human_msg}],
        )
        # Log stop_reason immediately — "max_tokens" here means the synthesis
        # was cut off; "end_turn" is the healthy completion path.
        _stop = getattr(response, "stop_reason", "unknown")
        if _stop != "end_turn":
            progress.update_status(
                agent_id, ticker,
                f"Tier 1 API stop_reason={_stop!r} — response may be incomplete"
            )
        text = ""
        n_searches = 0          # searches that RETURNED results (the floor counts these)
        _n_attempts = 0         # every server_tool_use web_search (progress + nudge gate)
        _seen_urls: set[str] = set()   # deduplicate citations by URL
        server_citations: list[dict] = []

        for block in response.content:
            btype = getattr(block, "type", None)

            # ── Count live searches ───────────────────────────────────────────
            # web_search_20260209 emits "server_tool_use" blocks (not "tool_use").
            # Accept both for resilience across SDK versions. Only a
            # web_search_tool_result with a non-empty result list counts toward
            # n_searches; an errored search is an attempt, not evidence.
            if _anthropic_search_result_ok(block):
                n_searches += 1
            if btype in ("server_tool_use", "tool_use") and getattr(block, "name", None) == "web_search":
                _n_attempts += 1
                query = getattr(block, "input", {}).get("query", "")
                progress.update_status(
                    agent_id, ticker,
                    f"Web search {_n_attempts}/{MAX_SEARCHES}: {query[:60]}",
                    partial_data={"live_search_query": {
                        "index": _n_attempts,
                        "total": MAX_SEARCHES,
                        "query": query[:80],
                    }}
                )

            # ── Extract text ──────────────────────────────────────────────────
            if hasattr(block, "text"):
                text += block.text

                # ── Extract server-verified citations from this text block ────
                # Citations are always enabled for web_search_20260209.
                # Each web_search_result_location has: url, title, cited_text,
                # encrypted_index.  cited_text, title, url do NOT count as tokens.
                _new_cits = _harvest_block_citations([block], _seen_urls, server_citations)

                # Stream new sources to frontend as they're discovered
                if _new_cits > 0:
                    progress.update_status(
                        agent_id, ticker,
                        f"Found {len(server_citations)} sources",
                        partial_data={"live_search_sources": [
                            {"url": c["url"], "title": c["title"]}
                            for c in server_citations
                        ]}
                    )

        # NOTE: we do NOT raise here for low/zero n_searches.
        # If the API call completed and returned text, that text is used — even if
        # the server_tool_use blocks weren't detected (e.g. SDK version differences).
        # Raising here previously caused all Tier 1 results to be discarded and
        # re-run through Tavily, wasting tokens. The _is_live flag (set by the
        # caller based on n_searches >= _MIN_LIVE_SEARCHES) handles the labelling.
        if n_searches == 0:
            progress.update_status(
                agent_id, ticker,
                ("Tier 1: no web_search blocks detected in response — text may be "
                 "training-based (block type/name mismatch); using result anyway")
                if _n_attempts == 0 else
                (f"Tier 1: {_n_attempts} web search(es) attempted, none returned "
                 "results — research will be marked degraded")
            )
        elif n_searches < _n_attempts:
            progress.update_status(
                agent_id, ticker,
                f"Tier 1: {_n_attempts - n_searches} of {_n_attempts} web searches "
                "errored or returned nothing — not counted toward the live floor"
            )
        text = _strip_narration(text)

        # ── Synthesis nudge ───────────────────────────────────────────────────
        # If searches ran but the model never emitted a text block (max_uses
        # exhausted or max_tokens hit mid-tool-loop), continue the conversation
        # without the search tool to force synthesis from the gathered results.
        # This avoids the 20s retry wait and reuses the already-paid-for searches.
        # If the nudge itself fails (API error or still empty), text stays ""
        # and the caller's ValueError → normal retry/Tier-2 path fires as before.
        if not text.strip() and _n_attempts > 0:
            progress.update_status(
                agent_id, ticker,
                f"Tier 1: {n_searches} searches completed but no synthesis — "
                "nudging model to write report from gathered results..."
            )
            try:
                nudge_resp = sdk_client.messages.create(
                    model=model_name,
                    max_tokens=_report_max_tokens(model_name),
                    system=_research_system,
                    # No tools: forces text-only output. Passing the prior
                    # assistant turn (which contains server_tool_use and
                    # web_search_tool_result blocks) gives the model full
                    # context of every search result it gathered.
                    messages=[
                        {"role": "user",      "content": human_msg},
                        {"role": "assistant", "content": response.content},
                        {"role": "user",      "content": (
                            "All web searches are complete. Now write the full "
                            "Section 2 research report — all sub-sections 2A "
                            "through 2G — using the search results above. "
                            "Do not perform any additional searches."
                        )},
                    ],
                )
                nudge_text = _strip_narration(
                    "".join(b.text for b in nudge_resp.content if hasattr(b, "text"))
                )
                if nudge_text.strip():
                    # Harvest citations attached to the nudge synthesis
                    _harvest_block_citations(nudge_resp.content, _seen_urls, server_citations)
                    text = nudge_text
                    # The nudge's own stop_reason now governs truncation repair
                    _stop = getattr(nudge_resp, "stop_reason", _stop)
                    progress.update_status(
                        agent_id, ticker,
                        f"Tier 1: synthesis nudge succeeded ({len(text):,} chars, "
                        f"{len(server_citations)} citations)"
                    )
            except anthropic.BadRequestError as _nudge_err:
                # 400 from the nudge call — the multi-turn payload with
                # server_tool_use blocks in the assistant turn was rejected.
                # Re-raise immediately so the outer except catches it and
                # falls through to Tier 2 without burning a retry cycle.
                progress.update_status(
                    agent_id, ticker,
                    f"Tier 1: synthesis nudge rejected (400 BadRequest) "
                    "— skipping to Tier 2..."
                )
                raise
            except Exception as _nudge_err:
                # Transient nudge failure (timeout, connection reset, etc.) —
                # leave text="" so caller raises ValueError → normal retry path.
                progress.update_status(
                    agent_id, ticker,
                    f"Tier 1: synthesis nudge failed "
                    f"({type(_nudge_err).__name__}: {str(_nudge_err)[:60]}) "
                    "— falling back to retry"
                )

        # ── C5: truncation repair (module helper _append_continuation) ────────
        if _stop == "max_tokens":
            text = _append_continuation(
                sdk_client, model_name, _research_system, human_msg,
                response.content, text, _seen_urls, server_citations, ticker,
            )

        # ── C4: search-coverage nudge (module helper _coverage_nudge) ─────────
        if 0 < n_searches < _MIN_LIVE_SEARCHES and text.strip():
            text, n_searches = _coverage_nudge(
                sdk_client, model_name, _research_system, human_msg,
                response.content, text, n_searches, _seen_urls,
                server_citations, ticker,
            )

        return text, n_searches, server_citations

    # Which Qwen search surface produced Tier 1: the Responses web_search tool
    # reports completed searches + sources (countable); the chat enable_search
    # fallback cannot count and stays on the uncountable-tier treatment.
    _qwen_surface: dict = {"countable": False}

    def _run_with_qwen_web_search() -> tuple[str, int, list[dict]]:
        """
        Tier 1 for HK tickers: Qwen native web search via OpenAI-compatible API.

        Qwen handles web search internally — no tool loop required.
        A single chat.completions call with enable_search=True + search_strategy="agent"
        causes the model to run multiple searches before synthesising the report.

        Returns (report_text, n_searches, citations).
        Note: OpenAI-compatible protocol does not return search source URLs,
        so citations is always [] — Tier 2 Tavily citations are richer.
        """
        try:
            from openai import OpenAI as _OpenAI
        except ImportError:
            raise RuntimeError("openai package not installed — cannot use Qwen web search")

        _search_base_url = os.environ.get(
            "DEEP_RESEARCH_SEARCH_BASE_URL",
            "https://dashscope-intl.aliyuncs.com/compatible-mode/v1",
        )
        _qwen_search_client = _OpenAI(
            api_key=anthropic_key,
            base_url=_search_base_url,
            timeout=CLIENT_TIMEOUT,
        )

        # Qwen handles search automatically — no "use the web_search tool" instruction
        human_msg_qwen = (
            _base_context
            + f"Research {company_display} ({sector} sector) using your web search capability "
            f"and produce the full Section 2 — Industry Structure report "
            f"(sub-sections 2A through 2G). "
            f"Focus on information from {int(year)-2}–{year}, with priority on "
            f"{int(year)-1}–{year}. "
            f"IMPORTANT: This analysis is specifically about {company_display} — not any "
            f"other company that shares a similar ticker symbol. Confirm you are researching "
            f"the correct company before writing.\n\n"
            f"QUANTITATIVE FOUNDATION (section 2A): The pre-loaded financial data above "
            f"gives you 5 years of revenue, net income, FCF, capex, and net debt. Use "
            f"those numbers to compute revenue CAGR, FCF conversion, capex intensity, and "
            f"net debt trajectory in 2A — show your calculations. Cite each figure as "
            f"(Financial Data API).\n\n"
            f"WEB SEARCH FOCUS: Use searches to explain the qualitative story the numbers "
            f"cannot tell — management strategy and guidance, competitive dynamics and "
            f"market share shifts, regulatory and policy developments, industry structure "
            f"and cycle position, analyst consensus and price targets, and any material "
            f"one-off events (write-downs, outages, contract wins/losses). Cite all "
            f"web-sourced claims with source name and date.\n\n"
            f"Search broadly on industry structure first, then drill into the most material "
            f"findings for each sub-section. Write the complete Section 2 report with all "
            f"sub-sections 2A through 2G fully populated."
        )

        # ── Responses API web_search (owner, 2026-11-26) ─────────────────────
        # The chat enable_search path below is one opaque call: no search count,
        # no sources, and on qwen3.8-flash with thinking off it searched once
        # and wrote a Singtel report a year stale (0 dated refs in 6 months).
        # DashScope's Responses API runs the web_search TOOL the way Anthropic's
        # server tool does: several searches, each with its queries and source
        # URLs. Probed 2026-11-26: flash 6 searches / 30 s, found the 13 Nov
        # H1 FY27 results. Any failure falls back to the chat path below.
        if _qwen_search_api() == "responses":
            try:
                _rs = _run_qwen_responses_search(
                    _qwen_search_client, model_name,
                    _build_research_system(
                        year, sector=sector, profile_name=profile_name,
                        reit_subtype=_reit_subtype_for_prompt, native_search=True,
                    ),
                    human_msg_qwen + (
                        f"\n\nToday is {today}. Lead with the most recent reported "
                        f"period and anything announced in the last six months; "
                        f"date every figure."
                    ),
                    agent_id=agent_id, ticker=ticker,
                )
                if _rs is not None:
                    # Countable surface: real completed-search count + sources.
                    _qwen_surface["countable"] = True
                    return _rs
            except Exception as _rs_err:            # noqa: BLE001
                progress.update_status(
                    agent_id, ticker,
                    f"Tier 1 Responses search failed ({type(_rs_err).__name__}: "
                    f"{str(_rs_err)[:80]}) — falling back to chat search..."
                )

        progress.update_status(agent_id, ticker, "Tier 1 — Qwen native web search (live)...")

        # Qwen web search requires streaming mode — non-streaming returns 400.
        # qwen3.6-plus is a thinking model by default — it returns
        # reasoning_content naturally during deep research without needing
        # enable_thinking=True. Do NOT combine enable_thinking with
        # enable_search — they are incompatible and cause API errors.
        # The native-search prompt: no tool to call (see _build_research_system).
        _research_system_native = _build_research_system(
            year, sector=sector, profile_name=profile_name,
            reit_subtype=_reit_subtype_for_prompt, native_search=True,
        )
        _body = _qwen_search_extra_body(model_name)
        _stream = _qwen_search_client.chat.completions.create(
            model=model_name,
            max_tokens=_report_max_tokens(model_name),
            messages=[
                {"role": "system", "content": _research_system_native},
                {"role": "user",   "content": human_msg_qwen},
            ],
            extra_body=_body,
            stream=True,
        )

        import time as _time

        def _consume_stream(_stream) -> tuple[str, str]:
          """Drain one Qwen stream into (text, reasoning), streaming progress as it goes."""
          text = ""
          reasoning = ""
          is_answering = False
          _chunk_count = 0
          _last_update = _time.time()

          for _chunk in _stream:
              _delta = getattr(_chunk.choices[0] if _chunk.choices else None, "delta", None)
              if not _delta:
                  continue

              now = _time.time()

              # ── Thinking phase (reasoning_content) ───────────────────────
              rc = getattr(_delta, "reasoning_content", None)
              if rc:
                  reasoning += rc
                  _chunk_count += 1
                  # Stream thinking every 20 chunks OR every 15 seconds (SSE keepalive)
                  if _chunk_count % 20 == 0 or (now - _last_update) > 15:
                      _snippet = reasoning[-150:].replace("\n", " ").strip()
                      progress.update_status(
                          agent_id, ticker,
                          f"Thinking: {_snippet}",
                          partial_data={"deep_research_thinking": reasoning[-300:]}
                      )
                      _last_update = now

              # ── Response phase (content) ─────────────────────────────────
              c = getattr(_delta, "content", None)
              if c:
                  if not is_answering:
                      is_answering = True
                      progress.update_status(
                          agent_id, ticker,
                          f"Writing research report ({len(reasoning):,} chars of reasoning complete)..."
                      )
                      _last_update = now
                  text += c
                  _chunk_count += 1
                  # Stream writing progress every 50 chunks OR every 15 seconds
                  if _chunk_count % 50 == 0 or (now - _last_update) > 15:
                      progress.update_status(
                          agent_id, ticker,
                          f"Writing report ({len(text):,} chars so far)..."
                      )
                      _last_update = now

              # ── SSE keepalive: if no update in 30s, send heartbeat ───────
              if (now - _last_update) > 30:
                  progress.update_status(
                      agent_id, ticker,
                      f"Deep research in progress ({len(reasoning):,} thinking + {len(text):,} content chars)..."
                  )
                  _last_update = now

          return text.strip(), reasoning

        text, reasoning = _consume_stream(_stream)

        # ── Degenerate Tier 1 (owner smoke, 2026-10-03) ──────────────────────
        # qwen3.8-flash with thinking off returned '[TOOL CALL] {"name": "web_search", ...}'
        # and nothing else (173 chars). A textual tool call or an answer far too
        # short to be a report gets ONE retry with the model's default thinking.
        if _tier1_degenerate(text) and _body.get("enable_thinking") is False:
            progress.update_status(
                agent_id, ticker,
                f"⚠ Tier 1 returned a degenerate answer ({len(text)} chars) with thinking off — "
                "retrying once with thinking on..."
            )
            _body = {k: v for k, v in _body.items() if k != "enable_thinking"}
            _stream = _qwen_search_client.chat.completions.create(
                model=model_name,
                max_tokens=_report_max_tokens(model_name),
                messages=[
                    {"role": "system", "content": _research_system_native},
                    {"role": "user",   "content": human_msg_qwen},
                ],
                extra_body=_body,
                stream=True,
            )
            text, reasoning = _consume_stream(_stream)

        # ─── Qwen empty-content retry (parallel-load mitigation) ───────────────
        # Observed failure: Qwen's enable_search+stream=True path can emit many
        # reasoning_content chunks but zero content chunks (the final-answer
        # phase never starts), leaving `text=""` while `reasoning` holds the
        # full deliberation. Manifests under concurrent pipeline runs —
        # DashScope's streaming layer drops the content phase silently. The
        # Anthropic tool-use path (line 2656+) has a "synthesis nudge" that
        # recovers; the Qwen path lacked an equivalent until now.
        #
        # Recovery strategy: send the captured reasoning back as an assistant
        # turn, ask for the final Section 2 report, with search disabled and
        # streaming off for deterministic output. Roughly mirrors the
        # Anthropic nudge pattern but adapted to OpenAI-compat chat format.
        if not text and reasoning.strip():
            progress.update_status(
                agent_id, ticker,
                f"⚠ Qwen stream emitted {len(reasoning):,} reasoning chars but 0 content. "
                "Retrying synthesis (non-streaming, no search)..."
            )
            # Small backoff in case a transient DashScope streaming glitch
            # caused the drop — cheap insurance, avoids retry storm.
            import time as _retry_time
            _retry_time.sleep(0.5)
            try:
                safe_reasoning = reasoning[:28_000]  # guard against context overflow
                retry_resp = _qwen_search_client.chat.completions.create(
                    model=model_name,
                    messages=[
                        {"role": "system",    "content": _research_system_native},
                        {"role": "user",      "content": human_msg_qwen},
                        {"role": "assistant", "content": safe_reasoning},
                        {"role": "user", "content": (
                            "Your reasoning above is excellent. Now write the complete "
                            "Section 2 report — all sub-sections 2A through 2G fully "
                            "populated. Do not perform additional searches. Output "
                            "only the final report content (no meta-commentary)."
                        )},
                    ],
                    extra_body={"enable_search": False},  # prevent recursive search loops
                    stream=False,                          # deterministic fallback
                    temperature=0.3,                       # low variance on retry
                    max_tokens=_report_max_tokens(model_name),  # content-phase budget (fast tier: 12k)
                )
                text = (retry_resp.choices[0].message.content or "").strip()
                if text:
                    progress.update_status(
                        agent_id, ticker,
                        f"✓ Qwen synthesis retry succeeded ({len(text):,} content chars)"
                    )
                else:
                    progress.update_status(
                        agent_id, ticker,
                        f"⚠ Qwen retry also returned empty — falling through to Tier 2"
                    )
            except Exception as _retry_err:
                progress.update_status(
                    agent_id, ticker,
                    f"✗ Qwen retry failed: {type(_retry_err).__name__}: "
                    f"{str(_retry_err)[:100]} — falling through to Tier 2"
                )
                logger.warning(
                    "[deep_research qwen retry] %s for ticker=%s: %s",
                    type(_retry_err).__name__, ticker, _retry_err
                )

        if reasoning:
            progress.update_status(
                agent_id, ticker,
                f"Deep research complete: {len(reasoning):,} chars thinking + {len(text):,} chars report"
            )

        # Observability: log prompt + output budget so ops can spot token
        # pressure (per Qwen review recommendation). If system+user exceeds
        # ~12k tokens consistently, consider splitting 2F into a follow-up call.
        logger.info(
            "[deep_research qwen] ticker=%s prompt_system=%d prompt_user=%d "
            "reasoning=%d content=%d",
            ticker, len(_research_system), len(human_msg_qwen),
            len(reasoning), len(text)
        )

        # Search count not available in streaming mode — use proxy of 1
        return text, 1, []   # citations not available from OpenAI-compat streaming

    def _run_knowledge_only() -> str:
        """
        Fallback: produce the Section 2 report from Claude's training knowledge.
        No tool attached — uses human_msg_kb which makes no mention of web search,
        so Claude writes directly from training data rather than apologising about
        a missing tool.  Produces the same 2A–2G structure as the web-search path.
        """
        response = sdk_client.messages.create(
            model=_synthesis_model,
            max_tokens=MAX_TOKENS,
            system=_research_system,
            messages=[{"role": "user", "content": human_msg_kb}],
        )
        return "".join(
            block.text for block in response.content if hasattr(block, "text")
        )

    def _run_with_tavily(tavily_key: str) -> tuple[str, int, list[dict]]:
        """
        Tier 2: agentic Claude + Tavily loop (client-side search execution).
        Returns (report_text, search_count, tavily_citations).

        tavily_citations — list of {title, url, cited_text, date} for every
        Tavily search result consumed during this run.  Added to the seed
        citation registry with verified=True so Phase 7f can trace which web
        pages informed the research.
        """
        msgs: list[dict] = [{"role": "user", "content": human_msg}]
        text = ""
        n_searches = 0       # successful, non-empty searches (the floor counts these)
        n_attempts = 0       # every tool call (the MAX_SEARCHES cap counts these)
        tavily_citations: list[dict] = []
        while n_attempts < MAX_SEARCHES:
            resp = sdk_client.messages.create(
                model=_synthesis_model,
                max_tokens=MAX_TOKENS,
                system=_research_system,
                tools=[_TAVILY_TOOL],
                messages=msgs,
            )
            msgs.append({"role": "assistant", "content": resp.content})
            if resp.stop_reason == "end_turn":
                for blk in resp.content:
                    if hasattr(blk, "text"):
                        text += blk.text
                break
            if resp.stop_reason == "tool_use":
                tool_results = []
                for blk in resp.content:
                    if blk.type == "tool_use":
                        # Guard: stop processing tool calls if cap already reached.
                        # Claude can batch multiple tool_use blocks in one response;
                        # without this check n_searches can exceed MAX_SEARCHES
                        # (observed as "12/10" when 3 calls arrive simultaneously).
                        if n_attempts >= MAX_SEARCHES:
                            break
                        query = blk.input.get("query", "")
                        n_attempts += 1
                        progress.update_status(
                            agent_id, ticker,
                            f"Tavily search {n_attempts}/{MAX_SEARCHES}: {query[:60]}"
                        )
                        result = _search_web(query, tavily_key,
                                             citation_sink=tavily_citations)
                        # _search_web returns an error / no-results string
                        # instead of raising: only real results count.
                        if _tavily_result_ok(result):
                            n_searches += 1
                        tool_results.append({
                            "type": "tool_result",
                            "tool_use_id": blk.id,
                            "content": result,
                        })
                # Only append tool results if there are any — avoids sending an
                # empty content list which triggers an API validation error when
                # the MAX_SEARCHES cap fires before any tool calls were processed.
                if tool_results:
                    msgs.append({"role": "user", "content": tool_results})
                if n_attempts >= MAX_SEARCHES:
                    msgs.append({
                        "role": "user",
                        "content": (
                            "You have reached the search limit. Write the complete "
                            "Section 2 — Industry Structure report now, covering all "
                            "sub-sections 2A through 2G with the data gathered."
                        ),
                    })
                    # CRITICAL: do NOT pass tools here. If the tool schema is still
                    # present the model can respond with tool_use instead of text,
                    # leaving the text accumulator empty → ValueError downstream.
                    # Removing tools forces stop_reason="end_turn" (text output).
                    final = sdk_client.messages.create(
                        model=_synthesis_model,
                        max_tokens=MAX_TOKENS,
                        system=_research_system,
                        messages=msgs,
                    )
                    for blk in final.content:
                        if hasattr(blk, "text"):
                            text += blk.text
                    break
            else:
                for blk in resp.content:
                    if hasattr(blk, "text"):
                        text += blk.text
                break
        return text, n_searches, tavily_citations

    # ── Three-tier fallback chain ──────────────────────────────────────────────
    # US  tickers: Tier 1 (Anthropic web search) → Tier 2 (Tavily) → Tier 3
    # HK  tickers: Tier 1 (Qwen native search)   → Tier 2 (Tavily) → Tier 3
    # Any failure at a tier falls through to the next; full error printed to console.

    tavily_key = os.environ.get("TAVILY_API_KEY")
    research_tier = "none"   # will be overwritten on success
    server_citations: list[dict] = []   # Tier 1 server-verified citations (verified=True)

    # Route Tier 1 by model family:
    #   Claude  → Anthropic web_search_20260209 (server-side tool)
    #   Qwen    → Qwen native web search via OpenAI-compatible API (enable_search=True)
    _use_qwen_search = not model_name.startswith("claude")

    try:
        if _use_qwen_search:
            # ── Tier 1 (HK): Qwen native web search ──────────────────────────
            final_report, search_count, server_citations = _run_with_qwen_web_search()
            if not final_report.strip():
                raise ValueError("Qwen web search returned no text — falling to Tier 2")
            research_tier = "qwen_web"
            progress.update_status(
                agent_id, ticker,
                f"Tier 1 complete: Qwen web search "
                f"({search_count} search(es), {len(final_report):,} chars)"
            )
        else:
            # ── Tier 1 (US): Anthropic native web search (LIVE — no training cutoff).
            # Application-level retry loop for TRANSIENT NETWORK FAULTS ONLY.
            #
            # Only APIConnectionError (TCP reset, DNS blip, SSL drop) and APITimeoutError
            # are retried — these are the only errors that are likely to self-resolve.
            #
            # Everything else (AttributeError from SDK/Pydantic parsing, AuthenticationError,
            # BadRequestError, ValueError, etc.) escapes the inner try immediately and is
            # caught by the outer except below, falling to Tier 2 with no wasted wait.
            _t1_attempt  = 0
            _t1_last_err = None
            _t1_success  = False

            while _t1_attempt <= _T1_MAX_RETRIES:
                try:
                    progress.update_status(
                        agent_id, ticker,
                        "Tier 1 — Anthropic web search (live)..."
                        if _t1_attempt == 0
                        else f"Tier 1 — retry {_t1_attempt}/{_T1_MAX_RETRIES} (Anthropic web search)..."
                    )
                    final_report, search_count, server_citations = _run_with_web_search()
                    if not final_report.strip():
                        raise ValueError("Anthropic web search returned no text")
                    research_tier = "anthropic_web"
                    progress.update_status(
                        agent_id, ticker,
                        f"Tier 1 complete — anthropic_web ({search_count} searches, LIVE | "
                        f"{len(server_citations)} server citations)"
                    )
                    _t1_success = True
                    break  # success — exit retry loop

                except (anthropic.APIConnectionError, anthropic.APITimeoutError, ValueError) as _attempt_err:
                    # Retry transient network faults AND empty-text responses (ValueError).
                    # Empty-text can occur when stop_reason != "end_turn" (e.g. max_tokens
                    # exhausted before synthesis, or server tool loop didn't emit a text block).
                    # All other exceptions (SDK parsing errors, auth, bad request, etc.)
                    # propagate out of the while loop to the outer except → Tier 2.
                    _t1_last_err = _attempt_err
                    _t1_attempt += 1
                    if _t1_attempt <= _T1_MAX_RETRIES:
                        print(
                            f"\n  [deep_research] Tier 1 attempt {_t1_attempt} failed for "
                            f"{ticker}: {type(_attempt_err).__name__}: {_attempt_err} "
                            f"— retrying in {_T1_RETRY_WAIT:.0f}s"
                            + (" (empty synthesis — likely max_tokens or stop_reason!=end_turn)"
                               if isinstance(_attempt_err, ValueError) else "")
                            + "..."
                        )
                        progress.update_status(
                            agent_id, ticker,
                            f"Tier 1 attempt {_t1_attempt} failed "
                            f"({type(_attempt_err).__name__}: {str(_attempt_err)[:80]}) "
                            f"— retrying in {_T1_RETRY_WAIT:.0f}s..."
                        )
                        time.sleep(_T1_RETRY_WAIT)

            if not _t1_success and _t1_last_err is not None:
                # Network retries exhausted — propagate to Tier 2/3 handler below
                raise _t1_last_err  # type: ignore[misc]

    except Exception as t1_err:
        print(f"\n  [deep_research] Tier 1 failed for {ticker}: {type(t1_err).__name__}: {t1_err}")
        logger.warning("[deep_research] Tier 1 fallback for %s: %s: %s",
                       ticker, type(t1_err).__name__, t1_err)
        progress.update_status(
            agent_id, ticker,
            f"Tier 1 failed ({type(t1_err).__name__}: {str(t1_err)[:120]})"
            + (" — trying Tier 2 Tavily..." if tavily_key else " — falling to Tier 3 knowledge-only...")
        )
        if tavily_key:
            try:
                # Tier 2: Tavily agentic loop (LIVE — no training cutoff)
                progress.update_status(agent_id, ticker, "Tier 2 — Tavily search loop (live)...")
                final_report, search_count, _tavily_cits = _run_with_tavily(tavily_key)
                if not final_report.strip():
                    raise ValueError("Tavily loop returned no text")
                research_tier = "tavily"
                # Merge Tavily source URLs into server_citations so they appear in the
                # seed citation registry with verified=True (consumed during research).
                _seen_tavily = {e["url"] for e in server_citations if e.get("url")}
                for _tc in _tavily_cits:
                    if _tc.get("url") and _tc["url"] not in _seen_tavily:
                        server_citations.append(_tc)
                        _seen_tavily.add(_tc["url"])
                progress.update_status(
                    agent_id, ticker,
                    f"Tier 2 complete — tavily ({search_count} searches, LIVE, "
                    f"{len(_tavily_cits)} source URLs captured)"
                )

            except Exception as t2_err:
                print(f"\n  [deep_research] Tier 2 failed for {ticker}: {type(t2_err).__name__}: {t2_err}")
                logger.warning("[deep_research] Tier 2 fallback for %s: %s: %s",
                               ticker, type(t2_err).__name__, t2_err)
                progress.update_status(
                    agent_id, ticker,
                    f"Tier 2 failed ({type(t2_err).__name__}: {str(t2_err)[:100]}) — falling to Tier 3 knowledge-only..."
                )
                try:
                    # Tier 3: knowledge-only (training cutoff ~early 2025)
                    final_report = _run_knowledge_only()
                    research_tier = "knowledge_only"
                    search_count = 0
                except Exception as kb_err:
                    logger.warning("[deep_research] ALL tiers failed for %s: %s: %s",
                                   ticker, type(kb_err).__name__, kb_err)
                    progress.update_status(agent_id, ticker, f"All tiers failed ({kb_err}) — skipping deep research")
                    return {
                        "deep_research": "", "deep_research_sections": {},
                        "research_tier": "none", "research_as_of": None,
                        "citation_registry": [],
                        "web_intelligence": {}, "cache_hit": False,
                        "cache_age_days": None, "cache_run_id": None,
                        "extractor_failures": [], "research_degraded": False,
                        "research_financial_divergences": {},
                    }
        else:
            try:
                # Tier 3: knowledge-only (no Tavily key configured)
                final_report = _run_knowledge_only()
                research_tier = "knowledge_only"
                search_count = 0
            except Exception as kb_err:
                progress.update_status(agent_id, ticker, f"All tiers failed ({kb_err}) — skipping deep research")
                return {
                    "deep_research": "", "deep_research_sections": {},
                    "research_tier": "none", "research_as_of": None,
                    "citation_registry": [],
                    "web_intelligence": {}, "cache_hit": False,
                    "cache_age_days": None, "cache_run_id": None,
                    "extractor_failures": [], "research_degraded": False,
                    "research_financial_divergences": {},
                }

    # C4: live-data gate — a live-tier run that never reached the search
    # floor is "degraded": the evidence base is too thin for the valuation
    # model to trust blindly. The flag rides in the result dict so
    # downstream consumers can see it.
    _countable_qwen = research_tier == "qwen_web" and _qwen_surface.get("countable", False)
    _is_live, _research_degraded, _evidence_label = _research_evidence_state(
        research_tier, search_count,
        countable=_countable_qwen,
        citation_count=len(server_citations) if _countable_qwen else None,
    )
    # Plain-English cause, carried to research_degraded_reasons / data_limitations.
    _research_degraded_text = None
    if _research_degraded:
        _research_degraded_text = (
            "Live research returned no cited sources, so its narrative is unverified."
            if search_count >= _MIN_LIVE_SEARCHES else
            f"Live research completed {search_count} successful web search"
            f"{'' if search_count == 1 else 'es'}, below the minimum of {_MIN_LIVE_SEARCHES}; "
            "failed or empty searches were not counted."
        )
    progress.update_status(
        agent_id, ticker,
        f"Deep research complete — tier={research_tier} | {search_count} web searches | "
        f"{sum(1 for l in final_report.splitlines() if l.strip())} non-empty lines"
        + _evidence_label
    )

    sections = _extract_sections(final_report)

    # Trace silent parser failures so future regressions are visible. The
    # widened regex above tolerates most LLM variants, but if a model emits
    # a wholly non-canonical format (e.g. "Section 2A" spelled out) the parser
    # drops to {"full": text} and downstream consumers (scenario_agent,
    # power_law_agent, investor agents) never see per-section data.
    if (not sections or set(sections.keys()) == {"full"}) and final_report.strip():
        logger.info(
            "[deep_research] Section parser matched NO 2A-2G headers for %s — "
            "LLM output may use a non-canonical header format. First 200 chars: %s",
            ticker, final_report[:200].replace(chr(10), ' | '),
        )

    # ── C6: deterministic research↔books consistency check (no LLM) ──────────
    research_financial_divergences = _check_research_financial_consistency(
        sections, raw_financials, ticker,
        reported_currency=reported_currency,
    )
    if research_financial_divergences:
        progress.update_status(
            agent_id, ticker,
            f"Consistency check: {len(research_financial_divergences)} "
            f"research↔books divergence(s) flagged"
        )

    # ── Citation Registry extraction ──────────────────────────────────────────
    progress.update_status(agent_id, ticker, "Extracting citation registry from report...")

    _server_urls: set[str] = {e["url"] for e in server_citations if e.get("url")}
    seed_registry: list[dict] = [
        {
            "ref_id":       i + 1,
            "claim":        (e.get("cited_text") or e.get("title") or "")[:120],
            "source_name":  e.get("title") or "",
            "source_type":  "web_search",
            "date":         "",
            "speaker":      "",
            "quote":        (e.get("cited_text") or "")[:200],
            "url":          e.get("url") or "",
            "section":      "unknown",
            "verified":     True,
            # the search API resolved the URL and the quoted span: a located web source, not a filed figure
            "verification": "matched_server_citation",
        }
        for i, e in enumerate(server_citations)
        if e.get("url")
    ]

    # B8: the extractor fan-out below does NOT depend on the citation
    # registry — run them concurrently (hides one citation call's wall
    # time on every fresh run). _extract_citation_registry returns []
    # on any failure, so the future never raises.
    from concurrent.futures import ThreadPoolExecutor as _B8Pool
    _cit_ex_f = _B8Pool(max_workers=1)
    _cit_future_f = _cit_ex_f.submit(
        _cost_meter_bind(_extract_citation_registry),
        sdk_client, _synthesis_model, final_report, ticker,
        edgar_filing_ref=edgar_filing_ref,
    )

    # ── Parallel extractor fan-out ───────────────────────────────────────────
    # Shared implementation with the cache-hit / delta paths (see
    # _run_extractor_fanout). Restored 2026-04-25 after persistence bug fix
    # (commit 1ac5490); refactored into the shared function by Workstream C1
    # so cached runs produce identical KPI coverage to fresh runs.
    #
    # Thread safety: each extractor holds its own request lifecycle via
    # sdk_client.messages.create(); the anthropic SDK handles concurrent
    # requests from the same client instance. I/O-bound workload means GIL
    # isn't a concern.
    #
    # B8: moved ahead of the citation-registry join — the two are independent.
    _results, _extractor_failures = _run_extractor_fanout(
        sdk_client, _synthesis_model, sections, final_report, ticker,
        sector, profile_name, raw_financials,
    )
    # C2: persist the fan-out outputs keyed on these sections — the next run
    # that cache-hits on this research reuses them with zero LLM calls.
    try:
        from src.memory.run_archive import (
            save_extractor_outputs as _save_persisted_ext,
        )
        _save_persisted_ext(
            ticker,
            _hash_research_sections(sections, profile_name),
            _results, _extractor_failures,
        )
    except Exception:
        pass

    llm_registry = _cit_future_f.result()
    _cit_ex_f.shutdown(wait=False)
    # R2: persist the LLM-extracted registry keyed by this fresh report text.
    # The archive stores final_report VERBATIM, so a follow-up cache hit's
    # _hash_research_text(cached text) matches this key exactly and serves
    # the registry with 0 LLM calls (killing the ~128 s cached-run floor).
    # Only llm_registry is persisted — NOT seed_registry + dedup — because
    # the seed entries come from THIS run's web_search tool result (free to
    # rebuild, never present on the cache path) and the persisted value must
    # be byte-equivalent to what a cache-path rebuild would produce.
    # Never persist an empty registry — a one-off extraction failure must
    # not be served to every future cache hit (rebuild gets another chance).
    if _citation_persist_enabled() and llm_registry:
        try:
            from src.memory.run_archive import (
                save_citation_registry as _save_cit_f,
            )
            if _save_cit_f(
                ticker, _hash_research_text(final_report), llm_registry,
            ):
                print(
                    f"  [R2] fresh path: citation registry persisted "
                    f"for {ticker} ({len(llm_registry)} entries)"
                )
        except Exception as _cit_save_exc:
            print(f"  [R2] fresh registry persist skipped: {_cit_save_exc}")
    ref_offset = len(seed_registry)
    llm_deduped: list[dict] = []
    for entry in llm_registry:
        if entry.get("url") and entry["url"] in _server_urls:
            continue
        entry["ref_id"] = ref_offset + len(llm_deduped) + 1
        llm_deduped.append(entry)

    citation_registry = seed_registry + llm_deduped
    n_verified = sum(1 for e in citation_registry if e.get("verified"))

    # ── Annotate report text with inline [n] citation markers ─────────────────
    # Match cited_text (server-verified exact quotes) against the report text and
    # insert [ref_id] immediately after each match.  Longest matches first to
    # prevent a short phrase from matching inside a longer quote.
    annotated_report = final_report
    _used_ids: set = set()
    _sortable = sorted(
        (e for e in citation_registry if e.get("quote") and len(e["quote"]) > 20),
        key=lambda e: len(e.get("quote", "")),
        reverse=True,
    )
    for entry in _sortable:
        ref_n = entry["ref_id"]
        if ref_n in _used_ids:
            continue
        search_phrase = entry["quote"][:120].strip()  # Use first 120 chars of quote
        idx = annotated_report.find(search_phrase)
        if idx >= 0:
            insert_pos = idx + len(search_phrase)
            annotated_report = (
                annotated_report[:insert_pos]
                + f"[{ref_n}]"
                + annotated_report[insert_pos:]
            )
            _used_ids.add(ref_n)

    progress.update_status(
        agent_id, ticker,
        f"Citation registry: {len(citation_registry)} entries | {n_verified} verified "
        f"({len(seed_registry)} server-verified + {len(llm_deduped)} LLM-extracted) | "
        f"{len(_used_ids)} inline markers inserted"
    )

    # (B8: the extractor fan-out + C2 persist ran CONCURRENTLY with the
    # citation registry rebuild above — see the fan-out block earlier in
    # this function.)

    dcf_calibration   = _results.get("dcf_calibration", {})
    guidance_estimates = _results.get("guidance_estimates", {})
    segment_scenarios = _results.get("segment_scenarios", {})
    pipeline_assets   = _results.get("pipeline_assets", [])
    reit_metrics      = _results.get("reit_metrics", {})
    bank_metrics      = _results.get("bank_metrics", {})
    saas_metrics      = _results.get("saas_metrics", {})
    insurance_metrics = _results.get("insurance_metrics", {})
    framework_metrics = _results.get("framework_metrics", {})

    progress.update_status(
        agent_id, ticker,
        f"DCF calibration: growth_adj={dcf_calibration.get('growth_rate_adj')}, "
        f"margin={dcf_calibration.get('margin_direction')}, "
        f"risk={dcf_calibration.get('risk_flag')}"
    )
    if guidance_estimates:
        _ge_base = (guidance_estimates.get("estimates") or {}).get("base") or {}
        progress.update_status(
            agent_id, ticker,
            f"Guidance → estimates ({guidance_estimates.get('confidence')}): "
            f"FY+1 revenue growth base {(_ge_base.get('revenue_growth_fy1') or 0):+.1%}"
        )
    if segment_scenarios:
        progress.update_status(
            agent_id, ticker,
            f"Segment scenarios: {len(segment_scenarios)} segments"
        )
    if pipeline_assets:
        progress.update_status(
            agent_id, ticker,
            f"Pipeline assets: {len(pipeline_assets)} extracted for rNPV"
        )
    if reit_metrics:
        progress.update_status(
            agent_id, ticker,
            f"REIT metrics: {sorted(reit_metrics.keys())}"
        )
    if bank_metrics:
        progress.update_status(
            agent_id, ticker,
            f"Bank metrics: {sorted(bank_metrics.keys())}"
        )
    if saas_metrics:
        progress.update_status(
            agent_id, ticker,
            f"SaaS metrics: {sorted(saas_metrics.keys())}"
        )
    if insurance_metrics:
        progress.update_status(
            agent_id, ticker,
            f"Insurance metrics: {sorted(insurance_metrics.keys())}"
        )
    if framework_metrics:
        # Strip framework metadata keys from log to keep status compact
        _kpi_keys = sorted(
            k for k in framework_metrics.keys() if not k.startswith("_")
        )
        progress.update_status(
            agent_id, ticker,
            f"Framework metrics ({profile_name}): {_kpi_keys} "
            f"[completeness={framework_metrics.get('_completeness_score', 'n/a')}]"
        )

    # ── Pipeline summary (stdout, visible in Railway logs) ────────────────────
    # One-shot overview so ops can grep a single line to see whether the
    # research pipeline succeeded end-to-end for each ticker.
    _sec_keys = sorted(sections.keys()) if isinstance(sections, dict) else []
    _report_len = len(final_report) if final_report else 0
    _status = "✓ OK" if _report_len > 1000 and _sec_keys else (
        "⚠ EMPTY report" if _report_len == 0 else
        "⚠ sections missing" if not _sec_keys else "⚠ short"
    )
    print(
        f"  Research summary ({ticker}): {_status} | "
        f"tier={research_tier!r} | report={_report_len:,} chars | "
        f"sections={_sec_keys} | citations={len(citation_registry)}"
    )

    # Per-section length breakdown + 2F preview — helps diagnose commentary
    # card failures on the frontend. If sections["2f"] is short or malformed,
    # the ResearchNarrativeCard subsection extraction (2F.N regex) or the
    # full-section fallback (min 80 chars) can both hide silently.
    if isinstance(sections, dict):
        _sec_lengths = {k: len(v) if isinstance(v, str) else 0 for k, v in sections.items()}
        print(f"  Section lengths ({ticker}): {_sec_lengths}")
        _s2f = sections.get("2f") or sections.get("2F") or ""
        if _s2f:
            # Preview: first 400 chars + any subsection headings found
            import re as _re_diag
            _subs = _re_diag.findall(r"(?:^|\n)\s*(?:\*{0,2})(2?[A-F]\.\d+)", _s2f, _re_diag.IGNORECASE)
            _subs_unique = sorted(set(s.upper() for s in _subs))
            _preview = _s2f[:400].replace("\n", " ⏎ ")
            print(
                f"  Section 2F preview ({ticker}, {len(_s2f)} chars, "
                f"subsections={_subs_unique}): {_preview}..."
            )
        else:
            print(f"  Section 2F MISSING ({ticker}) — no '2f' or '2F' key in sections dict")

    return {
        "deep_research":            final_report,
        "deep_research_annotated":  annotated_report,
        "deep_research_sections":   sections,
        "research_tier":          research_tier,
        # Owner, 2026-11-27: a live full pass searched today, so material news is in
        # it; a knowledge-only / failed pass cannot have it.
        "material_update":        _material_update_record(
            "fresh" if research_tier in _LIVE_RESEARCH_TIERS and not _research_degraded
            else "not_reflected", freshness_delta,
            reason=(None if research_tier in _LIVE_RESEARCH_TIERS else f"research tier {research_tier}")),
        # M2 A2: a full LIVE pass searched the web today, so the content is
        # current as of today. knowledge_only / "none" did no live research —
        # leave NULL (readers fall back to run_at; those tiers never qualify
        # for reuse anyway).
        "research_as_of":         today if research_tier in _LIVE_RESEARCH_TIERS else None,
        "citation_registry":      citation_registry,
        "web_intelligence":       {},
        "cache_hit":              False,
        "cache_age_days":         None,
        "cache_run_id":           None,
        "dcf_calibration":        dcf_calibration,
        "guidance_estimates":     guidance_estimates,
        "segment_scenarios":      segment_scenarios,
        "pipeline_assets":        pipeline_assets,
        "reit_metrics":           reit_metrics,
        "bank_metrics":           bank_metrics,
        "saas_metrics":           saas_metrics,
        "insurance_metrics":      insurance_metrics,
        "framework_metrics":      framework_metrics,
        "extractor_failures":     _extractor_failures,
        "research_degraded":      _research_degraded,
        "research_degraded_text": _research_degraded_text,
        "research_financial_divergences": research_financial_divergences,
    }


# ── Public entry point ────────────────────────────────────────────────────────

def run_deep_research_agent(state: AgentState) -> AgentState:
    """
    Phase 3.5: Deep research for ALL tickers in the query, run in parallel.

    Single ticker  → _research_one_ticker called directly (no thread overhead).
    Multiple tickers → ThreadPoolExecutor, max 4 concurrent workers.

    Reads:
        state["data"]["tickers"]        — full ticker list
        state["data"]["sectors"]        — per-ticker sector map (built by strategic_router)
        state["data"]["sector"]         — primary ticker sector (fallback)
        state["data"]["primary_ticker"] — primary ticker
        state["data"]["raw_financials"] — FMP pre-load for primary ticker
        state["data"]["insider_summary"]— insider text for primary ticker

    Writes:
        state["data"]["deep_research_map"]       — {ticker: result_dict} for all tickers
        state["data"]["deep_research"]           — primary ticker full report (backward-compat)
        state["data"]["deep_research_sections"]  — primary ticker sections (backward-compat)
        state["data"]["research_tier"]           — primary ticker tier (backward-compat)
        state["data"]["citation_registry"]       — primary ticker citations (backward-compat)
        state["data"]["web_intelligence"]        — {} (specialist uses deep_research)
    """
    from concurrent.futures import ThreadPoolExecutor, as_completed

    agent_id = "deep_research"

    # R2 checkpoint resume — seeded by the pipeline from a crashed predecessor
    # run's checkpoint (shaped like run_archive.get_recent_research's return).
    # Popped FIRST (before any early return) so it never leaks into the saved
    # run JSON; consumed for the PRIMARY ticker only.
    _resume_research = state["data"].pop("_resume_research", None)

    # US tickers → Anthropic (claude-sonnet-4-6, no base_url override)
    # HK tickers → Qwen3-max via Alibaba Cloud (DEEP_RESEARCH_* env vars)
    # Per-run overlay first (see src/utils/run_config.py), then process env.
    from src.utils.run_config import getenv as _cfg_getenv

    _us_key: str | None = _cfg_getenv("ANTHROPIC_API_KEY")
    _hk_key: str | None = _cfg_getenv("DEEP_RESEARCH_API_KEY") or _us_key
    _hk_base_url: str | None = _cfg_getenv("DEEP_RESEARCH_BASE_URL") or None
    _hk_model: str | None = _cfg_getenv("DEEP_RESEARCH_MODEL") or None

    # Require at least the US key to proceed
    anthropic_key = _us_key or _hk_key
    if not anthropic_key:
        progress.update_status(agent_id, "all", "ANTHROPIC_API_KEY not set — skipping deep research")
        state["data"]["deep_research"]          = ""
        state["data"]["deep_research_sections"] = {}
        state["data"]["deep_research_map"]      = {}
        return state

    tickers        = state["data"]["tickers"]
    primary_ticker = state["data"].get("primary_ticker", tickers[0])
    primary_sector = state["data"].get("sector", "Tech")
    sectors_map    = state["data"].get("sectors", {})
    end_date       = state["data"]["end_date"]

    # Default model for US tickers.
    # Priority: DEEP_RESEARCH_MODEL env/run-overlay → DEFAULT_RESEARCH_MODEL
    # (qwen3.8-flash, owner 2026-10-03: the report engine is the fast tier).
    # Deep research deliberately does NOT inherit the run model: live runs must
    # research on Qwen's native web search (user directive 2026-08-09), so a
    # missing env var falls back to the Qwen default instead of the run's Claude.
    _us_model: str = _cfg_getenv("DEEP_RESEARCH_MODEL") or DEFAULT_RESEARCH_MODEL

    # FMP data is fetched by strategic_router for the primary ticker only.
    # Secondary tickers run without pre-loaded financials (web searches pick up the gap).
    primary_raw_fin    = state["data"].get("raw_financials") or {}
    primary_insider    = state["data"].get("insider_summary") or ""
    edgar_refs_map     = state["data"].get("edgar_filing_refs") or {}
    news_sentiment_map = state["data"].get("news_sentiment") or {}
    # Sub-profile classification from strategic_router (commit 07d5f2d).
    # Used to look up _SECTION_2F_SECTOR_OVERLAYS so the deep research prompt
    # asks for sub-profile-specific KPIs (e.g. combined ratio for Insurance).
    profile_names_map  = state["data"].get("profile_names") or {}

    profile_names_map = state["data"].get("profile_names", {}) or {}

    def _task(t: str) -> tuple[str, dict]:
        from src.tools.hk.ticker import is_hk_ticker
        _sector    = sectors_map.get(t, primary_sector)
        _profile   = profile_names_map.get(t, "")
        _raw_fin   = primary_raw_fin if t == primary_ticker else {}
        _insider   = primary_insider if t == primary_ticker else ""
        _edgar_ref = edgar_refs_map.get(t) or {}
        _ns_data   = news_sentiment_map.get(t) or {}
        # Route: HK → Qwen (web search) + Qwen (synthesis/extractors), US → Anthropic
        # Synthesis default is DEFAULT_RESEARCH_MODEL (qwen3.8-flash since
        # 2026-10-03; qwen3.6-plus before) — confirmed working on /apps/anthropic
        # endpoint (user's setup). qwen3-max was the old default but 404s on
        # Anthropic-compat regional endpoints, causing every extractor call
        # (saas_metrics, bank_metrics, reit_metrics, pipeline_assets,
        # dcf_calibration, segment_scenarios) to fail silently and return {}.
        # This was the hidden bug behind empty saas_metrics on DDOG/CRM/SNOW
        # live runs — extractors were 404-ing in production, not rate-limited.
        # A Claude run (landing-page toggle, 2026-11-26) researches on Anthropic
        # in every market; only Qwen runs take the DashScope route for HK.
        if is_hk_ticker(t) and not str(_hk_model or "").startswith("claude"):
            _key              = _hk_key
            _base_url         = _hk_base_url
            _model            = _hk_model or DEFAULT_RESEARCH_MODEL   # OpenAI-compat web search
            _synthesis_model  = _extractor_model(_model)  # Anthropic-compat synthesis + extractors
        else:
            # When user selects a Qwen model for US tickers, use the DashScope
            # key and base URL (same as HK path) instead of the Anthropic key.
            if _us_model.startswith("qwen"):
                _key              = _hk_key
                _base_url         = _hk_base_url
                _model            = _us_model
                _synthesis_model  = _extractor_model(_model)
            else:
                _key              = _us_key or anthropic_key
                _base_url         = None
                _model            = _us_model
                _synthesis_model  = None   # same as _model for US
        result = _research_one_ticker(
            ticker=t,
            sector=_sector,
            profile_name=_profile,
            end_date=end_date,
            anthropic_key=_key,
            model_name=_model,
            raw_financials=_raw_fin,
            insider_summary=_insider,
            edgar_filing_ref=_edgar_ref,
            news_sentiment_data=_ns_data,
            base_url=_base_url,
            synthesis_model=_synthesis_model,
            resume_research=(_resume_research if t == primary_ticker else None),
            prior_recap=(state["data"].get("prior_recap") or {}).get(t),
            freshness_delta=(state["data"].get("freshness_delta") or {}).get(t),
            reported_currency=(
                str(state["data"].get("reported_currency") or "USD")
                if t == primary_ticker else "USD"
            ),
        )
        # Provenance for the learning ledger (run_features.research_model): the model this
        # run asked to research with. A cached tier reused older research; research_tier
        # says so beside it.
        if isinstance(result, dict):
            result.setdefault("research_model", _model)
        return t, result

    deep_research_map: dict[str, dict] = {}

    if len(tickers) == 1:
        t, result = _task(tickers[0])
        deep_research_map[t] = result
    else:
        max_workers = min(len(tickers), 4)
        progress.update_status(
            agent_id, primary_ticker,
            f"Launching parallel deep research for {len(tickers)} tickers "
            f"(max {max_workers} concurrent)..."
        )
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(_task, t): t for t in tickers}
            for fut in as_completed(futures):
                try:
                    t, result = fut.result()
                    deep_research_map[t] = result
                except Exception as exc:
                    t = futures[fut]
                    progress.update_status(agent_id, t, f"Research worker failed: {exc}")
                    deep_research_map[t] = {
                        "deep_research": "", "deep_research_sections": {},
                        "research_tier": "none", "research_as_of": None,
                        "citation_registry": [],
                        "web_intelligence": {}, "cache_hit": False,
                        "cache_age_days": None, "cache_run_id": None,
                        "extractor_failures": [], "research_degraded": False,
                        "research_financial_divergences": {},
                    }

    state["data"]["deep_research_map"] = deep_research_map

    # ── Per-ticker DCF calibration signals ────────────────────────────────────
    dcf_calibration_signals: dict[str, dict] = {}
    for t, res in deep_research_map.items():
        cal = res.get("dcf_calibration")
        if cal:
            dcf_calibration_signals[t] = cal
    state["data"]["dcf_calibration_signals"] = dcf_calibration_signals

    # ── Per-ticker guidance → estimates (owner, 2026-10-03) ────────────────────
    # The DCF reads these for its year 1–2 scenario growth; the report shows them.
    guidance_estimates_all: dict[str, dict] = {}
    for t, res in deep_research_map.items():
        ge = res.get("guidance_estimates")
        if ge:
            guidance_estimates_all[t] = ge
    state["data"]["guidance_estimates"] = guidance_estimates_all
    # Owner, 2026-11-27: what each ticker's research did with material news
    # (amended / fresh / not_reflected) -- the rating layer reads it.
    state["data"]["material_update"] = {
        t: res["material_update"] for t, res in deep_research_map.items()
        if res.get("material_update")}

    # ── Per-ticker segment scenarios (for probabilistic SOTP 12m) ─────────────
    segment_scenarios_all: dict[str, dict] = {}
    for t, res in deep_research_map.items():
        scen = res.get("segment_scenarios")
        if scen:
            segment_scenarios_all[t] = scen
    state["data"]["segment_scenarios"] = segment_scenarios_all

    # ── Per-ticker pipeline assets (for Biopharma rNPV method) ───────────────
    pipeline_assets_all: dict[str, list[dict]] = {}
    for t, res in deep_research_map.items():
        assets = res.get("pipeline_assets")
        if assets:
            pipeline_assets_all[t] = assets
    state["data"]["pipeline_assets"] = pipeline_assets_all

    # ── Per-ticker REIT metrics (cap rate override + DPU coverage) ───────────
    reit_metrics_all: dict[str, dict] = {}
    for t, res in deep_research_map.items():
        rm = res.get("reit_metrics")
        if rm:
            reit_metrics_all[t] = rm
    state["data"]["reit_metrics"] = reit_metrics_all

    # ── Per-ticker bank metrics (CET1 + target ROE overrides) ────────────────
    bank_metrics_all: dict[str, dict] = {}
    for t, res in deep_research_map.items():
        bm = res.get("bank_metrics")
        if bm:
            bank_metrics_all[t] = bm
    state["data"]["bank_metrics"] = bank_metrics_all

    # ── Per-ticker SaaS metrics (NRR + Rule of 40 + CAC payback) ─────────────
    saas_metrics_all: dict[str, dict] = {}
    for t, res in deep_research_map.items():
        sm = res.get("saas_metrics")
        if sm:
            saas_metrics_all[t] = sm
    state["data"]["saas_metrics"] = saas_metrics_all

    # ── Per-ticker insurance metrics (combined ratio + reserve dev) ──────────
    insurance_metrics_all: dict[str, dict] = {}
    for t, res in deep_research_map.items():
        im = res.get("insurance_metrics")
        if im:
            insurance_metrics_all[t] = im
    state["data"]["insurance_metrics"] = insurance_metrics_all

    # ── Per-ticker framework metrics (V3 SECTOR_KPI_FRAMEWORK dispatch) ──────
    # NEW v3.13 — was never aggregated before. Without this, the V3
    # SectorValuationCard renders empty for ALL non-legacy profiles even
    # when extract_via_framework() returned a populated dict.
    framework_metrics_all: dict[str, dict] = {}
    for t, res in deep_research_map.items():
        fm = res.get("framework_metrics")
        if fm:
            framework_metrics_all[t] = fm
    state["data"]["framework_metrics"] = framework_metrics_all

    # ── Per-ticker extractor failures (C3 diagnosability) ──────────────────
    # Exceptions and still-empty outputs recorded by _run_extractor_fanout so
    # silent {}s are visible in full_result_json / Railway logs.
    extractor_failures_all: dict[str, list] = {}
    for t, res in deep_research_map.items():
        _fl = res.get("extractor_failures")
        if _fl:
            extractor_failures_all[t] = _fl
    state["data"]["extractor_failures"] = extractor_failures_all

    # ── Per-ticker research↔books divergences (C6) ──────────────────────────
    # Deterministic checks in _check_research_financial_consistency flagged
    # research claims that contradict FMP line items. Consumed by
    # financial_editor (audit context) and surfaced in the pipeline return
    # dict. NOTE: separate key from consistency_flags — portfolio_manager
    # overwrites consistency_flags[ticker] with a string in phase 9, so
    # writing dicts here would get clobbered.
    divergences_all: dict[str, dict] = {}
    for t, res in deep_research_map.items():
        _dv = res.get("research_financial_divergences")
        if _dv:
            divergences_all[t] = _dv
    state["data"]["research_financial_divergences"] = divergences_all

    # ── v3.13 BRIDGE: also publish under `*_all` state keys ──────────────────
    # The new SectorValuationCard's _collect_kpi_values() reads these
    # `*_all`-suffixed keys (the canonical naming). Legacy panels keep reading
    # the no-`_all` keys above; both naming conventions now coexist.
    # Without this bridge, every non-legacy framework profile (REIT-only,
    # Stable Growth, Cybersecurity / Mission-Critical SaaS, Hyperscaler, etc.)
    # rendered the new card with mostly-empty values — only the FMP-augmented
    # KPIs (net_debt_to_ebitda, capex_intensity_pct) showed up because
    # pipeline.py wrote those directly to framework_metrics_all.
    state["data"]["framework_metrics_all"]  = framework_metrics_all
    state["data"]["insurance_metrics_all"]  = insurance_metrics_all
    state["data"]["saas_metrics_all"]       = saas_metrics_all
    state["data"]["bank_metrics_all"]       = bank_metrics_all
    state["data"]["reit_metrics_all"]       = reit_metrics_all
    state["data"]["pipeline_assets_all"]    = pipeline_assets_all

    # ── Tokyo listings: a bare "¥3,384" in the narrative is yen -> "JP¥3,384" (¥ is also the renminbi sign) ──
    try:
        from src.markets.japan import is_jp_ticker as _is_jp, normalize_yen as _jp_yen
        for t, res in deep_research_map.items():
            if _is_jp(t) and isinstance(res, dict):
                for _k in ("deep_research", "deep_research_annotated"):
                    if isinstance(res.get(_k), str):
                        res[_k] = _jp_yen(res[_k])
                if isinstance(res.get("deep_research_sections"), dict):
                    res["deep_research_sections"] = {k: _jp_yen(v) for k, v in res["deep_research_sections"].items()}
    except Exception:                                      # noqa: BLE001
        pass

    # ── Per-ticker management guidance extraction ─────────────────────────────
    mgmt_guidance: dict[str, dict] = {}
    for t, res in deep_research_map.items():
        _report = res.get("deep_research", "")
        if _report:
            mgmt_guidance[t] = _extract_management_guidance(_report)
    state["data"]["management_guidance"] = mgmt_guidance

    # ── Backward-compatible flat keys from primary ticker ─────────────────────
    primary = deep_research_map.get(primary_ticker) or deep_research_map.get(tickers[0]) or {}
    state["data"]["deep_research"]            = primary.get("deep_research", "")
    state["data"]["deep_research_annotated"]  = primary.get("deep_research_annotated", "")
    state["data"]["deep_research_sections"]   = primary.get("deep_research_sections", {})
    state["data"]["research_tier"]            = primary.get("research_tier", "none")
    state["data"]["research_model"]           = primary.get("research_model")
    # M2 A2: content date of the primary ticker's research — archived on
    # runs.research_as_of by save_run and drives content-age reuse.
    state["data"]["research_as_of"]           = primary.get("research_as_of")
    state["data"]["citation_registry"]        = primary.get("citation_registry", [])
    # C4: primary ticker below the live-search floor → downstream consumers
    # (DCF agent, investor agents) can discount thin-evidence research.
    state["data"]["research_degraded"]        = bool(primary.get("research_degraded"))
    # Owner, 2026-11-25: research that contradicts the books beyond the threshold is also
    # degraded, for disclosure. The reasons say which cause applies; the decision layer
    # (portfolio_manager._search_degraded) acts only on the search-floor cause.
    _deg_reasons: list[dict] = []
    if primary.get("research_degraded"):
        _deg_reasons.append({"source": "search_floor",
                             "text": primary.get("research_degraded_text")
                             or "Live research ran below the minimum number of confirmed web searches."})
    _deg_reasons += divergence_degradation(primary.get("research_financial_divergences"))
    if _deg_reasons:
        state["data"]["research_degraded"] = True
    state["data"]["research_degraded_reasons"] = _deg_reasons
    state["data"]["web_intelligence"]       = {}
    if primary.get("cache_hit"):
        state["data"]["research_cache_hit"]      = True
        state["data"]["research_cache_age_days"] = primary.get("cache_age_days")
        state["data"]["research_cache_run_id"]   = primary.get("cache_run_id")

    return state
