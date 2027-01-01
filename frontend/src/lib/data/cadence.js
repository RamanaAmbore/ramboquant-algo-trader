// Screen copies of the intervals the backend holds (#99). The backend is the
// source (backend/shared/helpers/cadence.py and the settings seeds);
// __tests__/data/cadence.test.js fails when the two drift.

/** Book tick and strategy refresh: STRATEGY_ANALYTICS_TTL_S, seeded as pulse.tick_interval_ms. */
export const STRATEGY_REFRESH_MS = 5_000;

// Screen poll intervals (#99, CFG-37). Every repeating poll takes its period
// from here; __tests__/data/pollCadence.test.js rejects a literal at a call.
export const POLL_INTRADAY_MS = 3_000;
export const POLL_SIM_MS = 4_000;
export const POLL_LIVE_MS = 5_000;
export const POLL_MEDIUM_MS = 15_000;
export const POLL_SLOW_MS = 30_000;
export const POLL_MINUTE_MS = 60_000;
export const POLL_HEADLINES_MS = 2 * 60_000;
export const POLL_CALENDAR_MS = 5 * 60_000;
export const POLL_NEWS_MS = 10 * 60_000;
export const POLL_REPORT_MS = 30 * 60_000;
/** Order fill watch until the polling.slow_ms setting has loaded. */
export const FILL_WATCH_DEFAULT_MS = 60_000;
