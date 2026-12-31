// orderPriority.js — order placement goes first. Price requests queue at the
// broker, so display polls (depth, chain, spot) skip while a placement or
// modify request is in flight.

let _inFlight = 0;

export const orderInFlight = () => _inFlight > 0;

/** Run one order-mutating request with display polls held back.
 *  @template T @param {() => Promise<T>} call @returns {Promise<T>} */
export async function withOrderPriority(call) {
  _inFlight += 1;
  try {
    return await call();
  } finally {
    _inFlight -= 1;
  }
}
