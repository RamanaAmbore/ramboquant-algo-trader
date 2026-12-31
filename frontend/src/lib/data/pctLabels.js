/**
 * pctLabels.js — SSOT for the day-change percent column labels (issue 206).
 * Name a column by what it computes:
 *   priceChange — the symbol's price against its previous close (no qty).
 *   dayPnl      — day P&L as a % of previous value.
 * Guard: __tests__/data/pctLabels.test.js rejects a hardcoded copy.
 */
export const PCT_LABELS = Object.freeze({
  priceChange: 'Chg %',
  dayPnl: 'Day %',
});

export const PRICE_CHANGE_HINT = 'Price change against previous close (no qty).';
