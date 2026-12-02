"""CLI for the Korean holdco template builder; the logic lives in src/markets/korea_holdco_builder.py so the steward's
holdco refresh (src/monitoring/holdco_refresh.py) can call it.

    python scripts/build_kr_holdco_templates.py --as-of 2026-12-01 --railway-dart [--write] [--report out.json] [TICKERS]

`--write` edits src/data/holdco_sotp_templates.json (the repo baseline). The steward never does that: its rebuilds
become versioned overlay proposals the owner accepts in the Owner Console.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.markets.korea_holdco_builder import *  # noqa: E402,F401,F403
from src.markets.korea_holdco_builder import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
