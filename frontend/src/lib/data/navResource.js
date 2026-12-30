/**
 * One fetched NAV slice: shared in-flight request, last-good value on failure,
 * and a `clear()` that drops late answers from a previous identity. Plain JS
 * (no runes) so Vitest runs the real code; navStore passes a `$state` holder.
 */

/** @typedef {{ value: any, error: string, loading: boolean, key: string|null }} NavSlice */

/** @returns {NavSlice} */
export const emptyNavSlice = () => ({ value: null, error: '', loading: false, key: null });

/**
 * @param {NavSlice} state
 * @param {(...args: any[]) => Promise<any>} fetcher
 * @param {{ share?: boolean }} [opts] `share:false` for callers that abort (history)
 */
export function createNavResource(state, fetcher, { share = true } = {}) {
  /** @type {Map<string, Promise<any>>} */
  const inflight = new Map();
  let gen = 0;
  let seq = 0;

  /**
   * Rejects when the fetch fails; `state` keeps the last good value of the same key.
   * @param {string} [key]
   * @param {any[]} args
   */
  function load(key = '', ...args) {
    const running = share ? inflight.get(key) : undefined;
    if (running) return running;
    const g = gen;
    const s = ++seq;
    const current = () => g === gen && s === seq;
    if (state.key !== key) { state.value = null; state.error = ''; state.key = key; }
    state.loading = true;
    const p = (async () => {
      try {
        const v = await fetcher(...args);
        if (current()) { state.value = v; state.error = ''; }
        return v;
      } catch (e) {
        if (current()) state.error = String(/** @type {any} */ (e)?.message || 'Fetch failed').slice(0, 80);
        throw e;
      } finally {
        if (g === gen) inflight.delete(key);
        if (current()) state.loading = false;
      }
    })();
    inflight.set(key, p);
    return p;
  }

  function clear() {
    gen += 1;
    inflight.clear();
    Object.assign(state, emptyNavSlice());
  }

  return { load, clear };
}

/**
 * Investor portal pair (token is the credential, so no api.js auth headers).
 * History is optional: a failed history request leaves it empty.
 * @param {string} token
 */
export async function fetchInvestorPortal(token) {
  const [sRes, hRes] = await Promise.all([
    fetch(`/api/investor/${token}/slice`),
    fetch(`/api/investor/${token}/history?days=180`),
  ]);
  if (!sRes.ok) {
    const body = await sRes.json().catch(() => ({}));
    throw new Error(body?.detail || 'This link is no longer active.');
  }
  const slice = await sRes.json();
  const h = hRes.ok ? await hRes.json() : null;
  return { slice, history: Array.isArray(h?.rows) ? h.rows : [] };
}
