/**
 * numberFormatRatchet.test.js - shrink-only ratchet for bare `.toFixed(` / `.toLocaleString(` calls
 * outside the shared formatter module `lib/format.js` (#88 DRV-31, 2026-12-26).
 * New display code must call a `$lib/format` helper (`fixedFmt`, `priceFmt`, `aggFmt`, `fmtPct*`, ...).
 * Existing sites are allow-listed per file at their current count; counts may only go down. Lower with:
 *   UPDATE_NUMFMT_ALLOWLIST=1 npx vitest run src/lib/__tests__/data/numberFormatRatchet.test.js
 */
import { describe, it, expect } from 'vitest';
// @ts-ignore
import { writeFileSync } from 'node:fs';
// @ts-ignore
import { fileURLToPath } from 'node:url';
import allow from './numberFormatRatchet.allowlist.json';
import { fixedFmt } from '$lib/format';

const SRC = import.meta.glob(
  ['../../../**/*.svelte', '../../../**/*.js', '!../../../**/__tests__/**', '!../../../lib/generated/**', '!../../../lib/format.js'],
  { query: '?raw', import: 'default', eager: true },
);

const stripComments = (/** @type {string} */ s) => s.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/.*$/gm, '$1');
const RE = /\.(?:toFixed|toLocaleString)\(/g;

/** @param {string} src */
export const rawFmtCount = (src) => (stripComments(src).match(RE) ?? []).length;

/** @type {Record<string, number>} */
const current = {};
for (const [p, src] of Object.entries(SRC)) {
  const n = rawFmtCount(/** @type {string} */ (src));
  if (n > 0) current[p.replace(/^(\.\.\/)+/, '')] = n;
}

if (/** @type {any} */ (process.env).UPDATE_NUMFMT_ALLOWLIST === '1') {
  /** @type {Record<string, number>} */
  const next = {};
  for (const [f, n] of Object.entries(current)) {
    const before = /** @type {any} */ (allow).files?.[f];
    if (before !== undefined && n > before) throw new Error(`refusing to raise ${f}: ${before} -> ${n}`);
    if (before === undefined && Object.keys(/** @type {any} */ (allow).files ?? {}).length) throw new Error(`refusing to add offender ${f}: ${n}`);
    next[f] = n;
  }
  writeFileSync(fileURLToPath(new URL('./numberFormatRatchet.allowlist.json', import.meta.url)), JSON.stringify({ files: next }, null, 2) + '\n');
}

describe('raw toFixed / toLocaleString ratchet (counts may only go down)', () => {
  it('no file exceeds its allow-listed count', () => {
    const over = [];
    for (const [f, n] of Object.entries(current)) {
      const allowed = /** @type {any} */ (allow).files?.[f] ?? 0;
      if (n > allowed) over.push(`${f}: ${n} > ${allowed}`);
    }
    expect(over, 'use a $lib/format helper (fixedFmt, priceFmt, aggFmt, fmtPctScaled) instead of a bare toFixed/toLocaleString').toEqual([]);
  });
  it('the counter sees calls and ignores comments', () => {
    expect(rawFmtCount('a.toFixed(2); b.toLocaleString("en-IN")')).toBe(2);
    expect(rawFmtCount('// x.toFixed(2)\n/* y.toFixed(1) */ const k = 1')).toBe(0);
  });
});

describe('fixedFmt (shared replacement)', () => {
  it('is byte-identical to toFixed for finite input', () => {
    for (const [v, d] of /** @type {any[][]} */ ([[1.005, 2], [-2.5, 1], [0, 2], [62.4999, 0], ['3.14159', 2]])) {
      expect(fixedFmt(v, d)).toBe(Number(v).toFixed(d));
    }
  });
  it('renders an em dash for null / NaN / Infinity', () => {
    expect(fixedFmt(null, 2)).toBe('—');
    expect(fixedFmt(undefined, 2)).toBe('—');
    expect(fixedFmt(NaN, 2)).toBe('—');
    expect(fixedFmt(Infinity, 1)).toBe('—');
  });
});
