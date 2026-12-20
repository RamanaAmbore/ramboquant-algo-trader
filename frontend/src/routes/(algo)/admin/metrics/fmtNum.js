// Shared by +page.svelte and PerfRuntimeTab.svelte (two byte-for-byte-ish copies existed).
// null/undefined -> '—'; non-number -> String(n); non-finite -> '—'; integer -> en-IN grouping; else 2 dp.
/** @param {number|null|undefined} n */
export function fmtNum(n) {
  if (n === null || n === undefined) return '—';
  if (typeof n !== 'number') return String(n);
  if (!Number.isFinite(n)) return '—';
  if (Number.isInteger(n)) return n.toLocaleString('en-IN');
  return n.toFixed(2);
}
