/**
 * requestResilience — pure helpers for polite polling against a slow API.
 *
 *  - backoffDelayMs / createBackoff : exponential backoff + jitter (cap 30s),
 *    reset on success. A 15s-timeout abort counts as a failure ("slow"),
 *    never as "no data".
 *  - createInflight                 : share one pending promise per key.
 *  - guardTick                      : skip a poll tick while the previous
 *    tick's promise is still pending (no pile-up).
 *  - createPerfRing                 : bounded ring of recent request timings
 *    (exposed as window.__rbqPerf by api.js).
 *
 * No Svelte runes, no DOM access: unit-tested in
 * __tests__/data/requestResilience.test.js.
 */

export const BACKOFF_BASE_MS = 2000;
export const BACKOFF_CAP_MS = 30000;

/**
 * Delay before the next attempt after `fails` consecutive failures.
 * 0 failures -> 0. Doubles from BACKOFF_BASE_MS, capped, with +/-20% jitter
 * (the cap is applied AFTER jitter so it is a hard ceiling).
 * @param {number} fails
 * @param {() => number} [rand]  injectable for tests, returns [0,1)
 * @returns {number}
 */
export function backoffDelayMs(fails, rand = Math.random) {
  if (!(fails > 0)) return 0;
  const raw = Math.min(BACKOFF_CAP_MS, BACKOFF_BASE_MS * 2 ** (fails - 1));
  const jittered = raw * (0.8 + 0.4 * rand());
  return Math.min(BACKOFF_CAP_MS, Math.round(jittered));
}

/**
 * Backoff state for ONE resource (a store, an endpoint key).
 * @param {() => number} [rand]
 */
export function createBackoff(rand = Math.random) {
  let fails = 0;
  let until = 0;
  return {
    /** @param {number} [now] */
    failure(now = Date.now()) {
      fails += 1;
      until = now + backoffDelayMs(fails, rand);
      return until;
    },
    success() { fails = 0; until = 0; },
    /** True while a retry would be too soon. @param {number} [now] */
    blocked(now = Date.now()) { return until > now; },
    get fails() { return fails; },
    get until() { return until; },
  };
}

/** One pending promise per key; settled entries are dropped immediately. */
export function createInflight() {
  /** @type {Map<string, Promise<any>>} */
  const m = new Map();
  return {
    /**
     * @template T
     * @param {string} key
     * @param {() => Promise<T>} factory
     * @returns {Promise<T>}
     */
    run(key, factory) {
      const cur = m.get(key);
      if (cur) return cur;
      const p = factory();
      m.set(key, p);
      const drop = () => { if (m.get(key) === p) m.delete(key); };
      p.then(drop, drop);
      return p;
    },
    has(/** @type {string} */ key) { return m.has(key); },
    get size() { return m.size; },
  };
}

/**
 * Wrap a poll callback so a tick is skipped while the previous tick's
 * returned promise is still pending. Synchronous callbacks are never held.
 * @param {() => any} fn
 * @returns {() => any}
 */
export function guardTick(fn) {
  let pending = false;
  return () => {
    if (pending) return undefined;
    const r = fn();
    if (r && typeof r.then === 'function') {
      pending = true;
      const done = () => { pending = false; };
      r.then(done, done);
    }
    return r;
  };
}

/**
 * Bounded ring of request timings.
 * @param {number} [max]
 */
export function createPerfRing(max = 200) {
  /** @type {Array<{ep: string, method: string, ms: number, status: number|string|null, aborted: boolean, attempt: number, at: number}>} */
  let buf = [];
  return {
    push(/** @type {any} */ e) {
      buf.push(e);
      if (buf.length > max) buf = buf.slice(buf.length - max);
    },
    list() { return buf.slice(); },
    clear() { buf = []; },
    get size() { return buf.length; },
  };
}

/** Requests slower than this (or aborted) are logged. */
export const SLOW_MS = 3000;

/**
 * Concise console line for a slow/aborted request, or null when quiet.
 * @param {{ep: string, method: string, ms: number, aborted: boolean, status?: any}} e
 * @returns {string|null}
 */
export function perfLine(e) {
  if (!e.aborted && e.ms <= SLOW_MS) return null;
  return `[perf] slow ${e.method} ${e.ep} ${(e.ms / 1000).toFixed(1)}s${e.aborted ? ' (aborted)' : ''}`;
}

/**
 * Treat a book/analytics payload as "no answer" (timeout swallowed as null):
 * never a genuine empty book, which is an object with empty rows.
 * @param {any} raw
 */
export function isNoAnswer(raw) {
  return raw === null || raw === undefined;
}
