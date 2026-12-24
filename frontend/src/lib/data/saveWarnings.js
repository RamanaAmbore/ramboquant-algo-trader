// Surface the non-blocking `warnings[]` a save response may carry (GAP-71:
// an agent saved with a fire_at_time that already passed today). The save
// itself succeeded; the operator just needs to know it will not fire today.
import { toast } from '$lib/data/toastStore.svelte.js';

/** @template T @param {T} resp @returns {T} the response, unchanged */
export function surfaceWarnings(resp) {
  const w = /** @type {any} */ (resp)?.warnings;
  if (Array.isArray(w)) for (const m of w) if (m) toast.warning(String(m));
  return resp;
}
