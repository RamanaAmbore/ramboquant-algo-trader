/**
 * cardHeaderGuards.test.js — ratchet for card-header hygiene (#30).
 *
 * 1. emptyMiddle: a CardHeader must not pass an empty `{#snippet middle()}{/snippet}` to trigger the divider.
 *    CardHeader draws `.ch-sep` only when the middle zone has content (or `separator` forces it).
 * 2. literalTitleColor: the title colour is a token. `--ch-title-color` and `.ch-title` / `.algo-card-title`
 *    colour must never be a hex / rgb literal.
 * Per-file allow-lists live in cardHeaderGuards.allowlist.json and only ever shrink: a file may not exceed its
 * count, files not listed must have 0.
 */
import { describe, it, expect } from 'vitest';
import allow from './cardHeaderGuards.allowlist.json';

const SRC = import.meta.glob(
  ['../../**/*.svelte', '../../**/*.js', '../../**/*.css', '!../../**/__tests__/**', '!../../lib/generated/**'],
  { query: '?raw', import: 'default', eager: true },
);

export const RULES = {
  emptyMiddle: /\{#snippet\s+middle\s*\(\s*\)\s*\}\s*\{\/snippet\}/g,
  literalTitleColor: /(?:--ch-title-color\s*:|(?:\.ch-title|\.algo-card-title)\s*\{[^{}]*?\bcolor\s*:)\s*(?:#[0-9a-fA-F]{3,8}\b|rgba?\()/g,
};

/** @param {string} rule */
function counts(rule) {
  /** @type {Record<string, number>} */
  const out = {};
  for (const [path, src] of Object.entries(SRC)) {
    const n = (String(src).match(RULES[/** @type {keyof typeof RULES} */ (rule)]) || []).length;
    if (n) out[path.replace('../../', '')] = n;
  }
  return out;
}

describe('card header guards (#30)', () => {
  for (const rule of Object.keys(RULES)) {
    it(`${rule}: no file exceeds its allow-listed count`, () => {
      const list = /** @type {Record<string, number>} */ ((/** @type {any} */ (allow))[rule] || {});
      for (const [file, n] of Object.entries(counts(rule))) {
        expect(n, `${file} has ${n} ${rule} offender(s), allowed ${list[file] ?? 0}`).toBeLessThanOrEqual(list[file] ?? 0);
      }
    });
    it(`${rule}: allow-list has no stale or over-generous entries (it only shrinks)`, () => {
      const list = /** @type {Record<string, number>} */ ((/** @type {any} */ (allow))[rule] || {});
      const now = counts(rule);
      for (const [file, n] of Object.entries(list)) {
        expect(now[file] ?? 0, `${file}: allow-list says ${n}, actual ${now[file] ?? 0} — lower it`).toBe(n);
      }
    });
  }
  it('the rules do detect their offenders', () => {
    expect('{#snippet middle()}{/snippet}'.match(RULES.emptyMiddle)).toHaveLength(1);
    expect('{#snippet middle()}\n{/snippet}'.match(RULES.emptyMiddle)).toHaveLength(1);
    expect('{#snippet middle()}x{/snippet}'.match(RULES.emptyMiddle)).toBeNull();
    expect('.x { --ch-title-color: #fff; }'.match(RULES.literalTitleColor)).toHaveLength(1);
    expect('.algo-card-title { font-size: 1px; color: #fbbf24; }'.match(RULES.literalTitleColor)).toHaveLength(1);
    expect('.ch-title { color: var(--c-action); }'.match(RULES.literalTitleColor)).toBeNull();
  });
});
