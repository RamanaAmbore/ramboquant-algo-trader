/**
 * uiTokenGuards.test.js — source-grep ratchet for UI token hygiene (Sprint 2 phase A, 2026-12-17).
 *
 * Counts, PER FILE, raw colour literals (hex / rgba()), bare z-index literals and Tailwind
 * `text-[#hex]` arbitrary colours across frontend/src (app.css is excluded: it is where the tokens
 * are DEFINED). A file may never exceed its allow-listed count; files not in the list must have 0.
 * Phase B adoption work lowers counts — regenerate the list afterwards so it only ever shrinks:
 *
 *   UPDATE_UI_TOKEN_ALLOWLIST=1 npx vitest run src/lib/__tests__/uiTokenGuards.test.js
 *
 * (the update run refuses to RAISE any count). text-[#hex] has a hard target of 0 — never allow-listed.
 */
import { describe, it, expect } from 'vitest';
// @ts-ignore — node builtins have no type decls in this jsconfig
import { writeFileSync } from 'node:fs';
// @ts-ignore
import { fileURLToPath } from 'node:url';
import allow from './uiTokenGuards.allowlist.json';

const SRC = import.meta.glob(
  [
    '../../**/*.svelte',
    '../../**/*.js',
    '!../../**/__tests__/**',
    '!../../lib/generated/**',
    '!../../lib/data/**',
  ],
  { query: '?raw', import: 'default', eager: true },
);

export const RULES = {
  hex: /(?<![\w&/&-])#(?:[0-9a-fA-F]{8}|[0-9a-fA-F]{6}|[0-9a-fA-F]{3})\b/g,
  rgba: /\brgba?\(\s*\d/g,
  zIndex: /(?:z-index\s*:\s*\d+|zIndex\s*[=:]\s*\{?\s*['"]?\d+)/g,
  tailwindHexText: /\btext-\[#/g,
};

const rel = (p) => p.replace(/^\.\.\/\.\.\//, '');

export function countFile(src) {
  /** @type {Record<string, number>} */
  const out = {};
  for (const [rule, re] of Object.entries(RULES)) out[rule] = (src.match(re) ?? []).length;
  return out;
}

const counts = {};
for (const [p, src] of Object.entries(SRC)) counts[rel(p)] = countFile(/** @type {string} */ (src));

if (/** @type {any} */ (process.env).UPDATE_UI_TOKEN_ALLOWLIST === '1') {
  const next = {};
  for (const [f, c] of Object.entries(counts)) {
    const keep = {};
    for (const rule of ['hex', 'rgba', 'zIndex']) {
      const before = allow.files?.[f]?.[rule];
      const now = c[rule];
      if (before !== undefined && now > before) throw new Error(`refusing to raise ${rule} for ${f}: ${before} -> ${now}`);
      if (now > 0) keep[rule] = now;
    }
    if (Object.keys(keep).length) next[f] = keep;
  }
  const out = fileURLToPath(new URL('./uiTokenGuards.allowlist.json', import.meta.url));
  writeFileSync(out, JSON.stringify({ files: next }, null, 2) + '\n');
}

describe('UI token guard ratchet (counts may only go down)', () => {
  for (const rule of ['hex', 'rgba', 'zIndex']) {
    it(`no file exceeds its allow-listed ${rule} literal count`, () => {
      const over = [];
      for (const [f, c] of Object.entries(counts)) {
        const allowed = allow.files?.[f]?.[rule] ?? 0;
        if (c[rule] > allowed) over.push(`${f}: ${c[rule]} > ${allowed}`);
      }
      expect(over, `new raw ${rule} literals — use an app.css token instead`).toEqual([]);
    });
  }

  it('text-[#hex] Tailwind arbitrary colours are banned (target 0)', () => {
    const offenders = Object.entries(counts).filter(([, c]) => c.tailwindHexText > 0).map(([f]) => f);
    expect(offenders).toEqual([]);
  });

  it('the guard actually scans source (sanity)', () => {
    expect(Object.keys(counts).length).toBeGreaterThan(100);
    expect(countFile('a { color: #fbbf24; background: rgba(1,2,3,.4); z-index: 50 } text-[#abc]'))
      .toEqual({ hex: 2, rgba: 1, zIndex: 1, tailwindHexText: 1 });
  });

  it('HTML numeric entities are not counted as hex colours', () => {
    expect(countFile('&#123; &#x1F600; x').hex).toBe(0);
  });
});
