# Market cycle: adding a country

Only IN is declared. A second country is a second `Cycle` beside it: the same engine and
run table (`market_cycle_runs`, keyed by `cycle_code`), its own everything else. This page
lists what the new country must provide.

## The declaration (`algo/market_cycle_stages.py`, added to `CYCLES`)

| Argument | Meaning |
|---|---|
| `code` | ISO 3166-1 alpha-2, for example `US` |
| `tz` | the country's IANA time zone (DST follows from it) |
| `calendar` | an object or module with the three methods below |
| `day_starts_at` | offset from local midnight at which its market day starts |
| `day_rules` | `{"every_day": (), "<name>": ("<market>", ...)}`: which markets must be open |
| `markers` | only for done markers already stored under an older key |
| `waits_for`, `wait_s` | startup task the first pass waits for (default: none) |

A `waits_for` name must be passed to `start_tasks` in `background.py`; a missing one stops
the API at startup.

## The calendar (`CycleCalendar` in `algo/market_cycle_types.py`)

| Method | Contract |
|---|---|
| `async refresh_schedule()` | awaited once per pass; bounded in time, never raises |
| `async market_day(date, market)` | `open`, `closed` or `unknown` |
| `hours(date, market, *, regular=False)` | sync `Hours(open, close, source)` in local time, or `UNKNOWN_HOURS` |

- `unknown` holds tasks in `waiting(calendar)` and alerts after 10 minutes. Never guess.
- `hours` answers the usual hours on a closed day; openness is `market_day`'s answer.
- `regular=True` answers the configured usual hours without the loaded schedule.

## Stages and tasks

- One tasks module per stage, added to `TASK_MODULES`. It is imported for every cycle, so
  each module registers on its own cycle's stages.
- Build times from the cycle: `cycle.at(fn)`, `cycle.end_of_day(n)`,
  `cycle.open_of(*markets)`, `cycle.close_of(*markets)`. The module builders need a `tz`.
- Done markers: `cycle.marker(name)` gives `task_markers.<code>.<name>`. The body that
  writes a marker and the `done` probe that reads it must both use it.
- A task's `uses` holds base setting keys (`()` if none); the engine matches a saved change
  under the cycle's country through `settings_country.storage_key`.
- The bodies are the country's own. IN's content, calendar refresh and status report
  bodies write IN's data and settings (including `news.last_reset_date`) and must not be
  reused for another country.

## IN as the reference

- `algo/market_cycle_calendar.py`: date row of the exchange's gate, then special session,
  then the configured session (MCX close by DST, CDS on the currency hours).
- "1700-cds-close" runs at the currency close of the date (`CYCLE.close_of("CDS")`), and at
  the configured close while the schedule is not loaded.
- The stage times of "0530-all-start" are operating times, not exchange hours: the holiday
  refresh time and the 08:00 session reset. The status report ends before the earliest
  usual NSE / MCX open.
- Limit: special sessions are readable synchronously for today only, so `hours` for
  another date answers the usual hours.

## Not parameterised yet

- The task name, health surface and admin route handle any code. The admin route's `now`
  and reset time stamps are still taken in IST.
- The engine's per-pass dates include the calendar date of `now` in the cycle's zone.
