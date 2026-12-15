/**
 * Per-underlying derivative indexes keep ONE exchange per underlying|type
 * family (registry priority: MCX over NCO). Regression for NCO-only GOLD
 * expiries becoming the Chain default (all bid/ask "—") and NCO contracts
 * (raw lot size 1) resolvable by findOption.
 */
import { describe, it, expect } from 'vitest';
import {
  _buildIndexes, listExpiries, listStrikes, findOption, listOptions,
  listFutures, getInstrument, hasOptions,
} from '$lib/data/instruments.js';

const Y = new Date().getFullYear() + 2;
const d = (m) => `${Y}-${m}`;
const opt = (s, e, t, k, x, ls) => ({ s, e, t, k, x, ls, ts: 1 });

function feed(order) {
  const mcx = [
    opt('GOLD1CE', 'MCX', 'CE', 100, d('01-29'), 100),
    opt('GOLD2CE', 'MCX', 'CE', 200, d('01-29'), 100),
    opt('GOLDM1CE', 'MCX', 'CE', 100, d('02-26'), 10),
    { s: 'GOLD1FUT', e: 'MCX', t: 'FUT', x: d('02-05'), ls: 100, ts: 1 },
  ];
  const nco = [
    opt('GOLD90CE', 'NCO', 'CE', 100, d('01-05'), 1), // NCO-only expiry (earlier)
    opt('GOLD91CE', 'NCO', 'CE', 100, d('01-29'), 1), // shared expiry
    opt('GOLD92CE', 'NCO', 'CE', 150, d('01-29'), 1), // NCO-only strike
    { s: 'GOLD9FUT', e: 'NCO', t: 'FUT', x: d('01-05'), ls: 1, ts: 1 },
  ];
  const nfo = [opt('NIFTY1CE', 'NFO', 'CE', 100, d('01-29'), 75)];
  return order === 'nco-first' ? [...nco, ...mcx, ...nfo] : [...mcx, ...nco, ...nfo];
}

describe.each(['mcx-first', 'nco-first'])('exchange priority (%s)', (order) => {
  it('listExpiries has no NCO-only expiry; first is MCX', () => {
    _buildIndexes(feed(order));
    expect(listExpiries('GOLD', 'CE')).toEqual([d('01-29')]);
    expect(listExpiries('GOLDM', 'CE')).toEqual([d('02-26')]);
  });
  it('strikes exclude NCO-only strikes; findOption returns MCX', () => {
    _buildIndexes(feed(order));
    expect(listStrikes('GOLD', 'CE', d('01-29'))).toEqual([100, 200]);
    expect(findOption('GOLD', 'CE', 100, d('01-29')).e).toBe('MCX');
    expect(findOption('GOLD', 'CE', 150, d('01-29'))).toBeNull();
  });
  it('listOptions/listFutures contain only MCX', () => {
    _buildIndexes(feed(order));
    expect(listOptions('GOLD', 'CE').every((r) => r.e === 'MCX')).toBe(true);
    expect(listFutures('GOLD').every((r) => r.e === 'MCX')).toBe(true);
  });
  it('NCO-only symbol still resolves by tradingsymbol; NFO unaffected', () => {
    _buildIndexes(feed(order));
    expect(getInstrument('GOLD92CE').e).toBe('NCO');
    expect(findOption('NIFTY', 'CE', 100, d('01-29')).e).toBe('NFO');
    expect(hasOptions('NIFTY')).toBe(true);
  });
});
