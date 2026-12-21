// Two-tier (tab-local sessionStorage + shared localStorage) stale-while-revalidate
// snapshot IO extracted verbatim from admin/derivatives/+page.svelte (no behaviour
// change). The page keeps the cache key constants and the payload shape; this
// module only reads/writes storage.

import { cachedRead, cachedWrite, classifyCacheEntry } from '$lib/data/persistentCache.js';

/** Read the persisted snapshot payload (raw `payload`, not the
 *  `cachedRead` wrapper), tab-local sessionStorage first, falling back
 *  to the shared localStorage tier only when this tab has no
 *  session-local copy of its own. The `d.ts` age check below is
 *  LOAD-BEARING on the sessionStorage branch — `cachedRead` never sees
 *  a raw `sessionStorage.getItem()` read, so nothing else enforces the
 *  5-minute TTL there. On the `cachedRead` branch the same check is
 *  redundant defense-in-depth: `cachedRead` already drops an expired
 *  localStorage entry internally (returns `null`), so this file's own
 *  `d.ts` compare there can never actually fire — kept anyway since
 *  the payload's own `ts` field is part of the preserved stored shape.
 *  Returns `null` when neither tier has a fresh entry.
 *
 *  Stale-while-revalidate (2026-12 "UI goes blank on tab return" fix):
 *  an entry past `maxAgeMs` is no longer DROPPED. `loadStrategy` polls
 *  through `marketAwareInterval`, which is a no-op while every segment is
 *  closed — so off-hours the snapshot aged past 5 minutes within any
 *  short absence, and the deploy-reload that quoteStream.js defers to
 *  tab-return (or a Safari background-tab eviction) came back to a page
 *  with NO strategy: empty Payoff card ("Resolving spot…"), empty
 *  Legs/Snapshot until the first fetch landed. Now the expired snapshot
 *  (within persistentCache's shared `STALE_READ_MAX_MS` ceiling) is
 *  restored and returned with `_stale: true`, so the caller can flag it
 *  (`_strategyHydratedStale` → the existing `.payoff-stale-badge` reads
 *  `CACHED`) while the normal refetch replaces it. Returns `null` only
 *  when neither tier has an entry within the stale ceiling.
 *  @param {string} cacheKey @param {string} sessionKey @param {number} maxAgeMs */
export function readStateCacheEntry(cacheKey, sessionKey, maxAgeMs) {
  try {
    if (typeof sessionStorage !== 'undefined') {
      const raw = sessionStorage.getItem(sessionKey);
      if (raw) {
        const d = JSON.parse(raw);
        const cls = classifyCacheEntry(
          d ? { refreshed_at: d.ts || 0, ttl_ms: maxAgeMs } : null, Date.now());
        if (cls === 'fresh') return { ...d, _stale: false };
        if (cls === 'stale') return { ...d, _stale: true };
        // Past the stale ceiling (or malformed) — drop it and fall
        // through to the shared tier below (a sibling tab may hold a
        // fresher one).
        try { sessionStorage.removeItem(sessionKey); } catch {}
      }
    }
  } catch (_) { /* parse failure / private mode — fall through */ }
  try {
    const cached = cachedRead(cacheKey, { allowStale: true });
    const d = cached?.value;
    if (!d) return null;
    // `cachedRead` already classified the entry by its own stored
    // `refreshed_at`/`ttl_ms` (written by `writeStateCacheEntry` with
    // `maxAgeMs`); trust that verdict rather than re-deriving
    // from the payload's own `ts` so the two tiers can never disagree.
    return { ...d, _stale: cached.stale === true };
  } catch (_) { return null; }
}

/** Persist a snapshot payload to both tiers (never throws).
 *  Tab-scoped tier, written first: this tab's own authoritative
 *  "what was I just looking at" record. Never clobbered by a
 *  sibling tab's write to the shared tier below, and never clobbers
 *  a sibling tab's own sessionStorage copy either.
 *  Shared tier: survives tab close / browser restart / a post-deploy
 *  reload so a brand-new tab with no session-local history of its
 *  own still paints instantly instead of a blank page. Only ever
 *  consulted as a FALLBACK — see `readStateCacheEntry`.
 *  @param {string} cacheKey @param {string} sessionKey @param {number} maxAgeMs
 *  @param {Record<string, any>} payload */
export function writeStateCacheEntry(cacheKey, sessionKey, maxAgeMs, payload) {
  try {
    try {
      if (typeof sessionStorage !== 'undefined') {
        sessionStorage.setItem(sessionKey, JSON.stringify(payload));
      }
    } catch (_) { /* quota / private mode — silent, matches cachedWrite's own silence */ }
    cachedWrite(cacheKey, payload, maxAgeMs);
  } catch (_) { /* quota / private mode — silent */ }
}
