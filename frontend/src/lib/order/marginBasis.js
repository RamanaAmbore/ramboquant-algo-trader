// marginBasis.js — which price the margin preview is priced at when the ticket
// fills the limit price itself from the moving quote. A typed price is an order
// input and is used as is; an auto-filled one re-prices the preview only when it
// moved materially, and at most once per MIN_GAP_MS (the last move is not lost).

export const MATERIAL_PCT = 0.01;
export const MIN_GAP_MS = 20_000;

export const isMaterialMove = (/** @type {number} */ from, /** @type {number} */ to) =>
  !(from > 0) || !(to > 0) ? from !== to : Math.abs(to - from) / from >= MATERIAL_PCT;

/** @param {(price: number) => void} onBasis */
export function createPriceBasis(onBasis) {
  let basis = 0;
  let setAt = 0;
  let latest = 0;
  let key = '';
  /** @type {ReturnType<typeof setTimeout>|null} */
  let timer = null;
  const cancel = () => { if (timer) clearTimeout(timer); timer = null; };
  const set = (/** @type {number} */ price) => {
    cancel();
    basis = price;
    setAt = Date.now();
    onBasis(price);
  };
  return {
    cancel,
    /** `orderKey` names the order (account, contract, side, qty...): a new one
     *  takes the current price at once. */
    offer(/** @type {number} */ price, /** @type {string} */ orderKey) {
      latest = price;
      if (orderKey !== key || !(basis > 0) || !(price > 0)) {
        key = orderKey;
        if (price !== basis) set(price); else cancel();
        return;
      }
      if (!isMaterialMove(basis, price)) { cancel(); return; }
      const wait = setAt + MIN_GAP_MS - Date.now();
      if (wait <= 0) set(price);
      else if (!timer) timer = setTimeout(() => { timer = null; set(latest); }, wait);
    },
  };
}
