/**
 * marketOutlookState.js — status -> message mapping for the public Market
 * page's Outlook tab. Pure; no Svelte/DOM imports.
 *
 * API `status`: "ok" | "pending" | "unavailable" (absent on older backends).
 * `unavailable_days`: IST days missed, null when never generated.
 */

export const OUTLOOK_PLACEHOLDER_PREFIX = 'Market outlook has not been generated yet';

/** @param {any} days */
export function outlookUnavailableSub(days) {
  if (typeof days !== 'number' || !Number.isFinite(days)) {
    return 'Market outlook has not been generated yet.';
  }
  const n = Math.max(0, Math.round(days));
  return `Last updated ${n} ${n === 1 ? 'day' : 'days'} ago`;
}

/**
 * @param {{status?: string, unavailable_days?: number|null, content?: string, [k: string]: any}|null|undefined} data
 * @returns {{kind: 'ok'|'pending'|'unavailable', title: string, sub: string, hasContent: boolean}}
 */
export function resolveOutlookState(data) {
  const content = data?.content ?? '';
  const hasContent = !!content && !content.startsWith(OUTLOOK_PLACEHOLDER_PREFIX);
  const status = data?.status;
  if (status === 'unavailable') {
    return {
      kind: 'unavailable',
      title: 'Market outlook is temporarily unavailable',
      sub: outlookUnavailableSub(data?.unavailable_days),
      hasContent,
    };
  }
  if (status === 'pending' || (!hasContent && content)) {
    return {
      kind: 'pending',
      title: "Today's market outlook isn't ready yet.",
      sub: 'The daily content-refresh cycle generates it between 05:30–08:00 IST. Check back shortly.',
      hasContent,
    };
  }
  return { kind: 'ok', title: '', sub: '', hasContent };
}
