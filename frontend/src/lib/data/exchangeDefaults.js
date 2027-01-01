/**
 * Fallback exchange for a row, leg or instrument that carries none: F&O for
 * order legs and book rows, cash for watchlist / equity rows, commodity for
 * anchor contracts. Screen-side twin of the backend's DEFAULT_FO_EXCHANGE.
 */
export const DEFAULT_FO_EXCHANGE = 'NFO';
export const DEFAULT_CASH_EXCHANGE = 'NSE';
export const DEFAULT_COMMODITY_EXCHANGE = 'MCX';
