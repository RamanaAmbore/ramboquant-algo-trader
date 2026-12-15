// lotQty.js — the ONE place that decides the `quantity` sent to the broker
// routes (pure, unit-tested).
//
// 2026-12-15 audit (P1-1): the client used `Number(lotSize) > 1` to decide
// "F&O => send lots". When the ticket's lot size was 0/1 at submit (cache not
// loaded, host passed none) an F&O order went out with CONTRACTS in a field
// the server always reads as LOTS (prod orders 1656/1659 on 2026-12-11: lots
// = 100). Rule now: F&O lots come ONLY from the resolved instrument row's lot
// size; an unresolved lot size BLOCKS the order. Contracts are never sent.

import exchangeRegistry from '$lib/generated/exchanges.json';
import { isFOSymbol } from '$lib/data/derivativesMath.js';

const FO_SET = new Set(exchangeRegistry.fo_exchanges);
export const LOT_UNRESOLVED_MSG = 'Lot size unresolved — wait a moment and retry';
export const CONTRACT_UNRESOLVED_MSG = 'Contract not resolved — pick a future or option';

const up = (/** @type {any} */ s) => String(s || '').toUpperCase();

/**
 * @param {{symbol?: string, exchange?: string, instrumentType?: string}} a
 * @returns {boolean} true for any F&O / commodity instrument
 */
export function isFoInstrument(a) {
  const s = up(a.symbol);
  const t = up(a.instrumentType);
  if (t === 'CE' || t === 'PE' || t === 'FUT') return true;
  if (isFOSymbol(s)) return true;
  return FO_SET.has(up(a.exchange));
}

/**
 * @param {{symbol?: string, exchange?: string, instrumentType?: string,
 *          instrumentLs?: number|null, lotSize?: number,
 *          lots?: number, qty?: number|string}} a
 *   instrumentLs = the lot size from the instruments ROW (cache), never a
 *   host/prop value. lotSize = what the ticket/leg claims it used.
 * @returns {{ok: boolean, quantity: number, lotSize: number, isFO: boolean, error: string}}
 */
export function resolveRequestQty(a) {
  const isFO = isFoInstrument(a);
  if (!isFO) {
    const q = a.lots != null && a.qty == null
      ? Math.max(1, (Number(a.lots) || 1) * (Number(a.lotSize) || 1))
      : Number(a.qty);
    return { ok: true, quantity: q, lotSize: Number(a.lotSize) || 0, isFO: false, error: '' };
  }
  // An F&O/commodity exchange paired with a CASH-EQUITY row (virtual root
  // 'SILVER' on MCX vs the NSE Silver ETF) is an unresolved contract.
  if (up(a.instrumentType) === 'EQ') return { ok: false, quantity: 0, lotSize: 0, isFO, error: CONTRACT_UNRESOLVED_MSG };
  const rowLs = Number(a.instrumentLs) || 0;
  if (rowLs < 1) return { ok: false, quantity: 0, lotSize: 0, isFO, error: LOT_UNRESOLVED_MSG };
  const claimed = Number(a.lotSize) || 0;
  if (claimed !== rowLs) return { ok: false, quantity: 0, lotSize: 0, isFO, error: LOT_UNRESOLVED_MSG };
  return { ok: true, quantity: Math.max(1, Number(a.lots) || 1), lotSize: rowLs, isFO: true, error: '' };
}

/**
 * Request qty for one staged basket/chain leg: the instrument row's own lot
 * size is read here (never a leg/host claim) — the ONE place SymbolPanel and
 * OptionChainTab both call.
 * @param {{sym?: string, exchange?: string, lotSize?: number, lots?: number}} leg
 * @param {(s: string) => any} getInstrument
 */
export function resolveLegRequestQty(leg, getInstrument) {
  const row = getInstrument(String(leg.sym || '').toUpperCase());
  return resolveRequestQty({
    symbol: leg.sym, exchange: leg.exchange,
    instrumentLs: Number(row?.ls) || 0,
    instrumentType: row?.t,
    lotSize: leg.lotSize, lots: leg.lots,
  });
}
