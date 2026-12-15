"""Shared pytest fixtures — session-level environment hygiene.

Import-time ``load_dotenv`` in production modules (``app/backend/routes/analysis.py``
loads ``.env.local`` when imported, which happens during collection of the
queue-mode test modules) injects REAL API keys into ``os.environ`` for the
whole pytest process. Without this guard, later tests that build LLM/HTTP
clients from env (card-QA judge, digest agent, FMP augmentation) silently
make live paid calls — each hanging up to a 60 s timeout and burning tokens.

Tests that need these vars set fake values themselves via
``monkeypatch.setenv`` (e.g. the dual-mode suites point RUN_ARCHIVE_PATH at a
tmp file), so stripping the real ones at session start is safe and keeps the
suite hermetic and offline.
"""
from __future__ import annotations

import os

import pytest

# Keys whose presence routes code paths to live external services.
_SENSITIVE_ENV_KEYS = (
    "FMP_API_KEY",
    "GEMINI_API_KEY",
    "ANTHROPIC_API_KEY",
    "DEEP_RESEARCH_API_KEY",
    "DEEPSEEK_API_KEY",
    "TAVILY_API_KEY",
    "SLACK_WEBHOOK_URL",
    "SMTP_USER",
    "SMTP_PASS",
    "DATABASE_URL",  # tests must use tmp sqlite, never the production Postgres
    "DART_API_KEY",  # Korea DART OpenAPI (src/markets/korea_dart.py)
    "EDINET_API_KEY",  # Japan EDINET API v2 (src/tools/edinet_segments.py, src/markets/japan_filings.py)
)


def pytest_addoption(parser):
    parser.addoption(
        "--update-snapshots", action="store_true", default=False,
        help="Rewrite tests/golden/snapshots.json from current golden replay "
             "output. Requires a non-empty GOLDEN_UPDATE_REASON env var.",
    )


def pytest_configure(config):
    """Gate the golden-baseline rewrite on a written reason.

    ``snapshots.json`` is the only artefact that records "the valuation
    engine's answer changed". Letting it move without a reason is how a
    regression becomes the new baseline, so the flag refuses to work unless
    the caller states why in ``GOLDEN_UPDATE_REASON``.
    """
    if not config.getoption("--update-snapshots"):
        return
    reason = os.environ.get("GOLDEN_UPDATE_REASON", "").strip()
    if not reason:
        raise pytest.UsageError(
            "--update-snapshots refuses to run without GOLDEN_UPDATE_REASON.\n"
            "The golden baseline pins end-to-end valuations; moving it is the\n"
            "one change that needs a written reason. Set it, e.g.:\n\n"
            "  GOLDEN_UPDATE_REASON=\"Phase 1.1: convergence fade on "
            "cyclical/conglomerate profiles\" \\\n"
            "  pytest tests/test_golden_valuations.py --update-snapshots\n"
        )
    config._golden_update_reason = reason


@pytest.fixture(scope="session")
def golden_update_reason(request) -> str | None:
    """The ``GOLDEN_UPDATE_REASON`` when ``--update-snapshots`` was passed."""
    return getattr(request.config, "_golden_update_reason", None)


@pytest.fixture(autouse=True, scope="session")
def _strip_live_api_keys():
    """Remove real keys leaked into the process env by import-time dotenv
    loads (collection imports production modules before any test runs)."""
    removed = {k: os.environ.pop(k) for k in _SENSITIVE_ENV_KEYS if k in os.environ}
    # Filing value plan P0: the filed-facts phase (SEC companyfacts, TDnet XBRL) is off unless a test turns it on;
    # its own tests mock HTTP and set FILING_FACTS=on through monkeypatch.
    os.environ.setdefault("FILING_FACTS", "off")
    # The EDINET segment note is a download; its tests stub the fetch and set EDINET_SEGMENTS=on themselves.
    os.environ.setdefault("EDINET_SEGMENTS", "off")
    if removed:
        print(
            "\n[conftest] stripped live keys leaked by import-time load_dotenv: "
            + ", ".join(sorted(removed))
        )
    yield


#: Process-lifetime memo caches. Each would otherwise carry one test's stubbed
#: upstream responses into the next test that asks for the same key.
_PROCESS_CACHES = (
    ("src.tools.api", "_STATEMENT_CACHE"),
    ("src.agents.routing.macro_regime", "_REGIME_CACHE"),
    ("src.memory.calibration", "_cache"),
    ("src.tools.earnings_calendar", "_CALENDAR_CACHE"),
    ("src.filings.tdnet_forecast", "_MEM"),
    ("src.memory.guidance_track", "_CACHE"),
    ("src.data.holdco_template_store", "_MEM"),
)


@pytest.fixture(autouse=True, scope="session")
def _tdnet_forecast_offline():
    """The TDnet 決算短信 forecast downloads a zip for any Tokyo name the engine values (owner, 2026-12-01); the suite
    stays offline. Tests of the reader set TDNET_FORECAST=on themselves and stub the fetch."""
    old = os.environ.get("TDNET_FORECAST")
    os.environ["TDNET_FORECAST"] = "off"
    yield
    if old is None:
        os.environ.pop("TDNET_FORECAST", None)
    else:
        os.environ["TDNET_FORECAST"] = old


@pytest.fixture(autouse=True, scope="session")
def _guidance_track_offline():
    """get_run_result attaches the guidance track record on read (P1-4, 2026-12-03) from the archive, and the
    nightly learning sweep fetches FMP annuals for it. Off for the suite; its own tests set GUIDANCE_TRACK=on and
    inject every read."""
    keys = ("GUIDANCE_TRACK",)
    old = {k: os.environ.get(k) for k in keys}
    for k in keys:
        os.environ[k] = "off"
    yield
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(autouse=True, scope="session")
def _holdco_overlay_offline():
    """holdco_sotp.template_for reads accepted template versions from the database (owner, 2026-12-02); a developer's
    local acceptances must not change what the suite values. Tests of the overlay set HOLDCO_TEMPLATE_OVERLAY=on.
    The captive-finance inputs have the same overlay (CAPTIVE_INPUT_OVERLAY) and refresh (STEWARD_CAPTIVE_REFRESH)."""
    keys = ("HOLDCO_TEMPLATE_OVERLAY", "STEWARD_HOLDCO_REFRESH",    # the refresh reaches FMP / DART: opt-in in tests
            "CAPTIVE_INPUT_OVERLAY", "STEWARD_CAPTIVE_REFRESH",     # SEC / Toyota IR / FMP / EDINET: opt-in in tests
            "ROUTING_OVERLAY", "STEWARD_ROUTING_REVIEW", "ROUTING_SEMANTIC",
            "CN_DECLARED_DPS")                                       # A-share declared dividends read FMP: opt-in            # routing learning loop (2026-12-15): opt-in in tests
    old = {k: os.environ.get(k) for k in keys}
    for k in keys:
        os.environ[k] = "off"
    yield
    for k, v in old.items():
        if v is None:
            os.environ.pop(k, None)
        else:
            os.environ[k] = v


@pytest.fixture(autouse=True)
def _clear_process_caches():
    import sys
    for module_name, attr in _PROCESS_CACHES:
        module = sys.modules.get(module_name)   # never import just to clear
        cache = getattr(module, attr, None) if module is not None else None
        if cache is not None:
            cache.clear()
    yield


@pytest.fixture(autouse=True)
def _join_screener_refresh_threads(monkeypatch):
    """A stale-serving screener read rebuilds on a daemon thread. Left running, it outlives the test and calls the
    NEXT test's monkeypatched fetchers, or holds that market's build lock (which made different screener tests fail
    on each full run). Requesting monkeypatch makes this teardown run before the patches are undone, so the thread
    finishes against the stubs it was started with."""
    import sys
    yield
    ss = sys.modules.get("app.backend.services.screener_service")
    threads = getattr(ss, "_REFRESH_THREADS", None) if ss is not None else None
    if threads:
        for th in list(threads):
            th.join(timeout=10)
        threads.clear()
