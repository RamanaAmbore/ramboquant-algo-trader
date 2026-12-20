// latestGuard.js — generation token for async request/response races
// (2026-12-16 audit 1B). The margin-preview effect used to let an OLDER
// request's response overwrite a NEWER one and clear `loading` while a newer
// call was still pending. Each run takes `begin()`; only the holder of the
// latest token may apply its result or clear loading; `invalidate()` (symbol
// change, suspend, teardown) retires every in-flight token.

export function createLatestGuard() {
  let gen = 0;
  return {
    /** Start a new request; returns its token. */
    begin() { return ++gen; },
    /** True when `token` is still the newest request. */
    isLatest(/** @type {number} */ token) { return token === gen; },
    /** Retire every in-flight request. */
    invalidate() { gen++; },
  };
}
