// strikeFmt.js — the ONE strike-label formatter (pure).
//
// 2026-12-15: the Chain rendered `k.toFixed(0)`, so ADANIPOWER 187.5 read
// "188" and COALINDIA 339.75 / 340 both read "340" while the order went out
// for the real strike. Strikes keep their natural precision, no float noise.

/**
 * @param {number|string|null|undefined} k
 * @returns {string}
 */
export function fmtStrike(k) {
  if (k == null || k === '') return '';
  const n = Number(k);
  if (!Number.isFinite(n)) return String(k);
  // 6 dp strips binary noise (97.75000000000001) without altering any real
  // exchange strike (max 4 dp in practice).
  return String(Number(n.toFixed(6)));
}
