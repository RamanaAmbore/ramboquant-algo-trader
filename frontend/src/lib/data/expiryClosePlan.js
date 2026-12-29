/**
 * expiryClosePlan.js — pure mapping of the BACKEND expiry close plan
 * (GET /api/expiry/close-plan) to the Expiry-close grid rows (issue 126).
 *
 * The browser no longer nets legs or classifies moneyness: the backend plan
 * is the SSOT. This module only PRESENTS it: band, pair tint, short display
 * ids, reason text, order-status chip, ordering, and the join to the live
 * candidate row (LTP / avg / P&L / real account) the grid already carries.
 *
 * Internal band keys stay `close | netted | otm` (the row template, CSS and
 * composition key on them); the display labels are "to close / netted / ok".
 */

import { maskAccountIdsInText, compareAccountsBy } from '$lib/account.js';
import { consolidateLotSplitPieces } from '$lib/data/lotPairSplit.js';

/** Band sort order — close first, then netted, then the no-action rows. */
const BAND_ORDER = { close: 0, netted: 1, otm: 2 };

/** Display label per internal band key (plan vocabulary: to-close / netted / ok). */
export const PLAN_BAND_LABEL = { close: 'to-close', netted: 'netted', otm: 'ok' };

/** Order-status chip text. null/undefined status = no chip. */
export const ORDER_STATUS_LABEL = {
  HELD: 'held', OPEN: 'open', FILLED: 'filled', REJECTED: 'rejected',
  CANCELLED: 'cancelled', UNFILLED: 'unfilled', OPERATOR_CANCELLED: 'op-cancelled',
};

/**
 * Masked form of an account id (`ZG0790` -> `ZG####`), mirroring the backend
 * mask so a plan leg can be joined to a candidate row.
 * @param {string|null|undefined} a
 */
export function maskAcct(a) {
  return maskAccountIdsInText(String(a || ''));
}

/**
 * Band of a plan leg: paired legs are netted, legs needing a close are
 * to-close, everything else needs no action.
 * @param {any} leg
 * @returns {'close'|'netted'|'otm'}
 */
export function planBand(leg) {
  if (leg.pair_id) return 'netted';
  return leg.needs_close ? 'close' : 'otm';
}

const _sign = (n) => (n > 0 ? '+' : '');

/**
 * Reason text for a row: the backend reason wins; a short fallback keeps the
 * grid readable when the backend omits it.
 * @param {any} leg
 * @param {'close'|'netted'|'otm'} band
 * @param {number} shownQty
 */
export function planReason(leg, band, shownQty) {
  if (leg.reason) return String(leg.reason);
  if (band === 'netted') return 'Netted — broker settles at expiry';
  if (band === 'close') {
    return leg.moneyness === 'ITM+buffer'
      ? `ITM+buffer — close before expiry (qty ${_sign(shownQty)}${shownQty})`
      : `${leg.moneyness || 'ITM'} — close before expiry (qty ${_sign(shownQty)}${shownQty})`;
  }
  return leg.moneyness || 'OK';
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

export const REPLANNING_REASON = 'Position changed: re-planning. Do not close from this row yet.';

/** A plan older than the book: show the book's quantity, offer no close. */
function _replanRow(leg, base, seg, qty) {
  const [row] = _legRows({ ...leg, qty, lots: null, position_qty: qty, pair_id: null,
    residual_qty: 0, needs_close: false, reason: REPLANNING_REASON }, base, seg);
  return { ...row, _replanning: true };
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

/** Row amounts that belong to a quantity: a split row carries its share only. */
const SHARE_FIELDS = ['pnl', 'realised', 'unrealised', 'day_change_val', 'day_pnl',
  'prev_settlement_pnl', 'overnight_quantity', 'model_day_pnl'];

/**
 * Give each display piece of one leg its share of the joined row's amounts,
 * so the pieces add up to the row (the last piece takes the remainder). A
 * future used only in part keeps only the used share.
 * @param {any[]} pieces @param {any} base joined candidate row
 */
function _shareAmounts(pieces, base) {
  const whole = Number(base.qty) || 0;
  if (!whole) return;
  const shown = pieces.reduce((s, p) => s + p._residualQty, 0);
  const used = {};
  pieces.forEach((p, i) => {
    if (p._residualQty === whole) return;
    const frac = p._residualQty / whole;
    const last = i === pieces.length - 1 && shown === whole;
    for (const f of SHARE_FIELDS) {
      if (base[f] == null) continue;
      const total = Number(base[f]) || 0;
      p[f] = last ? total - (used[f] || 0) : total * frac;
      used[f] = (used[f] || 0) + p[f];
    }
    p._lotFraction = frac;
  });
}

/** Contract size of a plan leg (contracts per lot); null when lots is unknown. */
function _lotSize(leg, base) {
  const lots = Math.abs(Number(leg.lots) || 0);
  const q = Math.abs(Number(leg.qty) || 0);
  if (lots > 0 && q > 0) return q / lots;
  const ls = Number(base?.lot_size) || 0;
  return ls > 0 ? ls : null;
}

/**
 * Build the display row(s) for one plan leg. A partially netted leg (pair_id
 * with a non-zero residual) yields two rows: the netted piece and the close
 * piece, each carrying its own `_residualQty`.
 */
function _legRows(leg, base, seg) {
  const qty = Number(leg.qty) || 0;
  const resid = Number(leg.residual_qty) || 0;
  const common = {
    ...base,
    kind: leg.option_type === 'FUT' ? 'fut' : 'opt',
    _segment: seg,
    _planLegId: leg.id,
    _moneyness: leg.moneyness,
    _depthPct: leg.depth_pct,
    _orderStatus: leg.order_status || null,
    _optType: leg.option_type,
    _legKey: leg.leg_key || null,
    _positionQty: leg.position_qty ?? null,
    _strike: leg.strike,
    _underlying: leg.underlying,
    _expiry: leg.expiry,
  };
  const out = [];
  const lotSize = _lotSize(leg, base);
  const piece = (band, shown, extra) => out.push({
    ...common,
    _band: band,
    _reason: planReason(leg, band, shown),
    _residualQty: shown,
    ...(shown === Number(base.qty) ? {}
      : { lots: lotSize ? Math.round(Math.abs(shown) / lotSize) * (shown < 0 ? -1 : 1) : null }),
    ...extra,
  });
  if (leg.pair_id) {
    const consumed = qty - resid;
    if (consumed !== 0) {
      piece('netted', consumed, { _pairRaw: leg.pair_id,
        _reason: resid !== 0
          ? `Netted (split ${_sign(qty)}${qty}→${consumed})`
          : (leg.reason || 'Netted — broker settles at expiry') });
    }
    if (resid !== 0) piece('close', resid, {});
  } else {
    const band = planBand(leg);
    piece(band, band === 'close' && resid !== 0 ? resid : qty, {});
  }
  _shareAmounts(out, base);
  return out;
}

/** Presentation comparator: band, then pair, then account (display order, #79) + symbol. */
export function planRowComparator(a, b, orderMap) {
  const bo = (BAND_ORDER[a._band] ?? 9) - (BAND_ORDER[b._band] ?? 9);
  if (bo !== 0) return bo;
  if (a._band === 'netted') {
    const ap = a._pairId || '';
    const bp = b._pairId || '';
    if (ap !== bp) return ap.localeCompare(bp, undefined, { numeric: true });
  }
  const ac = compareAccountsBy(orderMap)(String(a.account || ''), String(b.account || ''));
  if (ac !== 0) return ac;
  return String(a.symbol || '').localeCompare(String(b.symbol || ''));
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
    const target = seg === 'commodity' ? result.commodity : result.equity;
    /** @type {Map<string, string>} */
    const pairShort = new Map();
    const rows = [];
    for (const leg of ex.legs || []) {
      const openQty = _openQty(book, leg);
      if (!openQty) continue;                       // not in the book: not listed
      const cand = _join(idx, leg) || _join(book, leg);
      const base = { ...cand };
      const changed = openQty !== Number(leg.position_qty ?? leg.qty);
      for (const r of changed ? [_replanRow(leg, base, seg, openQty)] : _legRows(leg, base, seg)) {
        if (leg.pair_id) {
          if (!pairShort.has(leg.pair_id)) pairShort.set(leg.pair_id, `N${pairShort.size + 1}`);
          if (r._band === 'netted') r._pairId = pairShort.get(leg.pair_id);
        }
        rows.push(r);
      }
    }
    rows.sort((a, b) => planRowComparator(a, b, orderMap));
    let closeN = 0;
    let tint = -1;
    let lastPair = null;
    for (const r of rows) {
      if (r._band === 'close') r._closeId = `C${++closeN}`;
      if (r._band === 'netted' && r._pairId) {
        if (r._pairId !== lastPair) { tint = (tint + 1) % 5; lastPair = r._pairId; }
        r._pairTint = tint;
      }
    }
    target.push(...rows);
  }
  return result;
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
  return bands.equity.filter(r => r._band === 'close').length
    + bands.commodity.filter(r => r._band === 'close').length;
}
