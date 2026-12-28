"""Conn-service lifecycle hooks, startup preload/drift checks and watchdog tunables.

Moved verbatim out of app.py (facade split, no behaviour change).
"""
from __future__ import annotations

from litestar import Litestar
import asyncio
import logging

logger = logging.getLogger('backend.brokers.service.app')


async def _start_conn_event_queue(app: Litestar) -> None:
    """Start the broker-connection event queue on conn_service boot.

    Must run before _init_connections_on_startup so any login events
    emitted during rebuild_from_db are captured rather than silently
    dropped (the queue's _task guard in _emit_conn_event rejects
    writes before the task is live).
    """
    from backend.brokers.service.conn_events import broker_conn_event_queue
    await broker_conn_event_queue.start()
    logger.info("conn_service: broker_conn_event_queue started")


def _origin_hook(request) -> None:
    from backend.shared.helpers.log_store import ORIGIN_BRANCH
    ORIGIN_BRANCH.set(request.headers.get("X-Ramboq-Branch") or "unknown")


async def _start_log_store(app: Litestar) -> None:
    from backend.shared.helpers import log_store
    await log_store.start("conn")


async def _start_settings_sync(app: Litestar) -> None:
    """Load the DB settings into this process and keep them current: saves made in
    the API process reach the ticker and broker knobs within one reload (#147)."""
    from backend.shared.helpers import settings, settings_live
    from backend.shared.helpers.tasks import spawn_retained
    try:
        await settings.reload_cache()
    except Exception as e:  # noqa: BLE001 - boot on YAML defaults, the loop retries
        logger.warning("conn_service: settings load failed: %s", e)
    app.state.settings_sync = spawn_retained(settings_live.reload_forever(), name="conn-settings-reload")


async def _stop_log_store(app: Litestar) -> None:
    from backend.shared.helpers import log_store
    await log_store.stop()


async def _stop_conn_event_queue(app: Litestar) -> None:
    """Flush and stop the broker-connection event queue on shutdown."""
    from backend.brokers.service.conn_events import broker_conn_event_queue
    await broker_conn_event_queue.stop()
    logger.info("conn_service: broker_conn_event_queue stopped")


def _watchdog_threshold() -> int:
    """Unhealthy-cycle threshold before a failover swap is attempted.
    Read each iteration so /admin/settings edits take effect without restart.
    Minimum 1: 0 would swap on every cycle including transient blips.
    """
    from backend.shared.helpers.settings import get_int
    return max(1, get_int("kite_ticker.unhealthy_threshold", 2))


def _watchdog_cooldown_s() -> float:
    """Minimum seconds between consecutive account swaps."""
    from backend.shared.helpers.settings import get_int
    return float(max(30, get_int("kite_ticker.swap_cooldown_seconds", 300)))


def _watchdog_slowed_interval_s() -> float:
    """Watchdog sleep cadence when all accounts are exhausted."""
    from backend.shared.helpers.settings import get_int
    return float(max(30, get_int("kite_ticker.all_down_watchdog_seconds", 60)))


def _prewarm_force_stale_kite_token(conn, account: str, now_ist) -> bool:
    """Drop a Kite token minted before today's 06:00 IST expiry so the
    following `get_kite_conn(test_conn=True)` really re-mints instead of
    trusting a profile() probe. Returns True when the token was cleared.
    Self-limiting: once the re-mint succeeds `_conn_created_at` is after
    06:00 so later 60s ticks in the window clear nothing."""
    from backend.brokers.connections import _save_cached_token
    cutoff = now_ist.replace(hour=6, minute=0, second=0, microsecond=0)
    created = getattr(conn, "_conn_created_at", None)
    if created is not None and created >= cutoff:
        return False
    conn._access_token = None
    try:
        _save_cached_token(account, "")
    except Exception:
        logger.warning("[PREWARM] %s: failed to clear cached token", account, exc_info=True)
    return True


async def _preload_db_lkg_on_startup(app: Litestar) -> None:
    """Preload the DB-backed last-known-good (LKG) cache on conn_service
    boot — the exact same `background.py:_preload_db_lkg_cache()` the main
    API process already runs once at the start of `_task_performance`.

    Why conn_service needs this too: `_stale_substitute_frame`
    (broker_apis.py) short-circuits a breaker-OPEN / unhealthy-account
    fetch to the in-memory LKG first, then this DB-backed tier as a
    cold-restart fallback. Every account's in-memory LKG starts empty
    after ANY process restart — including conn_service's own, which
    owns every broker session and is the process this preload matters
    most for. Without it, a routine conn_service restart (deploy) makes
    every account look "never fetched before" until its first live
    fetch succeeds, maximizing exposure to the worst-case empty-response
    path a concurrent staleness-signal fix elsewhere addresses.

    Reuses the main API's own function rather than re-querying
    `daily_book` here — one query shape, one place to fix it. Wrapped
    in try/except, same as `_task_performance`'s own call site: this is
    a best-effort preload and must never block conn_service startup.
    """
    from backend.api.background import _preload_db_lkg_cache

    log = logger
    try:
        await _preload_db_lkg_cache()
    except Exception as e:
        log.warning("conn_service: DB-LKG preload failed (non-fatal): %s", e)


async def _check_credential_drift_on_startup(app: Litestar) -> None:
    """One-shot startup check: warn when `secrets.yaml` and the
    `broker_accounts` DB table disagree on a credential for an account
    that already has a DB row. Detection only — never auto-overwrites
    either side. See the 2026-11-20 ZJ6294 incident
    (`backend/brokers/credential_drift_check.py`'s own module docstring
    for the full background).

    The actual comparison logic lives in `credential_drift_check.py`,
    not here, so it's covered by the `backend/brokers/` pytest + CC
    gates (this file's startup-hook wiring is excluded from both —
    see CLAUDE.md "Test Coverage Rules"). This hook is just the
    lazy-import + top-level try/except wrapper, matching
    `_preload_db_lkg_on_startup`'s own best-effort shape: a failure
    here must never block conn_service startup.
    """
    from backend.brokers.credential_drift_check import run_credential_drift_check

    log = logger
    try:
        await run_credential_drift_check()
    except Exception as e:
        log.warning("conn_service: credential drift check failed (non-fatal): %s", e)
