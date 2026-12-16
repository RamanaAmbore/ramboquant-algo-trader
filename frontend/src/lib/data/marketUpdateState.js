/**
 * marketUpdateState.js — view-state for the public Market page's Daily
 * Market Report tab. Pure; no Svelte/DOM imports.
 *
 * API fields (all optional; absent on older backends => behave as before):
 *   status: 'ok' | 'pending' | 'stale'
 *   age_days: IST days the content is behind today's cycle (null = unknown)
 *   generated_by: 'ai' | 'digest' | null  (digest = deterministic snapshot)
 */

export const DIGEST_BADGE = 'Auto-generated snapshot — AI summary temporarily unavailable';

/** @param {any} days */
export function marketUpdateAgeText(days) {
  if (typeof days !== 'number' || !Number.isFinite(days)) return 'older than expected';
  const n = Math.max(0, Math.round(days));
  return `${n} ${n === 1 ? 'day' : 'days'} old`;
}

/**
 * @param {{status?: string, age_days?: number|null, generated_by?: string|null, [k: string]: any}|null|undefined} data
 * @returns {{kind: 'ok'|'pending'|'stale', banner: null|{tone: 'warn', title: string, sub: string}, badge: string|null}}
 */
export function resolveMarketUpdateState(data) {
  const status = data?.status;
  const kind = status === 'stale' ? 'stale' : status === 'pending' ? 'pending' : 'ok';
  const badge = data?.generated_by === 'digest' ? DIGEST_BADGE : null;
  /** @type {null|{tone: 'warn', title: string, sub: string}} */
  let banner = null;
  if (kind === 'stale') {
    const age = marketUpdateAgeText(data?.age_days);
    banner = {
      tone: /** @type {'warn'} */ ('warn'),
      title: `Market update is ${age} — fresh analysis temporarily unavailable`,
      sub: '',
    };
  }
  return { kind, banner, badge };
}
