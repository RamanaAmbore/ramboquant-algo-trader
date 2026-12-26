// Masked-account cache purge (issue #33, operator rule 2026-12-24: after
// sign-in no account id is masked). A tab that was already signed in before
// the rule shipped still holds `rbq.cache.*` entries written from masked
// responses; showing them next to fresh real-id rows would list one account
// twice. Drop every cache entry carrying a masked account code (e.g. the
// broker letter, an ordinal or letters, then four hashes) once per session.

import { MASKED_ACCOUNT_SHAPE } from '$lib/account';

const MASKED_ACCOUNT_RE = new RegExp(`"${MASKED_ACCOUNT_SHAPE}"`);
const CACHE_PREFIX = 'rbq.cache.';

/**
 * @param {string | null | undefined} raw
 * @returns {boolean} true when a serialized cache value holds a masked account id
 */
export function hasMaskedAccount(raw) {
  return !!raw && MASKED_ACCOUNT_RE.test(raw);
}

/**
 * Remove masked-account cache entries from a Storage. Returns removed keys.
 * @param {Storage} storage
 * @returns {string[]}
 */
export function purgeMaskedCache(storage) {
  /** @type {string[]} */
  const doomed = [];
  try {
    for (let i = 0; i < storage.length; i++) {
      const k = storage.key(i);
      if (k && k.startsWith(CACHE_PREFIX) && hasMaskedAccount(storage.getItem(k))) doomed.push(k);
    }
    for (const k of doomed) storage.removeItem(k);
  } catch { /* privacy mode / quota: non-fatal */ }
  return doomed;
}
