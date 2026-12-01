"""
Phase 7f — Governance & Citation Auditor: Data Provenance & Source of Truth

  Phase 0 — filed-figure verification: an entry is verified only when its number
             matches a filed figure (src/filings/verify.py, owner D1 2026-12-01)
  Phase 1 — Classify citations from the deep_research citation_registry
  Phase 2 — LLM audit: hallucination flags + source gap list + audit score

Inputs consumed from state:
  citation_registry       — structured list from deep_research.py
  deep_research_sections  — 2a–2f section text (fallback if registry empty)
  decisions, scenario, dcf_range

Output stored in state:
  state["data"]["citation_audit"][ticker]  — CitationAuditOutput dict
"""

from __future__ import annotations

from langchain_core.prompts import ChatPromptTemplate

from src.data.models import CitationAuditOutput
from src.graph.state import AgentState
from src.utils.llm import call_llm
from src.utils.progress import progress


# ── Audit system prompt ───────────────────────────────────────────────────────

_AUDIT_SYSTEM = """
You are a Supervisory Research Auditor. Do not search. Work only from the provided registry and context.

STEP 1 — FLAG HALLUCINATIONS if any registry entry shows:
- Metric the company stopped disclosing cited as current
- Financial figures in different currency units than current price
- Forward P/E, price targets cited without underlying EPS/EBITDA anchor
- WACC lacks country risk premium for non-US company
- Claims conflict with provided DCF/scenario data; arithmetic errors in ratios or growth rates
- Third-party research date attributed to company's SEC filing period
- Restructuring headcount without 8-K, earnings transcript, or dated press release
- Government contract values without SAM.gov, press release, or SEC filing
- Undisclosed segment margin cited as reported fact
- Private-company revenue cited as fact without "estimated" qualifier
- Source URL points to a different publisher than the named source

STEP 2 — GAP LIST: "GAP [n] — [description]: [suggested fix]"
Prioritise: contract values/headcount > market share > competitive estimates > background
Only list gaps where a primary source is realistically obtainable.

AUDIT SCORE (1-10):
- 7-10: financials sourced to correct filing; no material hallucination
- 5-6: minor attribution gaps; no hallucinations
- 3-4: significant unverified estimates present
- 1-2: material hallucination or pipeline failure
Floor is 4 for structurally plausible, internally consistent data.

Output JSON only — example structure:
{{"hallucination_flags": ["..."], "primary_source_gaps": ["GAP 1 — ..."], "audit_score": 7}}
""".strip()


def run_citation_auditor(state: AgentState) -> AgentState:
    """Phase 7f: Governance & Citation Auditor — hallucination flags + source gaps."""
    agent_id = "citation_auditor"
    tickers  = state["data"]["tickers"]
    audit_results: dict = {}

    # Pull citation registry built by deep_research.py
    citation_registry: list[dict] = state["data"].get("citation_registry", []) or []

    # Deep research sections as fallback context
    deep_research_sections = state["data"].get("deep_research_sections", {}) or {}
    deep_research_text     = state["data"].get("deep_research", "") or ""

    # EDGAR filing refs resolved by Phase 2.7 (used for pre-resolution)
    edgar_refs_map: dict = state["data"].get("edgar_filing_refs") or {}

    for ticker in tickers:
        progress.update_status(agent_id, ticker, "Phase 0 — filed-figure verification")

        # ── Pipeline data for audit context ───────────────────────────────────
        decision      = (state["data"].get("decisions") or {}).get(ticker, {})
        scenario      = (state["data"].get("scenario_analysis") or {}).get(ticker, {})
        dcf_ticker    = (state["data"].get("dcf_range") or {}).get(ticker, {})
        action      = str(decision.get("action", "HOLD")).upper()
        rationale   = str(decision.get("rationale", decision.get("reasoning", "")))[:600]
        ev          = scenario.get("expected_value", 0)
        curr_price  = scenario.get("current_price", 0)
        base_iv     = (dcf_ticker.get("base") or {}).get("intrinsic_value", 0)
        data_source = dcf_ticker.get("data_source", "unknown")
        cal_note    = dcf_ticker.get("calibration_note", "")
        fx_note     = dcf_ticker.get("fx_note", "")
        reported_currency = dcf_ticker.get("reported_currency", "USD")

        # ── Phase 0: filed-figure verification (owner D1, 2026-12-01) ─────────
        # The keyword upgrade that lived here set verified=True on any claim containing "revenue", "margin", ...
        # because "FMP financial data originates from this filing" -- no number was ever compared. A citation is
        # now verified only when its number matches a filed figure for the same period (src/filings/verify.py).
        # Entries already attributed to a filing form still get the filing URL as their source document.
        edgar_ref = edgar_refs_map.get(ticker) or {}
        edgar_preresolved: list[dict] = []
        _url = edgar_ref.get("filing_url", "") if edgar_ref.get("accession_number") else ""
        for entry in citation_registry:
            src_type = (entry.get("source_type") or "").lower()
            if (src_type in ("10-k", "20-f", "10-q", "regulatory_filing") and not entry.get("url") and _url):
                entry["url"] = _url
        try:
            from src.filings.verify import apply_verification
            _ff = (state["data"].get("filing_facts") or {}).get(ticker)
            _vcounts = apply_verification(citation_registry, _ff)
            edgar_preresolved = [e for e in citation_registry if e.get("verification") == "matched_filing"]
        except Exception:                                  # noqa: BLE001 -- verification never fails the audit
            _vcounts = {}
        if edgar_preresolved:
            progress.update_status(
                agent_id, ticker,
                f"Phase 0 filed-figure match: {len(edgar_preresolved)} entries matched a filed figure")

        n_total   = len(citation_registry)
        n_sourced = sum(1 for e in citation_registry if e.get("verified"))
        progress.update_status(
            agent_id, ticker,
            f"Phase 0 complete: {n_sourced}/{n_total} verified "
            f"({_vcounts.get('matched_filing', 0)} filed, {_vcounts.get('matched_server_citation', 0)} web) | "
            f"running audit"
        )

        # ── Audit LLM call ────────────────────────────────────────────────────
        progress.update_status(agent_id, ticker, "Audit — hallucination flags + source gaps")

        # Format registry for the audit prompt (increased cap: 40)
        registry_block = ""
        if citation_registry:
            lines = []
            for e in citation_registry[:40]:
                status = ({"matched_filing": "VERIFIED-FILED", "matched_server_citation": "WEB-SOURCE"}.get(
                    e.get("verification"), "VERIFIED") if e.get("verified") else "UNVERIFIED")
                src    = e.get("source_name", "") or "?"
                date   = e.get("date", "")
                url    = e.get("url", "")
                lines.append(
                    f"[{status}] REF-{e.get('ref_id',0):02d} | "
                    f"{e.get('section','?').upper()} | "
                    f"{e.get('claim','')[:80]} | "
                    f"Source: {src}" + (f" ({date})" if date else "")
                    + (f" | URL: {url[:60]}" if url else "")
                )
            registry_block = "\n".join(lines)
        else:
            # Fallback: use raw deep research text if no registry
            dr_parts = [
                deep_research_sections.get("2c", ""),
                deep_research_sections.get("2a", ""),
                deep_research_sections.get("2d", ""),
            ]
            registry_block = "\n\n".join(p for p in dr_parts if p)[:4000] or (
                deep_research_text[:3000] if deep_research_text else "No citation data available."
            )

        # EDGAR pre-resolution summary for audit prompt
        edgar_preresolve_block = ""
        if edgar_preresolved:
            _er = edgar_ref
            edgar_preresolve_block = (
                f"FILED-FIGURE MATCH — {len(edgar_preresolved)} claims matched a filed figure "
                f"({_er.get('company_name', ticker)} {_er.get('filing_type') or ''}, "
                f"period: {_er.get('period_of_report')})"
            )

        template = ChatPromptTemplate.from_messages([
            ("system", _AUDIT_SYSTEM),
            ("human", (
                "TICKER: {ticker}\n\n"
                "=== EDGAR PRE-RESOLUTION ===\n{edgar_preresolve}\n\n"
                "=== CITATION REGISTRY ===\n{registry}\n\n"
                "=== KEY PIPELINE CLAIMS ===\n"
                "Recommendation: {action}\n"
                "Rationale: {rationale}\n"
                "Expected Value (prob-wtd): ${ev:.2f} | Current Price: ${curr:.2f} | Base IV: ${base_iv:.2f}\n"
                "Reported currency: {currency} | FX note: {fx_note}\n"
                "Growth data source: {data_source} | Calibration: {cal_note}"
            )),
        ])

        prompt = template.invoke({
            "ticker":           ticker,
            "edgar_preresolve": edgar_preresolve_block or "No EDGAR filing ref available.",
            "registry":         registry_block or "No citation registry available.",
            "action":           action,
            "rationale":        rationale,
            "ev":               ev or 0,
            "curr":             curr_price or 0,
            "base_iv":          base_iv or 0,
            "currency":         reported_currency or "USD",
            "fx_note":          fx_note or "N/A",
            "data_source":      data_source,
            "cal_note":         cal_note or "N/A",
        })

        result: CitationAuditOutput = call_llm(
            prompt=prompt,
            pydantic_model=CitationAuditOutput,
            agent_name=agent_id,
            state=state,
            default_factory=lambda: CitationAuditOutput(
                hallucination_flags=["Citation auditor LLM call failed."],
                primary_source_gaps=["Full audit not available."],
                audit_score=5,
            ),
        )

        audit_results[ticker] = result.model_dump()

        progress.update_status(
            agent_id, ticker,
            f"Audit score: {result.audit_score}/10 | "
            f"{len(result.hallucination_flags)} hallucination flag(s) | "
            f"{len(result.primary_source_gaps)} source gap(s)"
        )

    state["data"]["citation_audit"] = audit_results
    return state
