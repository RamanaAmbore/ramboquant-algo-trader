/**
 * bookRows.js — the ONE per-row selector and totals reducer for the book
 * (positions + holdings). No runes, no stores: the caller injects the
 * symbolStore tick, which is used only while the row's own exchange is open. portfolioStore, Pulse, dashboard, Performance,
 * derivatives and NavBreakdown all read these figures.
 *
 * Selected fields are added next to the raw broker fields, which are never
 * overwritten (Day P&L reads raw `pnl`, so overwriting it would feed the live
 * lifetime figure back into Day P&L):
 *   _live_ltp  tick (open exchange only), else the polled last_price
 *   _live_pnl  lifetime P&L, tick-live
 *   _day_pnl   positions: baseline diff, poll-only. holdings: tick-live
 *   _prev_mv   previous-session value (the Day % denominator), null if unknown
 *   _day_pct   _day_pnl / _prev_mv * 100
 *   _qty _avg _pnl_pct  (holdings also _inv_val, _cur_val)
 *
 * On a position the tick enters as a delta, `(tick - last_price) * qty`. It is
 * linear in qty, so lot splits and closed/open splits sum back to the raw row.
 */
import {
  baseDayPnlForPosition, holdingDayPnl, holdingPrevMv, positionPrevMv,
  dayChangePct, isOpenedToday,
} from './nav.js';
import { closedEntryAvg } from './closedQty.js';
import { segmentOpenForExchange } from '../marketHours.js';

const _n = (/** @type {any} */ v) => (Number.isFinite(Number(v)) ? Number(v) : 0);
const _sym = (/** @type {any} */ r) => String(r?.tradingsymbol || r?.symbol || '').toUpperCase();
const _acct = (/** @type {any} */ r) => String(r?.account || '').toUpperCase();
const _pos = (/** @type {any} */ v) => (v != null && Number(v) > 0 ? Number(v) : null);

/**
 * The tick a row may use: null while its exchange is closed, so a leftover SSE
 * or quote value never moves the settled snapshot.
 * @param {any} r
 * @param {number|null|undefined} tick
 * @param {string} [exch] used when the row carries no exchange
 */
function _openTick(r, tick, exch = '') {
  const v = _pos(tick);
  return v != null && segmentOpenForExchange(String(r?.exchange || exch).toUpperCase()) ? v : null;
}

/**
 * Market value of a merged holdings row: the shown LTP x shares while its
 * exchange is open, else the selector's settled value.
 * @param {any} row merged Pulse row (`qty_hold`, `_cur_val_fallback`)
 * @param {number} ltp the row's displayed LTP, 0 when none
 */
export function holdingRowValue(row, ltp) {
  const qty = Math.abs(_n(row?.qty_hold));
  const v = _openTick(row, ltp, 'NSE');
  return v != null && qty !== 0 ? v * qty : _n(row?._cur_val_fallback);
}

/**
 * Tick-live lifetime P&L of one row. The broker's polled `pnl` plus the price
 * move since that poll, so booked (partial-close) P&L inside `pnl` is kept.
 * @param {any} r
 * @param {number|null|undefined} tick
 * @returns {number}
 */
export function lifetimePnl(r, tick) {
  const pnl = _n(r?.pnl);
  const ltp = _pos(tick);
  const qty = _n(r?.quantity ?? r?.qty);
  if (ltp == null || qty === 0) return pnl;
  const last = _pos(r?.last_price ?? r?.ltp);
  if (last != null) return pnl + (ltp - last) * qty;
  const avg = _pos(r?.average_price ?? r?.avg_cost);
  return avg != null ? (ltp - avg) * qty + _n(r?.realised) : pnl;
}

/** P&L % over cost basis; null without one. */
function _pnlPct(/** @type {any} */ r, /** @type {number} */ pnl) {
  const qty = _n(r?.quantity);
  let basis = Math.abs(_n(r?.average_price) * qty);
  if (qty === 0) {
    const ce = closedEntryAvg(r);
    basis = ce && ce.qty > 0 ? Math.abs(ce.avg * ce.qty) : 0;
  }
  return basis > 0 ? (pnl / basis) * 100 : null;
}

/**
 * Selected positions row. A position opened today keeps the polled lifetime
 * figure so it always equals its (poll-only) Day P&L.
 * @param {any} r raw broker row
 * @param {number|null} [tick] symbolStore ltp; pass null for a sim/paper book
 */
export function selectPosition(r, tick = null) {
  const live = isOpenedToday(r) ? null : _openTick(r, tick);
  const pnl = lifetimePnl(r, live);
  const day = baseDayPnlForPosition(r);
  const prevMv = positionPrevMv(r);
  return {
    ...r,
    _live_ltp: live ?? (r?.last_price ?? null),
    _live_pnl: pnl,
    _day_pnl: day,
    _prev_mv: prevMv,
    _day_pct: prevMv != null && prevMv > 0 ? dayChangePct(day, prevMv) : null,
    _qty: _n(r?.quantity),
    _avg: _n(r?.average_price),
    _pnl_pct: _pnlPct(r, pnl),
  };
}

/**
 * Selected holdings row. Day P&L, lifetime P&L and value share one LTP.
 * Uses `quantity` only (never opening_quantity: sold shares live in positions).
 * @param {any} h raw broker row
 * @param {number|null} [tick] symbolStore ltp
 */
export function selectHolding(h, tick = null) {
  const live = _openTick(h, tick, 'NSE');
  const qty = _n(h?.quantity);
  const last = _pos(h?.last_price);
  // A CNC holding's lifetime P&L is all unrealised: (tick - avg) x remaining qty.
  const avg = _pos(h?.average_price);
  const pnl = live != null && avg != null && qty !== 0 ? (live - avg) * qty : _n(h?.pnl);
  const day = holdingDayPnl(h, live);
  const prevMv = holdingPrevMv(h);
  const ltp = live ?? last;
  // Value: tick x qty, else last_price x qty, else the broker's cur_val
  // (which can equal inv_val when last_price is 0, so it is last).
  const curVal = ltp != null && qty !== 0 ? ltp * qty : _n(h?.cur_val);
  const invVal = h?.inv_val != null ? _n(h.inv_val) : _n(h?.average_price) * qty;
  return {
    ...h,
    _live_ltp: ltp,
    _live_pnl: pnl,
    _day_pnl: day,
    _prev_mv: prevMv,
    _day_pct: prevMv != null && prevMv > 0 ? dayChangePct(day, prevMv) : null,
    _qty: qty,
    _avg: _n(h?.average_price),
    _inv_val: invVal,
    _cur_val: curVal,
    _pnl_pct: invVal > 0 ? (pnl / invVal) * 100 : null,
  };
}

/**
 * Select a whole book.
 * @param {any[]|null|undefined} rows
 * @param {(sym: string) => (number|null|undefined)} [ltpOf]
 */
export function selectPositions(rows, ltpOf) {
  return (rows ?? []).map((r) => selectPosition(r, ltpOf?.(_sym(r)) ?? null));
}
/** @param {any[]|null|undefined} rows @param {(sym: string) => (number|null|undefined)} [ltpOf] */
export function selectHoldings(rows, ltpOf) {
  return (rows ?? []).map((r) => selectHolding(r, ltpOf?.(_sym(r)) ?? null));
}

/**
 * @typedef {{ day_pnl: number, pnl: number, prev_mv: number, dayPct: number|null,
 *   inv_val: number, cur_val: number, pnl_pct: number|null, count: number }} BookTotals
 */

/** @returns {BookTotals} */
const _zero = () => ({ day_pnl: 0, pnl: 0, prev_mv: 0, dayPct: null, inv_val: 0, cur_val: 0, pnl_pct: null, count: 0 });

/** @param {BookTotals} t @param {any} r */
function _add(t, r) {
  t.count += 1;
  t.day_pnl += _n(r._day_pnl);
  t.pnl += _n(r._live_pnl);
  t.prev_mv += _n(r._prev_mv);
  t.inv_val += _n(r._inv_val);
  t.cur_val += _n(r._cur_val);
}

/** @param {BookTotals} t */
function _finish(t) {
  t.dayPct = t.prev_mv > 0 ? dayChangePct(t.day_pnl, t.prev_mv) : null;
  t.pnl_pct = t.inv_val > 0 ? (t.pnl / t.inv_val) * 100 : null;
  return t;
}

/**
 * Totals over selected rows. Filters (account, strategy, root) are predicates.
 * @param {any[]|null|undefined} rows
 * @param {(r: any) => boolean} [keep]
 * @returns {BookTotals}
 */
export function sumRows(rows, keep) {
  const t = _zero();
  for (const r of rows ?? []) if (!keep || keep(r)) _add(t, r);
  return _finish(t);
}

/**
 * Totals grouped by any key (default: upper-cased account).
 * @param {any[]|null|undefined} rows
 * @param {(r: any) => boolean} [keep]
 * @param {(r: any) => string} [keyOf]
 * @returns {Record<string, BookTotals>}
 */
export function totalsBy(rows, keep, keyOf = _acct) {
  /** @type {Record<string, BookTotals>} */
  const by = {};
  for (const r of rows ?? []) {
    if (keep && !keep(r)) continue;
    _add(by[keyOf(r)] ??= _zero(), r);
  }
  for (const t of Object.values(by)) _finish(t);
  return by;
}

// ── Surface row builders ────────────────────────────────────────────────────

/** A selected positions row as a grid shows it (display fields = selector). */
export function gridPositionRow(/** @type {any} */ r) {
  return {
    ...r,
    pnl: r._live_pnl,
    pnl_percentage: r._pnl_pct,
    last_price: r._live_ltp,
    day_change_val: r._day_pnl,
    day_change_percentage: r._day_pct,
  };
}

/** A selected holdings row as a grid shows it. */
export function gridHoldingRow(/** @type {any} */ r) {
  return { ...gridPositionRow(r), cur_val: r._cur_val, inv_val: r._inv_val };
}

/**
 * Per-account summary rows plus the TOTAL over the same rows. Both spellings
 * of the day figure (`day_pnl` Pulse, `day_change_val` Performance).
 * @param {any[]} rows selected rows
 * @param {(r: any) => boolean} [keep]
 * @returns {{ body: any[], total: any[] }}
 */
export function summaryRows(rows, keep) {
  const shape = (/** @type {string} */ account, /** @type {BookTotals} */ t) => ({
    account,
    day_pnl: t.day_pnl,
    day_change_val: t.day_pnl,
    day_change_percentage: t.dayPct,
    day_prev_val: t.prev_mv,
    pnl: t.pnl,
    pnl_percentage: t.pnl_pct,
    cur_val: t.cur_val,
    inv_val: t.inv_val,
  });
  const by = totalsBy(rows, keep, (r) => String(r?.account || ''));
  delete by[''];
  const body = Object.entries(by).map(([a, t]) => shape(a, t));
  return { body, total: body.length ? [shape('TOTAL', sumRows(rows, keep))] : [] };
}

/**
 * Winners / losers candidates: one row per symbol, ranked by Day P&L for both
 * positions and holdings. `pnl` is the Day P&L; `day_pct` is Σ day / Σ previous
 * value across the accounts holding the symbol. Zero-sum symbols are dropped.
 * @param {any[]} rows selected rows
 */
export function moverRows(rows) {
  /** @type {Map<string, any[]>} */
  const bySym = new Map();
  for (const r of rows ?? []) {
    const sym = String(r?.tradingsymbol || r?.symbol || '');
    if (!sym) continue;
    const list = bySym.get(sym);
    if (list) list.push(r); else bySym.set(sym, [r]);
  }
  const out = [];
  for (const [symbol, list] of bySym) {
    const t = sumRows(list);
    if (t.day_pnl === 0) continue;
    const ltp = list.map((r) => Number(r._live_ltp) || 0).find(Boolean) ?? 0;
    out.push({ symbol, pnl: t.day_pnl, day_pct: t.dayPct, ltp, inv_val: t.inv_val, kind: 'user' });
  }
  return out;
}

/**
 * Tick-live lifetime P&L of a derivatives-page row (`qty` / `ltp` / `avg_cost`
 * shape). Only live F&O rows take the tick: sim and draft books are
 * synthetic, equity rows are already tick-live from `selectHolding`.
 * @param {any} c
 * @param {number|null|undefined} tick
 */
export function liveRowPnl(c, tick) {
  if (c?.source !== 'live' || c?.kind === 'eq' || c?._openedToday || c?._provisional) return _n(c?.pnl);
  return lifetimePnl(c, _openTick(c, tick));
}
