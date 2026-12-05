"""
src/research_ideas/sw46/
=========================
SW50 ("Burry - SW50 Screener"; package keeps its historical sw46 name):
an attributed replication of Michael Burry's Cassandra Unchained / Scion
screen, method as published 2026-12-03, over the 60 names of his composite
value ranking (incl. "the Generals"). A research idea only — nothing here
feeds the main valuation engine.

Layers (deterministic Python, no LLM):
  tragic_algebra.py  -- SBC cost on the issuance basis: Omega = C + V,
                        C = Cw - Ce, V = I x P, OE = N + G - Omega,
                        pooled dE = sum(OE)/sum(N) over 4-11 yrs; TT / NEAR-TT / NOT-TT
  roic.py            -- fully adjusted ROIC (freely-deployable-cash rule, other capital)
  aict.py            -- 5-tier AI Competitive Threat ladder + owned-vs-borrowed rule
  iv15.py            -- 15-yr / 15% hybrid DCF + Buffett terminal multiple (may be negative)
  composite_score.py -- our 100-pt Shareholder / Quality / Valuation score

Glue:
  schemas.py    -- pydantic output models (incl. the published anchor row)
  universe.py   -- universe, AICT table, sourced inputs, dated anchor sets
  data_fetch.py -- FMP + as-reported 10-K + SEC companyfacts fetchers, FX
  runner.py     -- orchestrator (cohort run, ThreadPoolExecutor parallel)
  _calibrate_burry.py -- ours vs published table (never persists)
"""
