// Port of backend/api/algo/derivatives.py — Black-Scholes risk-neutral helpers
//   normCdf  — Abramowitz & Stegun 7.1.26 approximation
//   probAbove(S, K, T, σ) — P(S_T ≥ K) under risk-neutral lognormal
//   expectedValueOnCurve — trapezoid ∫ expiry_value × pdf
//   multilegPopOnCurve — sum over contiguous profit segments

import { liveDteDays } from './dteSlider.js';
import { MCX_ALL_ROOTS } from './underlyingRoots.js';

export const RISK_FREE_R = 0.07; // matches backend default

export function normCdf(x) {
  const t = 1 / (1 + 0.2316419 * Math.abs(x));
  const d = 0.3989422804 * Math.exp(-x * x / 2);
  let p = d * t * (0.31938153
    + t * (-0.356563782
    + t * (1.781477937
    + t * (-1.821255978
    + t * 1.330274429))));
  return x > 0 ? 1 - p : p;
}

export function probAbove(S, K, T, sigma, r = RISK_FREE_R) {
  if (K <= 0 || S <= 0 || T <= 0 || sigma <= 0) return 0;
  const d2 = (Math.log(S / K) + (r - sigma * sigma / 2) * T)
           / (sigma * Math.sqrt(T));
  return normCdf(d2);
}

export function expectedValueOnCurve(curve, S, T, sigma, r = RISK_FREE_R) {
  if (!curve || curve.length < 2 || S <= 0 || T <= 0 || sigma <= 0) return 0;
  function pdf(ST) {
    if (ST <= 0) return 0;
    const lnRatio = Math.log(ST / S);
    const denom   = ST * sigma * Math.sqrt(2 * Math.PI * T);
    const expArg  = -Math.pow(
      lnRatio - (r - sigma * sigma / 2) * T, 2
    ) / (2 * sigma * sigma * T);
    return Math.exp(expArg) / denom;
  }
  let ev = 0;
  for (let i = 1; i < curve.length; i++) {
    const a = curve[i - 1], b = curve[i];
    const dx = b.spot - a.spot;
    ev += 0.5 * dx * (a.expiry_value * pdf(a.spot) + b.expiry_value * pdf(b.spot));
  }
  return ev;
}

// Port of backend `multileg_pop`: profit segments split at the interpolated
// zero crossing; a segment touching a curve edge is open-ended.
export function multilegPopOnCurve(curve, S, T, sigma, r = RISK_FREE_R) {
  if (!curve || curve.length < 2 || S <= 0 || T <= 0 || sigma <= 0) return null;
  const last = curve[curve.length - 1].spot;
  let pop = 0;
  let lo = curve[0].spot;
  let profit = curve[0].expiry_value > 0;
  const close = (/** @type {number} */ hi) => {
    if (!profit) return;
    const pLow  = Math.abs(lo - curve[0].spot) < 1e-6 ? 1 : probAbove(S, Math.max(0.01, lo), T, sigma, r);
    const pHigh = Math.abs(hi - last) < 1e-6 ? 0 : probAbove(S, Math.max(0.01, hi), T, sigma, r);
    pop += Math.max(0, pLow - pHigh);
  };
  for (let i = 1; i < curve.length; i++) {
    const a = curve[i - 1], b = curve[i];
    if ((a.expiry_value > 0) === (b.expiry_value > 0)) continue;
    const t = a.expiry_value / (a.expiry_value - b.expiry_value);
    const cross = a.spot + t * (b.spot - a.spot);
    close(cross);
    lo = cross;
    profit = b.expiry_value > 0;
  }
  close(last);
  return Math.max(0, Math.min(1, pop));
}

/** Drift of the underlying: an MCX "spot" is a futures price (0), else the risk-free rate (backend rule). */
export function riskDrift(underlying) {
  return MCX_ALL_ROOTS.has(String(underlying || '').toUpperCase()) ? 0 : RISK_FREE_R;
}

/**
 * The ONE spot and fractional days-to-expiry for EV and POP: the live anchor
 * spot while the strategy is current for the selection, else the strategy's own
 * spot; DTE from the clock to the close of the FARTHEST option expiry, the
 * backend's horizon (`strategy.expiry` is the nearest). `dte` is null when a
 * multi-expiry book's far expiry cannot be resolved, so the server figures stand.
 * @param {{ strategy: any, current: boolean, spot?: number|null, nowMs: number,
 *           expiryOf?: (symbol: string) => string|null|undefined }} p
 */
export function riskBasis({ strategy, current, spot, nowMs, expiryOf }) {
  const S = current && Number(spot) > 0 ? Number(spot) : Number(strategy?.spot || 0);
  const near = String(strategy?.expiry || '');
  let far = near;
  // A single-expiry response already names the only option expiry.
  for (const l of strategy?.multi_expiry ? strategy.legs ?? [] : []) {
    const x = l?.opt_type === 'FUT' ? '' : String(expiryOf?.(l?.symbol) || '');
    if (x > far) far = x;
  }
  const unresolved = !!strategy?.multi_expiry && far === near;
  const d = strategy && !unresolved
    ? liveDteDays(far, strategy.underlying, nowMs, far === near ? strategy.days_to_expiry : null)
    : null;
  return { S, dte: d == null ? null : Number(d), sigma: Number(strategy?.iv_proxy || 0), drift: riskDrift(strategy?.underlying) };
}

/**
 * EV and POP of an expiry curve on that basis. Past expiry both are null (not
 * 0); with no usable spot or IV the server's figures stand in.
 * @param {any[]|null|undefined} curve
 * @param {{ S: number, dte: number|null, sigma: number, drift: number }} basis
 * @param {{ ev?: number|null, pop?: number|null }} [fallback]
 */
export function evPopOnBasis(curve, { S, dte, sigma, drift }, fallback = {}) {
  if (dte != null && dte <= 0) return { ev: null, pop: null };
  const base = { ev: fallback.ev ?? null, pop: fallback.pop ?? null };
  if (!curve || curve.length < 2 || !(S > 0) || !(sigma > 0) || !(Number(dte) > 0)) return base;
  const T = Number(dte) / 365;
  const ev = expectedValueOnCurve(curve, S, T, sigma, drift);
  return { ev: Number.isFinite(ev) ? ev : base.ev, pop: multilegPopOnCurve(curve, S, T, sigma, drift) ?? base.pop };
}
