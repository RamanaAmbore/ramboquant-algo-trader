"""session_cycle: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
import time as _time
from datetime import date, datetime, timedelta, time as dtime
from backend.api.helpers import exchange_clock
from backend.api.helpers.exchange_clock import is_trading_day_today
from backend.brokers.client import is_cutover_on
from backend.api.algo.market_cycle_mode import cycle_owns
from backend.shared.helpers.date_time_utils import timestamp_indian, is_trading_day
from backend.shared.helpers.utils import config
from backend.api.background_tasks.broker_fetch import _fetch_settlement_closes
from backend.api.background_tasks._common import _run, logger
from backend.shared.helpers import market_times as _mt


# Per-gate daily dedup sentinel for _snapshot_probe_nse_mcx.
# Ensures each gate fires exactly once per calendar day even if multiple
# 30-second polls land in the ±1 min snapshot_time window.
_snapshot_fired_today: dict[str, "date | None"] = {"NON-MCX": None, "MCX": None}


# Ticker lifecycle sentinels — module scope so _session_guard can seed them
# at startup and _task_daily_snapshot's main loop respects the state without
# re-firing events already handled during startup recovery.
_unsub_nonmcx_done_global:   "date | None" = None  # non-MCX unsub sentinel


_ticker_stop_done_global:    "date | None" = None  # full ticker stop sentinel


async def trigger_close_snapshot(gate: str) -> bool:
    """Fire the daily_book LTP close snapshot for *gate* (e.g. "NON-MCX" or "MCX").

    Called by ``_snapshot_probe_nse_mcx`` when a session's ``snapshot_time``
    matches the current IST minute and the session is a regular trading window
    (not a settlement pass).  Logs the gate label so incidents are traceable.

    Returns ``_snapshot_fire``'s own result — whether the caller's daily dedup
    sentinel should be marked "fired" (see that function's docstring).
    """
    label = f"{gate.lower()}-close"
    logger.info(f"Background: {gate} close-snapshot trigger — firing [{label}]")
    return await _snapshot_fire(label)


async def trigger_settlement_capture(gate: str) -> bool:
    """Fire the BHAV/settlement snapshot pass for *gate*.

    Called by ``_snapshot_probe_nse_mcx`` when the matched session's
    ``session_name`` equals ``"settlement"`` — (legacy named session;
    the former fixed 16:15 / 00:15 passes no longer exist).  The ``market_open=False`` flag ensures ``snapshot_daily_book``
    captures settlement prices even if the time-of-day check would otherwise
    classify the exchange as still active.

    Returns ``_snapshot_fire``'s own result (see that function's docstring).
    """
    label = f"{gate.lower()}-settlement"
    logger.info(f"Background: {gate} settlement trigger — firing [{label}]")
    return await _snapshot_fire(label, market_open=False)


async def _snapshot_probe_nse_mcx() -> None:
    """Fire close-snapshot triggers keyed on the exchange_clock schedule.

    Called every 30 s from ``_task_daily_snapshot``. Delegates trigger detection
    to ``exchange_clock.sessions_with_snapshot_time_now()`` which returns sessions
    whose ``snapshot_time`` matches the current IST minute (±1 min tolerance).
    A per-gate daily dedup sentinel (``_snapshot_fired_today``) ensures each gate
    fires exactly once per calendar day even if multiple 30-second polls land in
    the ±1 min window — but ONLY once it actually succeeds cleanly for every
    account (2026-11-23 fix, see ``_snapshot_fire``'s own docstring). A run with
    per-account errors leaves the sentinel unset so the NEXT 30s tick inside the
    same window retries it, instead of silently never writing that account's
    EOD row for the day.

    Settlement snapshot sessions (session_name == "settlement") are intentionally
    skipped — previous_close is now set at 08:00 IST via fix_daily_book_prev_close
    using broker close_price, which provides the same settlement reference without
    a separate fixed-time snapshot pass.
    """
    from datetime import date as _date
    global _snapshot_fired_today
    from backend.api.algo.expiry_freeze import session_date_of
    today = session_date_of(timestamp_indian())  # GAP-65: session date, not calendar
    sessions = exchange_clock.sessions_with_snapshot_time_now()
    for session in sessions:
        if _snapshot_fired_today.get(session.gate) == today:
            continue  # already fired this gate today
        if session.session_name == "settlement":
            # Settlement snapshot passes removed — prev_close is updated at 08:00 IST
            # via fix_daily_book_prev_close(settlement_map=...). Skip silently.
            logger.debug(
                "Background: %s settlement session at snapshot_time — skipping "
                "(prev_close handled by 08:00 IST fix_daily_book_prev_close)",
                session.gate,
            )
            _snapshot_fired_today[session.gate] = today
        else:
            if await trigger_close_snapshot(session.gate):
                _snapshot_fired_today[session.gate] = today


async def _snapshot_fire(label: str, *, market_open: bool = True) -> bool:
    """Invoke ``snapshot_daily_book`` and log the result summary.

    Returns whether the caller should mark its daily dedup sentinel as
    "fired" (see ``_snapshot_fired_today``):

    - A raised exception (e.g. DB unreachable) is treated like a per-account
      error since GAP-03 (#25): alert-tagged log, retry on the next tick,
      bounded to ``snapshot_failure_alert.MAX_ATTEMPTS`` per label per day
      so a systemic failure cannot storm; the last attempt returns ``True``
      (stop retrying) with a "giving up" alert.
    - A clean run (``result["errors"]`` empty) returns ``True`` — the
      normal case.
    - A run with per-account errors (``result["errors"]`` non-empty, but
      ``snapshot_daily_book`` itself returned normally — e.g. one
      account's broker call threw a connection/server error at MCX close,
      caught per-account inside ``_fetch_account_data``) returns
      ``False``. 2026-11-23 fix (operator: "snapshot refresh ... when
      snapshot is not taken at the end of mcx because of server issue or
      connection issue with specific account") — this used to be
      indistinguishable from the clean case: the sentinel was marked
      "fired" either way, so that one account's EOD row for the day was
      never written and NOTHING ever retried it (not the next 30s tick,
      whose own dedup check saw "already fired"; not the restart
      catch-up path, which checks the identical sentinel). A per-account
      degradation is usually transient — allowing the caller to retry it
      within the same bounded ±1 min snapshot_time window (a handful of
      30s ticks, not an unbounded storm) gives it a real chance to
      self-heal same-night instead of silently staying stale until
      tomorrow.

    Also promotes the errors-present case from INFO to ERROR — logged
    through the generic ``logger.error`` call, ERROR_AGENT's existing
    blanket catch-all picks it up with no new alert wiring, same as
    every other unscoped error in this codebase.
    """
    from backend.api.algo.daily_snapshot import snapshot_daily_book
    from backend.api.algo import snapshot_failure_alert as _sfa

    try:
        result = await snapshot_daily_book(market_open=market_open)
        if result["errors"]:
            logger.error(
                f"Background: daily snapshot [{label}] had per-account "
                f"failures — accounts={result['accounts']} "
                f"h={result['holdings_rows']} p={result['positions_rows']} "
                f"t={result['trades_rows']} errors={result['errors']}"
            )
            return not _sfa.report_failure(label, result["errors"])  # GAP-03
        logger.info(
            f"Background: daily snapshot [{label}] — "
            f"accounts={result['accounts']} "
            f"h={result['holdings_rows']} p={result['positions_rows']} "
            f"t={result['trades_rows']} errors={result['errors']}"
        )
        return True
    except Exception as e:
        logger.error(f"Background: daily snapshot [{label}] failed: {e}")
        # GAP-03: a raised failure retries (bounded) instead of marking the day done.
        return not _sfa.report_failure(label, [str(e)])


async def _snapshot_unsub_nonmcx() -> None:
    """Unsubscribe all non-MCX ticker tokens (called at NON-MCX close + 1 min).

    NSE/BSE close at 15:30; OFS/special sessions end by ~16:15.  Dropping
    the non-MCX subscriptions reduces WebSocket payload volume for the
    evening MCX session.  This is a direct-KiteTicker-mode-only concern
    (the socket/subscription list it trims lives on the real
    ``TickerManager``).  Under ``RAMBOQ_USE_CONN_SERVICE=1`` the ticker
    object is a ``MmapTickReader`` that owns no socket of its own — the
    real subscription list lives in conn_service, so this is an
    intentional no-op here, not a missing-method skip.
    """
    try:
        from backend.brokers.kite_ticker import get_ticker
        _ticker_obj = get_ticker()
        if is_cutover_on():
            logger.debug(
                "Background: unsubscribe_non_mcx — intentional no-op in "
                "conn-service mode (MmapTickReader owns no socket to trim)"
            )
            return
        await _ticker_obj.unsubscribe_non_mcx()
    except Exception as _unsub_exc:
        logger.warning(f"Background: unsubscribe_non_mcx failed: {_unsub_exc}")


def _snapshot_stop_ticker() -> None:
    """Stop the KiteTicker after MCX settlement.

    Fires at MCX close + 1 min (default 23:31 IST, 23:56 IST during the
    US-winter non-agri window — see `_ticker_window_end()`) via
    ``_ds_tick_mcx_stop``; SessionGuard's ``_sg_recover_mcx_close`` can
    also fire it post-midnight in [00:00, 02:00) after a restart that
    missed the original window.

    Frees the Twisted reactor and socket so the 08:00 restart begins from
    a clean state.  This is a direct-KiteTicker-mode-only concern.  Under
    ``RAMBOQ_USE_CONN_SERVICE=1`` the ticker object is a
    ``MmapTickReader`` which owns no socket/reactor of its own (that
    lives in conn_service) — stopping its local poll task here would
    just kill the local tick-forwarder until the 08:00 restart, with no
    corresponding benefit, so this is an intentional no-op in that mode.

    2026-10-28 fix — also clears `_TICKER_CALENDAR_STATE`'s `connected`
    flag right here, in BOTH modes, instead of waiting for the IST
    calendar-date rollover at midnight. Before this fix,
    `ticker_connected_today()` (read by `_task_ticker_watchdog` to
    decide whether to skip broker/connection-inspection work entirely)
    kept reporting `True` for the ~29 minutes between this function's
    23:31 IST stop and the midnight rollover that used to be the only
    thing that could make `st.get("date") == timestamp_indian().date()`
    go False — during that window the ticker is genuinely stopped (by
    this same function), so the watchdog was skipping real checks
    against a connection that no longer exists.
    `get_ticker_calendar_status()` (the `/api/admin/broker-health`
    badge) was never affected by this gap — its own [08:00, window_end)
    clock-window check already reports idle regardless of this field's
    staleness; only `ticker_connected_today()`'s bare date-equality
    check had it. Uses the SAME `_ticker_calendar_mark()` idiom every
    other writer of this state uses — no parallel mechanism.

    2026-11 fix — the recorded `reason` string used to hardcode the
    literal text "23:31 IST" regardless of season. It now reflects the
    REAL resolved stop time for `today` (`_ticker_window_end(today) + 1
    min`, the same arithmetic `_ds_tick_mcx_stop()` itself uses to
    decide WHEN to call this function) — cosmetic only, since the real
    stop trigger was already DST-aware; this fixes only the displayed
    claim about it.
    """
    try:
        from backend.brokers.kite_ticker import get_ticker
        _ticker_obj = get_ticker()
        if is_cutover_on():
            logger.debug(
                "Background: ticker stop — intentional no-op in "
                "conn-service mode (MmapTickReader owns no socket/reactor)"
            )
        else:
            _ticker_obj.stop()
    except Exception as _stop_exc:
        logger.warning(f"Background: ticker stop failed: {_stop_exc}")
    finally:
        try:
            today = timestamp_indian().date()
            try:
                stop_at = (
                    datetime.combine(today, _ticker_window_end(today))
                    + timedelta(minutes=1)
                ).time()
                reason = f"ticker stopped for the night at {stop_at:%H:%M} IST"
            except Exception:
                # Never let a resolver hiccup block the real mark below —
                # degrade to the pre-fix literal text.
                reason = "ticker stopped for the night at 23:31 IST"
            _ticker_calendar_mark(
                today, connected=False, idle=True, reason=reason,
            )
        except Exception as _mark_exc:
            logger.warning(
                f"Background: ticker-calendar stop mark failed: {_mark_exc}"
            )


def _snapshot_restart_ticker() -> None:
    """Restart the KiteTicker at 08:00 IST with the freshly-rotated daily token.

    ``_task_holiday_refresh`` refreshes tokens at 05:30; this restart fires
    well after that so the new ``access_token`` is already in place.
    Under ``RAMBOQ_USE_CONN_SERVICE=1`` the ticker is a ``MmapTickReader``
    with no ``restart`` method — instead of skipping, this actively
    self-heals the local poll task via ``check_and_heal()``. This is a
    second, belt-and-suspenders layer on top of the continuous
    ``_task_ticker_watchdog`` supervision (which already calls
    ``check_and_heal()`` every 30s in conn-service mode) — cheap and
    idempotent, so running it here too costs nothing.

    Defensive ``set_loop()`` call (2026-10-24) — the calendar-gated
    connect (see "Calendar-gated ticker connect" above) can make THIS
    the very first interaction with the ticker singleton for a process
    that booted on a confirmed-closed day: ``_start_kite_ticker()``
    (app.py) — the one call site that normally wires the running loop
    at startup via ``get_ticker().set_loop(...)`` — is skipped entirely
    on such a day. Both ``TickerManager.restart()`` and
    ``MmapTickReader.check_and_heal()``/``start()`` rely on an earlier
    ``set_loop()`` call to wire ``BroadcastBus._loop``; without it,
    ``publish_many()`` silently drops every tick forever
    (``if not self._loop: return``) — the exact "LTP froze while Chg%
    moved" bug class documented in docs/reference/broker-conn.md's "Conn-service tick
    forwarder killed nightly" entry, reachable here via a NEW path.
    Idempotent on both ticker classes — safe to call every time.
    """
    try:
        from backend.brokers.kite_ticker import get_ticker
        from backend.brokers.connections import Connections

        _ticker_obj = get_ticker()
        try:
            import asyncio as _asyncio
            _ticker_obj.set_loop(_asyncio.get_running_loop())
        except Exception as _loop_exc:
            logger.warning(
                "Background: defensive ticker set_loop() failed: %s", _loop_exc,
            )
        if is_cutover_on():
            from backend.shared.helpers.utils import is_engine_idle
            if is_engine_idle():
                logger.debug(
                    "Background: 08:00 restart — skipped check_and_heal "
                    "(engine idle, conn-service mode)"
                )
                return
            _ticker_obj.check_and_heal()
            return
        _conn_map = Connections().conn
        _api_key = _access_token = _restart_account = ""
        for _acct, _conn in _conn_map.items():
            if hasattr(_conn, "kite") and getattr(_conn.kite, "access_token", None):
                _api_key         = _conn.kite.api_key
                _access_token    = _conn.kite.access_token
                _restart_account = _acct
                break
        if _api_key and _access_token:
            _ticker_obj.restart(_api_key, _access_token, _restart_account)
        else:
            logger.warning(
                "Background: 08:00 restart — no live Kite credentials found; "
                "ticker restart skipped"
            )
    except Exception as _restart_exc:
        logger.warning(f"Background: ticker restart failed: {_restart_exc}")


async def _build_settlement_map() -> "dict[tuple[str, str], float]":
    """Fetch broker holdings+positions and return (account, symbol) → prev_close map.

    Used at 08:00 IST to supply settlement prices to fix_daily_book_prev_close.
    Errors from either fetch are logged and skipped; an empty dict is safe (function falls back).
    """
    settlement_map: dict[tuple[str, str], float] = {}

    def _extract(df, update: bool) -> None:
        if df.empty:
            return
        if not {"account", "tradingsymbol", "prev_close"}.issubset(df.columns):
            return
        for row in df.itertuples(index=False):
            acct = str(getattr(row, "account", "") or "")
            sym  = str(getattr(row, "tradingsymbol", "") or "")
            cp   = float(getattr(row, "prev_close", 0) or 0)
            if acct and sym and cp > 0:
                if update:
                    settlement_map[(acct, sym)] = cp
                else:
                    settlement_map.setdefault((acct, sym), cp)

    try:
        (df_h, df_p) = await asyncio.wait_for(_run(_fetch_settlement_closes), timeout=30)
        _extract(df_h, update=True)
        _extract(df_p, update=False)
    except Exception as exc:
        logger.warning("[PREV-CLOSE-FIX] settlement_closes fetch failed: %s", exc)

    return settlement_map


async def _pcf_marker_date() -> "date | None":
    """DB-backed 'did today's prev-close-fix already run' marker.

    Shared by `_sg_recover_close_reset` (startup SessionGuard) and
    `_ds_tick_prev_close_fix` (the main `_task_daily_snapshot` loop's own
    30s tick) so whichever runs first on a given IST calendar day blocks
    the other from re-running later that same day — fixing a confirmed
    live bug: `_sg_recover_close_reset` previously ran unconditionally on
    every restart with `now_t >= 08:00` (no "already ran" check, no upper
    bound), and `fix_daily_book_prev_close`'s settlement-map UPDATE
    unconditionally sets `prev_close = ltp = close_price` for every
    today-dated holdings/positions row — so ANY restart after 08:00
    silently stomped `daily_book.ltp` back to the morning's settlement
    reference price, erasing that day's price movement. The loop's own
    local sentinel (`_prev_close_fix_done`, reset to `None` on every
    restart) could ALSO independently double-fire this same fix via the
    other call site — a single shared DB marker, consulted by both, is
    required; fixing only one leaves the double-fire possible via the
    other."""
    from backend.shared.helpers.settings import get_string
    raw = get_string("task_markers.prev_close_fix_date", "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except Exception:
        return None


async def _pcf_mark_done(today: date) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(
        "task_markers.prev_close_fix_date", today.isoformat(),
        category="task_markers",
        description=(
            "Last IST date fix_daily_book_prev_close's 08:00 new-session "
            "transition ran. Restart-safety marker consulted by both "
            "_sg_recover_close_reset and _ds_tick_prev_close_fix so a "
            "restart after 08:00 never re-runs (and re-stomps "
            "daily_book.ltp) for a day that already completed."
        ),
    )


async def _pcf_transition(today: date) -> None:
    """08:00 new-session prev_close transition: a deliberate no-op (GAP-02, GAP-59).

    The old job rewrote today-dated rows to the broker `close_price`, but no
    today-dated row exists before 08:00 (writes are dated by session_date_of),
    so it never updated anything. The only rows it could reach are the prior
    session's, whose `daily_book.ltp` IS the canonical prev_close; overwriting
    it with Kite's lagging `close_price` would break the close_price/ltp
    invariant. So no broker fetch and no UPDATE happen here; only the
    restart-safety marker is written (there is nothing to fail or retry).
    """
    logger.info(
        "[PREV-CLOSE-FIX] 08:00 transition is a no-op: daily_book.ltp of the "
        "prior session is the canonical prev_close (not rewritten, no broker fetch)"
    )
    await _pcf_mark_done(today)


async def _pcf_eod_already_fired_today(today: date) -> bool:
    """True when EITHER exchange's EOD close snapshot (NON-MCX ~15:45 IST,
    MCX ~23:45 IST) has already fired for *today*'s trading session.

    Restart-safety fix (2026-10-20, follow-up to the task_markers.*
    double-fire fix above): the marker above only ever protected against
    the morning transition RE-running once it had already succeeded —
    it did nothing for the opposite failure mode. If the 08:00 run is
    genuinely MISSED that day (server down through 08:00, or the job
    fails before the marker gets set) and the process restarts LATE —
    specifically AFTER that same day's own EOD snapshot has already
    fired — the catch-up path would still see "marker not set" and run
    `fix_daily_book_prev_close`'s settlement-map UPDATE, which sets
    `ltp = prev_close = close_price` UNCONDITIONALLY for every
    today-dated row. That stomps the EOD snapshot's already-correct,
    later `ltp` back down to the morning's settlement reference price —
    the same class of corruption this whole marker mechanism exists to
    prevent, just reached via a missed-then-late-catchup path instead of
    a duplicate-rerun path.

    Reuses `_snapshot_fired_today` — the SAME DB-backed-at-startup
    sentinel `_preload_snapshot_sentinels()` seeds and `a3a88aac` made
    session-boundary-aware — rather than adding a new signal. Checks
    BOTH gates: once EITHER has posted its EOD snapshot for today, the
    morning transition's entire reason to exist (seed a placeholder
    `ltp`/`prev_close` baseline before intraday polling begins) is moot
    for the whole row set it would touch — the UPDATE has no exchange
    scoping of its own, so a partial skip isn't meaningfully safer than
    skipping entirely.

    Sentinel-coverage gap (closed here): `_preload_snapshot_sentinels()`
    seeds `_snapshot_fired_today` only from `kind = 'positions'` rows,
    but `fix_daily_book_prev_close`'s UPDATE rewrites
    `kind IN ('holdings', 'positions')`. On a day where no account ever
    writes a `positions` row (holdings-only accounts, or every account's
    positions came back confirmed-empty via the `positions_empty`
    marker), the in-memory sentinel would never get seeded even though a
    genuine today-dated HOLDINGS EOD row exists — a late restart would
    then still stomp that holdings `ltp`. Falls back to a direct
    existence check against the UPDATE's own actual target set
    (`date = today AND kind IN ('holdings', 'positions')`) whenever the
    sentinel check alone comes back False, so this can never be fooled
    by the sentinel's narrower seeding source.
    """
    if (
        _snapshot_fired_today.get("NON-MCX") == today
        or _snapshot_fired_today.get("MCX") == today
    ):
        return True
    try:
        from backend.api.database import async_session
        from sqlalchemy import text as _sql
        async with async_session() as session:
            result = await session.execute(_sql(
                "SELECT 1 FROM daily_book "
                "WHERE date = :today AND kind IN ('holdings', 'positions') "
                "LIMIT 1"
            ), {"today": today})
            return result.first() is not None
    except Exception as e:
        logger.warning(
            "_pcf_eod_already_fired_today: fallback existence check "
            "failed — degrading to the pre-this-fix default (treat as "
            "not-yet-fired, let the caller proceed): %s", e,
        )
        return False


async def _sg_recover_close_reset(now: datetime, now_t: dtime) -> None:
    """a. CloseReset: prev_close new-session transition at ≥ 08:00 IST."""
    if now_t < _mt.SESSION_RESET:
        return
    today = now.date()
    if not await _draft_sweep_is_trading_day(today):
        return  # the close reset is the schedule's SSOT: market-open days only (2026-12-27)
    if await _pcf_marker_date() == today:
        logger.info("SessionGuard: CloseReset already ran today — skip (restart-safe)")
        return
    if await _pcf_eod_already_fired_today(today):
        logger.warning(
            "SessionGuard: CloseReset SKIPPED — today's EOD snapshot "
            "already fired; the 08:00 morning transition was missed and "
            "running it now would stomp the fresher EOD ltp back to the "
            "morning settlement price. Marking done without running."
        )
        await _pcf_mark_done(today)
        return
    await _pcf_transition(today)


async def _sg_recover_nonmcx_close(now_t: dtime, today: date) -> None:
    """b. NonMcxClose: non-MCX unsub at ≥ NON-MCX close_time + 1 min."""
    global _unsub_nonmcx_done_global
    from backend.api.helpers.exchange_clock import _effective_gate_rows
    rows = _effective_gate_rows("NON-MCX")
    close_t = rows[0].close_time if rows else None
    if close_t is None:
        return
    thresh = (datetime.combine(today, close_t) + timedelta(minutes=1)).time()
    if now_t < thresh:
        return
    logger.info("SessionGuard: running NonMcxClose (non-MCX unsub)")
    await _snapshot_unsub_nonmcx()
    _unsub_nonmcx_done_global = today


async def _sg_recover_nonmcx_snapshot(non_mcx_rows: list, now_t: dtime, today: date) -> None:
    """c. NonMcxSnapshot: NON-MCX EOD daily_book write."""
    if not non_mcx_rows:
        return
    from backend.api.helpers.exchange_clock import _effective_snapshot_time
    snap_t = _effective_snapshot_time(non_mcx_rows[0])
    if snap_t is None or now_t < snap_t:
        return
    if _snapshot_fired_today.get("NON-MCX") == today:
        return
    logger.info("SessionGuard: running NonMcxSnapshot (NON-MCX EOD write)")
    await _snapshot_fire("nse", market_open=False)
    _snapshot_fired_today["NON-MCX"] = today


def _sg_recover_mcx_close(now_t: dtime, today: date) -> None:
    """d. McxClose: full ticker stop at ≥ MCX close_time + 1 min."""
    global _ticker_stop_done_global
    from backend.api.helpers.exchange_clock import _effective_gate_rows
    rows = _effective_gate_rows("MCX")
    close_t = rows[0].close_time if rows else None
    if close_t is None:
        return
    stop_t = (datetime.combine(today, close_t) + timedelta(minutes=1)).time()
    # 00:30 IST crosses midnight — for times in [00:00, 02:00) treat as post-midnight.
    is_post_midnight = now_t < _mt.POST_MIDNIGHT_GUARD
    stop_date = today - timedelta(days=1) if is_post_midnight else today
    if not (is_post_midnight or now_t >= stop_t):
        return
    if _ticker_stop_done_global == stop_date:
        return
    logger.info("SessionGuard: running McxClose (ticker stop)")
    _snapshot_stop_ticker()
    _ticker_stop_done_global = stop_date


async def _sg_recover_mcx_snapshot(mcx_rows: list, now: datetime, today: date) -> None:
    """e. McxSnapshot: MCX EOD daily_book write.

    `today` here is `sess_today` (session_date_of(now)) per the caller —
    see `_session_guard()`'s own comment on why this one sentinel check
    needs the session-aware date while sibling McxClose/NonMcxClose keep
    using bare calendar `today`.

    2026-11-21 fix — `now` is now the FULL real datetime (was previously
    just its bare `.time()`). MCX's winter non-agri close (23:55 IST)
    derives a close-snapshot trigger (`close_time + 15 min`) that wraps
    to 00:10 THE NEXT CALENDAR DAY. The old bare-time heuristic
    (`now_t >= snap_t or now_t < _mt.POST_MIDNIGHT_GUARD`) could not represent that:
    `now_t >= time(0, 10)` is true at almost ANY time of day (e.g.
    10:00 AM), so a server restart at any point during the winter window
    — not just shortly after the real close — would wrongly fire a
    mid-session "EOD" write. Confirmed empirically before this fix.

    Resolved via `_anchor_snapshot_datetime(today, mcx_rows[0])` —
    anchored to the SESSION's own date (`today`/`sess_today`), rolling
    forward one day only when the derivation itself crosses midnight —
    compared against the real absolute `now`.

    An UPPER bound is also enforced:
    `[anchor_dt, datetime.combine(today + 1 day, time(2, 0)))`. The old
    heuristic's `now_t < _mt.POST_MIDNIGHT_GUARD` term was not only a carve-out for
    a normal post-midnight restart — paired with the `now_t >= snap_t`
    term, it bounded the WHOLE catch-up window to end at 02:00 the day
    after the session (e.g. a restart several days later must NOT
    retroactively fire a now-ancient EOD write). A bare `now >=
    anchor_dt` with no upper bound would silently widen that window to
    UNBOUNDED — e.g. a Tuesday 05:00 restart recovering Monday's
    never-fired sentinel would wrongly fire, something the old code
    never did. The upper bound reproduces the old window exactly for a
    non-wrapping close (`[D 23:45, D+1 02:00)`) and extends it correctly
    for a wrapping one (`[D+1 00:10, D+1 02:00)`), since both share the
    identical `today + 1 day, 02:00` ceiling.
    """
    if not mcx_rows:
        return
    from backend.api.helpers.exchange_clock import _anchor_snapshot_datetime
    anchor_dt = _anchor_snapshot_datetime(today, mcx_rows[0])
    if anchor_dt is None:
        return
    catchup_deadline = datetime.combine(
        today + timedelta(days=1), _mt.POST_MIDNIGHT_GUARD, tzinfo=now.tzinfo,
    )
    in_window = anchor_dt <= now < catchup_deadline
    if not in_window or _snapshot_fired_today.get("MCX") == today:
        return
    logger.info("SessionGuard: running McxSnapshot (MCX EOD write)")
    # 2026-11-23 fix — only mark the sentinel on a clean run (see
    # _snapshot_fire's own docstring). SessionGuard itself only runs once
    # per process start, so this doesn't add a retry loop here directly —
    # but it keeps this sentinel's meaning consistent with
    # _snapshot_probe_nse_mcx's, and a later restart (e.g. the next
    # deploy) will correctly retry a day that never cleanly succeeded
    # instead of silently treating it as done.
    if await _snapshot_fire("mcx", market_open=False):
        _snapshot_fired_today["MCX"] = today


async def _sg_recover_ticker_connect(now_t: dtime, today: date) -> None:
    """f. TickerConnect: cold-start catch-up (2026-10-24, Part 2 item 4) —
    a server starting after 08:00 IST on a calendar-confirmed-open day
    connects the KiteTicker immediately rather than waiting for the next
    in-window 30s tick. Backstop only — `_start_kite_ticker()` (app.py,
    runs earlier in the on_startup chain, any time of day) already
    performs the same calendar-gated connect using the sparkline
    broker's own credential-resolution path; this step re-tries via
    `_snapshot_restart_ticker()`'s DIFFERENT credential path
    (`Connections().conn`, the first live Kite account found) when that
    one deferred (e.g. the sparkline account's token wasn't ready yet).
    `_ticker_restart_done_global` is checked (cheap, no DB) before any
    of this runs, so a successful `_start_kite_ticker()` connect makes
    this step an instant no-op.

    Window upper bound is `_ticker_window_end(today)` (2026-11 DST fix)
    — 23:30 for most of the year, 23:55 during the US-winter non-agri
    window — same resolver `get_ticker_calendar_status()` and
    `_ds_tick_ticker_restart()` already use, so this backstop never
    disagrees with either of them about when the connect window ends.
    """
    if not (_mt.SESSION_RESET <= now_t < _ticker_window_end(today)):
        return
    if _ticker_restart_done_global == today:
        return
    await _ticker_calendar_decide_and_act(
        today, _snapshot_restart_ticker,
        label="SessionGuard cold-start catch-up", throttle=False,
    )


async def _session_guard() -> None:
    """Run at server startup to recover timed events missed during downtime.

    Works without DB persistence — all event functions are idempotent via
    the broker REST API (Kite returns correct settled prices regardless of
    how many times called). Recovers up to five events in time order:

      a. CloseReset     (≥ 08:00 IST) — prev_close new-session transition
      b. NonMcxClose    (≥ NON-MCX close_time) — gate flip + non-MCX unsub
      c. NonMcxSnapshot (≥ NON-MCX effective snapshot_time) — EOD daily_book write
      d. McxClose       (≥ MCX close_time) — gate flip + ticker stop
      e. McxSnapshot    (≥ MCX effective snapshot_time) — EOD daily_book write

    After recovery, checks if today is a market day. If not, returns early.
    If it is, future timed events are left to the _task_daily_snapshot main
    loop (already handles scheduling via exchange_clock + dedup sentinels).

    Module-scope sentinels (_unsub_nonmcx_done_global, _ticker_stop_done_global)
    are seeded here so the main loop does not double-fire events already
    handled during startup.
    """
    from backend.api.helpers.exchange_clock import (
        _is_market_day_today,
        _effective_gate_rows_for_date,
    )
    from backend.shared.helpers.date_time_utils import timestamp_indian

    now = timestamp_indian()
    now_t = now.time()
    today = now.date()
    # Session-boundary-aware date (2026-10-20 fix) — ONLY for the
    # _snapshot_fired_today sentinel checks (NonMcxSnapshot / McxSnapshot
    # below). A restart between 00:00 and 08:00 IST is still inside the
    # PRIOR trading session; comparing against bare calendar `today` here
    # would fail to recognise an already-settled EOD row from that prior
    # session and re-fire onto it. Every OTHER recovery step above/below
    # intentionally keeps using bare `today` — they key off different,
    # unrelated sentinels (_unsub_nonmcx_done_global / _ticker_stop_done_global)
    # that already implement their own post-midnight stop_date adjustment.
    from backend.api.algo.expiry_freeze import session_date_of
    sess_today = session_date_of(now)

    logger.info("SessionGuard: startup recovery — %s IST", now_t.strftime("%H:%M"))

    # Rows governing the SESSION date, not the calendar date (Mon 00:30 =
    # Sunday's session -> no rows; Sat 00:30 = Friday's -> Friday's rows).
    non_mcx_rows = _effective_gate_rows_for_date("NON-MCX", sess_today)
    mcx_rows = _effective_gate_rows_for_date("MCX", sess_today)

    # ── a. CloseReset ──────────────────────────────────────────────────────────
    try:
        await _sg_recover_close_reset(now, now_t)
    except Exception as _exc:
        logger.warning("SessionGuard: CloseReset failed — %s", _exc)

    # ── b. NonMcxClose ─────────────────────────────────────────────────────────
    try:
        await _sg_recover_nonmcx_close(now_t, today)
    except Exception as _exc:
        logger.warning("SessionGuard: NonMcxClose failed — %s", _exc)

    # ── c. NonMcxSnapshot ──────────────────────────────────────────────────────
    try:
        await _sg_recover_nonmcx_snapshot(non_mcx_rows, now_t, sess_today)
    except Exception as _exc:
        logger.warning("SessionGuard: NonMcxSnapshot failed — %s", _exc)

    # ── d. McxClose ────────────────────────────────────────────────────────────
    try:
        _sg_recover_mcx_close(now_t, today)
    except Exception as _exc:
        logger.warning("SessionGuard: McxClose failed — %s", _exc)

    # ── e. McxSnapshot ─────────────────────────────────────────────────────────
    try:
        await _sg_recover_mcx_snapshot(mcx_rows, now, sess_today)
    except Exception as _exc:
        logger.warning("SessionGuard: McxSnapshot failed — %s", _exc)

    # ── f. TickerConnect ───────────────────────────────────────────────────────
    try:
        await _sg_recover_ticker_connect(now_t, today)
    except Exception as _exc:
        logger.warning("SessionGuard: TickerConnect failed — %s", _exc)

    # ── market-day check ───────────────────────────────────────────────────────
    if not _is_market_day_today():
        logger.info("SessionGuard: not a trading day today — no future events scheduled")
        return

    logger.info("SessionGuard: trading day confirmed — future timed events handled by main loop")


def _mcx_eod_close_boundary_ist(sess_date: date) -> "datetime | None":
    """Resolve the absolute IST instant of MCX's real close for the
    trading SESSION dated *sess_date* (never bare today-anchored, unlike
    `_ticker_window_end`'s DB branch — a restart recovering a PRIOR
    session, e.g. at 03:00 IST, must resolve THAT session's own close,
    not today's).

    Prefers the session-date-aware DB resolver
    (`exchange_clock._effective_gate_rows_for_date("MCX", sess_date)`,
    the same mechanism line 4512's `_ds_tick_expiry_devolve_backfill`
    already uses for a session-anchored lookup), falling back to the
    DST-aware `mcx_non_agri_close_time(sess_date)` zoneinfo computation
    (no DB round-trip) when no row governs that date yet. Returns `None`
    only when BOTH paths fail — callers must treat `None` as "boundary
    unknown", never as "boundary is now", and must fail back to their
    own pre-existing (broader) condition rather than silently losing
    sentinel coverage.
    """
    from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE
    try:
        rows = exchange_clock._effective_gate_rows_for_date("MCX", sess_date)
        for row in rows:
            if row.close_time is not None:
                return datetime.combine(sess_date, row.close_time, tzinfo=INDIAN_TIMEZONE)
    except Exception:
        pass
    try:
        from backend.api.algo.derivatives import mcx_non_agri_close_time
        close_t = mcx_non_agri_close_time(sess_date)
        return datetime.combine(sess_date, close_t, tzinfo=INDIAN_TIMEZONE)
    except Exception:
        return None


async def _preload_snapshot_sentinels() -> None:
    """Restore _snapshot_fired_today from daily_book on startup.

    If today's EOD snapshots already exist (written by a prior process run),
    seed the sentinels so SessionGuard skips re-firing them and overwriting
    correct EOD data with stale BHAV values (close_price=0 before 08:00 IST).

    Session-boundary-aware window (2026-10-20 fix, amends the original
    bare-calendar-midnight version) — uses the SAME `session_date_of()`
    08:00 IST boundary convention `snapshot_daily_book`'s own target_date
    default now uses (D1a). A restart between 00:00 and 08:00 IST is
    still inside the PRIOR trading session's window (e.g. MCX's own EOD
    write landed ~23:45 the prior calendar day) — the bare-midnight window
    this replaces would miss that row entirely, leaving the sentinel
    unseeded and letting `_ds_startup_snapshot` / `_sg_recover_mcx_snapshot`
    / `_sg_recover_nonmcx_snapshot` re-fire onto the ALREADY-correct,
    already-settled row, clobbering its `settled` payload flag and `ltp`.

    `has_non_mcx` also counts any `kind='holdings'` row in the window
    (2026-11-05 live-incident fix). NSE/equity is normally carried as
    `holdings`, not intraday `positions` — on a day where every account's
    open `positions` rows happen to be MCX-only, the original query (which
    only ever looked at `kind='positions'`) could never see the real
    15:45 IST NON-MCX settlement write at all. The NON-MCX sentinel then
    stayed unseeded forever that day, so `_ds_startup_snapshot`'s `and`
    gate below never found both sentinels set and fell through to a REAL
    live broker fetch on every single restart between 00:00-08:00 IST —
    writing a fresh `daily_book` batch stamped with the restart's own
    wall-clock `captured_at`, which then outranks (via `MAX(captured_at)`
    per account) the correct frozen overnight settlement row everywhere
    positions/holdings are served. Live-confirmed 2026-11-05: a
    `ramboq_api` restart at 06:41 IST (well inside the 23:31→08:00 closed
    window) re-fired this exact fallback, momentarily serving a
    live-fetched batch instead of the snapshot. Holdings are never MCX,
    so this added signal cannot ever contaminate `has_mcx`.

    P1-A fix (2026-11-29 audit): `has_mcx` used to be satisfied by ANY
    `kind='positions' AND exchange='MCX'` row in the session window —
    including an ordinary mid-session intraday write, not just a real
    EOD close write. A restart landing anywhere between MCX close and
    next-session 08:00 IST would then wrongly seed the MCX sentinel from
    that earlier intraday row, causing every downstream recovery path
    that trusts this sentinel (the probe dedup guard, SessionGuard's
    `_sg_recover_mcx_snapshot`, and `_ds_startup_snapshot`'s own `and`
    gate) to believe the real EOD write already happened — even when the
    actual `<exch>:close`/`close_settled` lifecycle write never
    completed (e.g. the process was killed mid-close-handler, or the
    close transition was never observed across the restart at all).
    `has_mcx` now additionally requires `ltp > 0 AND captured_at >=`
    that SESSION's own resolved MCX close instant (`_mcx_eod_close_boundary_ist`,
    DST-aware via the same `exchange_schedule`/`mcx_non_agri_close_time`
    chain the ticker-stop/idle-badge resolvers already use — never a
    hardcoded time) — a row satisfying that can only be a close-or-later
    write, never an ordinary intraday one. When the boundary itself can't
    be resolved (cold cache, no DB row yet), this fails back to the PRIOR
    (broad) `has_mcx` condition rather than skipping the sentinel
    outright — a non-fatal startup preload must never regress existing
    MCX-sentinel coverage just because a DST-resolver dependency isn't
    warm yet.
    """
    from backend.api.algo.expiry_freeze import session_date_of
    from backend.api.database import async_session
    from sqlalchemy import text as _sql
    from backend.shared.helpers.date_time_utils import timestamp_indian
    from datetime import timedelta

    now = timestamp_indian()
    sess_date = session_date_of(now)
    from backend.shared.helpers.session_anchor import session_anchor
    session_start = session_anchor(now)
    session_end = session_start + timedelta(days=1)
    mcx_close_boundary = _mcx_eod_close_boundary_ist(sess_date)
    from backend.api.background_tasks.snapshot_sentinels import (
        nse_eod_close_boundary_ist, sentinel_conditions,
    )
    non_mcx_cond, mcx_condition, params = sentinel_conditions(
        mcx_close_boundary, nse_eod_close_boundary_ist(sess_date), session_start, session_end,
    )
    try:
        async with async_session() as session:
            result = await session.execute(_sql(f"""
                SELECT
                  bool_or({non_mcx_cond}) AS has_non_mcx,
                  bool_or({mcx_condition}) AS has_mcx
                FROM daily_book
                WHERE captured_at >= :session_start
                  AND captured_at <  :session_end
            """).bindparams(**params))
            row = result.one_or_none()
        if row:
            if row.has_non_mcx:
                _snapshot_fired_today["NON-MCX"] = sess_date
            if row.has_mcx:
                _snapshot_fired_today["MCX"] = sess_date
            logger.info("[STARTUP] snapshot sentinels restored from daily_book: %s", _snapshot_fired_today)
    except Exception as exc:
        logger.warning("[STARTUP] sentinel restore failed (non-fatal): %s", exc)


async def _ds_startup_snapshot(now_ist: datetime) -> None:
    """Fire startup EOD snapshot when markets are closed; skip if open or weekend/holiday.

    Caller MUST NOT return after this — fall through to the while loop so
    _supervised's tight-loop invariant is satisfied (park, don't return).
    """
    from backend.api.algo.expiry_freeze import session_date_of
    # Decide on the SESSION date (08:00-to-08:00 IST, `session_date_of`), never the
    # calendar date: Mon 00:30 belongs to Sunday's session (no live fetch), Sat 00:30
    # to Friday's (missed MCX EOD recovered). Muhurat/override rows are honoured.
    sess_date = session_date_of(now_ist)
    from backend.api.background_tasks.startup_snapshot_guard import schedule_cold
    if await schedule_cold():  # GAP-73: cold schedule would store mid-session prices as EOD
        return
    nse_open = exchange_clock.is_exchange_open("NSE")
    mcx_open = exchange_clock.is_exchange_open("MCX")
    if not is_trading_day_today(sess_date):
        logger.info(
            "Background: skipping startup snapshot — session %s is a "
            "weekend/holiday (existing EOD data serves closed-hours Pulse)",
            sess_date,
        )
        return  # fall-through handled by caller
    if nse_open or mcx_open:
        logger.info(
            "Background: skipping startup daily snapshot — markets open "
            "(NSE=%s, MCX=%s). Settlement passes still fire.", nse_open, mcx_open
        )
        return
    # Skip if both EOD snapshots are already written for this SESSION
    # (sentinels seeded from daily_book by _preload_snapshot_sentinels()
    # with the same session_date_of() convention, so this is restart-safe).
    if _snapshot_fired_today.get("NON-MCX") == sess_date and _snapshot_fired_today.get("MCX") == sess_date:
        logger.info(
            "Background: skipping startup snapshot — EOD snapshots already written "
            "for this session (existing EOD data serves closed-hours positions correctly)"
        )
        return
    # GAP-12: a final (settled) row for a gate also counts as that gate done.
    from backend.api.algo.snapshot_replay_guard import settled_gates
    done = {g for g in ("NON-MCX", "MCX") if _snapshot_fired_today.get(g) == sess_date}
    if done | await settled_gates(sess_date) >= {"NON-MCX", "MCX"}:
        logger.info("Background: skipping startup snapshot — settled EOD rows exist for this session")
        return
    # market_open=False: holiday or off-hours restart — force EOD mode so
    # _is_exchange_open_at's time-of-day check (which has no holiday
    # awareness) cannot suppress ltp capture for Dhan accounts.
    await _snapshot_fire("startup", market_open=False)


async def _ds_tick_prev_close_fix(now: datetime, today: date, done_ref: list) -> None:
    """Fires once per day at session open: update prev_close to new-session baseline.

    done_ref is a mutable [Optional[date]] box so the helper can update the
    sentinel without needing to return a value.

    Also consults the shared DB-backed `_pcf_marker_date()` marker (see its
    docstring) — `_sg_recover_close_reset` (SessionGuard, startup-only) and
    this tick (every 30s, all day) both gate on the SAME marker so whichever
    runs first on a given IST day blocks the other for the rest of that day.
    """
    # Window is dynamic: [nse_open_time, inf); 08:00 default when uncached.
    open_t = exchange_clock.get_nse_open_time()
    if open_t is None or now.time() < open_t or done_ref[0] == today:
        return
    if not await _draft_sweep_is_trading_day(today):
        return  # weekend: get_nse_open_time() falls back to 08:00 there; no reset, no marker
    if await _pcf_marker_date() == today:
        # Already run today via the other call site (SessionGuard at
        # startup, or an earlier tick before a mid-day restart) — just
        # seed the local sentinel so this tick stops re-checking the DB.
        done_ref[0] = today
        return
    if await _pcf_eod_already_fired_today(today):
        # 08:00 was missed entirely and this tick landed AFTER today's own
        # EOD snapshot already fired — running the morning transition now
        # would stomp the fresher EOD ltp back to the morning settlement
        # price. See _pcf_eod_already_fired_today's docstring.
        logger.warning(
            "Background: prev_close new-session transition SKIPPED — "
            "today's EOD snapshot already fired (08:00 run was missed)."
        )
        await _pcf_mark_done(today)
        done_ref[0] = today
        return
    await _pcf_transition(today)
    done_ref[0] = today


async def _ds_tick_nonmcx_unsub(now: datetime, today: date) -> None:
    """Unsubscribe non-MCX tokens once per day at NON-MCX close + 1 min.

    Scheduled 1 minute after NON-MCX close_time (default 15:30 → 15:31).
    Derived from exchange_schedule so date-specific overrides shift the
    time automatically. Seeded by _session_guard at startup so a restart
    after the window does not re-fire.
    """
    global _unsub_nonmcx_done_global
    rows = exchange_clock._effective_gate_rows("NON-MCX")
    close_t = rows[0].close_time if rows else None
    if close_t is None or _unsub_nonmcx_done_global == today:
        return
    thresh = (datetime.combine(today, close_t) + timedelta(minutes=1)).time()
    if now.time() < thresh:
        return
    logger.info(
        "Background: %s IST — unsubscribing non-MCX tokens",
        thresh.strftime("%H:%M"),
    )
    await _snapshot_unsub_nonmcx()
    _unsub_nonmcx_done_global = today


def _ticker_window_end(today: date) -> dtime:
    """Resolve the upper bound of the ticker's daily connectivity window
    for `today` — the moment MCX's real non-agri close makes a further
    connect/restart pointless for the day.

    Prefers the SAME DB-backed source `_ds_tick_mcx_stop()` already uses
    to decide when to actually tear the WebSocket down
    (`exchange_clock._effective_gate_rows("MCX")[0].close_time`), so the
    restart tick / idle badge and the real stop trigger can never
    silently disagree — e.g. the `exchange_schedule` DST sync hasn't run
    yet for `today` while the computed value already reflects it, or a
    date-specific override row exists. Falls back to
    `mcx_non_agri_close_time(today)` (computed directly via `zoneinfo`,
    no DB round-trip) when the cache is empty, no row governs `today`
    (a plain weekend/holiday with no override row), or the governing
    row is a holiday override (`close_time=None`) — covers cold start
    (before the daily sync has ever populated the DB row) and tests
    that never warm the `exchange_clock` cache.

    DST season (US DST active, roughly March-November) resolves to the
    unchanged 23:30 either way, so this is a no-op for most of the year
    — only the winter window (23:55) changes behaviour. See CLAUDE.md's
    "MCX DST-aware non-agri close time" entry.
    """
    try:
        rows = exchange_clock._effective_gate_rows("MCX")
        if rows and rows[0].close_time is not None:
            return rows[0].close_time
    except Exception:
        pass
    try:
        from backend.api.algo.derivatives import mcx_non_agri_close_time
        return mcx_non_agri_close_time(today)
    except Exception:
        # Last-resort fail-safe — never let a resolver hiccup (bad
        # import, zoneinfo failure) crash the background tick loop.
        # Matches the pre-fix literal, so a resolver failure degrades
        # to the pure DST rule rather than raising.
        from backend.shared.helpers.date_time_utils import mcx_dst_rule_close_time
        return mcx_dst_rule_close_time(today)


def _ds_tick_mcx_stop(now: datetime, today: date) -> None:
    """Stop KiteTicker once per day at MCX close + 1 min.

    Scheduled 1 minute after MCX close_time (default 23:30 → 23:31).
    MCX settles around 23:30; stopping 1 min later captures final ticks
    before WebSocket teardown. Post-midnight guard [00:00, 02:00) handles
    the date-rollover case where now_t < MCX close_t but the event is past.
    """
    global _ticker_stop_done_global
    is_post_midnight = now.time() < _mt.POST_MIDNIGHT_GUARD
    stop_date = today - timedelta(days=1) if is_post_midnight else today
    # GAP-52: post-midnight belongs to the previous day's session
    rows = (exchange_clock._effective_gate_rows_for_date("MCX", stop_date) if is_post_midnight else exchange_clock._effective_gate_rows("MCX"))
    close_t = rows[0].close_time if rows else None
    if close_t is None:
        return
    thresh = (datetime.combine(today, close_t) + timedelta(minutes=1)).time()
    if _ticker_stop_done_global == stop_date or not (is_post_midnight or now.time() >= thresh):
        return
    logger.info(
        "Background: %s IST — stopping KiteTicker (post-MCX-settlement)",
        thresh.strftime("%H:%M"),
    )
    _snapshot_stop_ticker()
    _ticker_stop_done_global = stop_date


# ---------------------------------------------------------------------------
# Expiry-devolvement delayed backfill (2026-11-28 live incident) — see
# `daily_snapshot.py:run_expiry_devolve_backfill()`'s own module comment
# for the full incident this exists to catch (an ITM MCX option
# devolving into a future at the broker a few minutes AFTER the main
# EOD close-snapshot already ran, leaving that future's first
# daily_book row missing for the whole next session).
# ---------------------------------------------------------------------------

async def _edb_marker_date() -> "date | None":
    """DB-backed 'did today's expiry-devolve backfill already run'
    marker — same restart-safety pattern as `_pcf_marker_date()` /
    `_msr_marker_date()` above. `done_ref` alone is an in-memory
    `[None]` box reset to `None` on every process restart; without this
    marker, a deploy landing inside the ~30-min-after-MCX-close firing
    window would re-run the backfill scan (and, if the on-disk gap
    somehow reappeared, re-send the alert) every time."""
    from backend.shared.helpers.settings import get_string
    raw = get_string("task_markers.expiry_devolve_backfill_date", "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except Exception:
        return None


async def _edb_mark_done(fire_date: date) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(
        "task_markers.expiry_devolve_backfill_date", fire_date.isoformat(),
        category="task_markers",
        description=(
            "Last IST trading-session date the ~30-min-after-MCX-close "
            "expiry-devolvement daily_book backfill ran. Restart-safety "
            "marker so a process restart inside the firing window never "
            "re-runs the scan for a session that already completed."
        ),
    )


async def _ds_tick_expiry_devolve_backfill(now: datetime, today: date, done_ref: list) -> None:
    """Fires once per day, ~30 minutes after MCX close: delayed re-check
    for an MCX option-devolvement daily_book gap the main EOD snapshot
    missed because the broker hadn't finished processing the
    devolvement yet. See `daily_snapshot.py:run_expiry_devolve_backfill`
    for the real work; this is scheduling only.

    Threshold math is deliberately NOT a bare `.time()` compare like
    `_ds_tick_mcx_stop`'s own +1-minute offset immediately above — MCX
    closes between 23:00 and 23:59 IST, so close_time + 30 minutes
    RELIABLY crosses the IST midnight boundary (unlike a +1-minute
    offset, which never does). Comparing bare times across that
    boundary is the exact "winter wrap" bug class documented in
    CLAUDE.md's "MCX DST-aware non-agri close time" entry — a 23:55
    `now` would read as ">= thresh" against a wrapped `00:00` bare time,
    firing 5 hours early. Anchoring the threshold to a full datetime on
    the SESSION's own calendar day and comparing full datetimes avoids
    this entirely.

    `done_ref` is a mutable `[Optional[date]]` box so the fast in-memory
    path never re-reads the DB marker once it's already fired today;
    `_edb_marker_date()` / `_edb_mark_done()` give the same guarantee
    across a process restart.

    2026-11-28 fix — `session_day` (the trading day this backfill
    belongs to) is now resolved BEFORE the gate-rows lookup, and that
    lookup calls `_effective_gate_rows_for_date("MCX", session_day)`
    instead of the bare, today-anchored `_effective_gate_rows("MCX")`.
    Since close_time + 30 minutes reliably crosses midnight (see above),
    this tick almost always runs on the CALENDAR day AFTER the session
    — e.g. a Friday MCX close is checked just after midnight on
    Saturday. The old `_effective_gate_rows("MCX")` call resolved rows
    for "today" at tick-run time (Saturday), whose Mon-Fri weekday
    filter (or a next-day MCX holiday override) returns `[]` — `close_t`
    then resolved to `None` and the function returned before the
    already-correct `is_post_midnight`/`session_day` adjustment below
    ever mattered, silently skipping the backfill for every Friday MCX
    session (or any session immediately followed by an MCX holiday).
    Same bug class as `_sg_recover_mcx_snapshot()`'s and
    `_run_nav_compute_once()`'s own midnight-wrap fixes (see CLAUDE.md's
    "`exchange_clock.py` weekday/midnight-wrap root cause" entry) —
    resolving a session's own governing rows must always use the
    SESSION's calendar date, never "now"'s real-clock date, once a
    derived post-close trigger crosses midnight.
    """
    # [00:00, 02:00) IST: `now` has already rolled past midnight, so the
    # close we're checking belongs to YESTERDAY's session (same
    # post-midnight catch-up window `_ds_tick_mcx_stop` uses, just
    # applied before building the threshold rather than after). Resolved
    # FIRST, before the gate-rows lookup below, so that lookup always
    # resolves the SESSION's own governing rows rather than "today"'s.
    is_post_midnight = now.time() < _mt.POST_MIDNIGHT_GUARD
    session_day = today - timedelta(days=1) if is_post_midnight else today
    fire_date = session_day
    if done_ref[0] == fire_date:
        return
    rows = exchange_clock._effective_gate_rows_for_date("MCX", session_day)
    close_t = rows[0].close_time if rows else None
    if close_t is None:
        return
    from backend.api.algo.expiry_cycle_offsets import offset_minutes  # #125
    thresh_dt = datetime.combine(session_day, close_t, tzinfo=now.tzinfo) + timedelta(
        minutes=offset_minutes("expiry.devolve_backfill_after_close_min"))
    if now < thresh_dt:
        return
    if await _edb_marker_date() == fire_date:
        # Already ran via an earlier tick before a mid-window restart —
        # just seed the local sentinel so this tick stops re-checking the DB.
        done_ref[0] = fire_date
        return
    # Mark BEFORE running — mirrors `_ds_tick_draft_sweep`'s own rule: a
    # mid-run exception must not retry on every subsequent 30s tick for
    # the rest of the day.
    done_ref[0] = fire_date
    try:
        from backend.api.algo.daily_snapshot import run_expiry_devolve_backfill
        await run_expiry_devolve_backfill()
    except Exception as e:
        logger.error(f"[EXPIRY-DEVOLVE-BACKFILL] tick failed: {e}")
    await _edb_mark_done(fire_date)


# ---------------------------------------------------------------------------
# Calendar-gated ticker connect (2026-10-24) — stop connecting to the
# broker WebSocket at all on a day nothing will trade, while never
# missing a genuinely open day (including a same-day special session
# discovered after the 05:30 calendar refresh). Three call sites share
# this machinery: `_start_kite_ticker()` (app.py, true process startup,
# any time of day), `_sg_recover_ticker_connect()` (SessionGuard
# cold-start catch-up), and `_ds_tick_ticker_restart()` (the main loop's
# own 08:00-23:30 tick, which also serves as the closed-day recheck
# loop). Fail-safe direction, per explicit operator instruction: any
# DB/config uncertainty during the check still connects — a wasted
# connection attempt is far cheaper than missing a real trading day.
# Only a cleanly-resolved CLOSED verdict (every configured segment
# confirms closed, no special-session override) skips the connect.
# ---------------------------------------------------------------------------

_CAL_OPEN = "open"


_CAL_CLOSED = "closed"


_CAL_UNKNOWN = "unknown"


# Throttles the closed-day DB recheck (item 5) — each recheck is a real
# `market_special_sessions` round-trip per configured segment; once
# today has been confirmed closed, re-verify every 5 min rather than
# every 30s tick for the rest of the 08:00-23:30 window.
_TICKER_RECHECK_INTERVAL_S = 300.0


# Shared in-process verdict for TODAY's ticker-connect decision.
#   date       — the IST calendar date this verdict applies to.
#   connected  — True once a connect has actually fired today.
#   idle       — True while today is CONFIRMED closed and nothing has
#                connected — surfaced by get_ticker_calendar_status()
#                as the `idle` broker-health state.
#   reason     — human-readable explanation for the current state.
#   checked_at — unix ts of the last verdict computation (throttle gate).
# Read by: ticker_connected_today() (both _task_ticker_watchdog loops —
# to skip ALL broker/connection-inspection work, not merely to no-op
# gracefully once it has) and get_ticker_calendar_status()
# (GET /api/admin/broker-health).
_TICKER_CALENDAR_STATE: dict = {
    "date": None, "connected": False, "idle": False, "reason": "", "checked_at": 0.0,
}


# Module sentinel mirroring `_ticker_stop_done_global` — set to `today`
# the moment ANY of the three connect call sites above successfully
# connects, so whichever runs first blocks the other two for the rest
# of the day.
_ticker_restart_done_global: "date | None" = None


def _ticker_calendar_mark(
    today: date, *, connected: bool, idle: bool, reason: str,
    seed_restart_sentinel: bool = True,
) -> None:
    """Record today's ticker-connect verdict.

    Setting connected=True normally ALSO seeds `_ticker_restart_done_global`
    so every other call site sees "today is done" and skips a redundant
    reconnect — this is correct for every call site except one.
    `_start_kite_ticker()` (app.py) runs at every process start, any time
    of day, including well before 08:00. If an early connect there seeded
    the sentinel unconditionally, the 08:00 fresh-token restart
    (`_ds_tick_ticker_restart`'s whole original purpose — binding the
    ticker to the token `_task_holiday_refresh` rotates at 05:30) would
    be silently skipped for the rest of the day. `seed_restart_sentinel`
    lets that one caller mark `connected=True` (so the watchdog still
    runs real checks) WITHOUT blocking the later in-window restart.
    """
    global _TICKER_CALENDAR_STATE, _ticker_restart_done_global
    _TICKER_CALENDAR_STATE = {
        "date": today, "connected": connected, "idle": idle,
        "reason": reason, "checked_at": _time.time(),
    }
    if connected and seed_restart_sentinel:
        _ticker_restart_done_global = today


def ticker_connected_today() -> bool:
    """True once today's calendar-gated ticker connect has actually
    fired. Used by `_task_ticker_watchdog` (both direct and
    conn-service-cutover loops) to skip ALL broker/connection-inspection
    work on a day with no established connection — the point is to do
    zero broker checks on a closed day, not merely to handle "nothing to
    heal" gracefully once inspected. False for any stale (not today, IST)
    or never-computed state, so a fresh process or a day whose verdict
    hasn't been decided yet defaults to running the real checks — this
    flag only ever SKIPS watchdog inspection, it never blocks the
    connect attempt itself."""
    st = _TICKER_CALENDAR_STATE
    return st.get("date") == timestamp_indian().date() and bool(st.get("connected"))


def get_ticker_calendar_status(now: "datetime | None" = None) -> dict:
    """Public accessor for `GET /api/admin/broker-health` — returns
    ``{"idle": bool, "reason": str}``.

    Two independent reasons an operator should see "idle", checked in
    this order:

    1. **Clock-window (2026-10-25 fix; DST-aware upper bound, 2026-11
       fix).** Outside [08:00, window_end) IST, the ticker is never
       expected to be connected — before today's connect window has
       started, OR after `_ds_tick_mcx_stop` has torn it down for the
       night — REGARDLESS of whether today is a trading day.
       `window_end` is resolved via `_ticker_window_end(today)` — 23:30
       for most of the year, 23:55 during the US-winter non-agri window
       (see CLAUDE.md's "MCX DST-aware non-agri close time"). Before the
       DST fix this was a hardcoded 23:30, so during the winter window
       the badge read idle for the ~25 minutes MCX genuinely still
       traded.
       `_TICKER_CALENDAR_STATE` only ever gets WRITTEN inside that same
       window (or by the CLOSED-day recheck loop, which also only runs
       inside it); nothing resets `connected`/`idle` back when the window
       ends, so without this clock check the badge fell through to each
       account's own REST auth-health state (green, since broker auth is
       genuinely fine) for the entire pre-8AM and post-market-close
       stretch of every single day — a real, operator-reported bug, not
       a cosmetic one, since this flag also underpins "treat the ticker
       as live right now" everywhere it's read.
    2. **Calendar verdict (pre-existing).** Inside the window, idle only
       when today is CONFIRMED closed (`_TICKER_CALENDAR_STATE["idle"]`,
       set by `_ticker_calendar_decide_and_act`/
       `_ticker_calendar_refresh_idle_status`) — unchanged.

    Reversing the 2026-10-24 design's own narrower stance (which
    deliberately did NOT mark idle before a trading day's connect window,
    reasoning "trading day, not yet connected" was a different state from
    "closed day, idle") — per explicit operator instruction: a stale
    `connected=True` reflecting an EARLIER successful connect that has
    since been torn down is not "connected now", and showing it as if it
    were is exactly the misleading state this flag exists to prevent.

    `now` is an injectable override (tests only) — production callers
    always use the default, which reads the real clock."""
    now = now if now is not None else timestamp_indian()
    st = _TICKER_CALENDAR_STATE
    same_day = st.get("date") == now.date()
    window_end = _ticker_window_end(now.date())
    if not (_mt.SESSION_RESET <= now.time() < window_end):
        # Prefer the more specific calendar reason when today's own state
        # already explains it (e.g. a genuine holiday) — the generic
        # clock-window text is only the fallback, for the common case
        # (pre-8AM / post-close on an ordinary trading day) where the
        # stored reason is stale ("connected") rather than explanatory.
        if same_day and st.get("idle"):
            return {"idle": True, "reason": str(st.get("reason") or "")}
        return {
            "idle": True,
            "reason": (
                f"outside the 08:00–{window_end.strftime('%H:%M')} "
                "IST connectivity window"
            ),
        }
    if not same_day:
        return {"idle": False, "reason": ""}
    return {"idle": bool(st.get("idle")), "reason": str(st.get("reason") or "")}


async def _ticker_calendar_verdict(today: date) -> str:
    """Tri-state calendar verdict for "will any configured market
    segment trade at some point today" — the real-money-relevant gate
    for whether the KiteTicker WebSocket bothers connecting at all.

    Deliberately NOT `_segment_is_open()` / `is_market_open()`'s own
    "open right now" question — at the 08:00 decision point neither NSE
    (09:15) nor MCX (09:00) has opened its window yet, so that check
    would always read False and the ticker would never connect. This
    asks a different question: will EITHER segment trade AT ALL today.

    Reads `market_segments` directly (the same YAML block
    `_segment_is_open()`/`warm_special_sessions_cache()` use) rather than
    `_get_segments()`'s gate-shaped dicts — `_get_segments()`'s
    exchange_clock-warm branch sets `holiday_exchange` to the GATE name
    ("NON-MCX"/"MCX"), not a real exchange code, which would silently
    mis-key `fetch_holidays()`/`market_special_sessions` for the equity
    segment.

    Per segment:
      1. Today in `market.extra_trading_days` (operator override, e.g.
         Muhurat Diwali / SEBI special Saturday) → OPEN.
      2. Calendar (weekday + `fetch_holidays(holiday_exchange)`) says a
         trading day → OPEN. No probe — `is_trading_day()` is called
         with no `exchange=`/`now=`, so this stays DB/config-only, never
         a live broker call (this function can run every 30s for hours
         on a closed day's recheck loop).
      3. Calendar says closed — a FRESH (no per-IST-date cache; a
         same-day operator addition must be seen without a restart)
         `market_special_sessions` row for today on this exchange with a
         non-zero-width window (`start != end`) means OPEN (a
         late-announced/ad-hoc session).
      4. A zero-width override row (the auto-inserted "MCX evening
         closed" marker) means CLOSED for this segment and blocks the
         evening-open default below — it must never be treated as an
         open signal.
      5. No special-session row at all, `evening_open_on_holidays` is
         set for this segment (MCX's default), and today is a weekday
         → OPEN — mirrors `is_market_open()`'s own precedence for this
         exact case.
      6. Otherwise this segment is CLOSED.

    Returns `_CAL_OPEN` the moment any segment resolves OPEN (short-
    circuits — does not consult the remaining segments). Returns
    `_CAL_UNKNOWN` if any lookup actually consulted raised. Returns
    `_CAL_CLOSED` only when every segment cleanly resolved closed.
    `_CAL_UNKNOWN` is treated exactly like `_CAL_OPEN` by every caller
    (fail-safe-to-connect) — the three-way split exists so logging and
    `get_ticker_calendar_status()`'s reason text can tell the two apart.
    """
    try:
        from backend.shared.helpers.date_time_utils import _parse_extra_trading_days
        from backend.brokers.broker_apis import fetch_holidays, _read_special_sessions_async

        extra = _parse_extra_trading_days()
        if today in extra:
            return _CAL_OPEN

        segments = config.get("market_segments", {}) or {}
        if not segments:
            segments = {
                "equity":    {"holiday_exchange": "NSE", "evening_open_on_holidays": False},
                "commodity": {"holiday_exchange": "MCX", "evening_open_on_holidays": True},
            }

        any_uncertain = False
        for seg_cfg in segments.values():
            exch = str((seg_cfg or {}).get("holiday_exchange", "NSE")).upper().strip()
            try:
                # Offloaded to a thread (matches `_watchdog_check_market_open`'s
                # own `await asyncio.to_thread(fetch_holidays, exch)`) — Tier
                # 1/2 are in-memory and effectively free, but a cold cache
                # falls through to a genuinely blocking Tier-3 DB read or
                # Tier-4 NSE HTTP call, which must never block the event
                # loop this function can run on every 30s for hours during
                # the closed-day recheck loop.
                holidays = await asyncio.to_thread(fetch_holidays, exch)
            except Exception as e:
                logger.warning("[TICKER-CALENDAR] fetch_holidays(%s) failed: %s", exch, e)
                any_uncertain = True
                continue
            if is_trading_day(today, holidays, extra_trading_days=extra):
                return _CAL_OPEN
            try:
                special = await _read_special_sessions_async(exch, today)
            except Exception as e:
                logger.warning("[TICKER-CALENDAR] special-sessions(%s) failed: %s", exch, e)
                any_uncertain = True
                continue
            if any(s.get("start") != s.get("end") for s in (special or [])):
                return _CAL_OPEN
            if special:
                # An explicit zero-width (closed) override row exists for
                # today on this exchange — blocks the evening-open
                # default below; do not fall through to it.
                continue
            evening = bool((seg_cfg or {}).get("evening_open_on_holidays", False))
            if evening and today.weekday() < 5:
                return _CAL_OPEN
        return _CAL_UNKNOWN if any_uncertain else _CAL_CLOSED
    except Exception as e:
        logger.warning(
            "[TICKER-CALENDAR] verdict computation failed — fail-safe to "
            "CONNECT: %s", e,
        )
        return _CAL_UNKNOWN


# Shared reason text for a CLOSED verdict — used by both the
# connect-and-mark path below and the status-only path
# (`_ticker_calendar_refresh_idle_status`) so the two can never drift
# into reporting different wording for the same state.
_TICKER_CALENDAR_CLOSED_REASON = (
    "market calendar confirms closed today — ticker not "
    "connected by design"
)


async def _ticker_calendar_decide_and_act(
    today: date, do_connect, *, label: str, throttle: bool,
) -> bool:
    """Shared decision+action body for the SessionGuard cold-start
    catch-up and the main-loop 08:00-23:30 tick (app.py's
    `_start_kite_ticker()` has its own inline copy of this logic — see
    its docstring — since its connect step branches on conn-service vs
    direct mode with different success semantics).

    Resolves the calendar verdict, calls the no-arg `do_connect()` on
    OPEN/UNKNOWN (fail-safe), marks the shared idle/connected status
    either way, and returns True iff it connected.
    """
    st = _TICKER_CALENDAR_STATE
    if throttle and st.get("date") == today and st.get("idle"):
        if _time.time() - float(st.get("checked_at") or 0.0) < _TICKER_RECHECK_INTERVAL_S:
            return False
    verdict = await _ticker_calendar_verdict(today)
    if verdict == _CAL_CLOSED:
        _ticker_calendar_mark(
            today, connected=False, idle=True,
            reason=_TICKER_CALENDAR_CLOSED_REASON,
        )
        return False
    logger.info(
        "Background: %s — calendar verdict=%s, connecting KiteTicker",
        label, verdict,
    )
    do_connect()
    _ticker_calendar_mark(today, connected=True, idle=False, reason="connected")
    return True


async def _ticker_calendar_refresh_idle_status(today: date) -> None:
    """Status-only calendar check (2026-10-24 bug fix) — safe to run at
    ANY time of day, including outside the 08:00-23:30 connect window.

    Bug this closes: `_TICKER_CALENDAR_STATE` was only ever marked by
    `_ticker_calendar_decide_and_act()`, and every call site of that
    function is gated to [08:00, 23:30) IST (or to a successful
    process-startup connect). Outside that window — e.g. any time on a
    confirmed-closed non-trading day like a Saturday, or any time
    before the first in-window tick after a restart — the state dict
    stayed stale/unset. `get_ticker_calendar_status()`'s own
    date-mismatch staleness check then silently defaulted to
    `{"idle": False}`, so `GET /api/admin/broker-health`'s `ticker_idle`
    field read False and the frontend fell back to its default
    per-account green/amber/red state instead of showing idle —
    misleadingly implying connectivity on a day nothing will ever
    connect.

    Structurally cannot connect anything — unlike
    `_ticker_calendar_decide_and_act()`, this function takes no
    `do_connect` callable at all, so "never calls a connect function"
    holds by construction, not by a runtime branch that could
    regress. On a CLOSED verdict it marks `_TICKER_CALENDAR_STATE`
    idle directly. On OPEN/UNKNOWN it leaves state untouched —
    "trading day, not yet connected" is a legitimately different
    state from "closed day, deliberately idle", and only the three
    real connect call sites (`_start_kite_ticker`,
    `_sg_recover_ticker_connect`, `_ds_tick_ticker_restart`) may mark
    either of those; conflating them here would show a misleading
    "idle" badge on a trading day that simply hasn't reached its
    connect window yet.

    Call this from a background loop that ticks at all hours — the
    ticker watchdog's two loop bodies (direct and conn-service/cutover)
    are the only current callers. Do NOT call this from anything
    already gated to the 08:00-23:30 connect window; that window's own
    idle-marking already happens via `_ticker_calendar_decide_and_act`.
    """
    st = _TICKER_CALENDAR_STATE
    if st.get("date") == today:
        # Already decided for today — by this function on an earlier
        # off-hours tick, or by one of the three real connect call
        # sites (which mark unconditionally, including a plain
        # idle=True CLOSED mark). A non-idle mark (connected, or a
        # same-day OPEN/UNKNOWN verdict already seen) needs no
        # re-check here — the in-window connect ticks own that. An
        # idle mark is re-verified, but only after the shared recheck
        # interval elapses, mirroring `_ticker_calendar_decide_and_act`'s
        # own throttle so an overnight closed window doesn't hit
        # `market_special_sessions` every 30s for hours.
        if not st.get("idle"):
            return
        if _time.time() - float(st.get("checked_at") or 0.0) < _TICKER_RECHECK_INTERVAL_S:
            return
    verdict = await _ticker_calendar_verdict(today)
    if verdict != _CAL_CLOSED:
        # OPEN/UNKNOWN outside the connect window — never mark state
        # here. The real connect call sites own that decision once
        # the window opens (or SessionGuard's cold-start catch-up
        # fires for a restart after 08:00).
        return
    _ticker_calendar_mark(
        today, connected=False, idle=True,
        reason=_TICKER_CALENDAR_CLOSED_REASON,
    )


async def _ds_tick_ticker_restart(now: datetime, today: date) -> None:
    """Restart KiteTicker once per trading day, calendar-gated (2026-10-24)
    instead of connecting unconditionally every day.

    Runs across the full active window [08:00, window_end) IST — widened
    from the original [08:00, 09:00) — so a confirmed-closed verdict keeps
    re-checking `market_special_sessions` for a same-day special session
    for the rest of the window (the "closed-day recheck loop", item 5).
    `window_end` is `_ticker_window_end(today)` (2026-11 DST fix) — 23:30
    for most of the year, 23:55 during the US-winter non-agri window.
    `_ticker_restart_done_global` (seeded by `_start_kite_ticker()` at
    true process startup or `_sg_recover_ticker_connect()`'s SessionGuard
    cold-start catch-up, same pattern as `_ticker_stop_done_global`)
    ensures whichever of the three call sites connects first blocks the
    others for the rest of the day.

    This is the FIRST-connect path for the day, not a continuous
    mid-session disconnect/reconnect mechanism — `_ticker_calendar_mark()`
    seeds `_ticker_restart_done_global` the moment `do_connect()` is
    called (regardless of whether that connect attempt itself actually
    succeeds), so after the first in-window tick that doesn't hit a
    CLOSED verdict, this function is a no-op for the rest of the day.
    A ticker that drops mid-session is recovered by the separate,
    continuously-running `_task_ticker_watchdog`, not here. The practical
    effect of widening `window_end` to 23:55 in winter is: (a) the
    closed-day recheck loop (a same-day special session discovered late)
    keeps running for the extra ~25 minutes instead of going silent at
    23:30, and (b) on a day that genuinely never connected (calendar
    verdict stayed CLOSED, or every earlier in-window tick was skipped —
    e.g. a cold process start after 23:30), the FIRST tick that can still
    attempt a connect is no longer refused 25 minutes early.
    """
    global _ticker_restart_done_global
    if _ticker_restart_done_global == today:
        return
    if not (_mt.SESSION_RESET <= now.time() < _ticker_window_end(today)):
        return
    if await _ticker_calendar_decide_and_act(
        today, _snapshot_restart_ticker, label="08:00-23:30 tick", throttle=True,
    ):
        _ticker_restart_done_global = today


async def _sweep_stale_drafts() -> int:
    """Delete `AlgoOrder` draft rows (`mode='draft'`, `status='OPEN'`)
    whose `created_at` predates the CURRENT 08:00 IST trading-day boundary
    (Item 2, 2026-10-22).

    A draft's whole premise is "what if I enter *now*" — its `avg_cost` is
    frozen at creation-time LTP, so a day-old draft no longer answers that
    question. Reuses `orders.py:_draft_delete_by_id`'s own delete (the
    same guard the manual Clear button goes through) rather than a
    separate bulk-DELETE code path, so a row that somehow isn't actually
    a draft by the time this runs is still left untouched.

    Cutoff: `exchange_clock.settlement_cutoff_for("NON-MCX")` — the last
    passed 08:00 IST boundary, same convention `positions.py` /
    `holdings.py` use for the prev_close session boundary. A draft
    created on the SAME trading day this sweep runs (i.e. after today's
    08:00 boundary already passed) is NOT swept — `created_at` is after
    the cutoff, so it survives until the NEXT occurrence.

    Returns the number of rows actually deleted.
    """
    from sqlalchemy import select
    from backend.api.database import async_session
    from backend.api.models import AlgoOrder

    cutoff = await exchange_clock.settlement_cutoff_for("NON-MCX")
    try:
        async with async_session() as s:
            ids = (await s.execute(
                select(AlgoOrder.id).where(
                    AlgoOrder.mode == "draft",
                    AlgoOrder.status == "OPEN",
                    AlgoOrder.created_at < cutoff,
                )
            )).scalars().all()
    except Exception as e:
        logger.warning(f"[DRAFT-SWEEP] query failed: {e}")
        return 0
    if not ids:
        return 0

    from backend.api.routes.orders import _draft_delete_by_id
    swept = 0
    for draft_id in ids:
        if await _draft_delete_by_id(draft_id):
            swept += 1
    return swept


async def _draft_sweep_is_trading_day(today: date) -> bool:
    """Calendar-only trading-day check for the draft sweep (Item 2,
    2026-10-22). Deliberately NOT `exchange_clock.get_nse_open_time()` —
    that function's `load_today_open_time()` falls back to
    `_TODAY_NSE_OPEN = time(8, 0)` (NOT None) whenever
    `_effective_gate_rows("NON-MCX")` returns an empty list, which is
    exactly what happens on a plain weekend with no explicit
    `exchange_schedule` override row — so `get_nse_open_time()` only
    returns None for an explicit holiday override row, never for a bare
    Saturday/Sunday. Using it here would have fired the sweep every
    Saturday/Sunday 08:00 and swept Friday's still-fresh drafts a full
    two days early.

    Uses the authoritative `is_trading_day()` SSOT instead, called WITHOUT
    `exchange=`/`now=` so it never probes the broker — pure calendar
    (weekday + holiday set + `extra_trading_days` operator overrides).
    """
    from backend.shared.helpers.date_time_utils import is_trading_day
    try:
        from backend.brokers.broker_apis import fetch_holidays
        holidays = fetch_holidays("NSE")
    except Exception:
        holidays = set()
    return is_trading_day(today, holidays)


async def _ds_tick_draft_sweep(now: datetime, today: date, done_ref: list) -> None:
    """Fires once per trading day at 08:00 IST: sweep stale draft
    AlgoOrder rows (Item 2, 2026-10-22). See `_draft_sweep_is_trading_day`
    for why the gate is calendar-based rather than `exchange_clock`-based.
    Silently no-ops on a non-trading day; the next trading day's own
    firing naturally sweeps anything created since (drafts created the
    same day this tick fires are NOT swept — their `created_at` is after
    today's own 08:00 boundary).

    Lightweight notification only (per plan — "keep this lightweight, do
    not build new UI"): logs + an info-tier Telegram line when N > 0, so
    an operator with notifications on sees "N draft(s) cleared at market
    open" rather than a silent disappearance.

    2026-11 alert-agent audit fix — this used to call
    `alert_utils._send_telegram_info()` directly, bypassing the
    log-then-dispatch architecture every other alert in this codebase
    uses (no tags, no `alert_event`, no seeded agent, no routing-table
    entry). Now logs a single tagged record instead — a new seeded
    `draft-sweep-alert` agent (`event_agents.py`, `generic_notice`
    renderer, same shape as `GTT_ORPHAN_CANCELLED_AGENT`/
    `VISITOR_REPORT_AGENT`) picks it up and sends it on the dedicated
    `telegram_info` channel via `alert_routing.py`'s per-slug override —
    the exact channel the old direct call used. `source_type`/
    `source_name` follow the 2026-11-06 operator SSOT instruction: a
    literal process name, not a fake-agent lookup — this scheduled
    sweep has no known trigger.
    """
    if now.time() < _mt.SESSION_RESET or done_ref[0] == today:
        return
    if not await _draft_sweep_is_trading_day(today):
        return
    # Mark done BEFORE the sweep so a mid-sweep exception can't retry on
    # every subsequent 30s tick for the rest of the day.
    done_ref[0] = today
    try:
        n = await _sweep_stale_drafts()
    except Exception as e:
        logger.warning(f"[DRAFT-SWEEP] failed: {e}")
        return
    if n > 0:
        body = f"{n} draft(s) cleared at market open (created before today's session)."
        logger.info(
            f"[DRAFT-SWEEP] {body}",
            extra={"tags": ["orders", "alert"], "alert_event": "draft_sweep",
                   "title": "Drafts cleared", "body": body,
                   "source_type": "process", "source_name": "Draft sweep"},
        )


async def _msr_marker_date() -> "date | None":
    """DB-backed 'did today's market-status report already fire' marker
    (Item 3, 2026-10-22) — same pattern as `_pcf_marker_date()` above.
    Required because `done_ref` is an in-memory `[None]` box reset to
    `None` on every process restart: without this marker, a deploy (or
    any restart) landing inside the firing window re-sends the Telegram
    + ntfy report, and a restart can happen several times a day."""
    from backend.shared.helpers.settings import get_string
    raw = get_string("task_markers.market_status_report_date", "")
    if not raw:
        return None
    try:
        return date.fromisoformat(raw)
    except Exception:
        return None


async def _msr_mark_done(today: date) -> None:
    from backend.shared.helpers.settings import set_string
    await set_string(
        "task_markers.market_status_report_date", today.isoformat(),
        category="task_markers",
        description=(
            "Last IST date the 05:35 market-status report fired. "
            "Restart-safety marker so a process restart inside the "
            "firing window never re-sends the same day's report."
        ),
    )


def _market_status_window_end() -> "dtime":
    """Earliest configured `market_segments` session start across all
    segments (today: MCX 09:00, NSE 09:15 -> returns 09:00) — the upper
    bound of the market-status report's firing window. Falls back to
    09:00 on any config error.

    The window's purpose: `_ds_tick_market_status_report` must fire only
    in `[05:35, this)`, never later — a tick landing at, say, 10:00
    (process restart, long GC pause, clock skew) must NOT send a stale
    "market status" report hours into the trading session."""
    try:
        from backend.shared.helpers.utils import config as _cfg
        segments = _cfg.get("market_segments", {}) or {}
        starts: list[dtime] = []
        for seg_cfg in segments.values():
            sessions = (seg_cfg or {}).get("sessions") or []
            for sess in sessions:
                hh, mm = (int(x) for x in str(sess.get("start", _mt.NSE_OPEN_STR)).split(":", 1))
                starts.append(dtime(hh, mm))
        return min(starts) if starts else _mt.MCX_OPEN
    except Exception:
        return _mt.MCX_OPEN


async def _market_status_agent_is_active() -> bool:
    """Best-effort read of the `market-status-report` Agent row's
    `status` column (Item 3, 2026-10-22) — lets the operator pause this
    report from the /agents page even though it is not actually triggered
    via `run_cycle()` (see `_ds_tick_market_status_report`'s docstring).

    Fails OPEN (returns True — fire) on any DB error, or when the row
    doesn't exist yet (e.g. the seed hasn't run on a fresh DB) — a
    transient DB hiccup must never silently suppress the report.
    """
    try:
        from sqlalchemy import select
        from backend.api.database import async_session
        from backend.api.models import Agent
        async with async_session() as s:
            row = (await s.execute(
                select(Agent.status).where(Agent.slug == "market-status-report")
            )).scalar_one_or_none()
        return row is None or row == "active"
    except Exception as e:
        logger.warning(f"[MARKET-STATUS] agent-status read failed (firing anyway): {e}")
        return True


async def _ds_tick_market_status_report(now: datetime, today: date, done_ref: list) -> None:
    """Fires once per CALENDAR day (deliberately NOT trading-day gated —
    see below), inside the window `[05:35, _market_status_window_end())`
    IST: sends the daily NSE/MCX market-status report (Item 3,
    2026-10-22).

    Architecture note — this does NOT go through `run_cycle()` /
    BUILTIN_AGENTS evaluation, even though a `market-status-report` Agent
    row exists (for /agents-page visibility + the `status` pause toggle
    `_market_status_agent_is_active` reads). `_task_performance`'s loop
    (the sole caller of `run_cycle`) does `if not open_segments: continue`
    — it skips agent evaluation ENTIRELY whenever no configured segment
    is currently open. `_get_segments()`'s own hours are the broad
    exchange_schedule window (08:00 open), not each segment's real
    09:00/09:15 session start — `market-open-nse` (fire_at_time=09:15)
    and `market-preclose-mcx` (23:00) both fire because 09:15/23:00 are
    already PAST that 08:00 open, not because either literally coincides
    with MCX/NSE's own session boundary. 05:35 IST is still BEFORE that
    08:00 gate on every day, open or closed — on a fully-closed day
    (weekend, or a holiday with no MCX evening session) `run_cycle` is
    never called AT ALL that day. No `fire_at_time` choice within the
    existing agent-engine trigger mechanism can satisfy the plan's
    "fires whether the market is open or closed" requirement, so this
    dedicated tick (same pattern as `_ds_tick_draft_sweep` above — the
    existing 30s loop this function runs from is itself unconditional,
    unlike `_task_performance`) calls the action handler directly
    instead.

    A side effect of this correction: the Agent row's own `conditions`/
    `fire_at_time`/`schedule` fields are informational metadata only
    (`schedule="never"` so `run_cycle` never attempts to evaluate it) —
    the real trigger is this tick, gated on the clock alone.

    Restart safety: `done_ref` alone is an in-memory `[None]` box that
    resets on every process restart — without the DB-backed
    `_msr_marker_date()` check below, a deploy/restart landing inside
    the firing window would re-send the report (confirmed real risk:
    this app deploys multiple times a day). The window's own upper bound
    (`_market_status_window_end()`, ~09:15) additionally guards against a
    late tick (long restart, clock skew) sending an hours-stale "market
    status" message well into the trading session.

    Dev-idle gate: mirrors `_task_performance`'s own `is_engine_idle()`
    check — on a non-main dev branch with no operator-picked execution
    mode, no alert should fire (this tick is NOT gated by
    `_task_performance`'s loop at all, so it must apply the same check
    itself; `send_ntfy_alert` in particular has no idle-suppression of
    its own, unlike `_send_telegram`).
    """
    if now.time() < _mt.market_status_report_start() or now.time() >= _market_status_window_end():
        return
    if await cycle_owns("day_start", today):
        return
    if done_ref[0] == today:
        return
    try:
        from backend.shared.helpers.utils import is_engine_idle
        if is_engine_idle():
            done_ref[0] = today
            return
    except Exception:
        pass
    if await _msr_marker_date() == today:
        # Already fired today via an earlier process instance (restart
        # inside the window) — seed the local sentinel and stop.
        done_ref[0] = today
        return
    done_ref[0] = today
    try:
        if await _market_status_agent_is_active():  # a pause is final for the day
            from backend.api.algo.actions_live import _action_live_send_market_status
            await _action_live_send_market_status({}, {})
        await _msr_mark_done(today)  # GAP-33: marker only after a successful send
    except Exception as e:
        logger.warning(f"[MARKET-STATUS] send failed: {e}")
        from backend.api.helpers.post_market_markers import retry_allowed
        done_ref[0] = None if retry_allowed("market_status_report", today) else today


async def _task_daily_snapshot() -> None:
    """
    Daily close snapshot task.

    Fires a close snapshot at the time configured in exchange_clock for each
    gate (NON-MCX ~15:45 IST, MCX ~23:45 IST). Settlement snapshot passes
    (session_name == "settlement") are intentionally skipped — previous_close
    is now set at 08:00 IST via fix_daily_book_prev_close(settlement_map=...)
    using broker close_price from BHAV, which Kite confirms by that time.

    Startup: fires once when both markets are closed so a service restart
    has data immediately.  Skipped during market hours to avoid polluting
    daily_book with mid-session LTPs (observed incident 2026-06-22).
    """
    # ── startup snapshot (closed hours only) ───────────────────────────
    _now_ist = timestamp_indian()
    # do NOT return after _ds_startup_snapshot — fall through to the while loop
    # so _supervised's tight-loop invariant is satisfied (park, don't return).
    await _ds_startup_snapshot(_now_ist)

    # Startup fix_daily_book_prev_close is intentionally removed.
    # prev_close is set once per day at 08:00 IST via the loop below,
    # using broker settlement prices from that morning's BHAV data.
    # Running it at startup (when broker data may not be ready or markets
    # are mid-session) can stamp wrong previous_close values.

    # ── ticker lifecycle dedup sentinels ──────────────────────────────
    # _unsub_nonmcx_done_global, _ticker_stop_done_global, and (2026-10-24)
    # _ticker_restart_done_global are module-scope so _session_guard /
    # _start_kite_ticker (app.py) can seed them at startup and the loop
    # respects any already-executed recovery/connect steps.
    # _prev_close_fix_done remains local — it only fires forward (no
    # recovery path needed).
    # Mutable [None] boxes allow helpers to update the sentinel in-place.
    global _unsub_nonmcx_done_global, _ticker_stop_done_global
    _prev_close_fix_done: list = [None]   # mutable box: Optional[date]
    _draft_sweep_done: list    = [None]   # mutable box: Optional[date] — Item 2, 2026-10-22
    _market_status_done: list = [None]   # mutable box: Optional[date] — Item 3, 2026-10-22
    _expiry_devolve_backfill_done: list = [None]   # mutable box: Optional[date] — 2026-11-28

    _POLL_INTERVAL_S = 30

    # ── main loop ──────────────────────────────────────────────────────
    while True:
        await asyncio.sleep(_POLL_INTERVAL_S)
        now   = timestamp_indian()
        today = now.date()

        # ---- Snapshot/settlement triggers: DB-driven via exchange_clock ----
        # exchange_clock.sessions_with_snapshot_time_now() returns sessions
        # whose snapshot_time column matches the current IST minute.
        # Minute-precision match guarantees each trigger fires at most once
        # per 30-second poll window (the poll sleeps 30 s between checks,
        # so any given minute is visited at most twice — the first visit
        # fires the trigger; the second visit within the same minute is a
        # no-op because snapshot_time still matches but _snapshot_fire is
        # idempotent for same-label same-day calls).
        await _snapshot_probe_nse_mcx()

        await _ds_tick_prev_close_fix(now, today, _prev_close_fix_done)
        await _ds_tick_nonmcx_unsub(now, today)
        _ds_tick_mcx_stop(now, today)
        await _ds_tick_ticker_restart(now, today)
        await _ds_tick_draft_sweep(now, today, _draft_sweep_done)
        await _ds_tick_market_status_report(now, today, _market_status_done)
        await _ds_tick_expiry_devolve_backfill(now, today, _expiry_devolve_backfill_done)
