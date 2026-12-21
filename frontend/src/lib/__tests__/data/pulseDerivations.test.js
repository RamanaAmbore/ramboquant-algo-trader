import { describe, it, expect } from 'vitest';
import {
  availableSourceValues, buildShowOptions, selectedSourcesOf, activeListIdsOf, pruneSelectedShow,
  filteredExpPnlMap, expPnlForRow, bucketOf, topMoverRows, MOVER_TABS, moverTabCounts, bestMoverTab,
  underlyingsWithActivePositions, buildPositionsSummaryRows, buildHoldingsSummaryRows,
  synthesiseSummaryTotalRow,
} from '../../data/pulseDerivations.js';

describe('show multiselect helpers', () => {
  it('availableSourceValues honours the enable flags', () => {
    const all = availableSourceValues({ enablePinned: true, enableWatchlists: true, enableMovers: true });
    expect([...all].sort()).toEqual(['holdings', 'losers', 'pinned', 'positions', 'watchlist', 'winners']);
    const min = availableSourceValues({ enablePinned: false, enableWatchlists: false, enableMovers: false });
    expect([...min].sort()).toEqual(['holdings', 'positions']);
  });
  it('buildShowOptions drops standalone watchlist, appends lists with default star', () => {
    const av = availableSourceValues({ enablePinned: true, enableWatchlists: true, enableMovers: false });
    const o = buildShowOptions(av, [{ id: 1, name: 'A', is_default: true }, { id: 2, name: 'B' }]);
    expect(o.map(x => x.value)).toEqual(['src:pinned', 'src:positions', 'src:holdings', 'wl:1', 'wl:2']);
    expect(o[3].label).toBe('A ★');
    expect(o[4].label).toBe('B');
  });
  it('selectedSourcesOf adds implicit watchlist once; activeListIdsOf parses ids', () => {
    expect(selectedSourcesOf(['src:positions', 'wl:3', 'wl:4'])).toEqual(['positions', 'watchlist']);
    expect(selectedSourcesOf(['src:positions'])).toEqual(['positions']);
    expect([...activeListIdsOf(['wl:3', 'wl:x', 'src:a'])]).toEqual([3]);
  });
  it('pruneSelectedShow strips disabled sources, deleted lists and unknown tokens', () => {
    const out = pruneSelectedShow(['src:pinned', 'src:holdings', 'wl:1', 'wl:9', 'junk'], new Set(['holdings']), [{ id: 1 }]);
    expect(out).toEqual(['src:holdings', 'wl:1']);
  });
});

describe('exp pnl maps', () => {
  const rows = [
    { account: 'A1', symbol: 'X', exp_pnl: 10, extrinsic: 1 },
    { account: 'B2', symbol: 'X', exp_pnl: 5, extrinsic: null },
  ];
  it('sums per symbol across the filter and per account key', () => {
    expect(filteredExpPnlMap(rows, [])).toEqual({ X: { exp_pnl: 15, extrinsic: 1 } });
    expect(filteredExpPnlMap(rows, ['a1'])).toEqual({ X: { exp_pnl: 10, extrinsic: 1 } });
    expect(filteredExpPnlMap(rows, [], true)['B2|X']).toEqual({ exp_pnl: 5, extrinsic: null });
  });
  it('expPnlForRow prefers own account, falls back to symbol map', () => {
    const byKey = { X: { exp_pnl: 15 } };
    const byAcct = { 'A1|X': { exp_pnl: 10 } };
    expect(expPnlForRow({ tradingsymbol: 'x', accounts: ['a1'] }, byAcct, byKey)).toEqual({ exp_pnl: 10 });
    expect(expPnlForRow({ tradingsymbol: 'x', accounts: ['zz'] }, byAcct, byKey)).toEqual({ exp_pnl: 15 });
    expect(expPnlForRow({ tradingsymbol: 'q' }, byAcct, byKey)).toBeNull();
  });
});

describe('buckets and movers', () => {
  it('bucketOf uses major group then legacy src flags', () => {
    expect(bucketOf({ _majorGroup: 'pinned' })).toBe(1);
    expect(bucketOf({ _majorGroup: 'movers' })).toBe(5);
    expect(bucketOf({ src: { w: 1 } })).toBe(2);
    expect(bucketOf({ src: { p: 1 } })).toBe(3);
    expect(bucketOf({ src: { h: 1 } })).toBe(4);
    expect(bucketOf({})).toBe(5);
  });
  const mk = (s, pct, dir = 'winners', groups = ['underlying']) =>
    ({ _majorGroup: 'movers', _moverDirection: dir, _moverGroups: groups, _mover_change_pct: pct, tradingsymbol: s });
  it('topMoverRows sorts by |pct| desc, tie-breaks by symbol, caps at N', () => {
    const rows = [mk('B', 2), mk('A', 2), mk('C', -5), mk('D', 1, 'losers'), mk('E', 9, 'winners', ['midcap'])];
    expect(topMoverRows(rows, 'winners', 'underlying', 2).map(r => r.tradingsymbol)).toEqual(['C', 'A']);
    expect(topMoverRows(rows, 'losers', 'underlying', 10).map(r => r.tradingsymbol)).toEqual(['D']);
  });
  it('moverTabCounts counts every tab a symbol belongs to; bestMoverTab picks the max', () => {
    const rows = [mk('A', 1, 'winners', ['underlying', 'large_cap']), mk('B', 1, 'winners', ['large_cap']), mk('C', 1, 'losers')];
    const c = moverTabCounts(rows, 'winners');
    expect(c).toEqual({ underlying: 1, large_cap: 2, midcap: 0, smallcap: 0 });
    expect(bestMoverTab(c)).toBe('large_cap');
    expect(bestMoverTab({ underlying: 0, large_cap: 0, midcap: 0, smallcap: 0 })).toBe('underlying');
    expect(MOVER_TABS).toHaveLength(4);
  });
  it('underlyingsWithActivePositions maps open positions to their underlying', () => {
    const inst = (s) => (s === 'NIFTY25CE' ? { u: 'nifty' } : null);
    const set = underlyingsWithActivePositions(
      [{ tradingsymbol: 'nifty25ce', quantity: 50 }, { tradingsymbol: 'NIFTY25CE', quantity: 0 }, { symbol: 'zz', qty_pos: 1 }], inst);
    expect([...set]).toEqual(['NIFTY']);
    expect(underlyingsWithActivePositions([{ quantity: 1, tradingsymbol: 'a' }], null).size).toBe(0);
  });
});

describe('summary rows', () => {
  it('buildPositionsSummaryRows re-sources day pnl / prev mv / pnl and drops TOTAL when filtered', () => {
    const args = {
      summary: [{ account: 'ZG1' }, { account: 'TOTAL' }, { account: '' }],
      filterActive: false,
      includesAcct: () => true,
      positionsDayPnlStore: { byAccount: { ZG1: 100 } },
      portfolioAggregates: { prevMvByAccount: { ZG1: 1000 }, livePositionsPnl: 7, livePositionsPnlByAccount: { ZG1: 3 } },
    };
    const rows = buildPositionsSummaryRows(args);
    expect(rows).toHaveLength(2);
    expect(rows[0]).toMatchObject({ account: 'ZG1', day_pnl: 100, pnl: 3, day_prev_val: 1000 });
    expect(rows[0].day_change_percentage).toBeCloseTo(10);
    expect(rows[1]).toMatchObject({ account: 'TOTAL', pnl: 7, day_pnl: 0 });
    expect(buildPositionsSummaryRows({ ...args, filterActive: true }).map(r => r.account)).toEqual(['ZG1']);
  });
  it('buildHoldingsSummaryRows prefers the store day pnl, falls back to the backend value', () => {
    const rows = buildHoldingsSummaryRows({
      summary: [{ account: 'H1', day_change_val: 5, cur_val: 110, inv_val: 90, pnl: 20, pnl_percentage: 22 },
                { account: 'H2', day_change_val: 4, cur_val: 0 }],
      filterActive: false, includesAcct: () => true, dayPnlByAccount: { H1: 10 },
    });
    expect(rows[0]).toMatchObject({ day_pnl: 10, cur_val: 110, inv_val: 90, pnl: 20, pnl_percentage: 22 });
    expect(rows[0].day_change_percentage).toBeCloseTo(10);
    expect(rows[1].day_pnl).toBe(4);
  });
  it('synthesiseSummaryTotalRow handles holdings, positions and empty shapes', () => {
    const h = synthesiseSummaryTotalRow([{ day_pnl: 10, pnl: 20, cur_val: 110, inv_val: 90 }]);
    expect(h.day_change_percentage).toBeCloseTo(10);
    expect(h.pnl_percentage).toBeCloseTo((20 / 90) * 100);
    const p = synthesiseSummaryTotalRow([{ day_pnl: 10, day_prev_val: 1000 }, { day_pnl: 10, day_prev_val: 1000 }]);
    expect(p.day_change_percentage).toBeCloseTo(1);
    expect(synthesiseSummaryTotalRow([])).toMatchObject({ account: 'TOTAL', day_change_percentage: null, pnl_percentage: null });
  });
});
