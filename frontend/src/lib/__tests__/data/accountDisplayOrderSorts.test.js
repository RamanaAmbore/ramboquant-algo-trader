/**
 * #79: pairGroupSort (MarketPulse, Legs) and the expiry close plan order accounts
 * by the configured display order (compareAccountsBy), not alphabetically.
 * The order map here is the REVERSE of alphabetical so the two cannot agree.
 */
import { describe, it, expect } from 'vitest';
import { pairGroupSort, sortRowsByAccountOnly } from '$lib/data/pairGroupSort.js';
import { composeDisplayedCandidates } from '$lib/data/candidateRowComposition.js';
import { pairGroupPostSort } from '$lib/data/pulseGridSetup.js';
import { planToBandRows } from '$lib/data/expiryClosePlan.js';

const ORDER = { ZZ3333: 10, ZZ2222: 20, ZZ1111: 30 };
const SYM = 'NIFTY26DEC25000PE';
const row = (account, extra = {}) => ({ account, symbol: SYM, tradingsymbol: SYM, underlying: 'NIFTY', ...extra });
const BOOK = () => [row('ZZ1111'), row('AA9999'), row('ZZ3333'), row(''), row('ZZ2222')];
const accounts = (rows) => rows.map((r) => r.account);
/** pairGroupSort works on ag-Grid row nodes; wrap plain rows for it. */
const paired = (rows, orderMap) => {
  const nodes = rows.map((data) => ({ data }));
  pairGroupSort(nodes, orderMap);
  return nodes.map((n) => n.data);
};

describe('account display order in the shared sorts', () => {
  it('Paired: configured order, then unknown accounts, blank last', () => {
    expect(accounts(paired(BOOK(), ORDER))).toEqual(['ZZ3333', 'ZZ2222', 'ZZ1111', 'AA9999', '']);
  });

  it('Legs: same account order, blank first as before', () => {
    expect(accounts(sortRowsByAccountOnly(BOOK(), ORDER))).toEqual(['', 'ZZ3333', 'ZZ2222', 'ZZ1111', 'AA9999']);
  });

  it('without an order map the order stays alphabetical', () => {
    expect(accounts(paired(BOOK()))).toEqual(['AA9999', 'ZZ1111', 'ZZ2222', 'ZZ3333', '']);
    expect(accounts(sortRowsByAccountOnly(BOOK()))).toEqual(['', 'AA9999', 'ZZ1111', 'ZZ2222', 'ZZ3333']);
  });

  it('pair groups stay together inside an account', () => {
    const rows = [row('ZZ1111', { pair_group_key: 'P2' }), row('ZZ3333'), row('ZZ3333', { pair_group_key: 'P1' }),
      row('ZZ1111', { pair_group_key: 'P2' })];
    expect(paired(rows, ORDER).map((r) => `${r.account}:${r.pair_group_key ?? '-'}`))
      .toEqual(['ZZ3333:P1', 'ZZ3333:-', 'ZZ1111:P2', 'ZZ1111:P2']);
  });

  it('composeDisplayedCandidates passes the map through in the Legs view', () => {
    for (const mode of /** @type {const} */ (['legs'])) {
      const out = composeDisplayedCandidates([row('ZZ1111'), row('ZZ3333')], {
        mode, sortState: null, columnSpecs: {}, orderMap: ORDER });
      expect(accounts(out)).toEqual(['ZZ3333', 'ZZ1111']);
    }
  });

  it('MarketPulse: node sort and post-sort follow the map, anchor stays first', () => {
    const nodes = () => [row('ZZ1111'), row('', { _isUnderlyingAnchor: true }), row('ZZ3333')].map((data) => ({ data }));
    const plain = nodes().filter((n) => n.data.account);
    pairGroupSort(plain, ORDER);
    expect(plain.map((n) => n.data.account)).toEqual(['ZZ3333', 'ZZ1111']);
    const list = nodes();
    pairGroupPostSort({ nodes: list, api: { getColumnState: () => [] } }, ORDER);
    expect(list.map((n) => n.data.account)).toEqual(['', 'ZZ3333', 'ZZ1111']);
  });

  it('expiry close plan rows follow the map', () => {
    const leg = (account) => ({ id: account, account, symbol: SYM, underlying: 'NIFTY', option_type: 'PE',
      strike: 25000, qty: -50, lots: -1, needs_close: true, moneyness: 'ITM', residual_qty: 0, pair_id: null });
    const plan = { exchanges: [{ exchange: 'NFO', status: 'ok', legs: [leg('ZZ1111'), leg('ZZ3333')] }] };
    const book = plan.exchanges[0].legs.map((l) => ({ symbol: l.symbol, account: l.account, qty: l.qty, source: 'live' }));
    const ordered = planToBandRows(plan, [], book, ORDER).equity;
    expect(accounts(ordered)).toEqual(['ZZ3333', 'ZZ1111']);
    expect(accounts(planToBandRows(plan, [], book).equity)).toEqual(['ZZ1111', 'ZZ3333']);
  });
});
