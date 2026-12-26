/**
 * payoffDecisionStats.js - pure helpers behind the Payoff chart's decision
 * overlays (2026-12-20): Max P&L, BE distance and POP overlay rows (Max P&L is
 * also the only row while the spot is out of view, see maxPlRow), the
 * 1σ/2σ expected-move band and the 50% / 90% profit-capture levels.
 *
 * Null discipline: a missing / non-finite input yields null (rows show '—'),
 * never 0, and never a fabricated band or level.
 */

import { fixedFmt } from '$lib/format';

/**
 * SSOT (#53): the plotted expiry curve is shifted by the realised / frozen
 * expiry offset (OptionsPayoff `expiryPnlOffset`), so every curve-derived
 * decision figure shifts by the same constant. Max P&L, max loss and EV
 * (a probability-weighted mean, so it moves by exactly the offset) are
 * shifted when finite; null / unbounded sides stay as they are. POP is
 * NOT shifted here: it is zero-crossing based and must be recomputed on the
 * shifted curve by the caller. Returns the same object for a zero /
 * unusable offset.
 * @template {{maxProfit?: any, maxLoss?: any, pop?: any, ev?: any}} D
 * @param {D|null|undefined} decision @param {number|null|undefined} offset
 * @returns {D|null|undefined}
 */
export function shiftDecisionByOffset(decision, offset) {
  const off = fin(offset);
  if (!decision || off == null || off === 0) return decision;
  /** @param {any} v */
  const sh = (v) => { const n = fin(v); return n == null ? v : n + off; };
  return { ...decision, maxProfit: sh(decision.maxProfit), maxLoss: sh(decision.maxLoss), ev: sh(decision.ev) };
}

/**
 * Decision shifted by the expiry offset, POP recomputed on the shifted curve
 * (zero-crossings move) via the caller's `popFn(curve, S, T, sigma)`; keeps
 * the base POP when prereqs are missing.
 * @param {any} base @param {number|null|undefined} offset @param {any[]} curve
 * @param {number} S @param {number} dte @param {number} sigma
 * @param {(curve:any[], S:number, T:number, sigma:number)=>number|null} popFn
 */
export function decisionWithOffset(base, offset, curve, S, dte, sigma, popFn) {
  const off = fin(offset);
  if (!off) return base;
  const shifted = shiftDecisionByOffset(base, off);
  const ok = Array.isArray(curve) && curve.length > 1;
  // Breakevens are the zero crossings of the shifted curve (same fn the chart uses).
  const out = ok ? { ...shifted, breakevens: curveBreakevens(curve, off) } : shifted;
  if (S > 0 && dte > 0 && sigma > 0 && ok) {
    const pop = popFn(curve.map((p) => ({ ...p, expiry_value: p.expiry_value + off })), S, dte / 365, sigma);
    if (fin(pop) != null) return { ...out, pop };
  }
  return out;
}

/**
 * Zero crossings of `expiry_value + offset` along the curve (linear
 * interpolation). SSOT for the chart's breakeven markers and the Risk & EV
 * card (#53): the offset moves the curve vertically, so breakevens are
 * recomputed, never translated.
 * @param {{spot:number, expiry_value:number}[]} curve @param {number} [offset]
 * @returns {number[]}
 */
export function curveBreakevens(curve, offset = 0) {
  /** @type {number[]} */
  const bes = [];
  if (!Array.isArray(curve)) return bes;
  for (let i = 1; i < curve.length; i++) {
    const a = curve[i - 1], b = curve[i];
    const ay = a.expiry_value + offset, by = b.expiry_value + offset;
    if ((ay <= 0 && by >= 0) || (ay >= 0 && by <= 0)) {
      const dy = by - ay;
      if (dy === 0) continue;
      bes.push(a.spot + (-ay / dy) * (b.spot - a.spot));
    }
  }
  return bes;
}

/** Capture fractions: 90% mirrors the auto-close agent's "90% of premium captured" rule. */
export const CAPTURE_FRACTIONS = [0.5, 0.9];

/** @param {unknown} n */
const fin = (n) => (typeof n === 'number' && Number.isFinite(n) ? n : null);

/**
 * One-σ expected move in price units: spot × iv × sqrt(dte / 365).
 * @param {number|null|undefined} spot @param {number|null|undefined} iv @param {number|null|undefined} dte
 * @returns {number|null}
 */
export function expectedMove(spot, iv, dte) {
  const s = fin(spot), v = fin(iv), d = fin(dte);
  if (s == null || v == null || d == null || s <= 0 || v <= 0 || d <= 0) return null;
  return s * v * Math.sqrt(d / 365);
}

/**
 * Expected-move band edges, clamped to the visible x-domain. Null when the
 * move is unknown or a band lies wholly outside the domain.
 * @returns {{ one: [number, number], two: [number, number] } | null}
 */
export function sigmaBand({ spot, iv, dte, sMin, sMax }) {
  const m = expectedMove(spot, iv, dte);
  const lo = fin(sMin), hi = fin(sMax);
  if (m == null || lo == null || hi == null || hi <= lo) return null;
  const s = /** @type {number} */ (spot);
  /** @param {number} k @returns {[number, number]|null} */
  const edge = (k) => {
    const a = Math.max(lo, s - k * m), b = Math.min(hi, s + k * m);
    return b > a ? [a, b] : null;
  };
  const one = edge(1), two = edge(2);
  return one && two ? { one, two } : null;
}

/**
 * Nearest breakeven to spot, as a signed % of spot and in σ units.
 * @returns {{ be: number, pct: number, sigmas: number|null } | null}
 */
export function beDistance({ breakevens, spot, iv, dte }) {
  const s = fin(spot);
  if (s == null || s <= 0 || !Array.isArray(breakevens)) return null;
  let best = null;
  for (const b of breakevens) {
    const n = fin(b);
    if (n != null && (best == null || Math.abs(n - s) < Math.abs(best - s))) best = n;
  }
  if (best == null) return null;
  const m = expectedMove(s, iv, dte);
  return { be: best, pct: ((best - s) / s) * 100, sigmas: m == null ? null : (best - s) / m };
}

/** "-2.1% · 0.8σ" (sign on %, σ unsigned: direction already shown by the %). */
export function fmtBeDist(d) {
  if (!d) return '—';
  const pct = `${d.pct >= 0 ? '+' : '−'}${fixedFmt(Math.abs(d.pct), 1)}%`;
  return d.sigmas == null ? pct : `${pct} · ${fixedFmt(Math.abs(d.sigmas), 1)}σ`;
}

/**
 * Profit-capture levels (₹ on the chart's P&L axis). Base = max profit when
 * bounded and positive, else positive EV, else none (no fabricated level).
 * @returns {{ frac: number, value: number, base: 'max'|'ev' }[]}
 */
export function captureLevels({ maxProfit, ev }) {
  const mp = fin(maxProfit), e = fin(ev);
  const base = mp != null && mp > 0 ? { v: mp, k: /** @type {'max'} */ ('max') }
    : e != null && e > 0 ? { v: e, k: /** @type {'ev'} */ ('ev') } : null;
  return base ? CAPTURE_FRACTIONS.map((frac) => ({ frac, value: base.v * frac, base: base.k })) : [];
}

/** "+₹25K / −₹10K"; each side '—' when null/unbounded. @param {(n:number)=>string} fmt */
export function fmtMaxPl(maxProfit, maxLoss, fmt) {
  // Operator 2026-12-21: show only the first (max-profit) side. maxLoss stays in the
  // signature so callers and the Risk & EV card keep one shared decision object.
  void maxLoss;
  const v = fin(maxProfit);
  // Sign follows the value: a book whose best case is a loss reads "−₹3.11L", never "+".
  return v == null ? '—' : `${v < 0 ? '−' : '+'}${fmt(Math.abs(v))}`;
}

/** One number, e.g. "62%"; '—' for null. @param {number|null|undefined} pop (fraction 0..1) */
export function fmtPop(pop) {
  const p = fin(pop);
  return p == null ? '—' : `${fixedFmt(p * 100, 0)}%`;
}

/**
 * Max P&L (profit side only) row for the stat list that carries Exp / Day P&L
 * while the spot is out of the zoomed view. Null when unbounded/unavailable
 * (never a fabricated 0). Same decision object the Risk & EV card reads.
 * @param {{maxProfit?: number|null, maxLoss?: number|null}|null|undefined} decision
 * @param {(n:number)=>string} fmt
 * @returns {{ key: 'maxpl', label: string, value: string, tone: string, hint: string } | null}
 */
export function maxPlRow(decision, fmt) {
  if (!decision || fin(decision.maxProfit) == null) return null;
  const mp = fin(decision.maxProfit);
  return { key: 'maxpl', label: 'Max P&L', value: fmtMaxPl(decision.maxProfit, decision.maxLoss, fmt),
    tone: mp > 0 ? 'ps-pos' : mp < 0 ? 'ps-neg' : 'ps-flat',
    hint: 'Best P&L at expiry across the whole price range (negative when even the best case is a loss). Hidden when unbounded or unavailable. Max loss is in the Risk & EV card.' };
}

/**
 * Overlay rows in display order (Max P&L first when bounded); [] when there is nothing to say or the spot
 * is unresolved. Each row: { key, label, value, hint }.
 */
export function decisionRows({ decision, breakevens, spot, iv, dte }, fmt) {
  if (!decision || fin(spot) == null) return [];
  const maxPl = maxPlRow(decision, fmt);
  return [
    ...(maxPl ? [maxPl] : []),
    { key: 'bedist', label: 'BE dist', value: fmtBeDist(beDistance({ breakevens, spot, iv, dte })),
      hint: 'Distance from spot to the nearest breakeven, as a % of spot and in σ (one-σ expected move to expiry: spot × IV × √(DTE/365)). Sign shows the side: + above spot, − below.' },
    { key: 'pop', label: 'POP', value: fmtPop(decision.pop),
      hint: 'Probability of profit at expiry under the lognormal model at the strategy IV. Same figure as POP in the Risk & EV card.' },
  ];
}
