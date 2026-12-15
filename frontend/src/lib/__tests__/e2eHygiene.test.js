/**
 * e2eHygiene.test.js — ratchet for Playwright spec hygiene (2026-12-15).
 *
 * Why: ~130 specs waited on `networkidle` (SSE/polling keeps the network busy, so they hit
 * 90s timeouts) and several hardcoded the dev site, which is how the browser suite rotted
 * unnoticed. Existing offenders are allow-listed in e2e/hygiene-allowlist.json; any NEW or
 * newly-edited spec must not add a banned pattern. After cleaning an offender, regenerate the
 * list (`node e2e/hygiene-allowlist.mjs`) so it only ever shrinks.
 */
import { describe, it, expect } from 'vitest';
import allow from '../../../e2e/hygiene-allowlist.json';

const SPECS = import.meta.glob('../../../e2e/*.spec.js', { query: '?raw', import: 'default', eager: true });

const RULES = {
  networkidle: /waitForLoadState\(\s*['"]networkidle['"]|waitUntil:\s*['"]networkidle['"]/,
  hardcodedDevBaseUrl: /baseURL:\s*['"]https:\/\/dev\.ramboq\.com/,
};

const name = (path) => path.split('/').pop();

describe('Playwright spec hygiene ratchet', () => {
  for (const [rule, re] of Object.entries(RULES)) {
    it(`no spec outside the allow-list uses ${rule}`, () => {
      const allowed = new Set(allow[rule] ?? []);
      const offenders = Object.entries(SPECS)
        .filter(([, src]) => re.test(/** @type {string} */ (src)))
        .map(([p]) => name(p))
        .filter((f) => !allowed.has(f));
      expect(
        offenders,
        `New ${rule} usage — use domcontentloaded + an explicit element wait / the default baseURL. ` +
          `If an existing spec was only edited, clean the pattern instead of allow-listing it.`,
      ).toEqual([]);
    });
  }
  it('the allow-list only names specs that still exist', () => {
    const existing = new Set(Object.keys(SPECS).map(name));
    const stale = Object.values(allow).flat().filter((f) => !existing.has(f));
    expect(stale, 'run `node e2e/hygiene-allowlist.mjs` to drop deleted specs').toEqual([]);
  });
});
