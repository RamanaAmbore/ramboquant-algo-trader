/**
 * pSlotLabels.js — SSOT for the NavStrip "P" pill slot labels and hint text.
 *
 * Slots, left to right: P:1 Market, P:2 Model, P:3 Lifetime, P:4 Expiry.
 * The compact NavStrip pill text is short ("Market P&L" / "Model P&L"); popup
 * surfaces (PositionStrip hints, NavBreakdown grid headers / caption / CSV)
 * use the explicit "Day" prefix. Pulse's pulseColumns.js headers ("Market P&L",
 * "Model P&L") should import PILL_LABELS from here when its owner migrates it.
 */

export const PILL_LABELS = Object.freeze({
  market: 'Market P&L',
  model: 'Model P&L',
  lifetime: 'P&L',
  expiry: 'Expiry P&L',
});

export const POPUP_LABELS = Object.freeze({
  market: 'Day Market P&L',
  model: 'Day Model P&L',
  lifetime: 'P&L',
  expiry: 'Expiry P&L',
});

export const P1_HINT_TEXT = '<b>Day Market P&L:</b> (realised + unrealised) − prior settlement snapshot, all accounts.';
export const P2_HINT_TEXT = '<b>Day Model P&L:</b> Model-derived (mark-to-model) counterpart to Day Market P&L — frozen-vol (Black-Scholes/Black-76) reprice delta since this morning\'s baseline for F&O legs; equity rows count at their actual Day P&L. Blind to vega (volatility) moves, since the vol input is frozen at this morning\'s value.';
export const P3_HINT_TEXT = '<b>Lifetime P&L:</b> Cumulative since position opened. Includes realised + unrealised.';
export const P4_HINT_TEXT = '<b>Expiry P&L:</b> Projected F&O value at expiry — intrinsic value (option payoff at spot, or spot itself for futures) minus cost basis, plus any realised P&L on the position.';
export const P_GROUP_HINT_TEXT = `${P1_HINT_TEXT}<br><br>${P2_HINT_TEXT}<br><br>${P3_HINT_TEXT}<br><br>${P4_HINT_TEXT}`;

/** NavBreakdown caption for the P slot (without the fallback-marker suffix). */
export const P_CAPTION_BASE =
  `${POPUP_LABELS.market} | ${POPUP_LABELS.model} (F&O, frozen-vol reprice since this morning's baseline) | ${POPUP_LABELS.lifetime} (Σ pnl) | ${POPUP_LABELS.expiry} (lognormal projection)`;
