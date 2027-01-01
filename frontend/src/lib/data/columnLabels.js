/**
 * columnLabels.js — SSOT for figure names shown on more than one surface
 * (issue 206). One figure has one name; abbreviations of that name are fine
 * where space is short. Percent labels: pctLabels.js. NavStrip P slots:
 * pSlotLabels.js (built on these).
 * Guard: __tests__/data/columnLabels.test.js rejects the retired names.
 */
export const LABELS = Object.freeze({
  dayPnl: 'Day P&L',
  dayModelPnl: 'Day Mdl P&L',
  pnl: 'P&L',
  markPnl: 'Mark P&L',
  modelPnl: 'Model P&L',
  liveCash: 'Live Cash',
  totalCash: 'Total Cash',
  openingBal: 'Opening Bal',
  availMargin: 'Avl.Margin',
  ltp: 'LTP',
  prevClose: 'P.Close',
});
