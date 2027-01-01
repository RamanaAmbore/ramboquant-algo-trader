# Market status: one resolver (#142, slice S2a)

## Rule (admin-approved)
One resolver per (date, gate) returns open or closed, open time, close time and source. First that applies wins:

1. `exchange_schedule` date row, open or closed. `is_open=false` is honoured. As in `exchange_clock`, a date row replaces the gate's defaults: an exchange it does not list is closed. A closed row also closes every exchange it lists, whichever gate it is on. Gates: NON-MCX, MCX, CURRENCY.
2. Holiday.
3. Weekday default hours.

A special or extra session is a date row and nothing else (#98): `helpers/schedule_store.py` is the one writer
(admin route, NSE evening-closed feed, one-time migration of the retired `market_special_sessions` table and
`market.extra_trading_days` setting).

The broker probe (a quiet calendar turned open by live ticks) belongs to level 3 only.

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

Slice S2b adds level 1 to the remaining readers:

| Reader | What follows the rule |
|---|---|
| `exchange_clock.is_exchange_open` / `is_any_segment_open` (price snapshot checks) | date rows |
| `get_today_gate_sessions` (gate list for pollers, watchdog) | the day's date rows |
| `close_time_for_exchange` (expiry close) | date row, ahead of the per-day cache |
| NSE open time, ticker calendar, draft sweep, simulator block | date row first |
| Ticker unsubscribe and stop | the date row's close |
| Daily status message, open alerts, `next_market_open_ist` | full rule |

Settlement cutoffs and previous-close queries use the default rows' reset time.

A schedule edit reaches the API process at once (the edit route reloads the cache), otherwise within about 90 s (60 s cache TTL plus the 30 s poll loop).

`resolve()` states the four levels; consumers call its level-1 part (`override`, `rule_override`) and keep the existing calendar path below it. A parity test holds the two together.

## Decisions
- "Today pins" (system rows created when a default close is shortened after the time passed) are not overrides.
- Date row windows are half-open `[open, close)`. Default windows stay inclusive.
- A date row with `is_open=true` but no times is closed.
- Cold schedule: if a load was attempted and nothing is loaded, order gates block (logged CRITICAL). Display keeps the previous answer.
- conn_service follows the rule too (see below); when it cannot read today's rows it answers UNKNOWN, not closed.
- F&O (NFO, BFO) has its own close, see "Equity F&O hours" below; `default_close_time` answers for cash only.
- A closed day keeps the default close in `close_time_for_exchange` (callers need a close).
- An open date row starting 08:00 keeps connectivity hours in the snapshot clock and trading hours at order gates.
- `next_market_open_ist` still skips a holiday that only has an MCX evening session.

## Connection service (slice S2c)
`backend/brokers/service/schedule_gate.py` reads today's date rows itself (no API schedule cache in that process) and applies level 1; a parity test holds it to `override`. It drives the connect decision, health suppression and the ticker quiet window. A same-day edit arrives within about 90 s (60 s TTL plus the 30 s watchdog), without a restart.

- Order hours and connectivity stay separate: health suppression clamps the open to the trading open; the quiet window does not, and a closed row never shortens it. The window is the MCX gate bounds widened by other gates' date rows; if an MCX row narrows the default, NSE and currency hours are kept unless a row closes NSE.
- A closed override stops connect attempts and health checks. Closed rows alone never disconnect a live ticker; a closed NSE row together with a later MCX open does, until MCX opens (watchdog reconnects, subscriptions kept).
- Fail-safe: a failed read keeps the last rows read for the same day; with none, the calendar path and default bounds apply (as before this slice). Failures are not cached.
- conn_service reads its own (branch-local) database; dev shares the prod conn service, so dev schedule edits do not reach it. Live only after a prod deploy restarts conn.

## Currency hours everywhere

CDS and BCD trade weekdays 09:00-17:00 (`currency_hours`); NCO follows MCX. Readers that ask "is this exchange, or anything, open" use each exchange's own hours, including the quote closed check, the API any-segment-open checks, the fill-poller cache, performance refresh, the startup EOD snapshot skip, the direct-mode ticker unsubscribe and the cached-bar completeness check. `market_segments.equity` still lists CDS/BCD for margin and P&L mapping. Exception: the two ticker health/failover checks (conn_service watchdog, API ticker watchdog) do not count currency, because with no currency token subscribed the silence would swap accounts; so there is no failover in a currency-only window.

## Equity F&O hours (#140)
SEBI circular HO/47/11/11(3)2025-MRD-POD2/I/23843/2026 (15 Oct 2026, in force 7 Dec 2026): index and stock F&O trade to 15:45; an expiring INDEX contract stops at 15:30; an expiring stock contract trades to 15:45; cash closing auction 15:30-15:40.

- Config `derivatives_hours` (YAML, like `currency_hours`); members `hours_group="derivatives"` (NFO, BFO) in `backend/shared/exchanges.py`. No effective-date switch: dates before 7 Dec 2026 resolve to the new hours too.
- NFO/BFO stay on the NON-MCX gate. The stored default row keeps the cash close; `helpers/fo_close.py` hands gate readers a copy ending at the F&O close (snapshot 16:00, ticker teardown 15:46, pollers, sentinels), and clamps NSE/BSE back to the cash close. A date row applies to cash and F&O as written.
- Contract level (`helpers/fo_contract.py`): DTE/greeks use 15:30 for index and 15:45 for stock contracts; ticket, basket, chase and release refuse an index contract after 15:30 on its expiry day.
- Order gate and `/api/market/status`: `nfo_open`, `sessions.nfo`. `nse_open` and the `minutes_*_nse_*` agent tokens stay on cash hours.
- Lifecycle segment `nfo`: `nfo:close` 15:45, `nfo:close_settled` 16:00.
- The cash `close_settled` pass at 15:45 marks every row settled, so a restart skips the `nfo` replay only when an F&O row was written settled at or after 16:00 (`snapshot_replay_guard.fo_final_pending`).
- **Expiry close orders are unchanged**: every NFO cycle time still counts back from 15:30, the earliest close among expiring contracts, so expiring stock legs close early although they trade to 15:45. Splitting the cycle per contract kind is not done.
- A special trading day closes derivatives 5 minutes after the closing auction (circular para 4.2.7); one NON-MCX date row cannot express two closes, so it applies the same close to cash and F&O.
- conn_service: `schedule_gate` / `calendar_gate` know the F&O group; live only after a prod deploy that restarts conn.

## Settings page (#144)
`/admin/settings` Exchange Schedule creates with POST, edits with PUT `/{id}`, deletes with DELETE `/{id}`.

- Gate names and each gate's exchanges come from the default rows; a new override starts with only the exchanges the gate owns ticked (NON-MCX lists CDS but does not tick it).
- Times are sent as `HH:MM:SS` (the API refuses `HH:MM`).
- An override needs a date, at least one exchange and, when open, both times. A default row cannot be given a date.
- CDS/BCD on the NON-MCX row follow the CURRENCY gate: a stock-market override leaves them open unless it is Closed and ticks them.
- The API accepts any gate name; only the page limits the choice.

Logic: `frontend/src/lib/data/exchangeSchedule.js`; spec `frontend/e2e/exchange_schedule_form.spec.js`.
