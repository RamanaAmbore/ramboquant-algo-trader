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
    let q = Number(a.qty);
    if (a.lots != null && a.qty == null) {
      // issue 187: a lots-only leg needs a known lot size; never assume 1.
      const ls = Number(a.instrumentLs) || Number(a.lotSize) || 0;
      if (ls < 1) return { ok: false, quantity: 0, lotSize: 0, isFO: false, error: LOT_UNRESOLVED_MSG };
      q = Math.max(1, (Number(a.lots) || 1) * ls);
    }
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

/**
 * Lots to seed a ticket with from a CONTRACT quantity: floor, never round, so a
 * held quantity that is not a lot multiple (15 contracts @ lot 10) can never
 * seed more than is held. Minimum 1 lot; 0 when the lot size is unknown.
 * @param {number} contracts
 * @param {number} lotSize
 */
export function lotsFromContracts(contracts, lotSize) {
  const ls = Number(lotSize) || 0;
  const c = Math.abs(Number(contracts) || 0);
  if (ls <= 0) return 0;
  return Math.max(1, Math.floor(c / ls));
}

/** True when `contracts` is not a whole number of lots (seeded lots then fall short of / differ from held). */
export function isOffLotQty(contracts, lotSize) {
  const ls = Number(lotSize) || 0;
  const c = Math.abs(Number(contracts) || 0);
  return ls > 1 && c > 0 && c % ls !== 0;
}

/**
 * Close-ticket seed for EXACTLY one account + product leg of a symbol — never
 * the merged total of a Pulse row that spans products (Kite nets a close only
 * within the same product). With an explicit `product` it picks that leg; with
 * none and several non-flat product legs it picks the largest |qty| leg (and
 * reports `ambiguous`). When no live leg is found it falls back to the host's
 * own signed qty/product.
 * @param {{symbol: string, account: string, product?: string|null, signedQty?: number,
 *          positionRows?: any[]}} a
 * @returns {{qty: number, currentQty: number, product: string|undefined, ambiguous: boolean}}
 */
export function resolveCloseSeed(a) {
  const sym = up(a.symbol);
  const acct = String(a.account || '');
  const want = a.product ? up(a.product) : '';
  const legs = [];
  if (sym && acct && Array.isArray(a.positionRows)) {
    for (const p of a.positionRows) {
      if (String(p?.account || '') !== acct) continue;
      if (up(p?.tradingsymbol || p?.symbol) !== sym) continue;
      const q = Number(p?.quantity ?? p?.qty ?? 0) || 0;
      if (q === 0) continue;
      legs.push({ product: up(p?.product), q });
    }
  }
  const pool = want ? legs.filter((l) => l.product === want) : legs;
  if (pool.length) {
    const best = pool.reduce((m, l) => (Math.abs(l.q) > Math.abs(m.q) ? l : m), pool[0]);
    return { qty: Math.abs(best.q), currentQty: best.q, product: best.product || undefined,
      ambiguous: !want && legs.length > 1 };
  }
  const sq = Number(a.signedQty) || 0;
  return { qty: Math.abs(sq), currentQty: sq, product: a.product ? String(a.product) : undefined, ambiguous: false };
}

/**
 * True when a ticket's lots must be re-seeded from its contract quantity: the
 * lot size moved off a placeholder (0 unknown, or a host's 1) to a resolved
 * one, including a real lot of 1. Equity stays at 0 and is never re-seeded.
 */
export function shouldReseedLots(/** @type {number} */ prev, /** @type {number} */ next, /** @type {boolean} */ touched) {
  return !touched && (prev === 0 || prev === 1) && next > 0 && next !== prev;
}
