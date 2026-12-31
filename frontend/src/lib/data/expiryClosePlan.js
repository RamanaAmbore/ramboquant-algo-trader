/**
 * expiryClosePlan.js — pure mapping of the BACKEND expiry close plan
 * (GET /api/expiry/close-plan) to the Exp Close and Paired grid rows
 * (issues 126, 179).
 *
 * The browser no longer nets legs or classifies moneyness: the backend plan
 * is the SSOT. This module only PRESENTS it: one row per position, the lots
 * covered by the plan's netting and the lots still to close, the pair group,
 * ordering, and the join to the live candidate row (LTP / avg / P&L / real
 * account) the grid already carries.
 *
 * `_covered` / `_toClose` are lots; null means "not known" (shown as a dash,
 * never 0). `_toCloseQty` is the signed contract quantity to close.
 */

import { maskAccountIdsInText, compareAccountsBy } from '$lib/account.js';
import { consolidateLotSplitPieces } from '$lib/data/lotPairSplit.js';
import { bucketRank, labelGroups } from '$lib/data/expiryBuckets.js';
import { resolveExpiryCloseDateTime } from '$lib/data/mcxCloseTime.js';

/**
 * Masked form of an account id (`ZG0000` -> `ZG####`), mirroring the backend
 * mask so a plan leg can be joined to a candidate row.
 * @param {string|null|undefined} a
 */
export function maskAcct(a) {
  return maskAccountIdsInText(String(a || ''));
}

/**
 * Index live candidate rows by `leg_key` (the backend join key, carried on
 * every positions row). Rows without a leg_key (drafts, holdings, sim rows)
 * are indexed only by the legacy masked account + symbol key, used solely for
 * a plan leg that itself has no leg_key.
 * @param {any[]} candidates
 */
function _indexCandidates(candidates) {
  /** @type {Map<string, any[]>} */
  const byKey = new Map();
  /** @type {Map<string, any[]>} */
  const legacy = new Map();
  const add = (m, k, c) => { const a = m.get(k); if (a) a.push(c); else m.set(k, [c]); };
  for (const c of candidates || []) {
    if (!c || c.source === 'draft') continue;
    if (c.leg_key) add(byKey, String(c.leg_key), c);
    const sym = String(c.symbol || '').toUpperCase();
    for (const acct of new Set([String(c.account || ''), maskAcct(c.account)])) {
      add(legacy, `${acct}|${sym}`, c);
    }
  }
  return { byKey, legacy };
}

/**
 * Join a plan leg to its candidate row by `leg_key` equality. One leg_key can
 * map to several display pieces (closed/reopened or lot split): the first
 * open piece wins. Legacy fallback (masked account + symbol, unique only)
 * applies ONLY to a leg that carries no leg_key.
 * @param {{byKey: Map<string, any[]>, legacy: Map<string, any[]>}} idx
 * @param {any} leg
 */
function _join(idx, leg) {
  if (leg.leg_key) {
    const hit = idx.byKey.get(String(leg.leg_key));
    if (!hit || !hit.length) return null;
    return hit.find(c => Number(c.qty) !== 0) || hit[0];
  }
  const hit = idx.legacy.get(`${leg.account}|${String(leg.symbol || '').toUpperCase()}`);
  return hit && hit.length === 1 ? hit[0] : null;
}

/** Rows of the broker book: open quantity only; drafts and sim rows are not it. */
function _openBook(rows) {
  return _indexCandidates(consolidateLotSplitPieces(rows || [])
    .filter(c => (!c?.source || c.source === 'live') && Number(c?.qty) !== 0));
}

/**
 * Net open quantity the book holds for a plan leg; 0 when it holds none. The
 * grid lists a leg only while the book does.
 */
function _openQty(book, leg) {
  const hits = leg.leg_key ? book.byKey.get(String(leg.leg_key))
    : book.legacy.get(`${leg.account}|${String(leg.symbol || '').toUpperCase()}`);
  if (!leg.leg_key && hits && hits.length > 1) return 0;  // account not identifiable
  return (hits || []).reduce((s, c) => s + Number(c.qty), 0);
}

/**
 * Changes only when a live quantity changes (never on a price tick); the page
 * reloads the plan on it.
 * @param {any[]} candidates
 */
export function planBookSignature(candidates) {
  return (candidates || [])
    .filter(c => c?.source === 'live')
    .map(c => `${c.leg_key || `${c.account}|${c.symbol}`}:${c.qty}`)
    .sort()
    .join(',');
}

/** Contract size of a plan leg (contracts per lot); null when not known. */
function _lotSize(leg, base) {
  const lots = Math.abs(Number(leg.lots) || 0);
  const q = Math.abs(Number(leg.qty) || 0);
  if (lots > 0 && q > 0) return q / lots;
  const ls = Number(base?.lot_size) || 0;
  return ls > 0 ? ls : null;
}

/**
 * One entry per position: a future offsetting two expiries comes as two plan
 * legs with one `leg_key`; they merge, and so do their pairs.
 * @param {any[]} legs
 * @returns {{legs: any[], groupOf: (leg: any) => string|null}}
 */
function _mergeLegs(legs) {
  /** @type {Map<string, string>} pair_id -> parent pair_id */
  const parent = new Map();
  const find = (p) => { let r = p; while (parent.has(r)) r = parent.get(r); return r; };
  /** @type {Map<string, any>} */
  const byKey = new Map();
  for (const leg of legs || []) {
    const key = String(leg.leg_key || leg.id);
    const prev = byKey.get(key);
    if (!prev) { byKey.set(key, { ...leg }); continue; }
    if (leg.pair_id && prev.pair_id) {
      const a = find(prev.pair_id);
      const b = find(leg.pair_id);
      if (a !== b) parent.set(b, a);
    }
    if (leg.option_type === 'FUT') {
      const size = _lotSize(prev, null) || _lotSize(leg, null);
      const held = Math.abs(Number(prev.position_qty ?? prev.qty) || 0);
      const used = (prev.pair_id ? Number(prev.qty) || 0 : 0) + (leg.pair_id ? Number(leg.qty) || 0 : 0);
      if (leg.pair_id || prev.pair_id) {
        prev.qty = Math.sign(used) * Math.min(Math.abs(used), held || Math.abs(used));
        prev.lots = null;
        prev._contractsPerLot = size;
      }
      prev.pair_id = prev.pair_id || leg.pair_id;
    }
  }
  return { legs: [...byKey.values()], groupOf: (leg) => (leg.pair_id ? find(leg.pair_id) : null) };
}

/** True when the plan does not know what this leg needs. */
function _unknown(leg) {
  return leg.moneyness === 'UNKNOWN' || leg.reason_code === 'UNKNOWN';
}

/**
 * Covered and to-close quantities of one plan leg, in contracts (signed).
 * A future only covers; the engine never closes it.
 */
function _amounts(leg) {
  const qty = Number(leg.qty) || 0;
  if (leg.option_type === 'FUT') {
    return { covered: leg.pair_id ? qty : 0, toClose: 0 };
  }
  const resid = Number(leg.residual_qty) || 0;
  const toClose = leg.needs_close ? (resid || qty) : 0;
  return { covered: leg.pair_id ? qty - resid : 0, toClose };
}

/**
 * Build the row of one plan leg. `stale` (the leg or its netting partner
 * changed since the plan was made) and unknown moneyness give no numbers.
 */
function _legRow(leg, base, seg, { openQty, stale, group }) {
  const size = leg._contractsPerLot || _lotSize(leg, base);
  const amounts = stale || _unknown(leg) ? null : _amounts(leg);
  const lots = (q) => (q === 0 ? 0 : (size ? Math.abs(q) / size : null));
  const toClose = amounts ? lots(amounts.toClose) : null;
  return {
    ...base,
    qty: openQty,
    kind: leg.option_type === 'FUT' ? 'fut' : 'opt',
    _segment: seg,
    _planLegId: leg.id,
    _legKey: leg.leg_key || null,
    _pairKey: group ? `${seg}:${group}` : null,
    _covered: amounts ? lots(amounts.covered) : null,
    _toClose: toClose,
    _toCloseQty: amounts?.toClose || null,
    _replanning: stale,
    _unknown: !amounts,
    _reason: amounts ? String(leg.reason || '') : '',
    _band: amounts?.toClose ? 'close' : (group ? 'netted' : 'otm'),
  };
}

/**
 * Order rows so a pair stays together (its future last), groups by bucket
 * (`expiryBuckets.js`), then account (display order, #79) and symbol; tint and
 * label each pair.
 * @param {any[]} rows
 * @param {Record<string, number>} [orderMap]
 * @returns {any[]}
 */
export function orderByPair(rows, orderMap) {
  /** @type {Map<any, any[]>} */
  const groups = new Map();
  for (const r of rows) {
    const k = r._pairKey || r;
    const g = groups.get(k);
    if (g) g.push(r); else groups.set(k, [r]);
  }
  const sym = (r) => String(r.symbol || '');
  const within = (a, b) => (Number(a.kind === 'fut') - Number(b.kind === 'fut')) || sym(a).localeCompare(sym(b));
  const account = compareAccountsBy(orderMap);
  const list = [...groups.values()].map((g) => g.sort(within));
  list.sort((a, b) => (bucketRank(a) - bucketRank(b))
    || account(String(a[0].account || ''), String(b[0].account || ''))
    || sym(a[0]).localeCompare(sym(b[0])));
  let tint = 0;
  for (const g of list) {
    if (!g[0]._pairKey) continue;
    for (const r of g) r._pairTint = tint;
    tint = (tint + 1) % 5;
  }
  return labelGroups(list);
}

/** Pair groups holding a leg that changed or left the book. */
function _staleGroups(legs, groupOf, book) {
  const stale = new Set();
  for (const leg of legs) {
    if (leg.pair_id && _openQty(book, leg) !== Number(leg.position_qty ?? leg.qty)) stale.add(groupOf(leg));
  }
  return stale;
}

/**
 * Map a close plan to the grid's `{ equity, commodity }` row sets.
 *
 * @param {{exchanges?: any[]}|null|undefined} plan
 * @param {any[]} candidates live candidate rows (joined for LTP/P&L/real account)
 * @param {any[]} [bookRows] the whole broker book (defaults to `candidates`):
 *   it decides which legs are listed, whatever the page's filters show
 * @param {Record<string, number>} [orderMap] account display order
 * @returns {{equity: any[], commodity: any[]}}
 */
export function planToBandRows(plan, candidates, bookRows = candidates, orderMap) {
  const result = { equity: /** @type {any[]} */ ([]), commodity: /** @type {any[]} */ ([]) };
  // The Legs grid splits one position into lot pieces; a plan leg is the whole.
  const idx = _indexCandidates(consolidateLotSplitPieces(candidates || []));
  const book = _openBook(bookRows);
  for (const ex of plan?.exchanges || []) {
    const seg = ex.exchange === 'MCX' ? 'commodity' : 'equity';
    const { legs, groupOf } = _mergeLegs(ex.legs);
    const staleGroups = _staleGroups(legs, groupOf, book);
    const rows = [];
    for (const leg of legs) {
      const openQty = _openQty(book, leg);
      if (!openQty) continue;                       // not in the book: not listed
      const group = groupOf(leg);
      const stale = openQty !== Number(leg.position_qty ?? leg.qty)
        || (!!group && staleGroups.has(group));
      const base = { ..._join(idx, leg) || _join(book, leg) };
      rows.push(_legRow(leg, base, seg, { openQty, stale, group }));
    }
    result[seg].push(...rows);
  }
  result.equity = orderByPair(result.equity, orderMap);
  result.commodity = orderByPair(result.commodity, orderMap);
  return result;
}

/** An open position (not a draft, not an equity holding). */
function _isActivePosition(c) {
  return !!c && c.source !== 'draft' && c.kind !== 'eq' && Number(c.qty) !== 0;
}

const _acctSym = (c) => `${String(c.account || '')}|${String(c.symbol || '').toUpperCase()}`;

/**
 * True when a live row's contract has closed: its session on the expiry day is
 * over, or the row is already flagged expired. The server plan leaves such a
 * contract out (#177). An unknown expiry keeps the row, as the server does.
 */
function _contractClosed(c, getInstrument, nowMs) {
  if (c.source && c.source !== 'live') return false;  // sim: not the real clock
  if (c._expiredFrozen) return true;
  const inst = getInstrument(String(c.symbol || '').toUpperCase());
  if (!inst?.x) return false;
  return nowMs >= resolveExpiryCloseDateTime(inst.x, (inst.e || c.exchange) === 'MCX').getTime();
}

/**
 * Rows of the Paired view: the plan's rows (paired and netted as the server
 * netted them) plus every open position the plan does not know, with no
 * numbers; a closed contract is not one of them. A row with lots to close keeps its `_toCloseQty`, so a click seeds
 * the same quantity as Exp Close; a manual close is never blocked here.
 *
 * @param {{equity: any[], commodity: any[]}} planRows from `planToBandRows`
 * @param {any[]} candidates live candidate rows
 * @param {Record<string, number>} [orderMap]
 * @param {{getInstrument?: (sym: string) => any, nowMs?: number}} [clock]
 * @returns {any[]}
 */
export function planToPairedRows(planRows, candidates, orderMap,
  { getInstrument = () => null, nowMs = Date.now() } = {}) {
  const planned = [...planRows.equity, ...planRows.commodity]
    .map((r) => ({ ...r, _replanning: false }));
  const keys = new Set(planned.map((r) => r.leg_key).filter(Boolean));
  const names = new Set(planned.map(_acctSym));
  const rest = consolidateLotSplitPieces(candidates || [])
    .filter((c) => _isActivePosition(c) && !(c.leg_key ? keys.has(c.leg_key) : names.has(_acctSym(c))))
    .filter((c) => !_contractClosed(c, getInstrument, nowMs))
    .map((c) => ({ ...c, _covered: null, _toClose: null, _toCloseQty: null, _pairKey: null, _unknown: true }));
  return orderByPair([...planned, ...rest], orderMap);
}

/**
 * Rows of the Exp Close view: both segments under one set of headings and one
 * run of C/N numbers.
 * @param {{equity: any[], commodity: any[]}} bands from `planToBandRows`
 * @param {Record<string, number>} [orderMap]
 */
export function planToExpiryRows(bands, orderMap) {
  return orderByPair([...bands.equity, ...bands.commodity].map((r) => ({ ...r })), orderMap);
}

/**
 * Per-exchange notices for a plan that is not fully known: `degraded` (a
 * position frame was a substitute) or `unavailable` (the scan failed, the
 * plan is NOT known, so an empty grid must not read as "nothing to close").
 * @param {{exchanges?: any[]}|null|undefined} plan
 * @returns {{exchange: string, status: 'degraded'|'unavailable', text: string}[]}
 */
export function planNotices(plan, error = '') {
  const out = [];
  if (error) {
    out.push({ exchange: 'ALL', status: 'unavailable',
      text: `Close preview failed to load - ${maskAccountIdsInText(String(error))}` });
  }
  for (const ex of plan?.exchanges || []) {
    if (ex.status !== 'degraded' && ex.status !== 'unavailable') continue;
    const head = ex.status === 'unavailable'
      ? `${ex.exchange}: close plan unavailable`
      : `${ex.exchange}: close plan degraded`;
    out.push({ exchange: ex.exchange, status: ex.status,
      text: ex.note ? `${head} - ${maskAccountIdsInText(String(ex.note))}` : head });
  }
  return out;
}

/**
 * Why the Expiry-close grid has no rows.
 * @param {{plan: any, error: string, underlying: string, expiries: string[], bookError?: boolean}} s
 */
export function planEmptyText({ plan, error, underlying, expiries, bookError = false }) {
  if (bookError) return 'The position book could not be read, so no positions are listed. Check the broker.';
  if (error) return 'The close preview did not load, so it is not known what would be closed.';
  if (!plan) return 'Loading close preview…';
  if ((plan.exchanges || []).some(ex => ex.status === 'unavailable')) {
    return 'The close preview is not known. Check the book.';
  }
  if ((plan.exchanges || []).some(ex => ex.legs?.length)) {
    return 'The position book does not show any of these positions as open.';
  }
  const when = expiries?.length ? ` for expiry ${expiries.join(', ')}` : '';
  return `No open option or future positions in ${underlying}${when} for the selected accounts.`;
}

/** Count of rows that still need a manual close (dropdown label). */
export function planCloseCount(bands) {
  return [...bands.equity, ...bands.commodity].filter(r => r._toCloseQty).length;
}

/**
 * TOTAL of "to close" lots over `rows`; null when any row is not known.
 * @param {any[]} rows
 * @returns {number|null}
 */
export function planToCloseTotal(rows) {
  if (rows.some((r) => r._toClose == null)) return null;
  return rows.reduce((s, r) => s + r._toClose, 0);
}
