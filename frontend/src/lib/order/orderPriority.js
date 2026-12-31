// orderPriority.js — order placement goes first. Price requests queue at the
// broker, so display polls (depth, chain, spot) skip while a placement or
// modify request is in flight.

let _inFlight = 0;
/** @type {Array<() => void>} */
let _idle = [];

export const orderInFlight = () => _inFlight > 0;

/** Resolves once no placement request is in flight. @returns {Promise<void>} */
export const ordersIdle = () => _inFlight === 0 ? Promise.resolve() : new Promise((r) => { _idle.push(r); });

/** Run one order-mutating request with display polls held back.
 *  @template T @param {() => Promise<T>} call @returns {Promise<T>} */
export async function withOrderPriority(call) {
  _inFlight += 1;
  try {
    return await call();
  } finally {
    _inFlight -= 1;
    if (_inFlight === 0) { for (const r of _idle) r(); _idle = []; }
  }
}
