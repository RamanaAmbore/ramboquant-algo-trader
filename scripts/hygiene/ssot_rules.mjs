// Frontend SSOT patterns: ONE definition, used by the push ratchet (derivationSsotGuards.test.js) and by the
// standing checks (ssot_scan.mjs). Plain ESM, no dependencies.

export const stripComments = (/** @type {string} */ s) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/.*$/gm, '$1');

export const SSOT_RULES = {
  // symbol-kind classification belongs to decomposeSymbol.js (isOptionSymbol / isFutureSymbol)
  bareCePe: /\/\(CE\|PE\)\$\/|\/CE\$\/|\/PE\$\/|endsWith\(['"](?:CE|PE)['"]\)/g,
  // book totals come from bookRows sumRows/totalsBy (#187), not a local reduce
  localBookReduce: /\.reduce\(\s*\([^)]*\)\s*=>[^;\n]*\??\.(?:_?day_pnl|_?live_pnl|pnl|day_change_val)\b/g,
  // money/date helpers have one home each
  localHelperCopy: /\b(?:function|const)\s+(?:_fmtInr|todayIST|isRealAcct|fmtMoney)\b/g,
};

// #186/#187: quote and close fields are read by the owner modules only; every
// other file takes underlyingQuote() / the store-derived value.
export const QUOTE_RULES = {
  rawCloseRead: /\??\.(?:prev_close|previous_close|spot_prev_close)\b|\bohlc\??\.close\b/g,
  rawChangeRead: /\??\.(?:change_pct|change_percent|day_change_pct|day_change_percentage|day_pct)\b/g,
  storeCloseRead: /\b(?:liveSnap|getSnapshot)\([^()]*(?:\([^()]*\))?[^()]*\)\??\.close\b|\b_?snap\??\.close\b/g,
};
export const QUOTE_OWNERS = [
  'data/underlyingSpotStore.svelte.js', 'data/resolveUnderlying.js', 'data/underlyingQuoteUtils.js',
  'data/symbolStore.svelte.js', 'data/symbolStoreArbitration.js', 'data/marketDataStores.svelte.js',
];
// The files that DEFINE isRealAcct / todayIST are not copies of them.
export const HELPER_OWNERS = ['account.js', 'dateFormat.js'];
export const ALL_RULES = { ...SSOT_RULES, ...QUOTE_RULES };

/** @param {string} src @returns {Record<string, number>} */
export function ssotCounts(src) {
  const code = stripComments(src);
  /** @type {Record<string, number>} */
  const out = {};
  for (const [k, re] of Object.entries(ALL_RULES)) out[k] = (code.match(re) ?? []).length;
  return out;
}
