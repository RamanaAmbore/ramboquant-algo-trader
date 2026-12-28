"""Market-window / segment-flag helpers, extracted from agent_engine.py."""

from datetime import timedelta


import backend.shared.exchanges as _shared_exchanges
# delegates to agent_engine.logger at call time (tests monkeypatch it)


# ── Phase 23 — per-order exchange-open gate ──────────────────────────
#
# Maps every Kite exchange code → the market_segment it belongs to.
# This is the single source of truth for "is THIS symbol's market
# open right now?" used by both the agent action layer and the
# operator-initiated ticket route.
#
# NSE / BSE / NFO / BFO / CDS / BCD → equity segment (09:15-15:30 IST,
#                                     NSE holidays).
# MCX / NCO                         → commodity segment (09:00-23:30
#                                     IST, MCX holidays).
# Unknown exchanges default to False (safer than wrongly allowing).
#
# `NCO` was missing until 2026-10-20 — every other MCX/NCO call site in
# the app (~25, e.g. `exchange in ("MCX", "NCO")` in orders_place.py,
# chase.py, actions_preflight.py, template_attach.py, both broker
# adapters) already treats NCO identically to MCX. Its absence here
# meant `_segment_for_exchange("NCO")` returned None, so
# `_symbol_exchange_open("NCO", ctx)` always returned False — every
# NCO order/basket leg/GTT-wing attach/chase was unconditionally
# rejected as "market closed", regardless of actual time. Fixed by
# adding the entry; this flips NCO from always-blocked to
# correctly-gated, a real-money-path behaviour change.
#
# 2026-12-14 — derived from `backend.shared.exchanges` (the canonical
# registry this dict's own correctness was independently cross-checked
# against by `test_exchanges_registry.py:TestSegmentAgreement`) rather
# than a fifth hand-maintained copy. Kept as a plain module-level dict
# (not a property/function call) so every existing caller that reads
# `_EXCHANGE_TO_SEGMENT` directly — including that same test — needs no
# change; the registry is now the one place a new exchange gets added.
_EXCHANGE_TO_SEGMENT = {spec.code: spec.segment for spec in _shared_exchanges.EXCHANGES.values()}


def _segment_for_exchange(exchange: str) -> str | None:
    """Return the market-segment name an exchange belongs to, or None
    when the code is unknown / unset. Delegates to the canonical
    registry's own `segment_for_exchange()` — kept as a thin wrapper
    (not a bare re-export) so every existing caller of this exact name
    is unaffected."""
    return _shared_exchanges.segment_for_exchange(exchange)


def _ae_cur_min_in_window(cur_min: int, start: int, end: int) -> bool:
    """Return True when cur_min falls inside [start, end].

    start <= end  → same-day range.
    start >  end  → crosses midnight; cur_min >= start OR cur_min <= end.
    Extracted from _in_blackout_window to remove the two-branch conditional."""
    if start <= end:
        return start <= cur_min <= end
    return cur_min >= start or cur_min <= end


def _in_blackout_window(now, windows: list) -> bool:
    """Phase 22 — return True if the current IST wall-clock falls inside
    any blackout window. Each window is `{"start": "HH:MM", "end": "HH:MM"}`
    in IST. Crossing-midnight windows ({"start":"23:00","end":"01:00"})
    are supported by treating start>end as "wraps".

    Empty or malformed entries are silently skipped — defense-in-depth
    so a bad row never accidentally mutes ALL agents."""
    if not windows or not now:
        return False
    try:
        from zoneinfo import ZoneInfo
        now_ist = now.astimezone(ZoneInfo("Asia/Kolkata"))
        cur_min = now_ist.hour * 60 + now_ist.minute
        for w in windows:
            if not isinstance(w, dict):
                continue
            try:
                sh, sm = (w.get("start") or "").split(":", 1)
                eh, em = (w.get("end")   or "").split(":", 1)
                start = int(sh) * 60 + int(sm)
                end   = int(eh) * 60 + int(em)
            except (TypeError, ValueError, AttributeError):
                continue
            if _ae_cur_min_in_window(cur_min, start, end):
                return True
        return False
    except Exception:
        return False


def _fire_at_window_active(fire_at: str, now, window_sec: int = 360) -> bool:
    """Return True when wall-clock IST is within `window_sec` of `fire_at`.

    `fire_at` is "HH:MM" IST. `now` is an aware datetime in any zone.
    Window opens at fire_at and lasts window_sec seconds — covers the
    full background poll cadence (default 5 min + 60 s slack so a
    single missed tick still catches the slot).

    Returns False on parse errors so a malformed value never fires
    an agent. The route layer already rejects bad input on save;
    this is defense-in-depth.
    """
    if not fire_at or not now:
        return False
    try:
        from zoneinfo import ZoneInfo
        hh_str, mm_str = fire_at.split(":", 1)
        hh, mm = int(hh_str), int(mm_str)
        now_ist = now.astimezone(ZoneInfo("Asia/Kolkata"))
        target = now_ist.replace(hour=hh, minute=mm, second=0, microsecond=0)
        delta = (now_ist - target).total_seconds()
        return 0 <= delta < window_sec
    except Exception:
        return False


def _v2_baseline_live(alert_state, now, offset_min: float) -> bool:
    start = alert_state.get('session_start') if alert_state else None
    if not start:
        return False
    return (now - start) >= timedelta(minutes=offset_min)


def _ae_pick_window(windows: list, t):
    """Given a list of ``(start, end)`` dtime tuples, return the one
    containing ``t``; else the most recently-ended one (needed for
    post-close minutes-since-close bookkeeping); else the first.

    Pure, no I/O. Shared by ``_ae_resolve_matched_window`` (regular
    sessions, parsed from config via ``_parse_session_windows``) and
    ``_ae_segment_flags``'s special-session branch (2026-10-20 fix,
    raw dtime tuples straight from the already-fetched
    ``fetch_special_sessions()`` row — no round-trip through
    ``"HH:MM"`` strings needed)."""
    for w_start, w_end in windows:
        if w_start <= t <= w_end:
            return w_start, w_end
    past = [w for w in windows if w[1] <= t]
    return past[-1] if past else windows[0]


def _ae_resolve_matched_window(sessions, legacy_start, legacy_end, t):
    """Resolve the session ``(start, end)`` window that governs clock
    time ``t``. Prefers the window actually containing ``t``; falls back
    to the most recently-ended window (needed for post-close
    minutes-since-close bookkeeping), else the first configured window.

    Pure, no I/O — delegates window parsing to the same
    ``_parse_session_windows`` the canonical ``is_market_open`` uses, so
    a segment's ``sessions`` list (or its legacy ``hours_start``/
    ``hours_end`` pair when ``sessions`` is absent) resolves identically
    here and there."""
    from backend.shared.helpers.date_time_utils import _parse_session_windows
    windows = _parse_session_windows(sessions, legacy_start, legacy_end)
    return _ae_pick_window(windows, t)


def _ae_special_sessions_today(special: "list | None", today) -> "list | None":
    """Return the list of ``(start, end)`` dtime tuples from ``special``
    (the already-fetched ``fetch_special_sessions()`` result) whose
    ``date`` field equals ``today``, or ``None`` when no row applies
    today.

    A non-``None`` result (even one containing only zero-width rows)
    signals ``_ae_segment_flags`` that a special-session override is in
    effect today and must supersede the evening-holiday approximation
    entirely — mirroring ``is_market_open()``'s own precedence
    (special sessions > holiday > regular sessions). Pure, no I/O."""
    if not special:
        return None
    rows_today = [s for s in special if s.get("date") == today]
    if not rows_today:
        return None
    return [(s["start"], s["end"]) for s in rows_today]


def _ae_had_session_today(now, is_holiday: bool, evening_open: bool) -> bool:
    """True when a real session ran (or is running) TODAY — calendar-only,
    no live probe. Deliberately does not consult the Kite bellwether
    probe (`is_trading_day`'s job): the probe only ever upgrades "is this
    instant open right now", it has no bearing on "did a session already
    end earlier today." An operator-declared extra trading day (e.g. a
    Muhurat Saturday) always counts, mirroring `is_trading_day`'s own
    precedence (extra_trading_days checked first)."""
    from backend.shared.helpers.date_time_utils import _parse_extra_trading_days
    if now.date() in _parse_extra_trading_days():
        return True
    if is_holiday:
        return bool(evening_open and now.weekday() < 5)
    return now.weekday() < 5


def _ae_minutes_until(is_open: bool, had_session_today: bool, now,
                       open_time, close_time) -> tuple:
    """Return ``(minutes_until_open, minutes_until_close)`` for one
    segment — new computed values, unlike `minutes_since_{prefix}_open`/
    `_close` above (those reuse pre-existing fields). Extracted to its
    own function to keep `_ae_segment_flags` under the radon complexity
    ceiling (2026-10-22, market-cycle event tokens).

    ``None`` (missing, never a coerced 0/1e9 sentinel) when the value
    isn't meaningful right now:
      - minutes_until_open  — 0 once open; counts down to `open_time`
        while before it on a day with a session; None once past today's
        close or on a no-session day (no more "today" open to count to).
      - minutes_until_close — counts down to `close_time` while open;
        None while closed (nothing to count down to).
    """
    if is_open:
        mins_until_open = 0
        mins_until_close = max(0, int((close_time - now).total_seconds() / 60))
    else:
        mins_until_close = None
        if had_session_today and now < open_time:
            mins_until_open = max(0, int((open_time - now).total_seconds() / 60))
        else:
            mins_until_open = None
    return mins_until_open, mins_until_close


def _ae_segment_flags(seg_name: str, seg_cfg: dict, now, prefix: "str | None" = None) -> dict:
    """Compute open/closed/holiday/minutes_since flags for one market segment.

    Routed through the canonical ``is_market_open()`` — the same
    mechanism `/api/market/status`, the quote gate, and the watchlist
    movers gate use via `_segment_is_open()` — instead of a blind
    `hours_start`/`hours_end` window comparison. Fixes a live incident
    (2026-10-20): on a calendar-holiday date, the old comparison's ONLY
    path to ever read "open" was `is_trading_day()`'s live Kite
    bellwether-probe fallback; a segment with `evening_open_on_holidays:
    true` (e.g. MCX) that was genuinely open in its 17:00+ evening
    session was rejected as closed whenever the probe didn't fire a
    confirming tick in time. Known residual gap from this fix, noted for
    the record: on a plain weekday holiday with no `evening_open_on_
    holidays` override, this function no longer falls through to the
    live probe at all (the old code's second, independent
    `is_trading_day()` call — now removed, see `_ae_had_session_today`
    below — was the only thing that ever gave the probe a say here); an
    ad-hoc SEBI-announced session on such a date would not be picked up
    by this function. `is_any_segment_open()` / `_segment_is_open()`
    callers are unaffected (they never consulted the probe from this
    path either).

    ``special_sessions`` IS wired in (2026-10-20, Step 2) via
    `fetch_special_sessions()` — see that function's own docstring in
    `broker_apis.py` for the residual cold-cache-on-main-loop gap this
    still carries for the async call sites that reach this function from
    a coroutine already running on the main event loop.

    Returns a flat dict with the ``{prefix}_*`` keys ready to merge into
    the top-level context. Extracted from _build_context to reduce CC there."""
    from datetime import time as _dtime
    from backend.brokers.broker_apis import fetch_holidays, fetch_special_sessions
    from backend.api.helpers.market_status_resolver import rule_override
    from backend.shared.helpers.date_time_utils import is_market_open, resolve_dst_aware_sessions

    prefix = prefix or ("nse" if seg_name == "equity" else "mcx")
    holiday_exchange = seg_cfg.get("holiday_exchange", "NSE")
    # DST-aware (2026-11-21 fix) — resolves MCX's real non-agri close
    # time (23:30 in-DST, 23:55 winter) instead of the static YAML
    # value, so this function — the REAL gate behind ticket/basket/
    # chase/template-attach order placement, per the "Order-path gate
    # status" note elsewhere in this file — agrees with the
    # exchange_schedule DB row every other reader already does. See
    # docs/reference/market-hours-calendar.md "MCX DST-aware non-agri close time".
    sessions = resolve_dst_aware_sessions(seg_cfg, now.date())
    evening_open = bool(seg_cfg.get("evening_open_on_holidays", False))

    from backend.shared.helpers import market_times as _mt
    legacy_start, legacy_end = _mt.segment_hours(seg_cfg)

    try:
        holidays = fetch_holidays(holiday_exchange)
    except Exception:
        holidays = set()
    try:
        special = fetch_special_sessions(holiday_exchange)
    except Exception:
        special = []

    is_holiday = now.date() in holidays
    t = now.time().replace(second=0, microsecond=0)

    is_open = is_market_open(
        now, holidays, legacy_start, legacy_end, exchange=holiday_exchange,
        sessions=sessions, evening_open_on_holidays=evening_open,
        special_sessions=special,
    )

    # Special-session override precedence (2026-10-20 fix). When a DB
    # row applies today, it supersedes the evening-holiday approximation
    # below entirely — resolve win_start/win_end FROM THE OVERRIDE'S OWN
    # dtime values directly (`is_open` itself is already correct via the
    # untouched `is_market_open()` call above; only the matched-window /
    # had-session-today bookkeeping needs to follow suit). Three
    # confirmed-wrong cases this fixes:
    #   1. A zero-width (start==end) override means no session ran today
    #      at all — `had_session_today` must be False, not derived from
    #      `evening_open_on_holidays`, else `{prefix}_closed` reports
    #      True alongside `{prefix}_open=False` (neither should be true).
    #   2. A real override window (e.g. an 18:15-19:15 Muhurat session)
    #      must anchor `minutes_since_{prefix}_open` to ITS OWN start,
    #      not the regular session's 09:15 start.
    #   3. A real override window ending AFTER the regular session's own
    #      close (e.g. 16:00-19:00 on an otherwise normal weekday) must
    #      anchor `{prefix}_closed` to ITS OWN end, not the regular
    #      15:30 close — else both `{prefix}_open` and `{prefix}_closed`
    #      report True simultaneously while still inside the override
    #      window.
    special_today = _ae_special_sessions_today(special, now.date())
    # #142: a schedule date row (or an extra day on a holiday) outranks both.
    hit = rule_override(
        now.date(), "CDS" if prefix == "cds" else "MCX" if holiday_exchange == "MCX" else "NSE",
        seg_cfg, holidays=holidays, special=special)
    if hit is not None:
        is_open = hit.open_at(t)
        special_today = list(hit.windows) or [(_dtime.min, _dtime.min)]
    if special_today is not None:
        non_zero = [w for w in special_today if w[0] != w[1]]
        had_session_today = bool(non_zero)
        win_start, win_end = _ae_pick_window(non_zero or special_today, t)
        open_time  = now.replace(hour=win_start.hour, minute=win_start.minute, second=0, microsecond=0)
        close_time = now.replace(hour=win_end.hour,   minute=win_end.minute,   second=0, microsecond=0)
    else:
        win_start, win_end = _ae_resolve_matched_window(sessions, legacy_start, legacy_end, t)
        open_time  = now.replace(hour=win_start.hour, minute=win_start.minute, second=0, microsecond=0)
        close_time = now.replace(hour=win_end.hour,   minute=win_end.minute,   second=0, microsecond=0)

        # Evening-holiday open anchor — the matched window may start at
        # 09:00, but trading only actually began at 17:00 on a holiday
        # evening session; anchoring "minutes since open" to the window
        # start would report ~540 min at 18:00 instead of ~60.
        #
        # Deliberately NOT gated on `is_open` (unlike the original
        # 2026-10-20 version of this block) — `mins_open` below still
        # only USES `open_time` inside its own `if is_open` branch, so
        # that field's value is unaffected either way. Gating removed so
        # `had_session_today` and the new minutes_until_{prefix}_open
        # calc (below) see the correct 17:00 anchor even BEFORE the
        # evening session actually starts (e.g. 10:00 IST on an MCX
        # holiday) — without this, minutes_until_open would measure
        # against the regular 09:00 window start instead of 17:00.
        if is_holiday and evening_open:
            evening_anchor = now.replace(hour=17, minute=0, second=0, microsecond=0)
            if evening_anchor > open_time:
                open_time = evening_anchor

        had_session_today = _ae_had_session_today(now, is_holiday, evening_open)

    mins_open  = (max(0, int((now - open_time).total_seconds() / 60))
                  if is_open else 0)
    mins_close = (max(0, int((now - close_time).total_seconds() / 60))
                  if now > close_time and had_session_today else 0)
    mins_until_open, mins_until_close = _ae_minutes_until(
        is_open, had_session_today, now, open_time, close_time
    )
    return {
        f"{prefix}_open":    is_open,
        f"{prefix}_closed":  (now > close_time) and had_session_today,
        f"{prefix}_holiday": is_holiday,
        f"minutes_since_{prefix}_open":  mins_open,
        f"minutes_since_{prefix}_close": mins_close,
        f"minutes_until_{prefix}_open":  mins_until_open,
        f"minutes_until_{prefix}_close": mins_until_close,
    }
