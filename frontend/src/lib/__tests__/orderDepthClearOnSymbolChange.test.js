// @ts-nocheck
import { describe, it, expect } from 'vitest';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const src = readFileSync(resolve(import.meta.dirname, '../order/OrderDepth.svelte'), 'utf8');

describe('OrderDepth clears the previous ladder on symbol change (E)', () => {
  it('has an effect that nulls q and invalidates in-flight polls when symbol changes', () => {
    expect(src).toMatch(/_pollGen\+\+;[\s\S]{0,80}q = null;/);
  });
  it('reports the symbol (and exchange) each successful poll was for', () => {
    expect(src).toMatch(/onQuote\?\.\(q, polledSym, polledExch\)/);
  });
});
