"""ticker_watchdog: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
import time as _time
from typing import Optional
from backend.brokers.client import is_cutover_on
from backend.shared.helpers.date_time_utils import timestamp_indian, is_market_open
from backend.api.background_tasks.market_status import (
    _fetch_special_sessions_safe,
    _get_segments,
    _yaml_segment_for_gate,
)
from backend.api.background_tasks.session_cycle import (
    _ticker_calendar_refresh_idle_status,
    ticker_connected_today,
)
from backend.api.background_tasks._common import logger


# ── Ticker watchdog ──────────────────────────────────────────────────────
#
# Failover for the KiteTicker WebSocket. Runs every 30s. If the ticker is
# started but has been disconnected for > FAILOVER_THRESHOLD seconds, picks
# the next eligible Kite account (historical_data_enabled = True, not the
# currently-bound account, not in a 5-min do-not-retry cool-off) and
# restarts the ticker against it. Previously-subscribed tokens carry over.
# When the failed account recovers + its cool-off expires, we don't bounce
# back automatically — the new account stays primary until ITS WebSocket
# breaks. Operator can force a re-assign by adjusting the
# connections.sparkline_account setting + restarting.
# Per-incident alert state for _task_ticker_watchdog.  Lives in-memory only —
# a process restart is itself a recovery event so resetting is correct.
_ticker_alert_state: dict = {
    "alert_active":    False,  # True while we are in a "no eligible account" incident
    "last_alerted_at": 0.0,   # unix ts of the most recent Telegram ping
    "incident_start":  0.0,   # unix ts when the current incident began
}


async def _watchdog_deferred_recycle() -> None:
    """Execute HARD-mode deferred ticker recycle if the flag is pending."""
    try:
        from backend.api.persistence.runtime_state import consume_ticker_reset_pending
        from backend.brokers.kite_ticker import get_ticker as _get_ticker
        if consume_ticker_reset_pending():
            try:
                _get_ticker().recycle()
                logger.info("ticker watchdog: ran deferred HARD-mode recycle")
            except Exception as e:
                logger.warning(f"ticker watchdog: deferred HARD-mode recycle failed: {e}")
    except Exception as e:
        logger.warning(f"ticker watchdog: pending-flag check failed: {e}")


async def _watchdog_check_market_open(
    holiday_cache: dict,
    holiday_year_ref: list,
    fetch_holidays: object,
) -> bool:
    """Refresh holiday cache if needed and return True if any segment is open."""
    now = timestamp_indian().replace(tzinfo=None)
    segments = _get_segments()
    if holiday_year_ref[0] != now.year:
        holiday_cache.clear()
        holiday_year_ref[0] = now.year
    for seg in segments:
        exch = seg['holiday_exchange']
        if exch not in holiday_cache:
            try:
                holiday_cache[exch] = await asyncio.to_thread(fetch_holidays, exch)  # type: ignore[operator]
            except Exception:
                holiday_cache[exch] = set()
    # Pre-fetch special sessions off the event loop before the generator runs.
    special_sessions: dict[str, list] = {}
    for seg in segments:
        exch = seg['holiday_exchange']
        if exch not in special_sessions:
            try:
                special_sessions[exch] = await asyncio.to_thread(
                    _fetch_special_sessions_safe, exch
                )
            except Exception:
                special_sessions[exch] = []
    # 2026-10-20 fix (Defect 2 unification) — thread evening_open_on_holidays=
    # from the real market_segments YAML block (via _yaml_segment_for_gate)
    # through to is_market_open. Previously missing entirely, so an MCX
    # evening session on an equity holiday always read closed regardless
    # of the pre-fetched special_sessions. Deliberately does NOT pass
    # the sessions kwarg — `seg['hours_start']`/`seg['hours_end']` are this gate's
    # own `exchange_schedule`-sourced window (today the recurring default,
    # but a future per-date override row — e.g. a DST-adjusted MCX close,
    # or a Muhurat session — is read from the SAME source); overriding
    # with the YAML's static sessions list would silently discard that
    # per-date accuracy.
    from backend.api.helpers.market_status_resolver import connectivity_verdict
    hits = [connectivity_verdict(s.get('exchanges') or [s['holiday_exchange']], now) for s in segments]
    if True in hits:  # #142: schedule date rows first
        return True
    return any(
        is_market_open(
            now,
            holiday_cache.get(seg['holiday_exchange'], set()),
            seg['hours_start'],
            seg['hours_end'],
            exchange=seg['holiday_exchange'],
            evening_open_on_holidays=bool(
                _yaml_segment_for_gate(seg['holiday_exchange']).get("evening_open_on_holidays", False)
            ),
            special_sessions=special_sessions.get(seg['holiday_exchange'], []),
        )
        for seg, hit in zip(segments, hits) if hit is None
    )


async def _watchdog_handle_recovery(ticker: object, status: dict) -> None:
    """Send a recovery alert when a previously-degraded ticker reconnects.

    2026-11 alert-identity audit fix — the body used to add its own
    "TickerWatchdog{branch_tag} — recovered" title line and a
    "Time: {ts}" line on top of the shared header's own
    "Source: Ticker watchdog" identity + timestamp
    (`_render_deploy_sync`/`format_notification_header()`, called by the
    renderer, never by this producer) — duplicating both. The body now
    carries only the actual message content, matching the established
    `_ds_tick_draft_sweep` precedent (its body also carries no
    branch_tag — verified: `format_notification_header()` itself has no
    branch concept at all; only `dispatch_payload()`'s separate
    rich-alert/summary flow computes one). A non-main branch therefore
    no longer shows a `[branch]` marker on this specific alert, same as
    `draft-sweep-alert` already doesn't — flagged here, not silently
    dropped, in case an operator wants it back as body content later.
    """
    _ticker_alert_state["alert_active"] = False
    now_ts = _time.time()
    duration_min = int((now_ts - _ticker_alert_state["incident_start"]) / 60)
    from backend.shared.helpers.utils import mask_account
    raw_acct = status.get("account", ticker.current_account() or "?")  # type: ignore[union-attr]
    connected_acct = mask_account(raw_acct) if raw_acct and raw_acct != "?" else "?"
    msg = (
        f"Ticker connected on {connected_acct}\n"
        f"Duration of incident: {duration_min} min"
    )
    logger.info(f"ticker watchdog: recovered on {connected_acct} after {duration_min} min")
    try:
        # 2026-10 audit fix: `_alert_route()` (the old config-driven
        # alert dispatcher) was deleted (commit 83dfd346) and this call
        # site was missed. Routed through the log-record + event-agent
        # pipeline (TICKER_RECOVERED_AGENT). Previously had NO try/except
        # at all — a failure here (e.g. a future alert-pipeline change)
        # would have propagated straight into the ticker watchdog loop.
        logger.info(
            "[TICKER-RECOVERED] %s", msg,
            # "alert" added additively (2026-10-25 tag-unification) so
            # TICKER_RECOVERED_AGENT's condition (now tag="alert") matches.
            # 2026-11-06 (operator SSOT instruction) — a literal process
            # name, not a fake-agent lookup: no known trigger.
            extra={"tags": ["broker", "alert"], "alert_event": "ticker_recovered",
                   "title": "Ticker recovered", "body": msg,
                   "source_type": "process", "source_name": "Ticker watchdog"},
        )
    except Exception as _alert_err:
        logger.debug(f"ticker-recovered alert record failed: {_alert_err}")


def _watchdog_select_failover(
    eligible: list,
    current: Optional[str],
    ticker: object,
    failover_cooloff_s: float,
) -> Optional[tuple[str, str, str]]:
    """Return (acct, api_key, access_token) for the next eligible failover account, or None."""
    for b in eligible:
        acct = getattr(b, "account", "") or ""
        if not acct or acct == current:
            continue
        if ticker.is_account_in_failover_cooloff(acct, failover_cooloff_s):  # type: ignore[union-attr]
            continue
        kc = getattr(b, "_conn", None) or getattr(b, "kite", None)
        api_key = getattr(kc, "api_key", None)
        access_token = (
            getattr(kc, "_access_token", None)
            or getattr(kc, "access_token", None)
        )
        if api_key and access_token:
            return (acct, api_key, access_token)
    return None


def _bg_build_degraded_msg(
    ticker: object,
    eligible: list,
    current: Optional[str],
    is_refire: bool,
) -> str:
    """Build the alert body for a ticker-degraded incident.

    2026-11 alert-identity audit fix — this used to add its own
    "TickerWatchdog{branch_tag} — degraded" title line and a
    "Time: {ts}" line on top of the shared header's own
    "Source: Ticker watchdog" identity + timestamp
    (`_render_deploy_sync`/`format_notification_header()`, called by the
    renderer, never by this producer) — duplicating both. The body now
    carries only the actual message content, matching the established
    `_ds_tick_draft_sweep` precedent (its body also carries no
    branch_tag — verified: `format_notification_header()` itself has no
    branch concept at all; only `dispatch_payload()`'s separate
    rich-alert/summary flow computes one). A non-main branch therefore
    no longer shows a `[branch]` marker on this specific alert, same as
    `draft-sweep-alert` already doesn't — flagged here, not silently
    dropped, in case an operator wants it back as body content later.
    """
    from backend.shared.helpers.utils import mask_account
    disconnected_s = ticker.seconds_since_disconnect()  # type: ignore[union-attr]
    acct_list = ", ".join(
        mask_account(b_acct) for b in eligible
        if (b_acct := getattr(b, "account", "") or "")
    ) or "?"
    current_masked = mask_account(current) if current else "?"
    refire_note = " (re-alert)" if is_refire else ""
    return (
        f"Degraded{refire_note}: both Kite accounts in failover cool-off.\n"
        f"Disconnect: {current_masked} → {acct_list} (all blocked)\n"
        f"Sparkline degrading to broker.ltp() polling.\n"
        f"Disconnected for: {disconnected_s:.0f}s"
    )


async def _watchdog_alert_degraded(
    ticker: object,
    eligible: list,
    current: Optional[str],
    alert_refire_s: float,
) -> None:
    """Fire (or re-fire) the degraded alert when all accounts are blocked."""
    now_ts = _time.time()
    should_alert = (
        not _ticker_alert_state["alert_active"]
        or (now_ts - _ticker_alert_state["last_alerted_at"]) > alert_refire_s
    )
    if not should_alert:
        return
    if not _ticker_alert_state["alert_active"]:
        _ticker_alert_state["alert_active"] = True
        _ticker_alert_state["incident_start"] = now_ts
    _ticker_alert_state["last_alerted_at"] = now_ts
    is_refire = _ticker_alert_state["last_alerted_at"] != _ticker_alert_state["incident_start"]
    msg = _bg_build_degraded_msg(ticker, eligible, current, is_refire)
    disconnected_s = ticker.seconds_since_disconnect()  # type: ignore[union-attr]
    logger.warning(
        f"ticker watchdog: no eligible failover account "
        f"(current={current or '?'}, disconnected_s={disconnected_s:.0f}) — "
        f"continuing to wait for primary to recover"
    )
    try:
        # 2026-10 audit fix: `_alert_route()` (the old config-driven
        # alert dispatcher) was deleted (commit 83dfd346) and this call
        # site was missed. Routed through the log-record + event-agent
        # pipeline (TICKER_DEGRADED_AGENT). Previously had NO try/except
        # at all — a failure here would have propagated straight into
        # the ticker watchdog loop.
        logger.warning(
            "[TICKER-DEGRADED] %s", msg,
            # "alert" added additively (2026-10-25 tag-unification) so
            # TICKER_DEGRADED_AGENT's condition (now tag="alert") matches.
            # 2026-11-06 (operator SSOT instruction) — a literal process
            # name, not a fake-agent lookup: no known trigger.
            extra={"tags": ["broker", "alert"], "alert_event": "ticker_degraded",
                   "title": "Ticker degraded", "body": msg,
                   "source_type": "process", "source_name": "Ticker watchdog"},
        )
    except Exception as _alert_err:
        logger.debug(f"ticker-degraded alert record failed: {_alert_err}")


def _bg_watchdog_reset_alert_state() -> None:
    """Clear the ticker-alert incident state when markets are closed."""
    if _ticker_alert_state["alert_active"]:
        _ticker_alert_state["alert_active"] = False
        _ticker_alert_state["incident_start"] = 0.0
        _ticker_alert_state["last_alerted_at"] = 0.0


async def _bg_watchdog_failover_or_alert(
    ticker: object,
    get_brokers,
    failover_cooloff_s: float,
    alert_refire_s: float,
) -> None:
    """Attempt ticker failover; fall back to degraded alert if no account available."""
    try:
        eligible = get_brokers()
    except Exception as e:
        logger.warning(f"ticker watchdog: eligible-broker lookup failed: {e}")
        return
    current = ticker.current_account()  # type: ignore[union-attr]
    next_kc = _watchdog_select_failover(eligible, current, ticker, failover_cooloff_s)
    if not next_kc:
        await _watchdog_alert_degraded(ticker, eligible, current, alert_refire_s)
        return
    acct, api_key, access_token = next_kc
    ok = ticker.restart_with_account(api_key, access_token, acct)  # type: ignore[union-attr]
    if ok:
        logger.info(f"ticker watchdog: failover OK → {acct}")
    else:
        logger.warning(f"ticker watchdog: failover to {acct} did not start")


async def _bg_watchdog_one_cycle(
    get_ticker,
    get_historical_brokers,
    failover_threshold_s: float,
    failover_cooloff_s: float,
    alert_refire_s: float,
) -> None:
    """Single watchdog poll: check ticker health and act if disconnected too long."""
    ticker = get_ticker()
    status = await asyncio.to_thread(ticker.status)
    # Watchdog applies only to a ticker that's STARTED but has
    # been disconnected longer than the threshold. A ticker that
    # never started is the warm task's job to recover.
    if not status.get("started"):
        return
    if status.get("connected"):
        if _ticker_alert_state["alert_active"]:
            await _watchdog_handle_recovery(ticker, status)
        return  # healthy
    if ticker.seconds_since_disconnect() < failover_threshold_s:
        return  # within KiteTicker's own retry window
    await _bg_watchdog_failover_or_alert(
        ticker, get_historical_brokers,
        failover_cooloff_s, alert_refire_s,
    )


async def _watchdog_cutover_heal_loop(get_ticker, interval_s: float) -> None:
    """Conn-service-mode body of ``_task_ticker_watchdog``.

    Every ``interval_s`` seconds, heal the local ``MmapTickReader`` poll
    task via ``check_and_heal()``. Sleeps first (matching the direct-mode
    loop) so startup gets a full interval before the first check. Runs
    until cancelled — never returns on its own, since `_supervised`
    restarts a coroutine that returns with no delay, which would starve
    the event loop and prevent on_startup from completing (port 8000
    never binds).

    Skips the heal while the engine is idle (dev, no active mode picked)
    — ``_start_kite_ticker`` deliberately never calls ``start()`` in that
    state (see its own ``is_engine_idle()`` gate), so a poll task that's
    `None` there is the INTENDED state, not a failure to heal. Without
    this gate, this loop would resurrect a reader the app chose not to
    start, firing a false CRITICAL on every idle dev boot.

    Also skips the heal entirely on a day with no calendar-gated connect
    established yet (2026-10-24, ``ticker_connected_today()`` — a pure
    in-process flag read, zero I/O) — "if you don't have a connection,
    you don't need to test for its health". This is a LOCAL-only
    decision: the real upstream KiteTicker WebSocket in conn-service mode
    lives in `conn_service` (`backend/brokers/service/`), a separate
    process this file does not control and does not gate — the residual
    risk is that conn_service connects on a day this process's own
    calendar verdict reads closed (a genuine calendar/DB disagreement,
    which the fail-safe-to-connect design keeps narrow and bounded to
    days with no real trading anyway). `ticker_connected_today()` flips
    True the instant any of the three connect call sites (app.py startup,
    SessionGuard catch-up, or the main loop's own recheck tick) actually
    connects, so this loop resumes healing within one `interval_s` cycle.
    """
    from backend.shared.helpers.utils import is_engine_idle
    while True:
        try:
            await asyncio.sleep(interval_s)
            if not is_cutover_on():
                return
            if not ticker_connected_today():
                # Status-only calendar refresh (2026-10-24 bug fix) —
                # this loop ticks at all hours, unlike the 08:00-23:30
                # connect ticks, so it's the right place to keep the
                # broker-health `idle` badge accurate on a confirmed
                # non-trading day. Never connects anything — see the
                # function's own docstring.
                try:
                    await _ticker_calendar_refresh_idle_status(timestamp_indian().date())
                except Exception:
                    logger.exception("ticker watchdog: calendar idle-status refresh failed")
                continue
            if is_engine_idle():
                continue
            get_ticker().check_and_heal()
        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("ticker watchdog: mmap heal check failed")


async def _task_ticker_watchdog(state: dict) -> None:
    CHECK_INTERVAL_S    = 30.0   # how often to poll ticker.status()
    # Raised from 60s in BG to absorb one full Twisted reconnect cycle.
    # KiteTicker's internal exponential backoff can reach 60–120s; with
    # the old 60s window, the second watchdog tick could trigger a
    # failover stop() exactly as Twisted was about to reconnect, killing
    # the recovery and pointlessly restarting on a different account.
    FAILOVER_THRESHOLD_S = 90.0  # how long disconnected before we fail over
    FAILOVER_COOLOFF_S  = 300.0  # don't retry a failed account for 5 min
    ALERT_REFIRE_S      = 1800.0  # re-alert after 30 min of sustained degradation

    from backend.brokers.kite_ticker import get_ticker
    from backend.brokers.registry import get_historical_brokers
    from backend.brokers.broker_apis import fetch_holidays

    # Per-watchdog holiday cache keyed by year so off-hours gating doesn't
    # hammer nseindia.com every 30 s. Refreshes naturally at year rollover.
    _wd_holiday_cache: dict = {}
    _wd_holiday_year_ref: list = [None]  # mutable container for year tracking

    # Cutover branch — when KiteTicker lives in conn_service:
    #   • upstream WS health (the real KiteTicker connection to the
    #     broker) is conn_service's job — it has its own watchdog, and
    #     failover-stop / restart-with-account calls on a MmapTickReader
    #     would be no-ops anyway; get_historical_brokers() would also
    #     return the conn_service account list, which would emit false
    #     "degraded" Telegram alerts every 30min during market hours.
    #     None of that is checked here — deliberately not dead code,
    #     just not this process's concern.
    #   • local forwarder health (the MmapTickReader poll task that
    #     tails /dev/shm/ramboq_ticks and republishes to the local SSE
    #     bus) IS this process's concern — nothing else supervises it —
    #     so it IS checked here, every cycle, via check_and_heal().
    if is_cutover_on():
        await _watchdog_cutover_heal_loop(get_ticker, CHECK_INTERVAL_S)
        return

    while True:
        try:
            await asyncio.sleep(CHECK_INTERVAL_S)

            # Calendar-gated skip (2026-10-24) — the very first, cheapest
            # step: a pure in-process flag read, zero I/O, zero broker
            # call. "If you don't have a connection, you don't need to
            # test for its health" — on a day nothing has connected yet
            # (calendar-closed, or simply not yet 08:00), this tick does
            # NO broker/connection-inspection work at all, not even the
            # deferred-recycle consumption or the market-open probe below
            # (which can itself trigger a live `probe_market_active` call
            # via `is_trading_day()` on a calendar-closed day — exactly
            # the broker-check work this skip exists to eliminate).
            # `ticker_connected_today()` flips True the instant a connect
            # actually happens, so this loop resumes real checks within
            # one 30s cycle of that.
            if not ticker_connected_today():
                # Status-only calendar refresh (2026-10-24 bug fix) —
                # keeps the broker-health `idle` badge accurate on a
                # confirmed non-trading day even though this tick
                # otherwise does zero broker/connection-inspection work
                # here (see the comment block above). The verdict
                # lookup itself is DB/config-only (holidays + special
                # sessions), never a live broker call — see
                # `_ticker_calendar_verdict()`'s own docstring — so this
                # does not reintroduce the broker-check work the skip
                # above exists to eliminate. Never connects anything —
                # see `_ticker_calendar_refresh_idle_status()`'s own
                # docstring.
                try:
                    await _ticker_calendar_refresh_idle_status(timestamp_indian().date())
                except Exception:
                    logger.exception("ticker watchdog: calendar idle-status refresh failed")
                continue

            await _watchdog_deferred_recycle()

            from backend.shared.helpers.utils import is_engine_idle
            if is_engine_idle():
                continue

            any_open = await _watchdog_check_market_open(
                _wd_holiday_cache, _wd_holiday_year_ref, fetch_holidays
            )
            if not any_open:
                _bg_watchdog_reset_alert_state()
                continue

            await _bg_watchdog_one_cycle(
                get_ticker, get_historical_brokers,
                FAILOVER_THRESHOLD_S, FAILOVER_COOLOFF_S, ALERT_REFIRE_S,
            )

        except asyncio.CancelledError:
            break
        except Exception:
            logger.exception("ticker watchdog: unexpected error")
