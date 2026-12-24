// Client-generated idempotency keys for order placement and draft create
// (GAP-23 / GAP-75 / GAP-68). One key per operator INTENT: a double click or
// an immediate retry of the same payload shares a key (the server then places
// once); a deliberate repeat after the grace window mints a fresh key, so a
// second identical order is never swallowed as a replay.

export const IDEMPOTENCY_HEADER = 'X-Idempotency-Key';
export const GRACE_MS = 1500;

/** @type {Map<string, {key: string, inflight: number, settledAt: number}>} */
const _intents = new Map();

function _uuid() {
  const c = /** @type {any} */ (globalThis).crypto;
  if (c && typeof c.randomUUID === 'function') return c.randomUUID();
  return 'k' + Date.now().toString(36) + Math.random().toString(36).slice(2, 12);
}

/** Stable fingerprint of an order/draft payload (field order independent). */
export function intentFingerprint(payload) {
  const p = payload || {};
  return JSON.stringify([
    p.mode, String(p.side || p.transaction_type || '').toUpperCase(),
    String(p.tradingsymbol || p.symbol || '').toUpperCase(),
    String(p.exchange || '').toUpperCase(), p.quantity, p.price ?? null,
    p.account || '', p.order_type || '', p.product || '',
  ]);
}

/** Key for this intent, reusing the live one inside the grace window.
 *  Call `settleIntent` (finally) when the request settles. */
export function beginIntent(payload, now = Date.now()) {
  const fp = intentFingerprint(payload);
  let e = _intents.get(fp);
  if (!e || (e.inflight === 0 && now - e.settledAt > GRACE_MS)) {
    e = { key: _uuid(), inflight: 0, settledAt: 0 };
    _intents.set(fp, e);
  }
  e.inflight += 1;
  return { fp, key: e.key };
}

export function settleIntent(fp, now = Date.now()) {
  const e = _intents.get(fp);
  if (!e) return;
  e.inflight = Math.max(0, e.inflight - 1);
  e.settledAt = now;
  if (_intents.size > 50) {
    for (const [k, v] of _intents) {
      if (v.inflight === 0 && now - v.settledAt > GRACE_MS) _intents.delete(k);
    }
  }
}

export function _resetIntentsForTest() { _intents.clear(); }
