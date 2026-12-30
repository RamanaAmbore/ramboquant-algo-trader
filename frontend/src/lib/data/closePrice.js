// The close-time price of one contract while its exchange is closed: the batch
// quote route serves the stored snapshot then. One source for the ticket's LTP,
// default limit, cost estimate and saved draft.

/**
 * @param {string} exchange @param {string} symbol
 * @param {(keys: string[]) => Promise<any>} batch  `batchQuote` from $lib/api
 * @returns {Promise<number|null>} null when there is no stored price
 */
export async function fetchClosePrice(exchange, symbol, batch) {
  if (!exchange || !symbol) return null;
  try {
    const sym = String(symbol).toUpperCase();
    const r = await batch([`${String(exchange).toUpperCase()}:${sym}`]);
    const row = (r?.items || []).find((/** @type {any} */ i) => String(i?.tradingsymbol).toUpperCase() === sym);
    const ltp = Number(row?.ltp);
    return Number.isFinite(ltp) && ltp > 0 ? ltp : null;
  } catch (_) {
    return null;
  }
}
