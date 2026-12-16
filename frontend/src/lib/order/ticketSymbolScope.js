// ticketSymbolScope.js — single source of truth for WHICH symbol/exchange the
// embedded OrderTicket orders (pure, unit-tested).
//
// 2026-12-15 live-money incident: SymbolPanel forwarded the HOST's original
// `symbol`/`exchange` prop to <OrderTicket> ahead of the operator's in-panel
// pick (`_ticketProps.symbol || _localSymbol`), so changing the symbol (or
// strike) inside the panel updated the picker/header but the order still
// went out for the symbol the panel was opened with.

import { exchangeRank } from '../data/exchangeSegment.js';

const up = (/** @type {any} */ s) => String(s || '').toUpperCase();

/**
 * Exchange hint arbitration for a DATED contract (2026-12-16 audit 2B). The
 * caller's `exchange` prop wins only when the instruments cache agrees (it
 * lists that exchange for this exact tradingsymbol) or is cold/unknown for the
 * symbol. When the cache lists the symbol but NOT on the hinted exchange, the
 * hint is a wrong guess (MarketPulse/pulseUnified default a missing exchange
 * to NSE; Groww F&O rows can report NSE) and the best-ranked listed exchange
 * wins (MCX before NCO). A legit NCO-held contract still keeps NCO because
 * `listed` holds every exchange the symbol trades on, not just the winner.
 *
 * @param {string[]} listed  every exchange the cache lists for the symbol
 * @param {string} hint      caller's exchange prop (any case, may be '')
 * @returns {{exchange: string, mismatch: boolean}}
 */
export function resolveExchangeHint(listed, hint) {
  const h = up(hint);
  const l = Array.isArray(listed) ? listed.map(up).filter(Boolean) : [];
  if (!h) return { exchange: '', mismatch: false };
  if (l.length === 0 || l.includes(h)) return { exchange: h, mismatch: false };
  const best = [...l].sort((a, b) => exchangeRank(a) - exchangeRank(b))[0];
  return { exchange: best, mismatch: true };
}

const _warnedMismatch = new Set();
/** console.warn once per (symbol, hint, resolved) triple. */
export function warnExchangeMismatch(sym, hint, resolved) {
  const k = `${sym}|${hint}|${resolved}`;
  if (_warnedMismatch.has(k)) return;
  _warnedMismatch.add(k);
  console.warn(`[TICKET-EXCH-MISMATCH] ${sym}: caller hint ${hint} not listed; using ${resolved}`);
}

/**
 * @param {{
 *   hostSymbol: string, hostExchange: string,
 *   localSymbol: string, contextSymbol: string,
 *   activeTab: string, pickedExchange: string, pickedSymbol: string,
 * }} c
 * @returns {{symbol: string, exchange: string, diverged: boolean}}
 *   symbol/exchange = what the ticket must show AND order; diverged = the
 *   operator moved off the host's symbol, so host position context
 *   (currentQty/action/orderId/draft id/avg cost) no longer applies.
 */
export function resolveTicketScope(c) {
  // While Chain is active `localSymbol` is the ROOT; the ticket (suspended)
  // keeps the contract context. Otherwise localSymbol is authoritative.
  const symbol = c.activeTab === 'chain'
    ? (up(c.contextSymbol) || up(c.localSymbol))
    : (up(c.localSymbol) || up(c.contextSymbol));
  const host = up(c.hostSymbol);
  const diverged = symbol !== host;
  let exchange = '';
  if (!diverged) exchange = String(c.hostExchange || '');
  else if (c.pickedExchange && up(c.pickedSymbol) === symbol) exchange = String(c.pickedExchange);
  return { symbol, exchange, diverged };
}

/**
 * Submit-time guard: the symbol about to be POSTed must be the symbol the
 * operator last EXPLICITLY picked (an independent source — never derived
 * from the same state the ticket displays).
 *  - dated contract expected  -> payload must be EXACTLY equal
 *  - bare root expected       -> payload must be a contract of that exact
 *    underlying family. Family comes from the instruments row (`u`) via the
 *    injected `rootOf`; only when the row is missing do we fall back to the
 *    `^ROOT\d` regex (which cannot tell SILVER from SILVER100...).
 * @param {{payloadSymbol: string, displayedSymbol: string,
 *          rootOf?: (sym: string) => (string|null|undefined)}} a
 * @returns {{ok: boolean, reason?: string}}
 */
export function checkSubmitSymbolAgreement(a) {
  const p = up(a.payloadSymbol);
  const d = up(a.displayedSymbol);
  if (!d) return { ok: true };            // no expectation supplied
  if (!p) return { ok: false, reason: 'No symbol resolved' };
  if (p === d) return { ok: true };
  if (!/\d/.test(d) && /\d/.test(p)) {
    let fam = null;
    try { fam = a.rootOf ? a.rootOf(p) : null; } catch { fam = null; }
    if (fam) {
      if (up(fam) === d) return { ok: true };
    } else if (new RegExp('^' + d.replace(/[^A-Z0-9]/g, '\\$&') + '\\d').test(p)) {
      return { ok: true };                // row missing: regex fallback
    }
  }
  return { ok: false, reason: `Symbol mismatch: ${p} vs ${d}` };
}

/**
 * Chain-tab same-root rule for the operator's last explicit pick. A bare
 * ROOT pick while on Chain, for the root already picked as a contract, is a
 * browse action and must not discard the contract expectation.
 * @param {string} prev  previous explicit pick
 * @param {string} next  newly picked symbol
 * @param {boolean} onChain
 * @param {(s:string)=>string} parseRoot
 * @returns {string} the new explicit pick
 */
export function nextExplicitPick(prev, next, onChain, parseRoot) {
  const n = up(next);
  if (!n) return up(prev);
  const pv = up(prev);
  if (onChain && !/\d/.test(n) && /\d/.test(pv) && parseRoot(pv) === n) return pv;
  return n;
}

/**
 * Pure model of SymbolPanel's explicit symbol-search pick. Any contract pick
 * (has a digit) sets the ticket context UNCONDITIONALLY — the 2026-12-15
 * incident was a same-root pick on Chain leaving the OLD contract as context.
 * @param {{local:string, context:string, explicit:string}} st
 * @param {string} sym
 * @param {string} activeTab
 * @param {(s:string)=>string} parseRoot
 */
export function applyContractPick(st, sym, activeTab, parseRoot) {
  const n = up(sym);
  const onChain = activeTab === 'chain';
  const ctx = (/\d/.test(n) || !onChain || parseRoot(n) !== parseRoot(st.context)) ? n : st.context;
  return { local: n, context: ctx, explicit: nextExplicitPick(st.explicit, n, onChain, parseRoot) };
}

/**
 * Pure model of SymbolPanel's tab swap (picker display only).
 * @param {{local:string, context:string, explicit:string}} st
 * @param {string} tab
 * @param {(s:string)=>string} parseRoot
 */
export function swapTab(st, tab, parseRoot) {
  if (tab === 'chain') return { ...st, local: parseRoot(st.context || st.local) };
  if (tab === 'ticket' || tab === 'chart') return { ...st, local: st.context || st.local };
  return st;
}

/**
 * A picked VIRTUAL root (MCX/CDS 'SILVER', 'GOLD', 'COPPER', ...) is never a
 * tradable instrument and must never fall through to a same-named cash-equity
 * row (NSE Silver ETF). Resolve it to its real front-month contract; when the
 * map cannot resolve it, report `unresolved` so the ticket blocks.
 * @param {string} sym
 * @param {{virtual?: boolean, exchange?: string}} meta
 * @param {(v: string, ex: string) => string} resolveVirtual
 * @returns {{symbol: string, exchange: string, unresolved: boolean}}
 */
export function resolvePickedSymbol(sym, meta, resolveVirtual) {
  const n = up(sym);
  const ex = up(meta?.exchange);
  if (!meta?.virtual) return { symbol: n, exchange: ex, unresolved: false };
  let real = n;
  try { real = up(resolveVirtual(n, ex)) || n; } catch { real = n; }
  const resolved = real !== n && /\d/.test(real);
  return { symbol: resolved ? real : n, exchange: ex, unresolved: !resolved };
}

/**
 * Host-supplied order context that is only valid for the HOST's own symbol.
 * Once the ticket diverges (operator re-pointed it), side/qty/product/price/
 * trigger are dropped so a close ticket never becomes a naked SELL and an old
 * strike's limit never rides onto a new one. `undefined` = "use the ticket's
 * own default"; side `null` = neutral (operator must choose).
 * @param {boolean} diverged
 * @param {{side: any, qty: any, product: any, price: any, trigger: any}} h
 */
export function ticketHostContext(diverged, h) {
  if (diverged) return { side: null, qty: 0, product: undefined, price: undefined, trigger: undefined };
  return { side: h.side, qty: h.qty, product: h.product, price: h.price, trigger: h.trigger };
}

/**
 * Submit guard over INDEPENDENT sources (P1-5, 2026-12-15). The payload symbol
 * is checked against: (1) the operator's last explicit pick, (2) the picker's
 * displayed value, (3) the symbol OrderDepth last SUCCESSFULLY polled. Empty
 * sources are skipped; any disagreement refuses.
 * @param {{payloadSymbol: string, explicitPick?: string, pickerSymbol?: string,
 *          depthSymbol?: string, rootOf?: (s:string)=>(string|null|undefined)}} a
 * @returns {{ok: boolean, reason?: string, source?: string}}
 */
export function checkIndependentSources(a) {
  const p = up(a.payloadSymbol);
  const pick = checkSubmitSymbolAgreement({ payloadSymbol: p, displayedSymbol: a.explicitPick || '', rootOf: a.rootOf });
  if (!pick.ok) return { ...pick, source: 'pick' };
  const picker = checkSubmitSymbolAgreement({ payloadSymbol: p, displayedSymbol: a.pickerSymbol || '', rootOf: a.rootOf });
  if (!picker.ok) return { ...picker, source: 'picker' };
  const d = up(a.depthSymbol);
  if (d && p && d !== p) return { ok: false, reason: `Symbol mismatch: ${p} vs depth ${d}`, source: 'depth' };
  return { ok: true };
}
