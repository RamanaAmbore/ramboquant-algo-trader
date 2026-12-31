// previewRetry.js — asks a failed or blocked margin preview again (the quote no
// longer re-runs it). Backs off 10 s -> 60 s, and waits while the tab is hidden.

export const RETRY_FIRST_MS = 10_000;
export const RETRY_MAX_MS = 60_000;

/** True when a preview answer is worth asking again. @param {any} p */
export const previewNeedsRetry = (p) =>
  !!(p?.error || p?.blocked?.length || p?.diagnostics?.margin_check_inconclusive);

/** @param {() => void} retry */
export function createPreviewRetry(retry) {
  let delay = RETRY_FIRST_MS;
  /** @type {ReturnType<typeof setTimeout>|null} */
  let timer = null;
  /** @type {(() => void)|null} */
  let waiting = null;
  const cancel = () => {
    if (timer) clearTimeout(timer);
    timer = null;
    if (waiting) document.removeEventListener('visibilitychange', waiting);
    waiting = null;
  };
  const fire = () => {
    if (typeof document !== 'undefined' && document.hidden) {
      waiting = () => { if (!document.hidden) { cancel(); retry(); } };
      document.addEventListener('visibilitychange', waiting);
      return;
    }
    retry();
  };
  return {
    cancel,
    /** Call with each settled preview: a good one resets the backoff. */
    settled(/** @type {any} */ preview) {
      cancel();
      if (!previewNeedsRetry(preview)) { delay = RETRY_FIRST_MS; return; }
      timer = setTimeout(fire, delay);
      delay = Math.min(delay * 2, RETRY_MAX_MS);
    },
  };
}
