// modalNotice.js — pure builders for the order-modal footer notice and the
// cash-available figure (2026-12-16 audit 1A/1C/2A). Kept out of
// SymbolPanel.svelte so the wording and the blocker labelling are unit-tested.

import { liveCashOf } from '$lib/data/fundsAggregate.js';

/** Blocker codes that really are a margin/funds shortfall. */
export const MARGIN_BLOCK_CODES = new Set(['MARGIN_SHORTFALL', 'INSUFFICIENT_FUNDS']);

/** Human labels for the non-margin blocker codes the preview can return. */
const _CODE_LABEL = {
  LOT_SIZE_UNKNOWN: 'Lot size unresolved',
  LOT_MULTIPLE: 'Qty not a lot multiple',
  FAT_FINGER_5_LOT_CAP: 'Over lot cap',
  SEGMENT_INACTIVE: 'Segment inactive',
  ACCOUNT_UNKNOWN: 'Account unknown',
  QTY_FREEZE: 'Over freeze qty',
};

/**
 * @param {any} blocker  `{code, reason, fix}` from /api/orders/preflight
 * @returns {{level: 'err', text: string, detail: string}}
 */
export function blockerNotice(blocker) {
  const code = String(blocker?.code || '');
  const reason = String(blocker?.reason || '');
  const fix = String(blocker?.fix || '');
  if (!code || MARGIN_BLOCK_CODES.has(code)) {
    // Margin / funds shortfall (or an uncoded legacy blocker): show the reason.
    return { level: 'err', text: '⚠ ' + (reason || 'preview blocked').slice(0, 60), detail: fix };
  }
  const label = _CODE_LABEL[code] || 'Order check failed';
  return {
    level: 'err',
    text: `⚠ ${label} (${code})`.slice(0, 60),
    detail: [reason, fix].filter(Boolean).join(' — '),
  };
}

/**
 * Closed-market wording. LIVE orders outside hours are REJECTED by the
 * backend (409 "Exchange X is closed", AMO included), never queued.
 * @param {string} exch  resolved exchange ('' / 'Market' = unknown)
 * @param {string} mode  'live' | 'paper' | 'sim' | 'shadow' | ...
 */
export function closedNotice(exch, mode) {
  const label = (exch === 'MCX' || exch === 'NCO') ? 'MCX' : 'Exchange';
  const m = String(mode || '').toLowerCase();
  if (m === 'live' || m === 'halt') {
    return {
      level: 'warn',
      text: `${label} closed — live orders will be rejected`,
      detail: `${exch} is outside its session hours; the broker/back end rejects LIVE orders now. PAPER orders still execute.`,
    };
  }
  return {
    level: 'warn',
    text: `${label} closed — executes in paper`,
    detail: `${exch} is outside its session hours; this ${m || 'paper'} order executes in paper/sim only. LIVE orders would be rejected.`,
  };
}

/**
 * @param {{margin: any, mktExch: string, mktOpen: boolean, draft: boolean, mode: string}} a
 * @returns {{level: string, text: string, detail: string} | null}
 */
export function buildModalNotice(a) {
  const m = a.margin;
  if (m?.error) return { level: 'err', text: '⚠ ' + String(m.error).slice(0, 60), detail: '' };
  if (Array.isArray(m?.blocked) && m.blocked.length > 0) return blockerNotice(m.blocked[0]);
  if (m?.diagnostics?.margin_check_inconclusive) {
    return {
      level: 'info',
      text: 'margin check unavailable — will be verified on submit',
      detail: String(m.diagnostics.margin_check_inconclusive).slice(0, 200),
    };
  }
  if (m?.diagnostics?.margin_advisory) {
    return {
      level: 'info',
      text: 'margin estimate — broker has final say',
      detail: String(m.diagnostics.margin_advisory).slice(0, 240),
    };
  }
  if (a.draft) return null;
  const exch = String(a.mktExch || '').toUpperCase();
  // Only a KNOWN exchange may produce a closed warning.
  if (!exch || exch === 'MARKET') return null;
  if (!a.mktOpen) return closedNotice(exch, a.mode);
  return null;
}

/**
 * Available CASH for a cash-mode leg: live (premium-debited) cash, not the
 * start-of-day opening balance. A cross-account TOTAL fallback (picked
 * account missing from the funds payload) gives NO verdict — it would compare
 * one account's order against the whole firm's cash.
 * @param {any} meta  OrderTicket chip meta
 * @returns {number | null}
 */
export function resolveCashAvailable(meta) {
  if (!meta || meta.fundsAccount === 'TOTAL') return null;
  if (typeof meta.liveCash !== 'number' && typeof meta.cash !== 'number') return null;
  // Same rule as the NavStrip and the funds pill.
  return liveCashOf({ live_cash: meta.liveCash, cash: meta.cash });
}
