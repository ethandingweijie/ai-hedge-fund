"""
Build src/research_ideas/data/sw50_forensic_capital.json — the sourced input
file for the SW50 forensic capital layer (owner decision 3, 2026-12-05).

For every US-GAAP filer in the SW50 universe: fetch the latest as-reported
10-K (FMP financial-reports-json), run forensic_capital.parse_report, pick one
value per field with summarise_candidates, and write it WITH the citation.

Hand entries already in the file whose record has "manual": true are kept as
they are (each must carry its own *_cite to a filing line). Foreign filers
(20-F / IFRS / non-US listings) have no 10-K here and are recorded as
unavailable so the screen can flag them.

Run:  .venv/Scripts/python scripts/sw50_forensic_extract.py [--cache DIR] [TICKER ...]
"""
from __future__ import annotations

import argparse
import datetime as _dt
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.research_ideas.sw46.data_fetch import (  # noqa: E402
    _fetch_annual_income_statement,
    _fetch_financial_report,
)
from src.research_ideas.sw46.forensic_capital import (  # noqa: E402
    FORENSIC_FILE,
    parse_report,
    summarise_candidates,
)
from src.research_ideas.sw46.universe import get_ticker_metadata, list_tickers  # noqa: E402


def _report(symbol: str, year: int, cache: str | None):
    path = os.path.join(cache, f"{symbol}_{year}.json") if cache else None
    if path and os.path.exists(path):
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    rep = _fetch_financial_report(symbol, year)
    if path and rep:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rep, f)
    return rep


def extract_one(ticker: str, cache: str | None) -> dict:
    md = get_ticker_metadata(ticker)
    symbol = md.get("fmp_symbol") or ticker
    if "." in symbol:
        return {"available": False, "reason": "no 10-K (non-US listing)"}
    inc = _fetch_annual_income_statement(symbol, 1)
    if not inc:
        return {"available": False, "reason": "no income statement"}
    fy_end = str(inc[0].get("date", ""))[:10]
    fy = int(fy_end[:4]) if fy_end else _dt.date.today().year
    rep = None
    for year in (fy, fy - 1):
        rep = _report(symbol, year, cache)
        if rep and len(rep) > 5:
            fy = year
            break
    if not rep or len(rep) <= 5:
        return {"available": False, "reason": "no as-reported 10-K (20-F / IFRS filer or not served)"}
    summary = summarise_candidates(parse_report(rep))
    return {"available": True, "filing": f"10-K FY{fy} (FMP financial-reports-json)",
            "fiscal_year_end": fy_end, **summary}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--cache", default=None)
    ap.add_argument("tickers", nargs="*")
    args = ap.parse_args()
    doc = json.loads(FORENSIC_FILE.read_text(encoding="utf-8")) if FORENSIC_FILE.exists() else {}
    for t in args.tickers or list_tickers():
        if (doc.get(t) or {}).get("manual"):
            print(f"{t:6s} kept (manual)")
            continue
        try:
            doc[t] = extract_one(t, args.cache)
        except Exception as exc:  # noqa: BLE001
            doc[t] = {"available": False, "reason": f"{type(exc).__name__}: {exc}"}
        r = doc[t]
        print(f"{t:6s} life={r.get('server_life')} srv={r.get('server_gross')} cip={r.get('cip')} "
              f"bld={r.get('building_gross')}/{r.get('building_life')} lnc={r.get('leases_not_commenced')} "
              f"po={r.get('purchase_obligation_type')} {r.get('reason', '')}")
    FORENSIC_FILE.write_text(json.dumps(doc, indent=1, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
