// Legs-grid decision columns — Close cost, Θ yield, Dist σ.
//
// Pure functions over data the Derivatives page already holds (the leg row,
// its strategy-analytics leg `lg`, the live LTP, the row's underlying spot).
// Every metric is null-safe: unknown input yields `null`, which the grid
// renders as '—' — never 0.
//
// Not shipped (no per-leg source in the data today): per-leg POP
// (`StrategyRisk.pop` is strategy-level only) and return-on-margin (no
// per-leg margin field on the position row).

import { fixedFmt } from '$lib/format';
import { getInstrument } from './instruments.js';
import { decomposeSymbol, guessExpiryYmdFromSymbol } from './decomposeSymbol.js';
import { legIsClosed, legDisplayQty } from './derivativesMath.js';
import { resolveExpiryCloseDateTime } from './mcxCloseTime.js';
import { segmentForExchange } from './exchangeSegment.js';
import { isStockFoRoot, MCX_ALL_ROOTS, MCX_AGRI_COMMODITIES } from './underlyingRoots.js';

const _MS_PER_DAY = 86_400_000;

/** @param {any} v @returns {number|null} finite number or null */
function _num(v) {
  if (v == null || v === '') return null;
  const n = Number(v);
  return Number.isFinite(n) ? n : null;
}

/**
 * Fractional days from `nowMs` to the contract's OWN close on `expiryYmd`
 * (YYYY-MM-DD): resolveExpiryCloseDateTime, so cash/index, stock F&O, MCX
 * (DST-aware) and MCX agri each use their real close (#68).
 * Zero or negative once the expiry cutoff has passed. Null on bad input.
 * @param {string|null|undefined} expiryYmd
 * @param {number} nowMs
 * @param {boolean} [isStockFo]
 * @param {boolean} [isMcx]
 * @param {boolean} [isAgri]
 */
export function legDteDays(expiryYmd, nowMs, isStockFo = false, isMcx = false, isAgri = false) {
  const m = /^(\d{4}-\d{2}-\d{2})/.exec(String(expiryYmd || ''));
  if (!m || !Number.isFinite(nowMs)) return null;
  const end = resolveExpiryCloseDateTime(m[1], isMcx, isAgri, isStockFo).getTime();
  return (end - nowMs) / _MS_PER_DAY;
}

/** True for a live option leg analytics record (not a future / equity). */
function _isOptionLeg(lg) {
  return !!lg && (lg.opt_type === 'CE' || lg.opt_type === 'PE');
}

/**
 * Cash to exit the position at the current LTP, debit-positive:
 * `-ltp × qty` (qty signed contracts, the same basis the P&L cell uses — no
 * extra lot factor). Short position (qty < 0) -> positive = cost to buy back;
 * long position -> negative = proceeds from selling out.
 * Null for a closed leg, missing/non-positive LTP, or zero qty.
 * @param {any} c row @param {number|null} ltp
 */
export function legCloseCost(c, ltp) {
  if (!c || legIsClosed(c)) return null;
  const px = _num(ltp);
  const qty = _num(legDisplayQty(c));
  if (px == null || px <= 0 || qty == null || qty === 0) return null;
  return -px * qty;
}

/**
 * Daily theta as a % of the option's current value, signed from the
 * position's side: positive = decay is earning (short), negative = decay is
 * costing (long). `lg.greeks.theta` is per unit per day.
 * Null for futures/equity, missing theta, non-positive LTP, or zero qty.
 * @param {any} c row @param {any} lg strategy leg @param {number|null} ltp
 */
export function legThetaYield(c, lg, ltp) {
  if (!_isOptionLeg(lg) || !c || legIsClosed(c)) return null;
  const theta = _num(lg.greeks?.theta);
  const px = _num(ltp);
  const qty = _num(legDisplayQty(c));
  if (theta == null || px == null || px <= 0 || qty == null || qty === 0) return null;
  return (theta * Math.sign(qty) / px) * 100;
}

/**
 * Distance from spot to the leg's strike in standard deviations of the
 * remaining move: |S-K| / (S · iv · sqrt(dte/365)). `iv` is a decimal
 * (0.18 = 18%). `pct` is |S-K|/S × 100, `otm` is true when the strike is out
 * of the money for its side. Null when any input is missing/non-positive or
 * the contract is at/past expiry.
 * @param {{spot:any, strike:any, iv:any, dte:any, optType?:string}} p
 */
export function distSigma({ spot, strike, iv, dte, optType }) {
  const S = _num(spot), K = _num(strike), v = _num(iv), d = _num(dte);
  if (S == null || S <= 0 || K == null || K <= 0 || v == null || v <= 0 || d == null || d <= 0) return null;
  const sd = S * v * Math.sqrt(d / 365);
  const sigma = Math.abs(S - K) / sd;
  const pct = (Math.abs(S - K) / S) * 100;
  const otm = optType === 'CE' ? K > S : optType === 'PE' ? K < S : null;
  return { sigma, pct, otm };
}

/**
 * Resolve the leg's expiry date: instruments master first (real expiry),
 * symbol-parsed guess otherwise.
 * @param {any} c row
 */
function _legExpiryYmd(c) {
  const sym = String(c?.symbol || '').toUpperCase();
  const inst = sym ? getInstrument(sym) : null;
  return inst?.x || guessExpiryYmdFromSymbol(sym) || null;
}

/** Days left on a leg, at its contract's close. The instruments row decides the
 *  segment; the broker row's exchange and the symbol cover a cold cache.
 *  @param {any} c row @param {number} nowMs */
function _legDte(c, nowMs) {
  const sym = String(c?.symbol || '').toUpperCase();
  const inst = getInstrument(sym);
  const exch = String(inst?.e || c?.exchange || '').toUpperCase();
  const root = String(inst?.u || decomposeSymbol(sym)?.root || '').toUpperCase();
  const isMcx = segmentForExchange(exch) === 'commodity';
  return legDteDays(_legExpiryYmd(c), nowMs,
    (exch === 'NFO' || exch === 'BFO') && isStockFoRoot(root),
    isMcx, isMcx && MCX_AGRI_COMMODITIES.has(root));
}

/**
 * The page's live spot for this leg, or null to keep the row's own
 * `underlying_ltp`: same root only, and on MCX (one futures price per month)
 * only for the strategy's own expiry.
 * @param {any} c row
 * @param {{root?:string, expiry?:string, spot?:number|null}|undefined} live
 */
export function legLiveSpot(c, live) {
  const spot = _num(live?.spot);
  const root = String(live?.root || '').toUpperCase();
  if (spot == null || spot <= 0 || !root) return null;
  const sym = String(c?.symbol || '').toUpperCase();
  const legRoot = String(getInstrument(sym)?.u || decomposeSymbol(sym)?.root || '').toUpperCase();
  if (legRoot !== root) return null;
  if (MCX_ALL_ROOTS.has(root) && _legExpiryYmd(c) !== live?.expiry) return null;
  return spot;
}

/**
 * All three decision metrics for one leg row.
 * @param {{c:any, lg:any, ltp:number|null, nowMs?:number, live?:{root?:string, expiry?:string, spot?:number|null, nowMs?:number}}} p
 * @returns {{closeCost:number|null, thetaYield:number|null, distSigma:number|null, distPct:number|null, otm:boolean|null}}
 */
export function legDecisionMetrics({ c, lg, ltp, live, nowMs = live?.nowMs ?? Date.now() }) {
  const none = { closeCost: null, thetaYield: null, distSigma: null, distPct: null, otm: null };
  if (!c) return none;
  let ds = null;
  if (_isOptionLeg(lg) && !legIsClosed(c)) {
    ds = distSigma({
      spot: legLiveSpot(c, live) ?? c.underlying_ltp,
      strike: lg.strike,
      iv: lg.iv,
      dte: _legDte(c, nowMs),
      optType: lg.opt_type,
    });
  }
  return {
    closeCost: legCloseCost(c, ltp),
    thetaYield: legThetaYield(c, lg, ltp),
    distSigma: ds ? ds.sigma : null,
    distPct: ds ? ds.pct : null,
    otm: ds ? ds.otm : null,
  };
}

/** '1.25σ' / '—'. */
export const fmtSigma = (v) => (v == null || !Number.isFinite(v) ? '—' : `${fixedFmt(v, 2)}σ`);
/** '-2.10%' / '—'. */
export const fmtYield = (v) => (v == null || !Number.isFinite(v) ? '—' : `${fixedFmt(v, 2)}%`);

/**
 * Sort specs for the three columns, in the `{type, accessor}` shape
 * `applyColumnSort` expects. `ctxOf(c)` supplies the page-level context
 * (`{lg, ltp, live}`) so accessors read exactly what the cells render.
 * @param {(c:any)=>{lg:any, ltp:number|null, live?:any}} ctxOf
 * @returns {Record<string, import('./columnSort.js').ColumnSpec>}
 */
export function legsDecisionSortSpecs(ctxOf) {
  const m = (c) => legDecisionMetrics({ c, ...ctxOf(c) });
  return {
    closeCost:  { type: 'number', accessor: (c) => m(c).closeCost },
    thetaYield: { type: 'number', accessor: (c) => m(c).thetaYield },
    distSigma:  { type: 'number', accessor: (c) => m(c).distSigma },
  };
}

/**
 * Σ Close cost over legs; null when ANY leg has no value (a partial sum is
 * never shown as a whole-book total).
 * @param {any[]} legs @param {(c:any)=>number|null} costOf
 */
export function sumCloseCost(legs, costOf) {
  if (!legs.length) return null;
  let t = 0;
  for (const c of legs) {
    const v = costOf(c);
    if (v == null) return null;
    t += v;
  }
  return t;
}
