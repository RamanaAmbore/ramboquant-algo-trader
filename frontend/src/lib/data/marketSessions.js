/**
 * marketSessions.js — today's trading window per segment (GAP-79, #25).
 *
 * `/api/market/status` carries `sessions: { nse|nfo|mcx|cds: { open, close, special } }`
 * resolved by the backend (YAML segment hours, MCX DST close, a same-day special
 * session such as Muhurat replacing the regular window). The gates in
 * `marketHours.js` read this instead of a second copy of the hours.
 *
 * FALLBACK below is the ONE place the frontend keeps literal hours, used only
 * until a status carrying `sessions` has landed for the current IST date (cold
 * start, older backend) or for a segment the payload omits. Pure module, no
 * `$app/environment` import, unit-testable directly.
 */

const hm = (h, m = 0) => h * 60 + m;

/** The only literal market hours in the frontend gate (cold-start fallback). */
export const FALLBACK = Object.freeze({
  nse: Object.freeze({ open: hm(9, 15), close: hm(15, 30) }),   // cash (NSE/BSE)
  nfo: Object.freeze({ open: hm(9, 15), close: hm(15, 45) }),   // equity F&O (NFO/BFO)
  mcx: Object.freeze({ open: hm(9, 0), close: null }),   // close: DST-aware, mcxCloseTime.js
  cds: Object.freeze({ open: hm(9, 0), close: hm(17, 0) }),
});
/**
 * Public content-refresh window (IST). Backend wakes the daily content cycle at
 * 05:30 and finishes before the 08:00 session reset; the public Market page
 * reads this one value for every "next refresh" hint.
 */
export const CONTENT_REFRESH = Object.freeze({ start: hm(5, 30), end: hm(8, 0) });
/** NSE close snapshot lands this many minutes after the NSE close. */
export const CLOSE_SNAPSHOT_LAG_MIN = 5;
/** 08:00 IST: backend session reset (prev_close rewrite); book-poller grace start. */
export const SESSION_RESET_MIN = hm(8, 0);

/** @type {{ date: string, windows: Record<string, {open: number, close: number, special: boolean}> } | null} */
let _state = null;

/** "HH:MM" -> minute-of-day, or null when malformed. */
export function parseHm(s) {
  const m = /^(\d{1,2}):(\d{2})$/.exec(String(s ?? ''));
  if (!m) return null;
  const h = +m[1], mi = +m[2];
  return h < 24 && mi < 60 ? h * 60 + mi : null;
}

/** minute-of-day -> "HH:MM". */
export function fmtHm(/** @type {number} */ min) {
  return `${String(Math.floor(min / 60) % 24).padStart(2, '0')}:${String(min % 60).padStart(2, '0')}`;
}

/** IST calendar-date key `YYYY-MM-DD` for a parts object ({year, month, day}). */
export const dateKey = (p) =>
  `${p.year}-${String(p.month).padStart(2, '0')}-${String(p.day).padStart(2, '0')}`;

/**
 * Remember the windows from a status payload, stamped with the IST date they
 * were resolved for. A payload without usable `sessions` clears nothing it
 * already holds for the same date.
 * @param {any} sessions
 * @param {string} istDate
 */
export function setSessions(sessions, istDate) {
  if (!sessions || typeof sessions !== 'object') return;
  /** @type {Record<string, any>} */
  const windows = {};
  for (const seg of ['nse', 'nfo', 'mcx', 'cds']) {
    const w = sessions[seg];
    const open = parseHm(w?.open), close = parseHm(w?.close);
    if (open !== null && close !== null) windows[seg] = { open, close, special: !!w.special };
  }
  if (Object.keys(windows).length) _state = { date: istDate, windows };
}

/** Window for `seg` on `istDate`: server value when known for that date, else FALLBACK. */
export function windowFor(/** @type {'nse'|'nfo'|'mcx'|'cds'} */ seg, /** @type {string} */ istDate) {
  const w = _state && _state.date === istDate ? _state.windows[seg] : null;
  return w ? { open: w.open, close: w.close, fromServer: true } : { ...FALLBACK[seg], fromServer: false };
}

export function _resetSessionsForTests() { _state = null; }
