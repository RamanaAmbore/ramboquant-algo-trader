// Surface the non-blocking `warnings[]` a save response may carry (GAP-71:
// an agent saved with a fire_at_time that already passed today). The save
// itself succeeded; the operator just needs to know it will not fire today.
//
// The toast store is a rune module (`.svelte.js`), so it is imported lazily
// at call time: a plain `api.js` import (Vitest, non-Svelte tooling) must not
// pull `$state` in. No warnings -> nothing is imported.

/** @template T @param {T} resp @returns {T} the response, unchanged */
export function surfaceWarnings(resp) {
  const w = /** @type {any} */ (resp)?.warnings;
  const msgs = Array.isArray(w) ? w.filter(Boolean).map(String) : [];
  if (msgs.length) {
    import('$lib/data/toastStore.svelte.js')
      .then(({ toast }) => { for (const m of msgs) toast.warning(m); })
      .catch(() => { /* toast is best effort; the save already succeeded */ });
  }
  return resp;
}
