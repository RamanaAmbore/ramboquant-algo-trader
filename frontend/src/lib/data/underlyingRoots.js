/**
 * underlyingRoots.js — the ONE place the app's hand-listed underlying roots
 * live. Pure data, no imports, so decomposeSymbol / resolveUnderlying /
 * accounts can all depend on it without cycles.
 *
 *  - INDEX_ROOTS         index roots decomposeSymbol classifies as kind 'idx'
 *  - MCX_COMMODITIES     MCX commodity roots (resolve to the front-month future)
 *  - MCX_AGRI_COMMODITIES agri subset (single 09:00-17:00 session)
 *  - CDS_CURRENCIES      currency-pair roots (resolve to the front-month future)
 *  - BARE_UNDERLYINGS    every root that is NOT itself a tradable symbol
 *                        (accounts.js blocks these as ticket/recent symbols)
 *
 * `BARE_UNDERLYINGS` is built FROM the sets above plus the small extras the
 * order flow also treats as bare (NSE index roots without a quote key and a
 * few thin MCX roots) — adding a root to a set above makes it bare everywhere.
 */

export const INDEX_ROOTS = new Set([
  'NIFTY', 'BANKNIFTY', 'FINNIFTY', 'MIDCPNIFTY', 'SENSEX',
  'BANKEX', 'NIFTYIT', 'NIFTYMIDCAP', 'INDIAVIX',
]);

/** NFO/BFO underlying that is a stock: its contracts trade to the F&O close even
 *  on expiry day (an expiring index contract stops with the cash session). */
const _INDEX_FO_ONLY = new Set(['NIFTYNXT50', 'SENSEX50']);
export function isStockFoRoot(/** @type {string} */ root) {
  const r = String(root || '').toUpperCase();
  return !!r && !INDEX_ROOTS.has(r) && !_INDEX_FO_ONLY.has(r)
    && !MCX_COMMODITIES.has(r) && !r.endsWith('INR');
}

export const MCX_COMMODITIES = new Set([
  'CRUDEOIL', 'CRUDEOILM', 'NATURALGAS', 'NATGASMINI',
  'GOLD', 'GOLDM', 'GOLDPETAL', 'GOLDGUINEA',
  'SILVER', 'SILVERM', 'SILVERMIC',
  'COPPER', 'ZINC', 'LEAD', 'ALUMINIUM', 'NICKEL',
  'MENTHAOIL', 'COTTON', 'CPO',
]);

// AGRI subset of MCX_COMMODITIES — see mcxCloseTime.js's MCX_AGRI_CLOSE_TIME.
export const MCX_AGRI_COMMODITIES = new Set(['MENTHAOIL', 'COTTON', 'CPO']);

export const CDS_CURRENCIES = new Set(['USDINR', 'EURINR', 'GBPINR', 'JPYINR']);

// Roots that are bare-only in the order flow but not (yet) in the sets above.
const _EXTRA_BARE = ['NIFTYNXT50', 'LEADMINI', 'ALUMINI', 'MENTHA', 'CARDAMOM'];

export const BARE_UNDERLYINGS = new Set([
  ...INDEX_ROOTS,
  ...MCX_COMMODITIES,
  ...CDS_CURRENCIES,
  ..._EXTRA_BARE,
]);
