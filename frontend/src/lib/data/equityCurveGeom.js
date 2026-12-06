/**
 * equityCurveGeom.js
 *
 * Sprint 29 — pure geometry helpers for EquityCurve.svelte's new
 * `points` (tick_index/value pair) rendering path. Extracted into a
 * plain module rather than written inline in the component for two
 * reasons:
 *   1. Testability — this repo's existing chart-component tests
 *      (chartCrosshairAudit.test.js) are `?raw` source-text audits, not
 *      mounted-component tests, so a pure function is the only
 *      practical way to exercise this new math directly in Vitest.
 *   2. Isolation — keeping this logic in its own module makes it
 *      obvious at a glance that none of it touches EquityCurve.svelte's
 *      existing `ticks` (timestamp-based) rendering path, which must
 *      stay byte-identical for its one existing live caller
 *      (SimulatorPanel.svelte).
 *
 * `[tick_index, value]` pairs come from the backend's
 * `compute_session_summary()` → `_downsample_pnl_history()`
 * (backend/api/algo/mode_session_summary.py) — a cumulative P&L value
 * sampled at a tick index, not a wall-clock timestamp. There is no
 * `ts` to parse, so every function here works in plain index units
 * instead of epoch milliseconds. The surrounding domain/scale MATH is
 * otherwise identical to EquityCurve's own ticks-path (same min/max +
 * 10%-pad y-domain rule, same M/L path-building loop, same "4 evenly
 * spaced labels" x-axis convention) — only the x-unit and label text
 * differ.
 */

/**
 * Normalize a raw `points` array into `{idx, pnl}` samples, dropping
 * any malformed entry (not an array, too short, or a non-finite
 * number) rather than letting it poison a domain/path computation.
 * The backend's own contract guarantees well-formed `[int, float]`
 * pairs whenever `summary` is non-null, but this stays defensive —
 * same posture as this repo's other data-shape boundaries.
 *
 * @param {Array<[number, number]> | null | undefined} points
 * @returns {Array<{idx: number, pnl: number}>}
 */
export function buildIndexSamples(points) {
  if (points == null) return [];
  return points
    .filter((p) => Array.isArray(p) && p.length >= 2
      && Number.isFinite(Number(p[0])) && Number.isFinite(Number(p[1])))
    .map((p) => ({ idx: Number(p[0]), pnl: Number(p[1]) }));
}

/**
 * X-domain over tick indices. `null` for zero samples (mirrors
 * EquityCurve's own `xDomain` returning `null` for zero ticks). A
 * degenerate single-value domain (every sample at the same index) is
 * padded by ±0.5 index units rather than EquityCurve's own ±500ms —
 * the two domains are in different units, so the ticks-path pad value
 * would be meaningless here.
 *
 * @param {Array<{idx: number, pnl: number}>} samples
 * @returns {{lo: number, hi: number} | null}
 */
export function indexXDomain(samples) {
  if (!samples.length) return null;
  const idxs = samples.map((s) => s.idx);
  const lo = Math.min(...idxs), hi = Math.max(...idxs);
  if (hi === lo) return { lo: lo - 0.5, hi: hi + 0.5 };
  return { lo, hi };
}

/**
 * Y-domain over sample values. Byte-for-byte the same rule as
 * EquityCurve's own `yDomain`: always include 0 (so the zero
 * reference line is visible), pad by 10% of the range (floor 1) so
 * the top/bottom values don't sit flush against the frame.
 *
 * @param {Array<{idx: number, pnl: number}>} samples
 * @returns {{lo: number, hi: number}}
 */
export function valueYDomain(samples) {
  if (!samples.length) return { lo: -1, hi: 1 };
  const vals = samples.map((s) => s.pnl);
  const lo0 = Math.min(0, ...vals);
  const hi0 = Math.max(0, ...vals);
  const pad = Math.max((hi0 - lo0) * 0.1, 1);
  return { lo: lo0 - pad, hi: hi0 + pad };
}

/**
 * Build the SVG `<path d="...">` for the equity line, given a caller-
 * supplied `xOf`/`yOf` scale pair (EquityCurve's own `xOf`/`yOf`
 * already read whichever domain is active, so this takes them as
 * plain functions rather than re-deriving scales itself).
 *
 * @param {Array<{idx: number, pnl: number}>} samples
 * @param {(v: number) => number} xOf
 * @param {(v: number) => number} yOf
 * @returns {string}
 */
export function buildLinePath(samples, xOf, yOf) {
  if (!samples.length) return '';
  let d = '';
  for (let i = 0; i < samples.length; i++) {
    const x = xOf(samples[i].idx);
    const y = yOf(samples[i].pnl);
    d += (i === 0 ? `M${x.toFixed(2)},${y.toFixed(2)}`
                  : ` L${x.toFixed(2)},${y.toFixed(2)}`);
  }
  return d;
}

/**
 * Build the filled-area `<path d="...">` between the line and zero —
 * same shape as EquityCurve's own `filledArea` for the ticks path.
 *
 * @param {Array<{idx: number, pnl: number}>} samples
 * @param {(v: number) => number} xOf
 * @param {(v: number) => number} yOf
 * @returns {string}
 */
export function buildFilledAreaPath(samples, xOf, yOf) {
  if (!samples.length) return '';
  const zeroY = yOf(0);
  let d = '';
  for (let i = 0; i < samples.length; i++) {
    const x = xOf(samples[i].idx);
    const y = yOf(samples[i].pnl);
    d += (i === 0 ? `M${x.toFixed(2)},${zeroY.toFixed(2)} L${x.toFixed(2)},${y.toFixed(2)}`
                  : ` L${x.toFixed(2)},${y.toFixed(2)}`);
  }
  const lastIdx = samples[samples.length - 1].idx;
  d += ` L${xOf(lastIdx).toFixed(2)},${zeroY.toFixed(2)} Z`;
  return d;
}

/**
 * Y-axis tick values (5 evenly spaced across the domain, plus a
 * forced tick at 0 when rounding wouldn't already land on one) —
 * same rule as EquityCurve's own `yTicks`, reusable here since it
 * only ever depends on the already-resolved y-domain, never on which
 * mode produced it.
 *
 * @param {{lo: number, hi: number}} yDomain
 * @param {boolean} hasData
 * @returns {number[]}
 */
export function buildYTicksFromDomain(yDomain, hasData) {
  if (!hasData) return [];
  const out = [];
  const step = (yDomain.hi - yDomain.lo) / 4;
  for (let i = 0; i <= 4; i++) out.push(yDomain.lo + i * step);
  if (!out.some((v) => Math.abs(v) < step * 0.05)) out.push(0);
  return out.sort((a, b) => a - b);
}

/**
 * X-axis labels for the index domain — "Tick N" rather than a
 * timestamp (there is no wall-clock time to format). 4 evenly spaced
 * labels, same convention as EquityCurve's own `xLabels`, with
 * adjacent duplicate labels collapsed (a narrow index range — e.g.
 * 0..2 — can otherwise produce the same rounded "Tick N" text twice
 * in a row).
 *
 * @param {{lo: number, hi: number} | null} xDomain
 * @param {(v: number) => number} xOf
 * @param {number} [count]
 * @returns {Array<{x: number, label: string}>}
 */
export function buildIndexXLabels(xDomain, xOf, count = 4) {
  if (!xDomain) return [];
  const out = [];
  let lastLabel = null;
  const divisor = count > 1 ? count - 1 : 1;
  for (let i = 0; i < count; i++) {
    const t = xDomain.lo + ((xDomain.hi - xDomain.lo) * i) / divisor;
    const label = `Tick ${Math.round(t)}`;
    if (label === lastLabel) continue;
    out.push({ x: xOf(t), label });
    lastLabel = label;
  }
  return out;
}

/**
 * Nearest sample to a hovered index position — the index-mode
 * equivalent of EquityCurve's own nearest-tick hover search.
 *
 * @param {Array<{idx: number, pnl: number}>} samples
 * @param {number} targetIdx
 * @returns {{idx: number, pnl: number} | null}
 */
export function nearestIndexSample(samples, targetIdx) {
  if (!samples.length) return null;
  let best = samples[0], bestD = Infinity;
  for (const s of samples) {
    const d = Math.abs(s.idx - targetIdx);
    if (d < bestD) { bestD = d; best = s; }
  }
  return best;
}
