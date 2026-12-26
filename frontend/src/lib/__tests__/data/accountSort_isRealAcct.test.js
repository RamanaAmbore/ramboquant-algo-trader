import { describe, it, expect } from 'vitest';
import { isRealAcct } from '$lib/account.js';

describe('isRealAcct', () => {
  it('real broker ids are routable; masked / blank are not', () => {
    expect(isRealAcct('ZG0790')).toBe(true);
    expect(isRealAcct('DH6847')).toBe(true);
    expect(isRealAcct('ZG####')).toBe(false);
    expect(isRealAcct('ZG#790')).toBe(false);
    expect(isRealAcct('')).toBe(false);
    expect(isRealAcct(null)).toBe(false);
    expect(isRealAcct(undefined)).toBe(false);
  });
});

import { isMaskedAcct, maskAccountIdsInText, MASKED_ACCOUNT_SHAPE } from '$lib/account.js';
import { hasMaskedAccount } from '$lib/data/maskedCachePurge.js';
// @ts-ignore
import apiSrc from '../../api.js?raw';
// @ts-ignore
import simSrc from '../../execution/SimulatorPanel.svelte?raw';

describe('masked-account shape SSOT (#78)', () => {
  it('isMaskedAcct is the inverse of isRealAcct for non-empty ids', () => {
    for (const a of ['ZG0790', 'ZG####', 'D1####', 'DH6847']) expect(isMaskedAcct(a)).toBe(!isRealAcct(a));
    expect(isMaskedAcct('')).toBe(false);
    expect(isMaskedAcct(null)).toBe(false);
  });
  it('maskAccountIdsInText uses the backend ZG#### shape, not the legacy Z##### one', () => {
    expect(maskAccountIdsInText('acct ZG0790 and ZJ6294 failed')).toBe('acct ZG#### and ZJ#### failed');
    expect(maskAccountIdsInText('DH3747 untouched')).toBe('DH3747 untouched');
    expect(isMaskedAcct(maskAccountIdsInText('ZG0790'))).toBe(true);
  });
  it('the cache purge regex is built from the shared shape and matches what the mask emits', () => {
    expect(MASKED_ACCOUNT_SHAPE).toContain('#{4,}');
    expect(hasMaskedAccount(`{"account":"${maskAccountIdsInText('ZG0790')}"}`)).toBe(true);
    expect(hasMaskedAccount('{"account":"ZG0790"}')).toBe(false);
  });
  it('api.js and the simulator panel carry no private mask shape', () => {
    expect(apiSrc).not.toContain("'Z#####'");
    expect(apiSrc).toContain('maskAccountIdsInText');
    expect(simSrc).not.toContain('placeholder="ZG####"');
  });
});

import { compareAccountsBy } from '$lib/account.js';
// @ts-ignore
import sortSrc from '../../data/accountSort.js?raw';
import { buildBreakdownRows } from '$lib/data/navCardBreakdown.js';
// @ts-ignore
import perfSrc from '../../PerformancePage.svelte?raw';
// @ts-ignore
import navCardSrc from '../../NavCard.svelte?raw';

describe('one account comparator (#79)', () => {
  const map = { ZJ6294: 20, ZG0790: 10, DH3747: 100 };
  it('order map first (unknown = 999), then account id', () => {
    expect(['DH6847', 'DH3747', 'ZJ6294', 'AB1', 'ZG0790'].sort(compareAccountsBy(map)))
      .toEqual(['ZG0790', 'ZJ6294', 'DH3747', 'AB1', 'DH6847']);
  });
  it('sortAccountsBy is that comparator (no inline order logic left)', () => {
    expect(sortSrc).toContain('.sort(compareAccountsBy(orderMap || _orderMap))');
    expect(sortSrc).not.toMatch(/\?\? 999/);
  });
  it('is independent of any stale flag: only the id and the map decide', () => {
    const cmp = compareAccountsBy(map);
    expect(cmp('ZG0790', 'ZJ6294')).toBeLessThan(0);
    expect(cmp('ZJ6294', 'ZG0790')).toBeGreaterThan(0);
    expect(cmp('ZG0790', 'ZG0790')).toBe(0);
  });
  it('NAV card breakdown rows follow the canonical order when given the comparator, alpha otherwise', () => {
    const a = { ZJ6294: 1, ZG0790: 2, DH3747: 3 };
    const canon = buildBreakdownRows(a, {}, null, { compare: compareAccountsBy(map) }).rows.map((r) => r.account);
    expect(canon).toEqual(['ZG0790', 'ZJ6294', 'DH3747']);
    const alpha = buildBreakdownRows(a, {}, null).rows.map((r) => r.account);
    expect(alpha).toEqual(['DH3747', 'ZG0790', 'ZJ6294']);
  });
  it('PerformancePage and NavCard use the shared comparator, no private order-map sort', () => {
    expect(perfSrc).toContain('compareAccountsBy(_perfOrderMap)');
    expect(perfSrc).not.toMatch(/_perfOrderMap\[a\?\.account\] \?\? 999/);
    expect(navCardSrc).toContain('compareAccountsBy(');
  });
});
