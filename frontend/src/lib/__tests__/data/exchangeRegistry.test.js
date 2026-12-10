/**
 * exchangeRegistry.test.js — Vitest coverage for Sprint 1 of
 * docs/audits/BACKLOG_COUNTRY_CODE_EXCHANGE.md: the frontend's switch to
 * reading `frontend/src/lib/generated/exchanges.json` (generated from
 * `backend/shared/exchanges.py` via `scripts/generate_exchange_artifacts.py`)
 * instead of hand-duplicated exchange literals.
 *
 * Covers:
 *   1. The generated artifact's own invariants (fo ⊆ all, commodity ⊆ fo,
 *      no duplicates, exact expected membership) — this is the contract
 *      every frontend consumer below relies on.
 *   2. `frontend/src/lib/command/grammars/agents.js`'s `_FO_EXCHANGES` Set,
 *      now built from `exchangeRegistry.fo_exchanges` instead of a literal
 *      — exercised end-to-end through the exported
 *      `compileAgentCliStatement()` entry point (product default NRML for
 *      F&O vs CNC for equity, matching the pre-refactor byte-identical set).
 *
 * Five quality dimensions:
 *  1. SSOT   — asserts the frontend artifact and the frontend consumer that
 *              reads it agree, not just that the JSON "looks right" in
 *              isolation.
 *  2. Perf   — synchronous, no I/O (JSON import is build-time, Vitest
 *              resolves it like any other static import).
 *  3. Stale  — pins the exact prior 6-member F&O set so a future registry
 *              change is a deliberate, visible test update, not a silent
 *              drift back to the pre-Sprint-1 omission bugs this registry
 *              was built to fix (see backend/shared/exchanges.py's own
 *              docstring for the BCD/stale-5-exchange history).
 *  4. Reuse  — both halves of this file exercise the SAME imported JSON
 *              object, never a second hand-typed copy of the expected list.
 *  5. UX     — the agents.js half proves a real operator-facing CLI
 *              compile path (bare `order(...)`) still resolves the correct
 *              product default after the refactor, not just that the Set
 *              construction doesn't throw.
 */

import { describe, it, expect, vi } from 'vitest';
import exchangeRegistry from '$lib/generated/exchanges.json';

// ── Part 1: generated-artifact invariants ───────────────────────────────

describe('exchanges.json — generated artifact invariants', () => {
  it('all_exchanges has exactly the 8 expected, unique codes', () => {
    expect(new Set(exchangeRegistry.all_exchanges).size).toBe(exchangeRegistry.all_exchanges.length);
    expect(exchangeRegistry.all_exchanges).toEqual(
      expect.arrayContaining(['NSE', 'BSE', 'NFO', 'BFO', 'CDS', 'BCD', 'MCX', 'NCO'])
    );
    expect(exchangeRegistry.all_exchanges.length).toBe(8);
  });

  it('fo_exchanges is exactly the 6-member F&O subset, unchanged from before this refactor', () => {
    // Pins the SAME 6 members `agents.js`'s old hardcoded literal had
    // (`new Set(['NFO', 'MCX', 'CDS', 'BFO', 'BCD', 'NCO'])`) — a
    // byte-identical set, order notwithstanding.
    expect(new Set(exchangeRegistry.fo_exchanges)).toEqual(
      new Set(['NFO', 'MCX', 'CDS', 'BFO', 'BCD', 'NCO'])
    );
  });

  it('commodity_exchanges is exactly {MCX, NCO}', () => {
    expect(new Set(exchangeRegistry.commodity_exchanges)).toEqual(new Set(['MCX', 'NCO']));
  });

  it('fo_exchanges is a strict subset of all_exchanges', () => {
    for (const ex of exchangeRegistry.fo_exchanges) {
      expect(exchangeRegistry.all_exchanges).toContain(ex);
    }
  });

  it('commodity_exchanges is a strict subset of fo_exchanges', () => {
    for (const ex of exchangeRegistry.commodity_exchanges) {
      expect(exchangeRegistry.fo_exchanges).toContain(ex);
    }
  });

  it('all_exchanges minus commodity_exchanges never drops NSE/BSE equity cash exchanges', () => {
    const nonCommodity = exchangeRegistry.all_exchanges.filter(
      (ex) => !exchangeRegistry.commodity_exchanges.includes(ex)
    );
    expect(nonCommodity).toEqual(
      expect.arrayContaining(['NSE', 'BSE', 'NFO', 'BFO', 'CDS', 'BCD'])
    );
    expect(nonCommodity.length).toBe(6);
  });
});

// ── Part 2: agents.js's _FO_EXCHANGES, now sourced from the artifact ────

vi.mock('$lib/data/instruments', () => ({ getInstrument: vi.fn(() => null) }));
vi.mock('$lib/api', () => ({ fetchGrammarTokens: vi.fn() }));

const { buildCatalog, compileAgentCliStatement } = await import('$lib/command/grammars/agents.js');

const FIXTURE_ROWS = [
  { grammar_kind: 'action', token_kind: 'action_type', token: 'place_order', value_type: 'void',
    params_schema: {
      account: { type: 'string', required: true },
      symbol: { type: 'string', required: true },
      exchange: { type: 'enum', enum: exchangeRegistry.all_exchanges, required: false },
      side: { type: 'enum', enum: ['BUY', 'SELL'], required: true },
      qty: { type: 'number', required: false },
      lots: { type: 'number', required: false },
      product: { type: 'enum', enum: ['MIS', 'CNC', 'NRML'], required: false, default: 'MIS' },
      order_type: { type: 'enum', enum: ['MARKET', 'LIMIT', 'SL', 'SL-M'], required: false, default: 'MARKET' },
      variety: { type: 'enum', enum: ['regular', 'amo', 'co'], required: false, default: 'regular' },
      price: { type: 'number', required: false, required_if: { field: 'order_type', in: ['LIMIT', 'SL'] } },
      trigger_price: { type: 'number', required: false, required_if: { field: 'order_type', in: ['SL', 'SL-M'] } },
    } },
];
const CATALOG = buildCatalog(FIXTURE_ROWS);

const LOT_SIZES = { NIFTY25JULFUT: 75, GOLD25DECFUT: 1 };
const lotSizeOf = (sym) => LOT_SIZES[sym] || null;
const EXCHANGES = { NIFTY25JULFUT: ['NFO'], GOLD25DECFUT: ['MCX'], RELIANCE: ['NSE'] };
const exchangesOf = (sym) => EXCHANGES[sym] || [];

function compile(text, opts = {}) {
  return compileAgentCliStatement(text, CATALOG, { lotSizeOf, exchangesOf, ...opts });
}

describe('agents.js _FO_EXCHANGES — sourced from exchanges.json, not a hardcoded literal', () => {
  it('an F&O exchange (NFO) defaults product to NRML', () => {
    const r = compile('order(account="ZG0790", symbol="NIFTY25JULFUT", side="SELL", lots=1, price=100)', { mode: 'paper' });
    expect(r.ok).toBe(true);
    expect(r.ticket.product).toBe('NRML');
  });

  it('a commodity F&O exchange (MCX) also defaults product to NRML', () => {
    const r = compile('order(account="ZG0790", symbol="GOLD25DECFUT", side="SELL", lots=1, price=100)', { mode: 'paper' });
    expect(r.ok).toBe(true);
    expect(r.ticket.product).toBe('NRML');
  });

  it('an equity exchange (NSE) defaults product to CNC, not NRML', () => {
    const r = compile('order(account="ZG0790", symbol="RELIANCE", exchange="NSE", side="SELL", qty=10, price=100)', { mode: 'paper' });
    expect(r.ok).toBe(true);
    expect(r.ticket.product).toBe('CNC');
  });
});
