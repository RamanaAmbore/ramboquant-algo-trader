/**
 * Frontend market-hours gate for auto-refresh polling.
 *
 * Indian market segments (matches `backend_config.yaml::market_segments`):
 *   NSE equity:    09:15-15:30 IST, Mon-Fri
 *   MCX commodity: 09:00-23:30/23:55 IST, Mon-Fri — the evening close is
 *     DST-aware (23:30 while US DST is active, 23:55 during US winter/
 *     standard time; see `./data/mcxCloseTime.js` and the backend's
 *     `mcx_non_agri_close_time()`), NOT a flat 23:30.
 *
 * Two sources of truth:
 *   1. Time-of-day (weekday + minute window) — cheap, sync, always-on.
 *      Used as fallback when the server hasn't been polled yet.
 *   2. Backend GET /api/market/status — holiday-aware. The backend
 *      consults the Kite-fetched NSE/MCX holiday calendars + a live
 *      quote-probe override, so the answer is correct on Republic Day,
 *      Diwali, Muhurat sessions, and MCX evening sessions on equity
 *      holidays. Polled every 5 min by startMarketStatusPoller() in
 *      stores.js; cached in this module so isNseOpen/isMcxOpen stay
 *      synchronous for tight render loops.
 *
 * Manual refresh buttons (the ↻ on /admin/options, the Refresh on
 * /performance, etc.) bypass the marketAwareInterval gate by design —
 * operators clicking a button are explicitly asking for a fresh fetch.
 * They DO consult the server-state for the "market closed" popup so
 * the popup fires correctly on Indian-market holidays.
 */

import { browser } from '$app/environment';
import { mcxNonAgriCloseMinuteOfDay } from './data/mcxCloseTime.js';
import { segmentForExchange } from './data/exchangeSegment.js';
import { windowFor, setSessions, dateKey, fmtHm, SESSION_RESET_MIN, CONTENT_REFRESH, CLOSE_SNAPSHOT_LAG_MIN } from './data/marketSessions.js';
import exchangeRegistry from '$lib/generated/exchanges.json';

const _CURRENCY_HOURS = new Set(exchangeRegistry.currency_hours_exchanges || ['CDS', 'BCD']);
// Equity F&O trades later than cash (NFO/BFO): its own status flag and window.
const _DERIVATIVES_HOURS = new Set(exchangeRegistry.derivatives_hours_exchanges || ['NFO', 'BFO']);

// Minute-of-day windows come from `./data/marketSessions.js`: the backend's
// resolved window for today (special sessions included) once /api/market/status
// has landed, else its single cold-start FALLBACK. MCX's evening close is
// DST-aware (23:30 in US DST, 23:55 otherwise), resolved per date via
// mcxNonAgriCloseMinuteOfDay() — never a flat 23:30 (see CLAUDE.md "MCX
// DST-aware non-agri close time").

const _WD_MAP = { Sun: 0, Mon: 1, Tue: 2, Wed: 3, Thu: 4, Fri: 5, Sat: 6 };

// Last server-side market status (holiday-aware). Null until the first
// poll completes. Once set, isNseOpen/isMcxOpen prefer this over the
// time-of-day calculation.
/** @type {{ nse_open: boolean, mcx_open: boolean, any_open: boolean, is_holiday: boolean, cds_open?: boolean, nfo_open?: boolean, _at: number } | null} */
let _serverStatus = null;

// Freshness policy (2026-12-16 audit 2C). The backend caches status ~60s and
// the poller runs every 5 min, so a status older than REFETCH_MS is re-fetched
// by the shared 30s tick, and one older than FALLBACK_MS (poll failing) is
// ignored in favour of the IST clock rather than trusted forever.
export const MARKET_STATUS_REFETCH_MS = 2 * 60 * 1000;
export const MARKET_STATUS_FALLBACK_MS = 6 * 60 * 1000;
const _MIN_REFETCH_GAP_MS = 20 * 1000;
let _lastFetchAttempt = 0;
let _fetchInFlight = false;

/** The cached status only while it is fresh enough to trust; else null. */
function _liveStatus() {
  if (!_serverStatus) return null;
  return (Date.now() - _serverStatus._at) <= MARKET_STATUS_FALLBACK_MS ? _serverStatus : null;
}

/** Age of the cached server status in ms (Infinity when none landed yet). */
export function marketStatusAgeMs() {
  return _serverStatus ? Date.now() - _serverStatus._at : Infinity;
}

/** Test hook: forget the cached status + fetch throttles. */
export function _resetMarketStatusForTests() {
  _serverStatus = null; _lastFetchAttempt = 0; _fetchInFlight = false;
}

const _IST_OFFSET_MS = 330 * 60 * 1000;

/**
 * True when a session boundary (09:00 MCX open, 09:15 NSE open, 15:30 NSE
 * close, 17:00 CDS close, MCX DST-aware close) fell between `sinceMs` and
 * `nowMs` on a weekday — the cached status predates it and may be wrong.
 */
export function sessionBoundaryCrossedSince(sinceMs, nowMs = Date.now()) {
  if (!(sinceMs > 0) || nowMs <= sinceMs) return false;
  const dayMs = 86400000;
  for (let d = Math.floor((sinceMs + _IST_OFFSET_MS) / dayMs); d <= Math.floor((nowMs + _IST_OFFSET_MS) / dayMs); d++) {
    const midnight = d * dayMs - _IST_OFFSET_MS;
    const parts = _istNow(new Date(midnight + 12 * 3600000));
    if (parts.weekday === 0 || parts.weekday === 6) continue;
    const nse = _win('nse', parts), cds = _win('cds', parts), nfo = _win('nfo', parts);
    const mins = [_win('mcx', parts).open, nse.open, nse.close, nfo.close, cds.open, cds.close, _mcxCloseMinFor(parts) + 1];
    for (const m of mins) {
      const t = midnight + m * 60000;
      if (t > sinceMs && t <= nowMs) return true;
    }
  }
  return false;
}

/**
 * Re-fetch /api/market/status when the cached copy is older than 2 min or a
 * session boundary was crossed since it landed. Throttled (20s) and
 * single-flight so a failing backend is not hammered by the 30s tick.
 * @returns {Promise<boolean>} whether a fetch was started
 */
export async function refreshMarketStatusIfStale(nowMs = Date.now()) {
  if (_fetchInFlight || nowMs - _lastFetchAttempt < _MIN_REFETCH_GAP_MS) return false;
  const at = _serverStatus ? _serverStatus._at : 0;
  const stale = !_serverStatus
    || nowMs - at > MARKET_STATUS_REFETCH_MS
    || sessionBoundaryCrossedSince(at, nowMs);
  if (!stale) return false;
  _lastFetchAttempt = nowMs;
  _fetchInFlight = true;
  try { await fetchMarketStatus(); } finally { _fetchInFlight = false; }
  return true;
}

/**
 * Resolve current IST weekday + minute-of-day + calendar-date parts
 * from a Date. The year/month/day fields are needed so callers can
 * resolve MCX's DST-aware close time per-date via
 * `mcxNonAgriCloseMinuteOfDay()` — a bare minute-of-day isn't enough to
 * know whether US DST is active for the date in question.
 */
function _istNow(/** @type {Date} */ now) {
  const parts = new Intl.DateTimeFormat('en-GB', {
    weekday: 'short', year: 'numeric', month: '2-digit', day: '2-digit',
    hour: '2-digit', minute: '2-digit', hour12: false,
    timeZone: 'Asia/Kolkata',
  }).formatToParts(now);
  const pick = (t) => (parts.find(p => p.type === t) || {}).value || '';
  const hh = parseInt(pick('hour'), 10) || 0;
  const mm = parseInt(pick('minute'), 10) || 0;
  return {
    weekday: _WD_MAP[pick('weekday')] ?? 0,
    minute:  hh * 60 + mm,
    year:    parseInt(pick('year'), 10) || 1970,
    month:   parseInt(pick('month'), 10) || 1,
    day:     parseInt(pick('day'), 10) || 1,
  };
}

/** MCX's DST-aware IST close minute-of-day for the IST calendar date
 *  carried by an `_istNow()` result. */
function _mcxCloseMinFor(/** @type {{year: number, month: number, day: number}} */ parts) {
  const w = windowFor('mcx', dateKey(parts));
  return w.fromServer ? w.close : mcxNonAgriCloseMinuteOfDay(parts.year, parts.month, parts.day);
}

/** Window (minute-of-day) of `seg` for the IST date in `parts`. */
/** Earlier of the NSE and MCX opens (not an alias of either, so a changed open cannot desync). */
function _anyOpenMin(/** @type {{year: number, month: number, day: number}} */ parts) {
  return Math.min(_win('nse', parts).open, _win('mcx', parts).open);
}

function _win(/** @type {'nse'|'nfo'|'mcx'|'cds'} */ seg, /** @type {{year: number, month: number, day: number}} */ parts) {
  const w = windowFor(seg, dateKey(parts));
  return { open: w.open, close: seg === 'mcx' ? _mcxCloseMinFor(parts) : w.close };
}

// ── Display labels (single source for hour hints in the UI) ──────────────
// Every "opens at / closes at / snapshot at" hint reads the same window the
// gates use (server `sessions` for today, else the one FALLBACK), never a
// hand-typed literal in a component.

/** @param {Date} [now] */
function _todayParts(now = new Date()) { return _istNow(now); }

/** "09:00 IST" — when `seg` opens today. */
export function sessionOpenLabel(/** @type {'nse'|'mcx'|'cds'} */ seg, now = new Date()) {
  return `${fmtHm(_win(seg, _todayParts(now)).open)} IST`;
}

/** "09:00-17:00 IST" — today's full window for `seg`. */
export function sessionWindowLabel(/** @type {'nse'|'mcx'|'cds'} */ seg, now = new Date()) {
  const w = _win(seg, _todayParts(now));
  return `${fmtHm(w.open)}-${fmtHm(w.close)} IST`;
}

/** Earliest open across NSE and MCX, e.g. "09:00 IST" (next-open hint). */
export function nextOpenLabel(now = new Date()) {
  return `${fmtHm(_anyOpenMin(_todayParts(now)))} IST`;
}

/** "15:35 IST" — when the NSE close snapshot is written (NSE close + lag). */
export function closeSnapshotLabel(now = new Date()) {
  return `${fmtHm(_win('nse', _todayParts(now)).close + CLOSE_SNAPSHOT_LAG_MIN)} IST`;
}

/** "05:30-08:00 IST" — public content-refresh window. */
export function contentRefreshLabel() {
  return `${fmtHm(CONTENT_REFRESH.start)}-${fmtHm(CONTENT_REFRESH.end)} IST`;
}

/**
 * Push a fresh status from the backend poller (called by stores.js).
 * Stale-but-present is always preferred over absent — even an hour-old
 * status is better than the time-only fallback on a holiday.
 *
 * @param {{ nse_open: boolean, mcx_open: boolean, any_open: boolean, is_holiday: boolean }} status
 */
export function setServerMarketStatus(status) {
  if (!status || typeof status !== 'object') return;
  _serverStatus = { ...status, _at: Date.now() };
  setSessions(/** @type {any} */ (status).sessions, dateKey(_istNow(new Date())));
  for (const cb of _statusListeners) {
    try { cb(); } catch { /* one bad listener must not break the others */ }
  }
}

/** @type {Set<() => void>} */
const _statusListeners = new Set();

/**
 * Register a callback fired synchronously every time a fresh poll result
 * lands via setServerMarketStatus(). Lets a consumer recompute immediately
 * instead of waiting for its own next timer tick — closes a real race
 * where a component mounts and seeds from the time-of-day fallback a few
 * hundred ms before the in-flight /api/market/status poll resolves (the
 * component would otherwise show a stale value until its next tick, up to
 * 30s later). Returns an unsubscribe function.
 *
 * @param {() => void} cb
 * @returns {() => void}
 */
export function onMarketStatusChange(cb) {
  _statusListeners.add(cb);
  return () => { _statusListeners.delete(cb); };
}

/** Any market segment open. Holiday-aware when the server poll has landed. */
export function isMarketOpen(/** @type {Date} */ now = new Date()) {
  { const st = _liveStatus(); if (st) return st.any_open; }
  const parts = _istNow(now);
  const { weekday, minute } = parts;
  if (weekday === 0 || weekday === 6) return false;
  // MCX closes last of the two segments, so its (DST-aware) close is
  // the "any segment open" upper bound.
  return minute >= _anyOpenMin(parts) && minute <= _mcxCloseMinFor(parts);
}

/** The stock market: cash OR equity F&O still trading (the pollers' "stocks
 *  open"). Per-exchange order hours go through `segmentOpenForExchange()`.
 *  Holiday-aware when the server poll has landed. */
export function isNseOpen(/** @type {Date} */ now = new Date()) {
  { const st = _liveStatus(); if (st) return st.nse_open || !!st.nfo_open; }
  return _clockOpen('nse', now) || _clockOpen('nfo', now);
}

/** IST-clock fallback for one segment window (weekdays only). */
function _clockOpen(/** @type {'nse'|'nfo'|'cds'} */ seg, /** @type {Date} */ now) {
  const parts = _istNow(now);
  const { weekday, minute } = parts;
  if (weekday === 0 || weekday === 6) return false;
  const w = _win(seg, parts);
  return minute >= w.open && minute <= w.close;
}

/** MCX commodity window. Holiday-aware when the server poll has landed.
 *  Close time is DST-aware (23:30 in-DST, 23:55 winter) — see
 *  `_mcxCloseMinFor()` / `./data/mcxCloseTime.js`. */
export function isMcxOpen(/** @type {Date} */ now = new Date()) {
  { const st = _liveStatus(); if (st) return st.mcx_open; }
  const parts = _istNow(now);
  const { weekday, minute } = parts;
  if (weekday === 0 || weekday === 6) return false;
  return minute >= _win('mcx', parts).open && minute <= _mcxCloseMinFor(parts);
}

/** True iff the server flagged today as an NSE-or-MCX holiday. False until
 *  the first poll lands (so callers fall back to "not flagged" rather than
 *  blocking on the network). */
export function isMarketHoliday() {
  const st = _liveStatus();
  return !!(st && st.is_holiday);
}

// ── Book-poller snapshot grace windows ──────────────────────────────────
//
// Consumed by `_tickBookPollers()` in
// `frontend/src/lib/data/marketDataStores.svelte.js`. Two narrow windows
// where the backend's `daily_book` genuinely changes even though
// isNseOpen()/isMcxOpen() are both false, per CLAUDE.md's "Market daily
// window" section:
//   - 08:00 IST: fix_daily_book_prev_close() resets prev_close for the new
//     session (the only moment prev_close changes outside a close
//     snapshot). Window runs until the earlier of NSE/MCX open (MCX,
//     09:00) — once either segment is open, the live
//     isNseOpen()/isMcxOpen() path already fetches, so the grace window
//     only needs to bridge 08:00→open.
//   - MCX close + 15 min: the MCX settlement snapshot write lands 15min
//     after MCX's real (DST-aware) close; +5min buffer absorbs
//     write/cron jitter. The NSE-only 15:45 close snapshot needs no
//     separate window of its own — MCX is still open at 15:45 (closes
//     23:30/23:55), so the live isMcxOpen() path already covers that
//     fetch.
// Outside these two windows the fully-closed span (overnight, weekends,
// holiday clusters) is genuinely static — `daily_book` cannot change
// again until the next of these two writes — so there is nothing worth
// fetching.
const _BOOK_PREMARKET_GRACE_START_MIN = SESSION_RESET_MIN;  // 08:00 IST backend session reset
const _BOOK_POSTCLOSE_GRACE_BUFFER_MIN = 20;     // close+15min write + 5min buffer

/**
 * True iff `minute` falls inside [closeMin, closeMin+20) on the SAME
 * calendar day, clamped to end-of-day — i.e. the part of the post-close
 * grace window that doesn't cross midnight. On a DST-window date
 * (23:30 close) this never wraps. On a winter-window date (23:55 close)
 * this covers only 23:55→23:59:59; the 00:00→00:15 spillover into the
 * NEXT calendar day is handled separately by the wrap check below.
 */
function _postCloseGraceSameDay(/** @type {number} */ minute, /** @type {number} */ closeMin) {
  const graceEnd = Math.min(closeMin + _BOOK_POSTCLOSE_GRACE_BUFFER_MIN, 24 * 60);
  return minute >= closeMin && minute < graceEnd;
}

/**
 * True iff `minute` (today's own minute-of-day) falls inside the part of
 * YESTERDAY's post-close grace window that spilled past midnight —
 * e.g. a winter-window 23:55 close + 20min = 00:15 the next IST day.
 * Mirrors the backend's "check yesterday's wrapped session too" rule
 * (`exchange_clock.py:is_market_active_for_prev_close` /
 * `_session_covers_instant`), which exists for the exact same reason:
 * a post-close window anchored to a close time can land after
 * midnight and a same-day-only check would miss it.
 */
function _postCloseGraceWrapFromYesterday(/** @type {number} */ minute, /** @type {number} */ yesterdayCloseMin) {
  const graceEnd = yesterdayCloseMin + _BOOK_POSTCLOSE_GRACE_BUFFER_MIN;
  if (graceEnd <= 24 * 60) return false; // no wrap on a DST-window (23:30) date
  const wrapEnd = graceEnd - 24 * 60;
  return minute < wrapEnd;
}

/**
 * True only inside the premarket (08:00→market open) or post-MCX-close
 * (DST-aware close→close+20min) snapshot-write windows described above.
 * Book-poller specific — NOT a general "market about to open" signal;
 * do not reuse for other polling decisions. Weekday + holiday-aware via
 * isMarketHoliday() (conservative default: not-a-holiday until the first
 * server poll lands, matching the rest of this module).
 */
export function isBookSnapshotGraceWindow(/** @type {Date} */ now = new Date()) {
  if (isMarketHoliday()) return false;
  const parts = _istNow(now);
  const { weekday, minute } = parts;
  if (weekday !== 0 && weekday !== 6) {
    if (minute >= _BOOK_PREMARKET_GRACE_START_MIN && minute < _anyOpenMin(parts)) return true;
    if (_postCloseGraceSameDay(minute, _mcxCloseMinFor(parts))) return true;
  }
  // Winter-window wrap check: yesterday's own close+20 can spill past
  // midnight into today's first few minutes. Uses YESTERDAY's IST
  // calendar date/weekday — exactly 24h back, which is always safe in
  // Asia/Kolkata since IST observes no DST of its own.
  const yParts = _istNow(new Date(now.getTime() - 24 * 60 * 60 * 1000));
  if (yParts.weekday !== 0 && yParts.weekday !== 6) {
    if (_postCloseGraceWrapFromYesterday(minute, _mcxCloseMinFor(yParts))) return true;
  }
  return false;
}

/**
 * Exchanges with their own hours: currency (CDS/BCD, `cds_open`), equity F&O
 * (NFO/BFO, `nfo_open`) and cash (NSE/BSE, `nse_open`). With no fresh status
 * fall back to the IST clock window. A fresh status WITHOUT the currency / F&O
 * field (older backend) returns null so the caller keeps the cash behaviour.
 * @param {string} exch
 * @returns {boolean | null}
 */
function _ownHoursOpen(exch) {
  const seg = _CURRENCY_HOURS.has(exch) ? 'cds' : _DERIVATIVES_HOURS.has(exch) ? 'nfo'
    : (exch === 'NSE' || exch === 'BSE') ? 'nse' : null;
  if (!seg) return null;
  const st = _liveStatus();
  if (st) {
    const flag = st[`${seg}_open`];
    return typeof flag === 'boolean' ? flag : null;
  }
  return _clockOpen(seg, new Date());
}

/**
 * Per-exchange open/closed resolution — Chain-tab counterpart to, and
 * (2026-12-14) the sole implementation behind, OrderTicket.svelte's own
 * `_mktOpenForExchange()`, which now delegates here rather than carrying
 * its own duplicate branch chain. Classification itself (which segment a
 * code belongs to) is read from the generated exchange registry via
 * `segmentForExchange()` (`./data/exchangeSegment.js`) — the single
 * source of truth both this function and OrderTicket used to hand-copy
 * independently. This function only owns the open/closed TRANSLATION
 * (commodity segment → isMcxOpen(), equity segment → isNseOpen(),
 * unknown → false), since that part is specific to "is this exchange's
 * market open right now", not to exchange classification in general.
 *
 * Mapping (via the registry): MCX/NCO → isMcxOpen() (commodity segment);
 * NSE/BSE, NFO/BFO, CDS/BCD → their own hours (see _ownHoursOpen); any other/
 * unrecognized exchange code → false (fail-closed, matching the
 * backend's "unknown segment → never wrongly allow" convention — a code
 * absent from the registry resolves to `null` from `segmentForExchange()`
 * and is never treated as equity by default).
 *
 * @param {string} exch — already-uppercased exchange code
 * @returns {boolean}
 */
export function segmentOpenForExchange(exch) {
  const segment = segmentForExchange(exch);
  if (segment === 'commodity') return isMcxOpen();
  const own = _ownHoursOpen(exch);
  if (own !== null) return own;
  if (segment === 'equity') return isNseOpen();
  return false;
}

/**
 * Defaults to the real global `setInterval`/`clearInterval`. `stores.js`
 * passes `visibleInterval` instead for `setIntervalFn`, plus a
 * `clearIntervalFn` that invokes the teardown function `visibleInterval`
 * returns — so the shared poll pauses while the tab is hidden and
 * refires immediately on return, the exact behaviour every per-component
 * timer it replaces already had. `setIntervalFn`'s return type is
 * deliberately `any` (not `typeof setInterval`'s numeric handle), since
 * `visibleInterval` returns a teardown function instead.
 *
 * @typedef {object} MarketOpenPollDeps
 * @property {(fn: () => void, ms: number) => any} [setIntervalFn]
 * @property {(handle: any) => void} [clearIntervalFn]
 * @property {number} [intervalMs]
 * @property {(cb: () => void) => () => void} [onStatusChange]
 * @property {() => any} [refreshIfStale]  re-fetch hook; defaults to refreshMarketStatusIfStale
 */

/**
 * Shared market-open poll — a pure, dependency-injectable factory
 * consolidating what used to be four independent 30s `visibleInterval`
 * timers (RefreshButton.svelte, PositionStrip.svelte, OrderTicket.svelte,
 * SymbolPanel.svelte's Chain-tab resolution), each re-invoking
 * isNseOpen()/isMcxOpen() on its own schedule and caching the result in
 * local component `$state`. One instance of this is wired as the
 * `marketOpenStore` singleton in `stores.js`; kept here (not there) so
 * it's independently unit-testable without a Svelte-compiler-dependent
 * harness — `stores.js` transitively imports a runes (`.svelte.js`)
 * module, which this project's plain-Node Vitest config can't evaluate.
 *
 * `isNseOpen()`/`isMcxOpen()` themselves are unchanged — this only
 * centralizes the "recompute every 30s, plus instantly on a fresh
 * /api/market/status poll" orchestration into one place instead of N.
 *
 * Every field on `deps` is injectable for tests; each defaults to the
 * real browser/global implementation.
 *
 * @param {MarketOpenPollDeps} [deps]
 * @returns {{
 *   read: () => { nseOpen: boolean, mcxOpen: boolean },
 *   start: (onChange: (state: { nseOpen: boolean, mcxOpen: boolean }) => void) => () => void,
 * }}
 */
export function createMarketOpenPoll(deps = {}) {
  const _setInterval = deps.setIntervalFn ?? setInterval;
  const _clearInterval = deps.clearIntervalFn ?? clearInterval;
  const intervalMs = deps.intervalMs ?? 30_000;
  const _onStatusChange = deps.onStatusChange ?? onMarketStatusChange;
  const _refreshIfStale = deps.refreshIfStale ?? (() => refreshMarketStatusIfStale());

  function read() {
    return { nseOpen: isNseOpen(), mcxOpen: isMcxOpen() };
  }

  /**
   * Starts the shared timer + status-change subscription. `onChange`
   * fires immediately with the current reading (so a fresh subscriber
   * never renders a stale seed value), then on every interval tick and
   * every landed /api/market/status poll. Returns a teardown function.
   *
   * @param {(state: { nseOpen: boolean, mcxOpen: boolean }) => void} onChange
   * @returns {() => void}
   */
  function start(onChange) {
    onChange(read());
    const id = _setInterval(() => {
      // Stale-status re-fetch (audit 2C); a landed fetch re-notifies via
      // onStatusChange. Never let a refresh failure break the tick.
      try { Promise.resolve(_refreshIfStale()).catch(() => {}); } catch { /* ignore */ }
      onChange(read());
    }, intervalMs);
    const unsubStatus = _onStatusChange(() => onChange(read()));
    return () => {
      _clearInterval(id);
      unsubStatus();
    };
  }

  return { read, start };
}

/**
 * One-shot fetch of /api/market/status. Stores.js wires this into a
 * 5-min visibleInterval. Resolves silently on failure so a backend
 * outage just leaves the time-only fallback active.
 */
export async function fetchMarketStatus() {
  if (!browser) return;
  try {
    const r = await fetch('/api/market/status', { credentials: 'include' });
    if (!r.ok) return;
    const j = await r.json();
    setServerMarketStatus(j);
  } catch { /* silent — fallback stays active */ }
}
