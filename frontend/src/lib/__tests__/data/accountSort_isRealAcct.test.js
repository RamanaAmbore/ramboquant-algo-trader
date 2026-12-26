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
