import { FUTURE_EXPIRY } from './futureExpiry.js';
/**
 * Synthetic MCX book for the Paired / Exp Close pair tests (#179), with the
 * plan the server's own netting and `build_exchange_plan` produce for it
 * (ZG0000 book, contract size 100): 20 lots short deep put, 3 lots short
 * further put, 12 lots short near-money call, 9 lots short future. The call
 * is near the money, so it is not netted.
 */

export const PAIR_ACCOUNT = 'ZG0000';
export const DEEP_PUT = 'CRUDEOIL26DEC6600PE';
export const FURTHER_PUT = 'CRUDEOIL26DEC6800PE';
export const NEAR_CALL = 'CRUDEOIL26DEC5990CE';
export const FUTURE = 'CRUDEOIL26DECFUT';

export const pairKey = (symbol, account = 'ZG####') => `${account}|MCX|${symbol}|NRML`;

const leg = (symbol, o) => ({
  id: pairKey(symbol), leg_key: pairKey(symbol), account: 'ZG####', symbol, product: 'NRML',
  underlying: 'CRUDEOIL', expiry: FUTURE_EXPIRY, depth_pct: 1, order_status: null, order_id: null, ...o,
});

export const PAIR_LEGS = [
  leg(NEAR_CALL, { option_type: 'CE', strike: 5990, qty: -1200, lots: -12, moneyness: 'NTM', pair_id: null,
    residual_qty: -1200, needs_close: true, reason: 'MCX unhedged NTM after 4-rule netting', reason_code: 'NTM' }),
  leg(DEEP_PUT, { option_type: 'PE', strike: 6600, qty: -2000, lots: -20, moneyness: 'ITM', pair_id: 'MCX-N1',
    residual_qty: -1400, needs_close: true, reason: 'MCX unhedged ITM after 4-rule netting', reason_code: 'ITM' }),
  leg(FURTHER_PUT, { option_type: 'PE', strike: 6800, qty: -300, lots: -3, moneyness: 'ITM', pair_id: 'MCX-N1',
    residual_qty: 0, needs_close: false, reason: 'Netted: the broker settles the pair at expiry', reason_code: 'netted' }),
  { ...leg(FUTURE, { option_type: 'FUT', strike: null, qty: -900, lots: -9, position_qty: -900, moneyness: '',
    pair_id: 'MCX-N1', residual_qty: 0, needs_close: false, reason: 'Future offsets 900 of its 900',
    reason_code: 'netted' }), expiry: null },
];

export const pairPlan = (legs = PAIR_LEGS) => ({
  generated_at: '2026-12-26T10:00:00Z',
  exchanges: [{ exchange: 'MCX', status: 'ok', note: '', close_utc: null, pairs: [], legs }],
});

/** Candidate / book rows holding exactly the four legs. */
export const pairBook = () => PAIR_LEGS.map((l) => ({
  symbol: l.symbol, account: PAIR_ACCOUNT, leg_key: l.leg_key, qty: l.qty, source: 'live',
  kind: l.option_type === 'FUT' ? 'fut' : 'opt',
}));
