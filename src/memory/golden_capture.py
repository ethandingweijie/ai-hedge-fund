"""Golden-fixture capture/replay harness (Phase 0, item 7).

The valuation engine's end-to-end outputs were never pinned, so the
reinvestment charge moved DCF values between -84% and -309% and the suite
still passed. This module is the recording equipment the golden suite runs
on: it captures every external input to ``run_dcf_agent`` during one live
run, and replays it byte-for-byte offline.

Two capture layers, deliberately different:

1. **Raw FMP JSON** (``src.tools.api._fmp_get``). Recorded unparsed and
   replayed unparsed, so the real parsing code in ``search_line_items``,
   ``get_analyst_estimates``, ``get_prices``, ``get_fx_rate`` and
   ``get_price_target_consensus`` runs during replay exactly as it did
   during capture. Patching the high-level seams instead would freeze the
   *parsed* objects and silently stop testing the parser.

   ``_fmp_get`` is the single network choke point for all three markets —
   HK and SG route through it via ``intl_provider.try_fmp`` before any
   akshare/yfinance fallback (verified 2026-09-16 on 02888.HK and D05.SI).

2. **Recorded returns** for the DB- and file-backed reads
   (``src.memory.*``, ``segment_providers``, the curated SOTP tables).
   These are not network calls with a raw response to replay; they read
   local sqlite files that are gitignored, so a replay that called through
   would produce machine-specific numbers. They are frozen instead.

The frozen layer is limited to LLM-only and curated inputs. Deterministic
KPIs are *not* frozen — replay recomputes them from the recorded raw
series, so Phase 1.3's precedence flip is exercised offline rather than
masked by stale metrics.

Replay keys each call on ``(target name, normalised args)``. Repeat
identical calls are served from a per-key queue in call order, which keeps
a function that returns different values on successive calls honest.
"""
from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Callable

#: Raw-response capture point. Every FMP read in the engine funnels here.
FMP_TARGET = "src.tools.api._fmp_get"

#: DB/file-backed reads frozen as (args -> return value).
#: ``src.memory.assumption_store`` is patched at source because the engine
#: imports it inline (``from src.memory import assumption_store``) at call
#: time, so patching a dcf_agent attribute would miss it.
#:
#: ``get_fred_spread`` is here rather than in the raw layer because it is a
#: bare ``urllib.request.urlopen`` with no shared choke point, and because its
#: absence is silent: the caller falls back to a Damodaran static table. An
#: uncaptured FRED seam is what made the first BN4.SI replay diverge
#: (base IV 5.83 recorded with a live spread, 6.86 replayed on the fallback)
#: — a WACC input moving the answer 18% with nothing in the diff to explain it.
FROZEN_TARGETS: tuple[str, ...] = (
    "src.memory.assumption_store.get_latest_earnings_assumptions",
    "src.memory.assumption_store.get_open_challenges",
    "src.memory.assumption_store.get_analyst_reports",
    "src.memory.analyst_basis.get_analyst_basis",
    "src.memory.analyst_basis.method_disagrees",
    "src.memory.calibration.active_version",
    "src.memory.calibration.iv_multiplier",
    "src.memory.calibration.apply_profile_weights",
    "src.memory.assumption_steward.steward_enabled",
    "src.tools.segment_providers.get_segment_footnote",
    "src.tools.fred.get_fred_spread",
    "src.tools.api.get_company_industry",
    "src.tools.api.get_listing_currency",
    "src.agents.analysis.sotp_snapshot.curated_holdco_discount",
    "src.agents.analysis.sotp_snapshot.load_sotp_snapshot",
    "src.agents.analysis.sotp_snapshot.lookup_snapshot",
    "src.agents.analysis.sotp_ground_truth.check_table",
)

ALL_TARGETS: tuple[str, ...] = (FMP_TARGET,) + FROZEN_TARGETS


def _new_calibration_family(args: tuple, kwargs: dict) -> bool:
    family = kwargs.get("family", args[0] if args else "iv")
    return family in ("pt", "est")


#: Unrecorded calls a replay may answer with None instead of a miss, because None is
#: exactly what production returns for them until the owner promotes something: the
#: self-learning calibration families (pt, est) added 2026-10-03, which every fixture
#: recorded before that date never asked for. Anything else unrecorded is still a miss.
INERT_UNRECORDED: dict[str, Callable[[tuple, dict], bool]] = {
    "src.memory.calibration.active_version": _new_calibration_family,
}

#: Positional argument indexes that must never enter a replay key or a
#: fixture. ``_fmp_get(path, params, api_key, uncap)`` takes the key
#: POSITIONALLY at index 2 — filtering only the ``api_key`` keyword let a live
#: key be written into tests/fixtures/golden/BN4_SI/raw/calls.json, which is
#: not gitignored. Redaction is therefore positional per target, and
#: :func:`scrub_secrets` sweeps the whole document as a second line of defence.
SECRET_POSITIONAL_ARGS: dict[str, frozenset[int]] = {
    FMP_TARGET: frozenset({2}),
}

#: Keyword names dropped from every replay key.
SECRET_KWARGS: frozenset[str] = frozenset({"api_key", "apikey", "key", "token"})

#: Env vars whose values are secrets and must not survive into a fixture.
SECRET_ENV_VARS: tuple[str, ...] = (
    "FMP_API_KEY", "FRED_API_KEY", "GEMINI_API_KEY", "ANTHROPIC_API_KEY",
    "DEEP_RESEARCH_API_KEY", "DEEPSEEK_API_KEY", "TAVILY_API_KEY",
    "DATABASE_URL", "SMTP_PASS", "EDINET_API_KEY",
)

#: Stand-in written in place of a redacted secret.
REDACTED = "<redacted>"

#: Repo root. ``golden_capture`` lives at ``src/memory/``, so parents[2].
PROJECT_ROOT = Path(__file__).resolve().parents[2]

#: Dotenv files this project keeps secrets in.
#:
#: ``.env.local`` is the LIVE one (20 keys). ``.env`` is older and holds a
#: 3-key subset — crucially it has NO ``FMP_API_KEY``, which is the key that
#: actually leaked into ``BN4_SI/raw/calls.json`` once. So a caller that does a
#: bare ``load_dotenv()`` finds ``.env`` first, arms 3 of the 9 names above,
#: and the sweep goes blind to exactly the credential with a history.
#: ``app/frontend/.env.local`` carries no name from the list, but is read so
#: that adding one there later does not silently reopen the hole.
SECRET_DOTENV_FILES: tuple[str, ...] = (
    ".env", ".env.local", "app/frontend/.env.local",
)

#: Shortest value treated as a real secret rather than a placeholder.
MIN_SECRET_LEN = 8


# ── Target resolution ────────────────────────────────────────────────────────

def resolve(target: str) -> tuple[Any, str]:
    """Split ``pkg.mod.attr`` into (module_object, attribute_name)."""
    mod_name, _, attr = target.rpartition(".")
    if not mod_name:
        raise ValueError(f"target must be a dotted path: {target!r}")
    import importlib
    return importlib.import_module(mod_name), attr


def _key_args(target: str, args: tuple, kwargs: dict) -> list:
    """Normalise call arguments into a JSON-stable list.

    Secret positions are replaced with a placeholder rather than dropped, so
    the argument SHAPE stays visible in a key and two calls that differ only
    by key still collide (which is correct — they fetch the same resource).

    Objects that are not natively serialisable fall back to their repr, which
    is stable for the pydantic models and dicts the engine passes here.
    """
    secret_positions = SECRET_POSITIONAL_ARGS.get(target, frozenset())
    out: list = []
    for i, a in enumerate(args):
        out.append(REDACTED if i in secret_positions else _norm(a))
    for k in sorted(kwargs):
        if k.lower() in SECRET_KWARGS:
            out.append([k, REDACTED])
            continue
        out.append([k, _norm(kwargs[k])])
    return out


def _norm(v: Any) -> Any:
    if v is None or isinstance(v, (bool, int, float, str)):
        return v
    if isinstance(v, dict):
        return {str(k): _norm(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_norm(x) for x in v]
    return repr(v)


def make_key(target: str, args: tuple, kwargs: dict) -> str:
    payload = [target, _key_args(target, args, kwargs)]
    return json.dumps(payload, sort_keys=True, default=repr)


def _dotenv_secrets(root: Path | None = None) -> dict[str, set[str]]:
    """Every :data:`SECRET_ENV_VARS` value written in the project's dotenv files.

    PARSED, not loaded: reading the files directly means the sweep is armed
    even in a process that never imported dotenv, and it never mutates
    ``os.environ`` as a side effect of a security check. Returns names mapped
    to every value seen for them, because more than one file can name the same
    var with a different value and both must be scrubbed.
    """
    root = root or PROJECT_ROOT
    found: dict[str, set[str]] = {}
    for rel in SECRET_DOTENV_FILES:
        try:
            text = (root / rel).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            name, _, val = line.partition("=")
            name = name.strip()
            if name not in SECRET_ENV_VARS:
                continue
            val = val.strip().strip('"').strip("'")
            if len(val) >= MIN_SECRET_LEN:
                found.setdefault(name, set()).add(val)
    return found


def unarmed_secret_vars(root: Path | None = None) -> list[str]:
    """Names of secrets that exist on disk but are absent from ``os.environ``.

    Diagnostics only, and names only — never a value. A record pass that
    reports a non-empty list is running with an environment that does not match
    the files, which is how a caller ends up scrubbing against a smaller set of
    credentials than the project actually holds.
    """
    on_disk = _dotenv_secrets(root)
    out: list[str] = []
    for name, vals in on_disk.items():
        env_val = os.environ.get(name) or ""
        if env_val not in vals:
            out.append(name)
    return sorted(out)


def known_secrets(root: Path | None = None) -> set[str]:
    """Live secret values that must never be written into a fixture.

    The union of the environment and the project's dotenv files. A fixture is
    committed test data, so a leaked key is a credential in git history —
    positional redaction stops the known argument slots, and this sweep catches
    anything that arrived inside a response body or an echoed request URL.

    Reading the files as well as the environment is the point. An env-only
    version of this function is armed by whatever the caller happened to load,
    and ``assert_no_secrets`` returns ``[]`` when it is handed an empty set — so
    an under-armed gate reports CLEAN, which is indistinguishable from a
    genuinely clean fixture. ``scripts/record_golden_fixtures.py`` does load
    ``.env.local`` explicitly (L47-48), so the record pass was never blind; but
    the gate should not depend on a caller 140 lines away remembering to.
    """
    out: set[str] = set()
    for var in SECRET_ENV_VARS:
        val = os.environ.get(var)
        if val and len(val) >= MIN_SECRET_LEN:
            out.add(val)
    for vals in _dotenv_secrets(root).values():
        out |= vals
    return out


def scrub_secrets(obj: Any, secrets: set[str] | None = None) -> Any:
    """Recursively replace any known secret value with :data:`REDACTED`.

    Also matches secrets embedded in longer strings (a request URL carrying
    ``apikey=...``, a libpq DSN with a password), which is how a key would
    survive a naive whole-value comparison.
    """
    secrets = known_secrets() if secrets is None else secrets
    if not secrets:
        return obj
    if isinstance(obj, str):
        if obj in secrets:
            return REDACTED
        hit = next((s for s in secrets if s in obj), None)
        return obj.replace(hit, REDACTED) if hit else obj
    if isinstance(obj, dict):
        return {k: scrub_secrets(v, secrets) for k, v in obj.items()}
    if isinstance(obj, list):
        return [scrub_secrets(v, secrets) for v in obj]
    return obj


# ── Recording ────────────────────────────────────────────────────────────────

class Recorder:
    """Installs capturing wrappers over :data:`ALL_TARGETS`.

    Use as a context manager. ``calls`` is the list to serialise into the
    fixture; each entry is ``{key, target, result}`` in call order.
    """

    def __init__(self) -> None:
        self.calls: list[dict] = []
        self._undo: list[Callable[[], None]] = []
        self._lock = threading.Lock()
        #: Targets that were hit. Anything in ALL_TARGETS missing from here
        #: after a run means the engine never called it for that ticker.
        self.hits: dict[str, int] = {}
        #: Snapshot taken at install time, so a key loaded later by an
        #: import-time dotenv cannot slip past the sweep.
        self._secrets = known_secrets()
        #: Set while a FROZEN_TARGET's real implementation is on the stack.
        #: Calls made from inside it are not recorded: on replay the frozen
        #: wrapper returns the recorded value before reaching them, so
        #: recording them would leave a permanent ``unused()`` entry and blind
        #: the drift assertion. (``get_company_industry`` and
        #: ``get_listing_currency`` both fetch ``/stable/profile`` internally;
        #: their return values are what replay serves.)
        self._local = threading.local()

    @property
    def _in_frozen(self) -> bool:
        return getattr(self._local, "in_frozen", False)

    def __enter__(self) -> "Recorder":
        for target in ALL_TARGETS:
            self._install(target)
        return self

    def __exit__(self, *exc) -> None:
        while self._undo:
            self._undo.pop()()

    def _install(self, target: str) -> None:
        module, attr = resolve(target)
        original = getattr(module, attr)
        recorder = self
        is_frozen = target in FROZEN_TARGETS

        def wrapper(*args, **kwargs):
            if is_frozen:
                prev = getattr(recorder._local, "in_frozen", False)
                recorder._local.in_frozen = True
                try:
                    result = original(*args, **kwargs)
                finally:
                    recorder._local.in_frozen = prev
            else:
                result = original(*args, **kwargs)
            key = make_key(target, args, kwargs)
            with recorder._lock:
                if recorder._in_frozen and not is_frozen:
                    return result   # nested under a frozen read; not replayed
                recorder.calls.append({
                    "key": key,
                    "target": target,
                    "result": scrub_secrets(_norm(result), recorder._secrets),
                })
                recorder.hits[target] = recorder.hits.get(target, 0) + 1
            return result

        setattr(module, attr, wrapper)
        self._undo.append(lambda: setattr(module, attr, original))


# ── Replay ───────────────────────────────────────────────────────────────────

class ReplayError(AssertionError):
    """An offline run asked for something the fixture does not contain."""


class Replayer:
    """Serves recorded results; never touches the network or the DB.

    An unrecorded call raises rather than returning None. A silent None would
    let a missing fixture degrade a valuation into a fallback path and still
    "pass", which is exactly the failure mode the golden suite exists to
    catch.

    The raise is best-effort, and the miss list is the real gate: the engine
    wraps most of its optional inputs in ``except Exception`` (``_regional_peer_multiples``
    returns ``{}`` on any failure), so a :class:`ReplayError` raised there is
    swallowed and the run completes on degraded inputs. Every miss is recorded
    on ``self.misses`` regardless, and ``test_golden_valuation`` asserts that
    list is empty — which is what actually caught the first basket's
    cache-warming defect rather than the exception.
    """

    def __init__(self, calls: list[dict]) -> None:
        self._queues: dict[str, list[Any]] = {}
        for entry in calls:
            self._queues.setdefault(entry["key"], []).append(entry["result"])
        self._lock = threading.Lock()
        self._undo: list[Callable[[], None]] = []
        #: Keys served, for the "fixture was never used" assertion.
        self.served: set[str] = set()
        self.misses: list[str] = []

    def __enter__(self) -> "Replayer":
        for target in ALL_TARGETS:
            self._install(target)
        return self

    def __exit__(self, *exc) -> None:
        while self._undo:
            self._undo.pop()()

    def _install(self, target: str) -> None:
        module, attr = resolve(target)
        original = getattr(module, attr)
        replayer = self

        def wrapper(*args, **kwargs):
            key = make_key(target, args, kwargs)
            with replayer._lock:
                queue = replayer._queues.get(key)
                if not queue:
                    inert = INERT_UNRECORDED.get(target)
                    if inert is not None and inert(args, kwargs):
                        return None
                    replayer.misses.append(key)
                    raise ReplayError(
                        f"unrecorded call during golden replay: {target}{_sig(args, kwargs)}\n"
                        f"  key={key[:200]}"
                    )
                replayer.served.add(key)
                # A single recorded value is reused for repeat calls; a
                # multi-value queue is consumed in order.
                return queue[0] if len(queue) == 1 else queue.pop(0)

        setattr(module, attr, wrapper)
        self._undo.append(lambda: setattr(module, attr, original))

    def unused(self) -> list[str]:
        """Recorded keys never asked for — a fixture drifting out of date."""
        return [k for k in self._queues if k not in self.served]


def _sig(args: tuple, kwargs: dict) -> str:
    parts = [repr(a)[:60] for a in args]
    parts += [f"{k}={repr(v)[:40]}" for k, v in sorted(kwargs.items())
              if k != "api_key"]
    return "(" + ", ".join(parts) + ")"


# ── Fixture IO ───────────────────────────────────────────────────────────────

GOLDEN_ROOT = Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "golden"


def fixture_dir(ticker: str) -> Path:
    return GOLDEN_ROOT / ticker.replace(".", "_")


def write_fixture(ticker: str, doc: dict) -> Path:
    """Write ``raw/calls.json`` plus capture metadata.

    The whole document is swept for known secrets on the way out, so a key
    that reached a fixture through a path nobody anticipated still does not
    get committed.
    """
    secrets = known_secrets()
    d = fixture_dir(ticker)
    (d / "raw").mkdir(parents=True, exist_ok=True)
    calls_path = d / "raw" / "calls.json"
    with open(calls_path, "w", encoding="utf-8") as fh:
        json.dump(scrub_secrets(doc["calls"], secrets), fh, indent=1,
                  default=repr, sort_keys=False)
    meta_path = d / "meta.json"
    with open(meta_path, "w", encoding="utf-8") as fh:
        json.dump(scrub_secrets({k: v for k, v in doc.items() if k != "calls"},
                                secrets),
                  fh, indent=2, default=str)
    return calls_path


def write_web_run(ticker: str, doc: dict) -> Path:
    """Persist the archived production row that supplies replay's frozen
    LLM-only inputs. Swept for secrets on the same reasoning."""
    path = fixture_dir(ticker) / "web_run.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(scrub_secrets(doc, known_secrets()), fh, indent=1, default=str)
    return path


def assert_no_secrets(paths: list[Path], *,
                      allow_unarmed: bool = False) -> list[str]:
    """Return every path that still contains a known secret value.

    Run after a record pass. A fixture directory is committed test data and is
    NOT gitignored, so this is the last gate before a credential reaches git
    history.

    Raises rather than returning ``[]`` when it has no secret to compare
    against. An empty comparison set used to short-circuit to a clean report,
    which is exactly wrong for a gate: "I checked nothing" and "I found
    nothing" are different statements, and only the second one is a pass. The
    caller that really is running on a keyless box passes
    ``allow_unarmed=True`` and says so out loud.
    """
    secrets = known_secrets()
    if not secrets:
        if allow_unarmed:
            return []
        on_disk = sorted(_dotenv_secrets())
        raise RuntimeError(
            "assert_no_secrets() has no secret value to compare against, so it "
            "cannot certify these fixtures as clean.\n"
            f"  env vars armed  : 0 of {len(SECRET_ENV_VARS)}\n"
            f"  dotenv files  : {', '.join(SECRET_DOTENV_FILES)}\n"
            f"  names on disk : {on_disk or 'none'}\n"
            "Load the project's dotenv files before recording, or pass "
            "allow_unarmed=True if this environment genuinely holds no keys."
        )
    leaked: list[str] = []
    for p in paths:
        if not p.exists():
            continue
        try:
            text = p.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for s in secrets:
            if s in text:
                leaked.append(f"{p}: contains a live secret value")
                break
    return leaked


def read_fixture(ticker: str) -> tuple[list[dict], dict]:
    d = fixture_dir(ticker)
    with open(d / "raw" / "calls.json", encoding="utf-8") as fh:
        calls = json.load(fh)
    with open(d / "meta.json", encoding="utf-8") as fh:
        meta = json.load(fh)
    return calls, meta


def comps_from_entry(entry: dict) -> dict:
    """The live peer multiples a run resolved, as `get_regional_multiples`
    returned them, plus the comps age. Static/dynamic fields are not comps and
    are left out: replay recomputes those from the tables in code."""
    mu = (entry or {}).get("multiples_used") or {}
    fields = {}
    for f, info in (mu.get("fields") or {}).items():
        if (info or {}).get("basis") in ("industry", "sector") and info.get("value") is not None:
            fields[f] = {k: info.get(k) for k in
                         ("value", "basis", "cohort", "peer_count", "key", "exchange")}
    return {"fields": fields, "comp_age_days": mu.get("comp_age_days")}


def write_comps(ticker: str, comps: dict) -> Path:
    path = fixture_dir(ticker) / "comps.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(comps, fh, indent=1, sort_keys=True)
    return path


def read_comps(ticker: str) -> dict | None:
    path = fixture_dir(ticker) / "comps.json"
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


#: The comps-store readers the engine calls besides get_regional_multiples (curated profile baskets, explicit member
#: baskets, ruled labels, the developer cluster, label members and per-basket field values). Cross-sector audit,
#: 2026-10-10: these read the LOCAL store live during replay, so refreshing it moved four goldens (AAPL, V, BABA,
#: 09988.HK) with no code change. They are now recorded into comps.json["store_calls"] and served from there.
_STORE_READERS = ("profile_basket_multiples", "basket_multiples", "label_multiples_ruled",
                  "developer_cluster_multiples", "label_member_symbols", "basket_field_values",
                  # owner, 2026-12-01 (D-new-5): the memory through-cycle P/E; unrecorded -> {} (the trailing P/E)
                  "through_cycle_pe_basket",
                  # owner, 2026-12-09 (TSLA option (a)): a segment's peer-derived multiple; unrecorded -> {} (unpriced)
                  "label_cohort_multiple")
_LIST_READERS = ("label_member_symbols", "basket_field_values")


def _store_key(fn: str, args: tuple, kwargs: dict) -> str:
    return fn + "|" + json.dumps([list(args), kwargs], sort_keys=True, default=str)


class frozen_comps:
    """Serve a fixture's recorded comps instead of the regional_comps table.

    Without this, replay read the LOCAL store: a local refresh moved every
    fixture's peer multiples (US names flipped from static tables to live
    industry medians) with no code change. A fixture without comps.json
    resolves no live comps at all, which is what a stale store gave it.

    The store readers in _STORE_READERS are served from comps.json["store_calls"]; a call never recorded
    returns the empty result (no basket). GOLDEN_RECORD_STORE_CALLS=1 records them from the live store
    instead and writes them back into the fixture's comps.json on exit (an explicit, reviewed re-record).
    """

    def __init__(self, comps: dict | None, ticker: str | None = None):
        c = comps or {}
        self._comps = c
        self._ticker = ticker
        self._fields = c.get("fields") or {}
        self._age = c.get("comp_age_days")
        self._store = dict(c.get("store_calls") or {})
        self._record = bool(ticker) and os.environ.get("GOLDEN_RECORD_STORE_CALLS", "").strip() in ("1", "true", "yes")
        self._recorded = False

    def __enter__(self):
        from src.data import regional_comps as rc
        self._rc = rc
        self._orig = (rc.get_regional_multiples, rc.latest_refresh_age_days)
        self._orig_store = {fn: getattr(rc, fn) for fn in _STORE_READERS if hasattr(rc, fn)}
        fields, age = self._fields, self._age
        rc.get_regional_multiples = lambda *a, **k: {f: dict(v) for f, v in fields.items()}
        rc.latest_refresh_age_days = lambda *a, **k: age
        for fn, real in self._orig_store.items():
            setattr(rc, fn, self._reader(fn, real))
        # The local credit_ratings table is a store too (owner, 2026-10-08 default for US tickers): a local run
        # outside pytest researches ratings and records them, which then surfaced in replay. A fixture carries
        # no rating record, so replay sees none.
        from src.data import credit_ratings as cr
        self._cr, self._cr_lookup = cr, cr.lookup
        cr.lookup = lambda *a, **k: {}
        return self

    def _reader(self, fn, real):
        store, record = self._store, self._record

        def served(*a, **k):
            key = _store_key(fn, a, k)
            if record:
                out = real(*a, **k)
                store[key] = json.loads(json.dumps(out, default=str))
                self._recorded = True
                return out
            if key in store:
                return json.loads(json.dumps(store[key]))
            return [] if fn in _LIST_READERS else {}
        return served

    def __exit__(self, *exc):
        self._rc.get_regional_multiples, self._rc.latest_refresh_age_days = self._orig
        for fn, real in self._orig_store.items():
            setattr(self._rc, fn, real)
        self._cr.lookup = self._cr_lookup
        if self._recorded and self._ticker:
            write_comps(self._ticker, {**self._comps, "store_calls": self._store})
        return False


def read_web_run(ticker: str) -> dict | None:
    path = fixture_dir(ticker) / "web_run.json"
    if not path.exists():
        return None
    with open(path, encoding="utf-8") as fh:
        return json.load(fh)


def available_tickers() -> list[str]:
    if not GOLDEN_ROOT.exists():
        return []
    out = []
    for p in sorted(GOLDEN_ROOT.iterdir()):
        if p.is_dir() and (p / "raw" / "calls.json").exists():
            out.append(p.name)
    return out


# ── Hermetic environment ─────────────────────────────────────────────────────

#: Env vars that must be pinned so a replay is reproducible on any machine.
#: ASSUMPTION_STEWARD gates a DB read; EARNINGS_ASSUMPTIONS gates the R1
#: guidance path; VALUATION_CALIBRATION_DISABLED would short-circuit the
#: calibration seam the fixture records.
PINNED_ENV = {
    "ASSUMPTION_STEWARD": "true",
    "EARNINGS_ASSUMPTIONS": "true",
    "VALUATION_CALIBRATION_DISABLED": "false",
    # Dynamic multiples are a DB table updated each quarter; a replay reading
    # it would move with the table. Off in replay -- the live path is covered
    # by tests/test_dynamic_multiples_industry.py.
    "DYNAMIC_MULTIPLES_ENABLED": "false",
    # Cross-sector audit E17 (2026-10-10): the HK / SG quote is a call the fixtures recorded before it existed.
    "HKSG_QUOTE_CROSSCHECK": "off",
    # Owner, 2026-11-12: the cycle measure's 15-year income-statement fetch is a call the fixtures recorded before it
    # existed; in replay the measure reads the valuation series.
    "CYCLE_LONG_HISTORY": "off",
    # Owner, 2026-11-25: the firm CAPM's live 10-year Treasury (FRED DGS10) is a call the fixtures hold no record of.
    "CAPM_LIVE_RF": "off",
    # Owner, 2026-11-25 (moat): the ROIC history fetch (FMP key metrics) is a call the fixtures hold no record of.
    "MOAT_HISTORY": "off",
    # Filing value plan P0 (2026-12-01): SEC companyfacts / TDnet XBRL reads are calls the fixtures hold no record
    # of, and a replay must not move with what a filer publishes next. The DCF reads filed facts only from state,
    # which a fixture does not carry, so the reconciliation is `not_run` and the overrides switch stays off.
    "FILING_FACTS": "off",
    "RECONCILE_OVERRIDE": "off",
    # Owner, 2026-12-01 (filing plan P0-4): the TDnet 決算短信 forecast is a download (and a store read) the fixtures
    # hold no record of; no golden name is Japanese, and a replay must not reach the network.
    "TDNET_FORECAST": "off",
    # Owner, 2026-12-02 (HSBC, option B): a bank's filed total income / loan book / tax rate are SEC companyfacts
    # reads the fixtures hold no record of; a replay must not reach the network or move with the next 20-F.
    "BANK_FILED_TOTAL_INCOME": "off",
    # 2026-12-02 (Japan segment feed): the EDINET 有価証券報告書 segment note is a download the fixtures hold no record
    # of. get_segment_footnote is frozen above, so a replay never calls through; the pin is the second lock, and it
    # also routes .T names back to the plain SEC route they had when every fixture was recorded.
    "EDINET_SEGMENTS": "off",
    # Owner, 2026-12-02 (Korean holdcos): a look-through stake recorded as a filed share count is priced on the
    # line's last close, a price read the fixtures hold no record of.
    "HOLDCO_SHARES_HELD_PRICING": "off",
    # Owner, 2026-12-02: accepted holdco template versions live in the database (holdco_template_versions); a replay
    # values the repo templates only, so it cannot move with an approval.
    "HOLDCO_TEMPLATE_OVERLAY": "off",
    # Owner, 2026-12-02: accepted captive-finance input versions live in the database (captive_input_versions); a
    # replay reads the repo input file only.
    "CAPTIVE_INPUT_OVERLAY": "off",
    # Owner, 2026-12-15 (routing learning loop): accepted routes live in the database (routing_overlay_versions); a
    # replay routes on code pins only.
    "ROUTING_OVERLAY": "off",
    # Owner, 2026-12-15 (bank fixes): A-share declared dividends are an FMP dividends read; a replay must not reach the
    # network (no golden name is an A-share).
    "CN_DECLARED_DPS": "off",
    # 2026-12-02 (Japan recommendation 1): the profit-based segment SOTP cross-check reads the segment note and the
    # cross-market comps store; no golden name is in its table, and a replay must not depend on either.
    "SEGMENT_EARNINGS_SOTP": "off",
    # 2026-12-02 (trading houses): the ten-year ROE history behind the justified P/B is a statement fetch the
    # fixtures hold no record of; no golden name is on the profile, and a replay must not reach the network.
    "PB_ROE_LONG_HISTORY": "off",
    # 2026-12-04: the loss-maker valuation path is a valuation change awaiting owner sign-off; the baseline is pinned
    # to the flag's default so a developer shell with it on cannot move a golden.
    "LOSSMAKER_VALUATION": "off",
    "PYTHONUTF8": "1",
}


#: Operator feature flags: every env var with this prefix is cleared in a replay (see pinned_env.__enter__).
FLAG_ENV_PREFIX = "FEATURE_"


class pinned_env:
    """Pin :data:`PINNED_ENV` and make the process strictly offline.

    Every credential in :data:`SECRET_ENV_VARS` is REMOVED, not merely
    defaulted — an unset key is a guarantee, a dummy key is a hope. With no
    ``FMP_API_KEY`` a stray uncaptured request cannot authenticate, and with
    no ``FRED_API_KEY`` the spread cannot be fetched live behind the frozen
    ``get_fred_spread``. ``DATABASE_URL`` goes for the same reason: a replay
    must not be able to reach production Postgres, whose contents move.

    ``FMP_API_KEY`` is then set to a dummy because callers format the key into
    log lines and a missing key changes those code paths.
    """

    def __init__(self) -> None:
        self._undo: list[tuple[str, Any]] = []

    def __enter__(self) -> "pinned_env":
        # 2026-11-28: operator feature flags (FEATURE_*, set per deployment) are CLEARED. The pinned baseline is the
        # engine with every flag at its code default; prod's FEATURE_RESOURCE_HOLDCO_MAP_V2 + _TICKERS rerouted
        # BN4.SI / U96.SI to SOTP / NAV and the nightly canary reported a deliberate setting as unexplained drift.
        # A flag the baseline should run with belongs in PINNED_ENV, where it is the same on every machine.
        for k in [k for k in os.environ if k.startswith(FLAG_ENV_PREFIX) and k not in PINNED_ENV]:
            self._set(k, None)
        for k, v in PINNED_ENV.items():
            self._set(k, v)
        for k in SECRET_ENV_VARS:
            self._set(k, None)
        self._set("FMP_API_KEY", "golden-replay-no-network")
        # 2026-09-26: the review-gated inputs store keeps its acceptances in the
        # run-archive sqlite. A developer's local acceptance (BABA's Gemini SOTP
        # that day) changed what the engine did inside a golden replay. Inside
        # the replay every review reads PENDING: the fixture is the engine on
        # its recorded inputs, never on whatever the developer has accepted.
        # (Pinning an EMPTY archive instead was tried and rejected: the comps
        # and dynamic-multiples tables live in the same file, and emptying them
        # moved 09988.HK from 119.82 to 103.54 against its own recording.)
        from src.data import industry_inputs as _ii
        self._review_undo = _ii.review_for
        _ii.review_for = lambda ticker, kind, e, *, overlay=False: {
            "status": "pending", "reviewer": None, "reviewed_at": None, "stale": False}
        return self

    def __exit__(self, *exc) -> None:
        for k, old in reversed(self._undo):
            if old is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = old
        try:
            from src.data import industry_inputs as _ii
            _ii.review_for = self._review_undo
        except Exception:                                  # noqa: BLE001
            pass

    def _set(self, key: str, value: str | None) -> None:
        self._undo.append((key, os.environ.get(key)))
        if value is None:
            os.environ.pop(key, None)
        else:
            os.environ[key] = value
