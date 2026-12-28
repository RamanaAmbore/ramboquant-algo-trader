# Market status: one resolver (#142, slice S2a)

## Rule (admin-approved)
One resolver per (date, gate) returns open or closed, open time, close time and source. First that applies wins:

1. `exchange_schedule` date row, open or closed. `is_open=false` is honoured. As in `exchange_clock`, a date row replaces the gate's defaults: an exchange it does not list is closed. A closed row also closes every exchange it lists, whichever gate it is on. Gates: NON-MCX, MCX, CURRENCY.
2. Special session (`market_special_sessions`), then the `market.extra_trading_days` setting.
3. Holiday.
4. Weekday default hours.

The broker probe (a quiet calendar turned open by live ticks) belongs to level 4 only.

## Trading hours and connectivity are separate
`exchange_schedule` default rows open at 08:00 (connectivity). Trading opens 09:15 (equity), 09:00 (MCX, currency), from YAML.
A date row can move the open later, never earlier than the YAML trading open. Default rows never change order hours.

## Module and consumers
`backend/api/helpers/market_status_resolver.py`.

| Consumer | How |
|---|---|
| Order gates (ticket, basket, chase, release, actions) | `_ae_segment_flags` and `_symbol_exchange_open` |
| `/market/status`, quote, movers, pre-open pin | `_segment_is_open`, `today_session_windows`, `_segment_today_open_time` |
| Performance refresh and ticker watchdog (connectivity hours) | `connectivity_verdict` |
| Market lifecycle (open, close, settle) | `_exchange_is_open` |
| Fill and order pollers | `is_segment_open_cached`, `is_any_segment_open_cached` |
| Market cycle | `market_cycle_calendar.market_day` |

Slice S2b adds levels 1 and 2 to the remaining readers:

| Reader | What follows the rule |
|---|---|
| `exchange_clock.is_exchange_open` / `is_any_segment_open` (price snapshot checks) | closing date row, special session, extra day |
| `get_today_gate_sessions` (gate list for pollers, watchdog) | same, on a day the calendar shows closed |
| `close_time_for_exchange` (expiry close) | date row or today's special session, ahead of the per-day cache |
| NSE open time, ticker calendar, draft sweep, simulator block | date row first |
| Ticker unsubscribe and stop | never earlier than a special session's end |
| Daily status message, open alerts, `next_market_open_ist` | full rule |

Settlement cutoffs, previous-close queries and `_effective_gate_rows*` are unchanged.

A schedule edit reaches the API process at once (the edit route reloads the cache), otherwise within about 90 s (60 s cache TTL plus the 30 s poll loop).

`resolve()` states the four levels; consumers call its level-1 part (`override`, `rule_override`) and keep the existing calendar path below it. A parity test holds the two together.

## Decisions
- "Today pins" (system rows created when a default close is shortened after the time passed) are not overrides.
- Date row windows are half-open `[open, close)`, like special sessions. Default windows stay inclusive.
- A date row with `is_open=true` but no times is closed.
- Cold schedule: if a load was attempted and nothing is loaded, order gates block (logged CRITICAL). Display keeps the previous answer.
- conn_service does not load the schedule cache, so it keeps the previous answer (later slice).
- F&O close times are unchanged (#140): `default_close_time` is untouched.
- A closed day keeps the default close in `close_time_for_exchange` (callers need a close).
- An extra trading day keeps connectivity hours in the snapshot clock and trading hours at order gates.
- `next_market_open_ist` still skips a holiday that only has an MCX evening session.
