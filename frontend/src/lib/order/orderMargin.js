// orderMargin.js — the ONE view of "what will this order cost or release",
// shared by the ticket, chain and basket action bar (SymbolPanelFooter).
// Pure helpers plus the basket-leg preview controller; unit-tested.

import { aggFmt, aggCompact } from '$lib/format';
import { DEFAULT_FO_EXCHANGE } from '../data/exchangeDefaults.js';
import { createLatestGuard } from './latestGuard.js';
import { orderInFlight, ordersIdle } from './orderPriority.js';
import { marginChipMode } from './orderTicketSubmit.js';
import { heldQtyFor } from '$lib/data/spreadGate';
import { isOptionSymbol, isFutureSymbol } from '$lib/data/decomposeSymbol.js';
import { fundsFor } from '$lib/data/fundsAggregate.js';

const WORD = { cash_cost: 'cost', cash_released: 'cash release', margin_released: 'margin release', margin_required: 'margin' };

const num = (/** @type {any} */ v) => (v === null || v === undefined || v === '' || !Number.isFinite(Number(v)) ? null : Number(v));

/** Full figure; lakh / crore short form only when `compact` and the figure is at least 1 lakh. */
export function fundsFmt(/** @type {number} */ v, compact = false) {
  return compact && Math.abs(v) >= 1e5 ? aggCompact(v) : aggFmt(v);
}

/**
 * @typedef {{state: 'idle'|'computing'|'value'|'short'|'unavailable',
 *            tone: 'neutral'|'ok'|'warn'|'err',
 *            parts: Array<{key?: string, val?: string, text?: string}>,
 *            title: string, note: string|null}} MarginView
 */

/** A state with a sentence instead of figures. @returns {MarginView} */
function sentence(/** @type {MarginView['state']} */ state, /** @type {string} */ text, tone = /** @type {MarginView['tone']} */ ('neutral'), title = text) {
  return { state, tone, parts: [{ text }], title, note: null };
}

/**
 * @param {{computing?: boolean, reason?: string|null, error?: string|null,
 *          cashFlowKind?: string, required?: number|null, available?: number|null,
 *          estCredit?: number|null, shortfall?: number|null, closeNote?: string|null,
 *          compact?: boolean, draft?: boolean, draftAmount?: number|null,
 *          pricedAt?: number|null}} a
 * @returns {MarginView}
 */
export function marginView(a) {
  const kind = a.cashFlowKind || 'margin_required';
  // A draft makes no broker call: premium / cash orders show price x quantity,
  // margin orders say that no check is made.
  if (a.draft) {
    const amount = num(a.draftAmount);
    if ((kind !== 'cash_cost' && kind !== 'cash_released') || amount === null || !(amount > 0)) {
      return sentence('idle', 'Draft: no margin check');
    }
    const key = kind === 'cash_cost' ? 'Est. cost' : 'Est. credit';
    return { state: 'value', tone: 'neutral', note: null,
      parts: [{ key, val: fundsFmt(amount, !!a.compact) }],
      title: `Draft estimate (price x quantity) ₹${aggFmt(amount)}; no margin check` };
  }
  if (a.reason) return sentence('idle', a.reason);
  if (a.computing) return sentence('computing', `Computing ${WORD[kind] || 'margin'}…`);
  const required = num(a.required);
  if (a.error || required === null) {
    return sentence('unavailable', 'Margin unavailable', 'err', `Preview: ${a.error || 'no margin figure returned'}`);
  }
  const compact = !!a.compact;
  const full = (/** @type {number|null} */ v) => `₹${aggFmt(v ?? 0)}`;
  const available = num(a.available);
  const estCredit = num(a.estCredit);
  const isCash = kind === 'cash_cost' || kind === 'cash_released';
  const released = required < 0;
  const useCredit = !released && kind === 'cash_released' && estCredit !== null;
  const noCreditYet = !released && kind === 'cash_released' && estCredit === null;
  const reqKey = released ? 'Released' : useCredit ? 'Credit' : isCash ? 'Cost' : 'Req';
  const avlKey = isCash ? 'Cash' : 'Avail';
  const reqVal = released ? Math.abs(required) : useCredit ? /** @type {number} */ (estCredit) : required;

  let shortfall = isCash
    ? (available !== null && available < required ? required - available : 0)
    : (num(a.shortfall) ?? 0);
  /** @type {MarginView['tone']} */
  let tone = 'neutral';
  if (available !== null) {
    const after = available - required;
    const pct = available > 0 ? (after / available) * 100 : 0;
    tone = after < 0 || pct < 10 ? 'err' : pct < 40 ? 'warn' : 'ok';
  }
  // A verified close that the broker prices naked is already allowed: no alarm.
  if (a.closeNote) { shortfall = 0; if (tone !== 'neutral') tone = 'ok'; }
  if (shortfall > 0) tone = 'err';

  const vs = `vs ${avlKey} ${available === null ? '—' : full(available)}`;
  const title = released
    ? `${isCash ? 'Cash released' : 'Margin released'}: ${full(Math.abs(required))} ${vs}`
    : useCredit ? `Cash released (est. premium): ${full(estCredit)} ${vs}`
    : noCreditYet ? `Closing releases cash — set a limit price for an estimate ${vs}`
    : kind === 'margin_released' ? `Closing a short releases margin — broker req ${full(required)} ${vs}`
    : `${kind === 'cash_cost' ? 'Cash debit' : 'Margin required'}: ${full(reqVal)} ${vs}`;

  // "*" = broker figure priced at an earlier quote than the order shows now.
  const pricedAt = useCredit ? null : num(a.pricedAt);
  const est = pricedAt === null ? '' : '*';
  /** @type {MarginView['parts']} */
  const parts = noCreditYet ? [{ text: 'Releases cash' }]
    : kind === 'margin_released' && required === 0 ? [{ text: 'Releases margin' }] : [{ key: reqKey, val: fundsFmt(reqVal, compact) + est }];
  if (shortfall > 0) parts.push({ key: 'Short', val: fundsFmt(shortfall, compact) });
  if (available !== null) parts.push({ key: avlKey, val: fundsFmt(available, compact) });
  return {
    state: shortfall > 0 ? 'short' : 'value', tone, parts,
    title: (shortfall > 0 ? `Short by ${full(shortfall)}. ${title}` : title)
      + (est ? ` (* priced at ${full(pricedAt)}; price has moved since)` : ''),
    note: a.closeNote || null,
  };
}

/** Contracts, side, option kind and close/open class of one staged leg. */
export function legFacts(/** @type {any} */ leg, /** @type {string} */ account, /** @type {any[]} */ positionRows) {
  const sym = String(leg.sym || '').toUpperCase();
  const lots = Math.max(1, Number(leg.lots) || 1);
  const kind = isOptionSymbol(sym) ? sym.slice(-2) : isFutureSymbol(sym) ? 'FUT' : 'EQ';
  // An F&O lot size that is not known stays 0: no contract count, never 1.
  const lotSize = Number(leg.lotSize) || (kind === 'EQ' ? 1 : 0);
  const contracts = lots * lotSize;
  const isEquity = lotSize <= 1 && kind === 'EQ';
  const held = isEquity ? 0 : heldQtyFor(sym, account, positionRows || []);
  const cashFlowKind = marginChipMode({ isEquity, kind, side: leg.side, currentQty: held, orderQty: contracts });
  return { sym, lots, lotSize, contracts, held, cashFlowKind };
}

const isClosingKind = (/** @type {string} */ k) => k === 'cash_released' || k === 'margin_released';

/** One classification and credit estimate for a whole basket. */
export function basketClass(/** @type {Array<{facts: ReturnType<typeof legFacts>, price: number}>} */ rows) {
  const kinds = rows.map((r) => r.facts.cashFlowKind);
  const allClosing = kinds.length > 0 && kinds.every(isClosingKind);
  const cashFlowKind = kinds.every((k) => k === kinds[0]) ? kinds[0]
    : allClosing ? 'margin_released' : 'margin_required';
  const estCredit = cashFlowKind === 'cash_released' && rows.every((r) => r.price > 0)
    ? rows.reduce((s, r) => s + r.price * r.facts.contracts, 0) : null;
  return { cashFlowKind, estCredit, allClosing };
}

/**
 * Totals of a multi-leg (basket endpoint) answer. Available comes from the
 * account's funds row (the endpoint's own figure is 0 for some brokers). A
 * missing number, a partial group or a zero requirement on an opening basket
 * is "unavailable", never a 0.
 * @param {any[]} groups @param {(account: string) => number|null} availableFor @param {boolean} allClosing
 */
export function basketTotals(groups, availableFor, allClosing) {
  const rows = (groups || []).map((g) => {
    const required = num(g.required);
    const available = availableFor(String(g.account || ''));
    const error = g.error || (required === null || (required <= 0 && !allClosing) ? 'no margin figure from broker' : null);
    return {
      account: g.account, required: required ?? 0, available, error,
      shortfall: !error && available !== null ? Math.max(0, /** @type {number} */ (required) - available) : 0,
    };
  });
  const bad = rows.find((r) => r.error);
  return {
    rows,
    error: !rows.length ? 'no margin figure returned' : bad ? String(bad.error) : null,
    required: rows.reduce((s, r) => s + r.required, 0),
    available: rows.every((r) => r.available !== null) ? rows.reduce((s, r) => s + Number(r.available), 0) : null,
    shortfall: rows.reduce((s, r) => s + r.shortfall, 0),
  };
}

/**
 * Debounced, latest-request-wins preview runner. `run(null)` clears.
 * State: {phase: 'idle'|'computing'|'ready', data?, error?}.
 * @param {(state: {phase: string, data?: any, error?: string}) => void} onState
 * @param {number} [delayMs]
 */
export function createPreviewRunner(onState, delayMs = 350) {
  const guard = createLatestGuard();
  /** @type {ReturnType<typeof setTimeout>|null} */
  let timer = null;
  function cancel() {
    if (timer) clearTimeout(timer);
    timer = null;
    guard.invalidate();
  }
  return {
    cancel,
    run(/** @type {(() => Promise<any>) | null} */ call) {
      cancel();
      if (!call) { onState({ phase: 'idle' }); return; }
      const token = guard.begin();
      onState({ phase: 'computing' });
      timer = setTimeout(async () => {
        try {
          if (orderInFlight()) { await ordersIdle(); if (!guard.isLatest(token)) return; }
          const data = await call();
          if (!guard.isLatest(token)) return;
          onState(data ? { phase: 'ready', data } : { phase: 'ready', error: 'preview timed out' });
        } catch (e) {
          if (!guard.isLatest(token)) return;
          onState({ phase: 'ready', error: String(/** @type {any} */ (e)?.message || 'preview failed').slice(0, 60) });
        }
      }, delayMs);
    },
  };
}

/**
 * What to ask for the staged basket. One leg uses the ticket's own preflight
 * (same figures and blockers as the ticket); two or more use the offset-aware
 * basket endpoint. `reason` is set instead when nothing can be computed yet.
 * @param {{legs: any[], accountOf: (leg: any) => string, positionRows: any[],
 *          fieldsOf: (leg: any) => {product: string, intent: string|null},
 *          lotCheck: (leg: any) => {ok: boolean}, draft: boolean, demo: boolean,
 *          draftPriceOf?: (leg: any) => number|null}} a
 */
export function buildBasketRequest(a) {
  if (!a.legs.length) return null;
  const rows = a.legs.map((leg) => {
    const account = a.accountOf(leg);
    return { leg, account, price: Number(leg.limit) || 0, facts: legFacts(leg, account, a.positionRows) };
  });
  const cls = basketClass(rows);
  const reason = a.demo ? 'Sign in to see margin'
    : a.draft ? 'draft'
    : rows.some((r) => !r.account) ? 'Pick an account for margin'
    : rows.some((r) => !a.lotCheck(r.leg).ok) ? 'Lot size not resolved yet'
    : rows.some((r) => !(r.price > 0)) ? 'Set a limit price for margin'
    : '';
  /** @type {{cls: typeof cls, reason: string, draftAmount?: number|null, single?: any, groups?: any[]}} */
  const req = { cls, reason };
  if (reason === 'draft') {
    // The same price each draft will be saved at.
    const px = rows.map((r) => Number(a.draftPriceOf ? a.draftPriceOf(r.leg) : r.price) || 0);
    req.draftAmount = rows.every((r, i) => px[i] > 0 && r.facts.contracts > 0)
      ? rows.reduce((s, r, i) => s + px[i] * r.facts.contracts, 0) : null;
  }
  if (reason) return req;
  if (rows.length === 1) {
    const { leg, account, price, facts } = rows[0];
    const f = a.fieldsOf(leg);
    req.single = {
      account, tradingsymbol: leg.sym, exchange: leg.exchange || DEFAULT_FO_EXCHANGE,
      quantity: facts.contracts, side: leg.side, order_type: 'LIMIT', product: f.product,
      variety: 'regular', validity: 'DAY', price, trigger_price: 0, intent: f.intent || 'open',
      ...(facts.lotSize > 1 ? { expect_lot_size: facts.lotSize } : {}),
    };
    return req;
  }
  /** @type {Map<string, any[]>} */
  const byAcct = new Map();
  for (const { leg, account, price, facts } of rows) {
    if (!byAcct.has(account)) byAcct.set(account, []);
    byAcct.get(account)?.push({
      tradingsymbol: leg.sym, exchange: leg.exchange || DEFAULT_FO_EXCHANGE, transaction_type: leg.side,
      // LOTS for F&O, raw shares for equity (same as submit).
      quantity: facts.lotSize > 1 ? facts.lots : facts.contracts,
      product: a.fieldsOf(leg).product, order_type: 'LIMIT', price,
    });
  }
  req.groups = [...byAcct.entries()].map(([account, legs]) => ({ account, legs }));
  return req;
}

/**
 * The view for a staged basket from its request and preview state.
 * @param {ReturnType<typeof buildBasketRequest>} req
 * @param {{phase: string, data?: any, error?: string}} state
 * @param {Parameters<typeof fundsFor>[0]} funds `portfolioStore.funds` @param {boolean} [compact]
 */
export function basketView(req, state, funds, compact = false) {
  if (!req) return { view: null, rows: [] };
  const { cashFlowKind, estCredit, allClosing } = req.cls;
  const isCash = cashFlowKind === 'cash_cost' || cashFlowKind === 'cash_released';
  const availableFor = (/** @type {string} */ account) => {
    const f = fundsFor(funds, account);
    return !f ? null : isCash ? f.cash : f.avail_known ? num(f.avail_margin) : null;
  };
  const base = { cashFlowKind, estCredit, compact };
  if (req.reason === 'draft') return { view: marginView({ ...base, draft: true, draftAmount: req.draftAmount }), rows: [] };
  if (req.reason) return { view: marginView({ ...base, reason: req.reason }), rows: [] };
  if (state.phase !== 'ready') return { view: marginView({ ...base, computing: true }), rows: [] };
  if (state.error) return { view: marginView({ ...base, error: state.error }), rows: [] };
  if (req.single) {
    const d = state.data?.diagnostics ?? {};
    return { rows: [], view: marginView({
      ...base,
      error: d.margin_check_inconclusive ? 'margin check unavailable' : null,
      required: d.basket_margin_used,
      available: isCash ? availableFor(req.single.account) : d.available_margin,
      shortfall: d.margin_shortfall, closeNote: d.close_exemption_note,
    }) };
  }
  const t = basketTotals(state.data?.groups, availableFor, allClosing);
  return { rows: t.rows, view: marginView({ ...base, error: t.error, required: t.required, available: t.available, shortfall: t.shortfall }) };
}
