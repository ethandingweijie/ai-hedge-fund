"""Structured figures read from company filings (filing value plan P0, 2026-12-01).

  sec_facts     SEC companyfacts for US filers (revenue, net income, equity, cover-page shares, debt)
  tdnet_xbrl    the shared parser of a TDnet 決算短信 summary iXBRL zip (actuals, shares, forecast)
  tdnet_facts   fetches the zip a TDnet ref points at and reads it through tdnet_xbrl
  store         the filing_facts table (Postgres in production, sqlite locally), keyed by document
  phase         run_filing_facts(state): fills state["data"]["filing_facts"][ticker]
  reconcile     FMP's figures against the filed ones (flag-only unless RECONCILE_OVERRIDE is on)
  verify        a citation is verified only when its number matches a filed figure (owner D1)

No LLM calls. Every network call is soft-fail with a timeout; FILING_FACTS=off turns the phase off.
"""
