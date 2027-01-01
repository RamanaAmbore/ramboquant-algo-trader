/**
 * pSlotLabels.js — SSOT for the NavStrip "P" pill slot labels and hint text.
 *
 * Slots, left to right: P:1 day, P:2 day model, P:3 lifetime, P:4 expiry.
 * The names come from columnLabels.js.
 */

import { LABELS } from './columnLabels.js';

export const PILL_LABELS = Object.freeze({
  market: LABELS.dayPnl,
  model: LABELS.dayModelPnl,
  lifetime: LABELS.pnl,
  expiry: 'Expiry P&L',
});

export const POPUP_LABELS = Object.freeze({
  market: LABELS.dayPnl,
  model: 'Day Model P&L',
  lifetime: LABELS.pnl,
  expiry: 'Expiry P&L',
});

export const P1_HINT_TEXT = '<b>Day P&L:</b> (realised + unrealised) − prior settlement snapshot, all accounts.';
export const P2_HINT_TEXT = '<b>Day Model P&L:</b> Model-derived (mark-to-model) counterpart to Day P&L — frozen-vol (Black-Scholes/Black-76) reprice delta since this morning\'s baseline for F&O legs; equity rows count at their actual Day P&L. Blind to vega (volatility) moves, since the vol input is frozen at this morning\'s value.';
export const P3_HINT_TEXT = '<b>P&L:</b> Cumulative since position opened. Includes realised + unrealised.';
export const P4_HINT_TEXT = '<b>Expiry P&L:</b> Projected F&O value at expiry — intrinsic value (option payoff at spot, or spot itself for futures) minus cost basis, plus any realised P&L on the position.';
export const P_GROUP_HINT_TEXT = `${P1_HINT_TEXT}<br><br>${P2_HINT_TEXT}<br><br>${P3_HINT_TEXT}<br><br>${P4_HINT_TEXT}`;

/** NavBreakdown caption for the P slot (without the fallback-marker suffix). */
export const P_CAPTION_BASE =
  `${POPUP_LABELS.market} | ${POPUP_LABELS.model} (F&O, frozen-vol reprice since this morning's baseline) | ${POPUP_LABELS.lifetime} (Σ pnl) | ${POPUP_LABELS.expiry} (lognormal projection)`;
