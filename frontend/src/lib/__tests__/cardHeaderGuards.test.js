/**
 * cardHeaderGuards.test.js — ratchet for card-header hygiene (#30).
 *
 * 1. emptyMiddle: a CardHeader must not pass an empty `{#snippet middle()}{/snippet}` to trigger the divider.
 *    CardHeader draws `.ch-sep` only when the middle zone has content (or `separator` forces it).
 * 2. literalTitleColor: the title colour is a token. `--ch-title-color` and `.ch-title` / `.algo-card-title`
 *    colour must never be a hex / rgb literal.
 * 3. handRolledHeader: a new hand-rolled header (class containing card-head / card-title / section-heading /
 *    canonical-modal-header / panel-header / header-row / section-head) must use CardHeader instead. Existing
 *    surfaces are allow-listed WITH a reason string; the list only shrinks.
 * 4. infoHintOutsideLeft: a title-info `<InfoHint>` inside a CardHeader goes in the `left` snippet, right after
 *    the title. Anchor-only hints (`hideButton`) are exempt.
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
  handRolledHeader: /class="[^"]*(?<![\w-])[\w-]*(?:card-head|card-title|section-heading|canonical-modal-header|panel-header|header-row|section-head)(?![\w-])/g,
  literalTitleColor: /(?:--ch-title-color\s*:|(?:\.ch-title|\.algo-card-title)\s*\{[^{}]*?\bcolor\s*:)\s*(?:#[0-9a-fA-F]{3,8}\b|rgba?\()/g,
};

/** Title-info InfoHints (not hideButton anchors) inside a CardHeader's prefix / middle / right snippet. */
export function infoHintOutsideLeft(/** @type {string} */ src) {
  if (!src.includes('CardHeader')) return 0;
  let n = 0;
  for (const m of src.matchAll(/\{#snippet (?:prefix|middle|right)\(\)\}([\s\S]*?)\{\/snippet\}/g)) {
    for (const h of m[1].matchAll(/<InfoHint\b[^>]*>?/g)) if (!/hideButton/.test(h[0])) n++;
  }
  return n;
}

/** @param {string} rule */
function counts(rule) {
  /** @type {Record<string, number>} */
  const out = {};
  for (const [path, src] of Object.entries(SRC)) {
    const n = rule === 'infoHintOutsideLeft'
      ? infoHintOutsideLeft(String(src))
      : (String(src).match(RULES[/** @type {keyof typeof RULES} */ (rule)]) || []).length;
    if (n) out[path.startsWith('../../') ? path.slice(6) : 'lib/' + path.slice(3)] = n;
  }
  return out;
}

/** allow-list entry: a number, or {n, reason} (reason is mandatory for handRolledHeader). */
const _n = (/** @type {any} */ v) => (typeof v === 'number' ? v : (v?.n ?? 0));

describe('card header guards (#30)', () => {
  it('every handRolledHeader allow-list entry carries a reason', () => {
    for (const [file, v] of Object.entries(/** @type {any} */ (allow).handRolledHeader)) {
      expect(String(/** @type {any} */ (v).reason ?? '').length, `${file} needs a reason`).toBeGreaterThan(10);
    }
  });
  for (const rule of [...Object.keys(RULES), 'infoHintOutsideLeft']) {
    it(`${rule}: no file exceeds its allow-listed count`, () => {
      const list = /** @type {Record<string, any>} */ ((/** @type {any} */ (allow))[rule] || {});
      for (const [file, n] of Object.entries(counts(rule))) {
        expect(n, `${file} has ${n} ${rule} offender(s), allowed ${_n(list[file])}`).toBeLessThanOrEqual(_n(list[file]));
      }
    });
    it(`${rule}: allow-list has no stale or over-generous entries (it only shrinks)`, () => {
      const list = /** @type {Record<string, any>} */ ((/** @type {any} */ (allow))[rule] || {});
      const now = counts(rule);
      for (const [file, v] of Object.entries(list)) {
        expect(now[file] ?? 0, `${file}: allow-list says ${_n(v)}, actual ${now[file] ?? 0} — lower it`).toBe(_n(v));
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
    expect('<div class="perf-card-head">'.match(RULES.handRolledHeader)).toHaveLength(1);
    expect('<div class="card-header">'.match(RULES.handRolledHeader)).toBeNull();
    expect(infoHintOutsideLeft('<CardHeader>{#snippet right()}<InfoHint text="x" />{/snippet}</CardHeader>')).toBe(1);
    expect(infoHintOutsideLeft('<CardHeader>{#snippet left()}<InfoHint text="x" />{/snippet}</CardHeader>')).toBe(0);
    expect(infoHintOutsideLeft('<CardHeader>{#snippet middle()}<InfoHint hideButton id="a" />{/snippet}</CardHeader>')).toBe(0);
  });
});
