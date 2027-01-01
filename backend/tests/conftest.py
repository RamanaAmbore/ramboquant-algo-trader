"""
Shared test fixtures for RamboQuant backend tests.

Provides:
  - AsyncTestClient for Litestar routes (with DB init bypassed)
  - Demo and admin request mocking
  - Singleton cleanup (Connections, SimDriver, PaperEngine)
  - Database session isolation
"""

import collections
import os
import sys
import pytest
import pytest_asyncio
from unittest.mock import MagicMock, AsyncMock, patch
from litestar.testing import AsyncTestClient

from backend.tests import network_guard

network_guard.install()  # before any backend import

from backend.shared.helpers.singleton_base import SingletonBase

# Mark pytest as running so any code that checks can skip DB init
os.environ['PYTEST_RUNNING'] = '1'

# Cross-process state files (circuit-breaker state, login cool-offs, failover
# cool-off, token locks) default to /tmp/ramboq_*. Tests must neither read what
# a previous/concurrent run (or this machine's real services) left there nor
# leave state for the next run, so point them at a per-session temp dir BEFORE
# any backend module is imported (several load their file at import time).
import atexit
import shutil
import tempfile

if "RAMBOQ_STATE_DIR" not in os.environ:
    _STATE_TMP = tempfile.mkdtemp(prefix="ramboq_test_state_")
    os.environ["RAMBOQ_STATE_DIR"] = _STATE_TMP
    atexit.register(shutil.rmtree, _STATE_TMP, ignore_errors=True)


def pytest_collection_modifyitems(config, items):
    """Order-independence probe (test infrastructure only).

    `RAMBOQ_TEST_SHUFFLE=<seed>` reorders test MODULES with that seed
    (tests inside a module keep their relative order, so class/module
    fixtures stay valid). Unset = collection order, unchanged. Run the full
    suite under two seeds and compare pass counts to prove independence.
    """
    seed = os.environ.get("RAMBOQ_TEST_SHUFFLE")
    if not seed:
        return
    import random
    by_mod: dict = {}
    for it in items:
        by_mod.setdefault(it.module.__name__ if it.module else "", []).append(it)
    mods = list(by_mod)
    random.Random(seed).shuffle(mods)
    items[:] = [it for m in mods for it in by_mod[m]]


@pytest.fixture(autouse=True)
def _no_network_access():
    """Fail a test that tried to leave the machine, even if it swallowed the refusal."""
    network_guard.REFUSED.clear()
    yield
    if network_guard.REFUSED:
        pytest.fail(f"test tried to connect off this machine: {network_guard.REFUSED[:3]}")


# Hosts the code under test reaches for on its own (broker logins, instrument
# and holiday feeds). They answer as unreachable before a socket is opened.
_OFFLINE_HOSTS = ("zerodha.com", "kite.trade", "dhan.co", "groww.in", "nseindia.com")


@pytest.fixture(autouse=True)
def _external_hosts_offline(monkeypatch):
    """A test that mocks `requests` or `urlopen` itself overrides this."""
    import urllib.error
    import urllib.request
    import requests
    real_request, real_urlopen = requests.Session.request, urllib.request.urlopen
    fx = "backend.shared.helpers.fx_rates"

    def request(self, method, url, *a, **k):
        if any(h in str(url) for h in _OFFLINE_HOSTS):
            network_guard.record_blocked(str(url))
            raise requests.ConnectionError("offline in tests")
        return real_request(self, method, url, *a, **k)

    def urlopen(req, *a, **k):
        url = getattr(req, "full_url", req)
        if any(h in str(url) for h in _OFFLINE_HOSTS) or (
                fx in sys.modules and url == sys.modules[fx]._FX_ENDPOINT):
            network_guard.record_blocked(str(url))
            raise urllib.error.URLError("offline in tests")
        return real_urlopen(req, *a, **k)

    monkeypatch.setattr(requests.Session, "request", request)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    dhan = sys.modules.get("backend.brokers.adapters.dhan")
    if dhan is not None:  # binds the name at import
        monkeypatch.setattr(dhan, "urlopen", urlopen)


def pytest_terminal_summary(terminalreporter):
    if network_guard.BLOCKED:
        terminalreporter.section("calls to offline hosts (blocked, not failed)")
        for line in sorted(set(network_guard.BLOCKED)):
            terminalreporter.write_line(line)


def _no_conn_service():
    raise OSError("conn service is offline in tests")


@pytest.fixture(autouse=True)
def _conn_service_offline(request, monkeypatch):
    """The tick reader's tests forward to the conn service over its socket."""
    if request.module.__name__.endswith("test_mmap_reader"):
        monkeypatch.setattr("backend.brokers.client.sync._get_client", _no_conn_service)


@pytest.fixture(autouse=True)
def _schedule_load_not_attempted():
    """#142: an attempted but empty schedule load blocks order gates; the flag is
    per process, so one test's refresh must not block the next test's gate."""
    from backend.api.helpers import exchange_clock
    exchange_clock._load_attempted = False
    yield


@pytest.fixture(autouse=True)
def _pnl_cli_session_roll_gate_off(request, monkeypatch):
    """The CLI P&L syncs refuse to start before the 08:00 session roll (GAP-22), which
    would make every script test depend on the wall clock; the gate's own tests unset this."""
    if request.module.__name__.endswith("test_pnl_cli_session_roll_2026_12_24"):
        monkeypatch.delenv("PNL_SYNC_SKIP_SESSION_ROLL_GATE", raising=False)
    else:
        monkeypatch.setenv("PNL_SYNC_SKIP_SESSION_ROLL_GATE", "1")
    yield


@pytest.fixture(autouse=True)
def _release_gate_open_by_default(request, monkeypatch):
    """`release_held_order` refuses while the row's exchange is closed (GAP-15), which
    would make every release test depend on the wall clock. Pin it open; the gate's
    own tests (test_order_release_gate_2026_12_24.py) exercise the real function."""
    if request.module.__name__.endswith("test_order_release_gate_2026_12_24"):
        yield
        return
    from unittest.mock import AsyncMock
    monkeypatch.setattr("backend.api.algo.order_release.closed_exchange_reason",
                        AsyncMock(return_value=None))
    yield


@pytest.fixture(autouse=True)
def _isolate_funds_persist(tmp_path, monkeypatch):
    """The last-good funds file (helpers/funds_persist.py) must never leak between
    tests: a cold-cache test would otherwise be primed by an earlier test's fetch."""
    from backend.api.helpers import funds_persist
    monkeypatch.setattr(funds_persist, "FUNDS_STATE_PATH", str(tmp_path / "funds_last_good.json"))
    yield


@pytest.fixture(autouse=True)
def _isolate_kite_console_sync_lock(tmp_path, monkeypatch):
    """`scripts.kite_console_pnl_sync.main()` takes a REAL flock on a fixed
    /tmp path and keeps the fd in a module global for the process. Without
    isolation, one test's main() call (or a concurrent pytest run / the real
    nightly job) makes every later main() return EX_TEMPFAIL (75). Point
    each test at its own lock file and a clean fd slot."""
    m = sys.modules.get("scripts.kite_console_pnl_sync")
    if m is None:
        yield
        return
    monkeypatch.setattr(m, "_SINGLE_INSTANCE_LOCK_PATH", str(tmp_path / "console_sync.lock"))
    monkeypatch.setattr(m, "_single_instance_fd", None)
    yield
    fd = getattr(m, "_single_instance_fd", None)
    if fd is not None:
        try:
            fd.close()
        except Exception:
            pass


# (module, attribute) pairs of process-global mutable state that individual
# tests are known to mutate without restoring. Restored after EVERY test so
# the suite is order-independent. Only modules already imported are touched
# (no import side effects). Add a pair here when a polluter is found.
_GUARDED_MODULE_STATE = [
    ("backend.shared.helpers.utils", "_REGISTRY"),                    # account mask registry
    ("backend.api.background_tasks.session_cycle", "_snapshot_fired_today"),
    # options route spot / chain caches (spot-resolution + close-db fallback tests)
    ("backend.api.routes.options", "_LAST_KNOWN_SPOT"),
    ("backend.api.routes.options", "_MCX_FUT_CACHE"),
    ("backend.api.routes.options", "_INSTRUMENTS_CACHE"),
    ("backend.api.routes.options", "_LEG_CURVE_CACHE"),
    ("backend.api.routes.options", "_STRATEGY_ANALYTICS_CACHE"),
    ("backend.api.routes.options", "_FIRST_COLD_EMPTY"),
    ("backend.api.routes.options", "_CHAIN_SYM_CACHE"),
    ("backend.api.routes.options", "_CHAIN_QUOTES_CLOSED_CACHE"),
    # quote route token-map / closed-hours warm / log-throttle state
    ("backend.api.routes.quote", "_TOKEN_MAP_CACHE"),
    ("backend.api.routes.quote", "_spark_empty_last_log"),
    ("backend.api.routes.quote", "_spark_db_only_last_log"),
    ("backend.api.routes.quote", "_closed_hours_warm_signatures"),
    ("backend.api.routes.quote", "_closed_hours_warm_failed_until"),
    ("backend.api.routes.quote", "_closed_hours_warm_day"),
    ("backend.api.routes.quote", "_SINGLE_QUOTE_SUBSCRIBED"),
    # broker_apis last-good caches / holiday + special-session caches
    ("backend.brokers.broker_apis", "_LAST_GOOD_QUOTE"),
    ("backend.brokers.broker_apis", "_LAST_GOOD_LTP"),
    ("backend.brokers.broker_apis", "_LKG_FRAME_BY_ACCT"),
    ("backend.brokers.broker_apis", "_HOLIDAY_CACHE"),
    ("backend.brokers.broker_apis", "_SPECIAL_SESSION_CACHE"),
    # response / log throttles
    ("backend.api.helpers.snapshot_gate", "_last_response_by_route"),
    ("backend.api.helpers.self_heal_log", "_SELF_HEAL_LOG_TS"),
    ("backend.api.helpers.ltp_patch", "_ltp_gap_last"),
    ("backend.api.cache", "_store"),
    # broker registry / chase / broker_apis process-global bookkeeping
    ("backend.brokers.registry", "_RATE_LIMIT_COOLOFF"),
    ("backend.brokers.registry", "_REMOTE_BROKER_ID_CACHE"),
    ("backend.api.algo.chase", "_KILLED_ORDER_IDS"),
    ("backend.api.algo.chase", "_KILLED_ALGO_ORDER_IDS"),
    ("backend.api.algo.chase", "_CH_PRE_FILL_NET_QTY"),
    ("backend.api.algo.chase", "_CHASE_POSITION_LOCKS"),
    ("backend.api.algo.chase", "_INSTRUMENT_INDEX"),
    ("backend.api.algo.chase", "_INSTRUMENT_INDEX_FOR"),
    ("backend.brokers.broker_apis", "_FETCH_HEALTH"),
    ("backend.brokers.broker_apis", "_breaker_open_history"),
    ("backend.brokers.broker_apis", "_dhan_next_poll"),
    ("backend.brokers.broker_apis", "_dhan_margins_next_poll"),
    ("backend.brokers.broker_apis", "_dhan_poll_priority_cache"),
    ("backend.brokers.broker_apis", "_breaker_optin_cache"),
    ("backend.brokers.broker_apis", "_downgrade_cooloff_until"),
    ("backend.brokers.broker_apis", "_positions_ssot_refresh_at"),
    ("backend.brokers.broker_apis", "_holdings_ssot_refresh_at"),
    ("backend.brokers.broker_apis", "_margins_ssot_refresh_at"),
    ("backend.brokers.broker_apis", "_ACCOUNT_ORDER_CACHE"),
    ("backend.brokers.broker_apis", "_ACCOUNT_ORDER_CACHE_AT"),
    ("backend.brokers.broker_apis", "_last_session_ok_event_at"),
    ("backend.api.algo.agent_engine", "_V2_LATCH"),
    ("backend.api.algo.agent_engine", "_V2_LAST_RESET_DATE"),
    ("backend.api.algo.alert_routing", "_WARNED_COMBOS"),
    # last Gemini failure class: a leaked "quota_exhausted" makes the next
    # daily-content cycle think today's quota is already spent (1 attempt, no retry)
    ("backend.shared.helpers.genai_api", "_LAST_FAILURE"),
    # nav account -> broker-id cross-reference, connections module overrides
    ("backend.api.algo.nav", "_DB_BROKER_IDS"),
    ("backend.brokers.connections", "_GROWW_PATCHED"),
    ("backend.brokers.connections", "_TOKEN_CACHE_PATH"),
    ("backend.brokers.connections", "_IPV6_FAMILY_OVERRIDE"),
    ("backend.brokers.connections", "_GROWW_SOURCE_IP_OVERRIDE"),
    ("backend.brokers.connections", "_FALLBACK_TOKEN_CACHE"),
    ("backend.brokers.connections", "_env_path"),
    # per-fill trade log poll state (open->closed sweep flag, unresolved-order grace, warn throttle)
    ("backend.api.background_tasks.trade_fill_poll", "_POLL_STATE"),
    ("backend.api.background_tasks.trade_fill_poll", "_FAIL_WARNED"),
    ("backend.api.algo.trade_fills", "_UNRESOLVED_FIRST_SEEN"),
    ("backend.api.algo.trade_fills", "_UNREGISTERED_WARNED"),
]


# State that must also START EMPTY for every test: several modules call
# `register_accounts([...])` at import/collection time, so whether
# `mask_account("DH3747")` is masked by registry or by scalar fallback would
# depend on which test ran first. Tests that need a registry set it up in
# their own fixture (the dhan/console pnl modules already do).
_RESET_AT_START = {("backend.shared.helpers.utils", "_REGISTRY")}


_SSOT_FNS: list = []
_SSOT_SCAN_AT = [0]


def _ssot_wrapped_functions() -> list:
    """Every `@ssot_fetch`-wrapped callable in the loaded backend modules.
    Each keeps a process-global `_result_cache` ("sequential fast-path") that
    survives between tests; rescanned only when new modules were imported."""
    n = len(sys.modules)
    if n != _SSOT_SCAN_AT[0]:
        _SSOT_SCAN_AT[0] = n
        seen, found = set(), []
        for name, m in list(sys.modules.items()):
            if not name.startswith("backend.") or m is None:
                continue
            for v in list(vars(m).values()):
                if callable(v) and isinstance(getattr(v, "_result_cache", None), dict) \
                        and id(v) not in seen:
                    seen.add(id(v))
                    found.append(v)
        _SSOT_FNS[:] = found
    return _SSOT_FNS


@pytest.fixture(autouse=True)
def _restore_ssot_result_caches():
    """Undo any `@ssot_fetch` result cached during a test (e.g. the day's
    token map or raw broker frames) so it cannot answer a later test."""
    snaps = {id(f._result_cache): (f._result_cache, dict(f._result_cache))
             for f in _ssot_wrapped_functions()}
    yield
    for cache, snap in snaps.values():
        cache.clear()
        cache.update(snap)
    # Functions first imported DURING the test started with an empty cache.
    for f in _ssot_wrapped_functions():
        if id(f._result_cache) not in snaps:
            f._result_cache.clear()


@pytest.fixture(autouse=True)
def _reset_market_data_broker_ctx():
    """`registry._MDB_CTX` is a ContextVar set by `get_market_data_broker()`
    in whatever context first calls it. Set from a sync test it leaks into
    every later test's context; clear it before and after each test."""
    reg = sys.modules.get("backend.brokers.registry")
    ctx = getattr(reg, "_MDB_CTX", None)
    if ctx is not None:
        ctx.set(None)
    yield
    if ctx is not None:
        ctx.set(None)


@pytest.fixture(autouse=True)
def _restore_exchange_schedule_cache():
    """`exchange_clock._CACHE` is a module global that some tests assign
    directly or rebind via `_force_refresh()` and never restore. A populated
    leftover makes a later `patch.dict(ec._CACHE, ...)` raise on exit and
    leaves the schedule empty for the next test (#221). Restore the schedule
    globals after every test."""
    from backend.api.helpers import exchange_clock as ec
    saved = ec._CACHE, ec._cache_loaded_at, ec._load_attempted
    yield
    ec._CACHE, ec._cache_loaded_at, ec._load_attempted = saved


def _snapshot_container(obj):
    if isinstance(obj, (dict, set)):
        return obj.copy()
    if isinstance(obj, (list, collections.deque)):
        return list(obj)
    return None


def _restore_container(obj, snap) -> None:
    obj.clear()
    if isinstance(obj, (dict, set)):
        obj.update(snap)
    else:
        obj.extend(snap)


@pytest.fixture(autouse=True)
def _restore_guarded_module_state():
    saved = []
    for mod_name, attr in _GUARDED_MODULE_STATE:
        m = sys.modules.get(mod_name)
        if m is None or not hasattr(m, attr):
            continue
        obj = getattr(m, attr)
        saved.append((m, attr, obj, _snapshot_container(obj)))
        if (mod_name, attr) in _RESET_AT_START:
            setattr(m, attr, type(obj)())
    yield
    for m, attr, obj, snap in saved:
        setattr(m, attr, obj)            # undo a rebind (identity)
        if snap is not None:
            _restore_container(obj, snap)    # undo in-place mutation (contents)


@pytest.fixture(autouse=True)
def _alert_transport_opt_in(request, monkeypatch):
    """Set RAMBOQ_ALERT_TRANSPORT_OK=1 only for tests explicitly marked
    `@pytest.mark.alert_transport` — the escape hatch for
    pytest_alert_transport_blocked(). Uses monkeypatch (not a direct
    os.environ assignment) so the override is undone after each test
    and can never leak into later tests in the same session."""
    if request.node.get_closest_marker("alert_transport") is not None:
        monkeypatch.setenv("RAMBOQ_ALERT_TRANSPORT_OK", "1")


@pytest_asyncio.fixture
async def app(request):
    """Get the Litestar app instance for testing.

    Creates a test-mode Litestar app by patching out the DB initialization
    and background task startup. The real app's route handlers are preserved,
    but expensive startup operations are skipped.
    """
    # Create no-op async functions for startup/shutdown tasks
    async def noop():
        pass

    # Patch the imports in app.py BEFORE it's imported (if not already)
    with patch('backend.api.app.init_db', new=noop), \
         patch('backend.api.app._rebuild_broker_connections', new=noop), \
         patch('backend.api.app.bg_startup', new=noop), \
         patch('backend.api.app.bg_shutdown', new=noop):

        # Import the app (will use the patched functions)
        from backend.api.app import app as litestar_app

        # Additionally patch the app's on_startup/on_shutdown to be empty
        # in case the patch above didn't work
        litestar_app.on_startup = []
        litestar_app.on_shutdown = []

        yield litestar_app


@pytest_asyncio.fixture
async def async_client(app):
    """Async test client for the Litestar app.

    The app's startup handlers have been patched to skip database initialization
    and background tasks. Routes that require DB access should mock the relevant
    session/model methods.
    """
    async with AsyncTestClient(app=app) as client:
        yield client


@pytest.fixture
def reset_singletons():
    """
    Reset all singleton instances before and after a test.
    Call this fixture to wipe Connections, SimDriver, PaperEngine, etc.
    """
    # Clear all singleton instances
    SingletonBase._instances.clear()
    yield
    # Clean up after test
    SingletonBase._instances.clear()


@pytest.fixture(autouse=True)
def _reset_preflight_instruments_cache():
    """R1 test-isolation fix — `run_preflight` now caches
    `broker.instruments(exchange)` behind a real 5s TTL keyed by
    `account:exchange` (see `actions_preflight.py:_preflight_fetch_instruments`).
    Several preflight test modules reuse the same account/exchange
    across test functions with DIFFERENT mocked `instruments()`
    content within the same pytest process; without a per-test purge,
    a later test could observe an earlier test's stale cached dump.
    Narrowly scoped to the `preflight_instr:` key prefix only — does
    NOT do a blanket `_store.clear()`, since other test modules may
    seed `_store["instruments"]` via a module/class-scoped fixture and
    a full wipe could break that."""
    from backend.api import cache as _cache_mod
    _PREFIX = "preflight_instr:"

    def _purge():
        for k in [k for k in _cache_mod._store if k.startswith(_PREFIX)]:
            _cache_mod._store.pop(k, None)
        for k in [k for k in _cache_mod._locks if k.startswith(_PREFIX)]:
            _cache_mod._locks.pop(k, None)

    _purge()
    yield
    _purge()


def _reset_auth_nav_caches_if_loaded() -> None:
    """Reset auth.py's `_NAV_CACHE` / `_NAV_LAST_GOOD` ONLY when that
    module is already imported in this process — never imports it
    ourselves. This autouse fixture runs before/after EVERY test in the
    suite; unconditionally importing `backend.api.routes.auth` here
    would force it (and its own import chain) onto every test module's
    collection, a new import-order dependency this reset doesn't need to
    introduce (the module-level dicts don't exist to leak until
    something else has already imported auth.py)."""
    mod = sys.modules.get("backend.api.routes.auth")
    if mod is None:
        return
    mod._NAV_CACHE.update(ts=0.0, value=None)
    mod._NAV_LAST_GOOD.update(ts=0.0, value=None)


@pytest.fixture(autouse=True)
def _reset_auth_nav_module_caches():
    """`auth.py`'s `_NAV_CACHE` / `_NAV_LAST_GOOD` are module-level state
    (2026-09-27 council audit) — without a global autouse reset, one
    test's populated `_NAV_LAST_GOOD` can leak into ANY later test in the
    same pytest process (not just within one test file) and mask a real
    regression, since freeze-on-understated changes returned VALUES, not
    only the `stale` flag. Reset before AND after every test."""
    _reset_auth_nav_caches_if_loaded()
    yield
    _reset_auth_nav_caches_if_loaded()


@pytest.fixture(autouse=True)
def _reset_nse_holiday_json_memo():
    """`broker_apis._fetch_nse_holiday_master_json()`'s short-TTL memo
    (2026-10-20 fix) is process-global and keyless by design — it exists
    to collapse two real calls MILLISECONDS apart in production, not to
    survive a whole test run. Without a global autouse reset, any test
    anywhere in the suite that mocks `requests.get` for this endpoint
    (several do, across multiple files) can warm the memo, and a
    DIFFERENT test running within the 5s TTL window silently gets the
    FIRST test's stale mocked response instead of exercising its own
    mock — confirmed live: this broke 3 pre-existing tests in
    `test_broker_apis_coverage.py` the first time this memo shipped,
    purely from test execution order. Reset before AND after every test,
    unconditionally — `broker_apis` is already a normal, widely-imported
    module with no special import-order sensitivity to defer for."""
    from backend.brokers import broker_apis
    broker_apis._NSE_HOLIDAY_JSON_MEMO.clear()
    yield
    broker_apis._NSE_HOLIDAY_JSON_MEMO.clear()


@pytest.fixture(autouse=True)
def _reset_quote_batch_cache():
    """`quote.py:_get_cached_batch_quote`'s 2s TTL `get_or_fetch` cache
    (keyed `"quote_batch:" + sha1(sorted broker keys)`) is the same bug
    class as `_NSE_HOLIDAY_JSON_MEMO` above — process-global, keyed only
    on the symbol set, with no test-scoped reset. Two DIFFERENT test
    modules independently exercising `batch_quote`'s open-market path for
    the same symbol (e.g. "NSE:RELIANCE") within the 2s TTL window can
    silently observe each other's mocked broker response instead of their
    own, purely from pytest's execution order/speed on a given run —
    reproduced deterministically in this repo's own test run: an
    unrelated fix elsewhere (correcting two mismatched `patch()` targets)
    nudged `test_batch_quote_non_virtual_passthrough`'s timing into this
    exact collision with `test_batch_quote_open_calls_broker`, confirmed
    by code inspection of `_get_cached_batch_quote`'s cache-key logic (not
    independently verified against an unmodified baseline run — stash/
    worktree verification was unavailable in that session). Narrowly
    scoped to the `quote_batch:` prefix only, matching the
    `preflight_instr:` precedent above — never a blanket `_store.clear()`."""
    from backend.api import cache as _cache_mod
    _PREFIX = "quote_batch:"

    def _purge():
        for k in [k for k in _cache_mod._store if k.startswith(_PREFIX)]:
            _cache_mod._store.pop(k, None)
        for k in [k for k in _cache_mod._locks if k.startswith(_PREFIX)]:
            _cache_mod._locks.pop(k, None)

    _purge()
    yield
    _purge()


@pytest.fixture(autouse=True)
def _reset_kite_known_instruments():
    """`kite._KNOWN_INSTRUMENTS/_KNOWN_EXCHANGES` back the server-side
    "unknown instrument" gate (2026-12-15). They are process-global and never
    shrink in production, so tests that rebuild the lot index would otherwise
    leak a "loaded" index into unrelated order-route tests that patch only
    `get_lot_size` (which would then see an unlisted symbol -> 400)."""
    try:
        from backend.brokers.adapters import kite as _k
        _k._KNOWN_INSTRUMENTS.clear()
        _k._KNOWN_EXCHANGES.clear()
    except Exception:
        pass
    yield


@pytest.fixture(autouse=True)
def _reset_mcx_instrument_indexes():
    """`derivatives._instrument_index()` / `_mcx_futures_by_root_index()`
    (2026-11-28, the MCX option→future resolver unification) cache by
    `id(items)`, bounded to 2 entries each — the same convention as the
    REAL, long-lived, TTL-backed instruments cache this is meant to sit
    behind. `id()` is only unique for an object's LIFETIME: across many
    short-lived `MagicMock`/`SimpleNamespace`-based fixture lists in a
    single pytest process, CPython can and does reuse a freed list's
    memory address for a brand-new one — confirmed live via a
    reproduced cross-file failure (`test_mcx_bimonthly_option_
    underlying_spot_key.py` run together with `test_expiry_close_
    release_part_c.py`) where a later test's `items` fixture got a
    STALE index built for an earlier, already-collected test's fixture
    that happened to land at the same id.

    Both cache functions now store `(items, index)` and only honour a
    hit when `entry[0] is items` — a reused id degrades to a clean
    rebuild instead of a silently wrong answer, which is the real
    correctness fix (this resolver sits on the real-money MCX netting
    path). That identity check does NOT make this reset redundant: a
    test can still observe a slower rebuild (not a wrong answer) if the
    bound-2 dict happens to hold an unrelated entry, and keeping this
    reset matches the same hygiene precedent as the `preflight_instr:`/
    `quote_batch:`/NSE-holiday-memo resets above. Reset before AND
    after every test."""
    from backend.api.algo import derivatives as deriv
    deriv._INSTRUMENT_INDEX_BY_ID.clear()
    deriv._MCX_FUT_BY_ROOT_INDEX_BY_ID.clear()
    yield
    deriv._INSTRUMENT_INDEX_BY_ID.clear()
    deriv._MCX_FUT_BY_ROOT_INDEX_BY_ID.clear()


@pytest.fixture(autouse=True)
def _reset_close_time_for_exchange_cache():
    """`date_time_utils.close_time_for_exchange()`'s `_CLOSE_TIME_CACHE`
    (P3-4, 2026-11-27) is the same bug class as `_NSE_HOLIDAY_JSON_MEMO`
    / the quote-batch cache above — process-global, keyed on (exchange,
    date) with no test-scoped reset. A test that patches
    `market_segments` config or `mcx_non_agri_close_time()` for a given
    (exchange, date) pair and asserts a resolved close time would
    otherwise silently read back a DIFFERENT, earlier test's cached
    value for that exact same pair. Reset before AND after every test."""
    from backend.shared.helpers.date_time_utils import clear_close_time_cache
    clear_close_time_cache()
    yield
    clear_close_time_cache()


@pytest.fixture
def stub_kite_connection():
    """
    Create a stub KiteConnection-like object with minimal attributes
    needed by the broker code paths. Returns a dict mapping account
    ID to the stub so tests can patch Connections().conn.

    `spec=KiteConnection` makes the mock satisfy `isinstance(c,
    KiteConnection)` checks — the postback HMAC handler filters
    candidates to Kite-only connections by class, so a plain MagicMock
    would be silently skipped (sig_valid stays False → 401).
    """
    from backend.brokers.connections import KiteConnection
    stub = MagicMock(spec=KiteConnection)
    stub._api_secret = "test_secret_123"
    stub.api_secret = "test_secret_123"   # mirrors the public property on KiteConnection
    stub.get_kite_conn = MagicMock(return_value=MagicMock())
    return {"ZG0790": stub}


@pytest.fixture
def stub_connections(reset_singletons, stub_kite_connection):
    """
    Patch the Connections singleton with stub KiteConnections.
    Tests can use this to avoid hitting real Kite API.
    """
    from backend.brokers.connections import Connections
    conn = Connections()
    conn.conn = stub_kite_connection
    return conn




@pytest.fixture(autouse=True)
def _reset_quote_gateway_state():
    """Drop the quote gateway's in-flight/last-good maps so one test's quote
    can never answer (cached-first / stale-served) a later test."""
    from backend.api.helpers import quote_gateway
    quote_gateway.reset_for_tests()
    yield
    quote_gateway.reset_for_tests()


_CONTENT_WINDOW_MODULES = {
    "test_market_news_shared_generation", "test_market_outlook", "test_news_daily_reset",
}


@pytest.fixture(autouse=True)
def freeze_clock_inside_content_window(request):
    """The daily content cycle only runs 05:30-08:00 IST; for the content
    test modules pin the clock inside that window (real date) so they pass
    at any hour."""
    if request.module.__name__.rsplit(".", 1)[-1] not in _CONTENT_WINDOW_MODULES:
        yield
        return
    from unittest.mock import patch as _p
    from backend.api.background_tasks import market_content as _mc
    from backend.shared.helpers.date_time_utils import timestamp_indian as _real
    _now = _real().replace(hour=6, minute=0, second=0, microsecond=0)
    with _p.object(_mc, "timestamp_indian", return_value=_now):
        yield


@pytest.fixture
def stub_deploy_branch():
    """Pin both deploy_branch signals (`<target>.config` and the resolver's
    `_RESOLVED_DEPLOY_BRANCH`, #107) with one call: `stub_deploy_branch(mp, mod, "main")`."""
    def _stub(mp, target, branch):
        mp.setattr(target, "config", {"deploy_branch": branch})
        mp.setattr("backend.shared.helpers.utils._RESOLVED_DEPLOY_BRANCH", branch)
    return _stub


@pytest.fixture(autouse=True)
def _order_confirmation_sources(request, monkeypatch):
    """The order routes ask for confirmation after reading earlier orders and a
    live quote; neither exists here, so both answer "nothing to confirm".
    `@pytest.mark.real_order_confirm` keeps the real reads."""
    if request.node.get_closest_marker("real_order_confirm"):
        return
    from backend.api.routes import orders_confirm

    async def _nothing(*_a, **_k):
        return None

    monkeypatch.setattr(orders_confirm, "_previous_order", _nothing)
    monkeypatch.setattr(orders_confirm, "spread_warning", _nothing)


@pytest.fixture(autouse=True)
def _no_position_read_before_orders(monkeypatch):
    """Order placement notes the position first (#198); no broker exists here.
    Tests of that module keep the real function by holding their own reference."""
    from backend.api.algo import fill_baseline

    async def _nothing(*_a, **_k):
        return None

    monkeypatch.setattr(fill_baseline, "note_before_order", _nothing)
    fill_baseline._BEFORE.clear()


@pytest.fixture(autouse=True)
def _reset_rejection_breaker():
    """The order rejection breaker is a module global (#192); no test inherits another's."""
    import sys
    yield
    helpers = sys.modules.get("backend.api.routes.orders_helpers")
    if helpers is not None:
        helpers._REJECTION_TRACKER.clear()


# Recovery tests with no database row or broker book behind them: the last row
# re-read and the unsaved-order lookup (#212) are answered "nothing there".
# test_chase_recovery_outside_cancel_212.py covers both for real.
_NO_RECOVERY_LOOKUPS = (
    "test_chase_fill_accounting",
    "test_expiry_d3_held_row_keeps_close_2026_12_26",
    "test_f1_halt_blocks_release_and_chase_recovery",
    "test_g1_halt_blocks_chase_released",
    "test_g2_stuck_open_pre_resume_check",
    "test_p1_1_halt_deferred_chase_verify_close",
)


@pytest.fixture(autouse=True)
def _recovery_lookups_offline(request, monkeypatch):
    if request.module.__name__.rsplit(".", 1)[-1] in _NO_RECOVERY_LOOKUPS:
        from backend.api.algo import chase_recovery_guard as guard
        monkeypatch.setattr(guard, "overtaken", AsyncMock(return_value=False))
        monkeypatch.setattr(guard, "unsaved_order", AsyncMock(return_value=""))
        monkeypatch.setattr(guard, "resume_unsaved", AsyncMock(return_value=False))
        # their rows carry no id only to skip the broker read
        monkeypatch.setattr(guard, "never_sent", lambda row: False)


@pytest.fixture
def position_free():
    """#224: the position gate reports every contract free. For tests of other
    behaviour that run a close / place / release path with no order table."""
    from unittest.mock import AsyncMock, patch
    with patch("backend.api.algo.order_inflight.position_busy",
               new=AsyncMock(return_value=None)):
        yield


_NO_ORDER_TABLE = {
    "test_action_handlers_schema_fixes",
    "test_actions",
    "test_actions_live_runtime_error_account_masking",
    "test_actions_notify",
    "test_agent_close_guards",
    "test_chase_caller_consistency_2026_10_23",
    "test_chase_close_index",
    "test_exit_tp_short_option_90_sprint4",
    "test_expiry_close_batch_hold_alert_2026_11_28",
    "test_f1_halt_blocks_release_and_chase_recovery",
    "test_g1_halt_blocks_chase_released",
    "test_hedge_leg_actions",
    "test_live_close_broker_resolve",
    "test_order_hold_repeated_rejection_release",
    "test_order_release",
    "test_order_release_chase_level_persistence",
    "test_order_release_close_intent_reverify",
    "test_profit_hold_223",
    "test_sprint1_autoclose_foundation",
}


@pytest.fixture(autouse=True)
def _position_free_without_order_table(request):
    if request.module.__name__.rsplit(".", 1)[-1] in _NO_ORDER_TABLE:
        request.getfixturevalue("position_free")
