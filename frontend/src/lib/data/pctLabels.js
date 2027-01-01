/**
 * pctLabels.js — SSOT for the day-change percent column labels (issue 206).
 * The same number has the same name on every surface:
 *   priceChange — the symbol's price against its previous close (no qty). A
 *                 holdings symbol row is this figure.
 *   dayPnl      — day P&L as a % of previous value, where that can differ from
 *                 the price change: positions (short legs flip the sign,
 *                 intraday trades), account and TOTAL summaries.
 * Guard: __tests__/data/pctLabels.test.js rejects a hardcoded copy.
 */
export const PCT_LABELS = Object.freeze({
  priceChange: 'Chg %',
  dayPnl: 'Day %',
});

export const PRICE_CHANGE_HINT = 'Price change against previous close (no qty).';
