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
 * (the update run refuses to RAISE any count AND refuses to ADD a file/rule that is not already listed).
 * text-[#hex] has a hard target of 0 — never allow-listed.
 *
 * A brand-new rule is introduced ONCE with UPDATE_UI_TOKEN_ALLOWLIST=bootstrap (adds counts only for rules that
 * appear nowhere in the list yet); every later regeneration treats an unlisted file/rule as allowance 0.
 * Decoration rules (2026-12-19): borderRadius, boxShadow, fontSize, fontFamily — raw literals only (var(...) is fine).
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
  borderRadius: /border-radius\s*:\s*(?!0\b)\d/g,
  boxShadow: /box-shadow\s*:\s*(?!none\b|var\(|inherit\b|initial\b)[^;}\s]/g,
  fontSize: /font-size\s*:\s*\d/g,
  fontFamily: /font-family\s*:\s*(?!var\(|inherit\b|initial\b)[^;}\s]/g,
};
export const RATCHETED = ['hex', 'rgba', 'zIndex', 'borderRadius', 'boxShadow', 'fontSize', 'fontFamily'];

/**
 * Pure shrink-only regeneration. mode: 'update' (refuse to raise OR add) | 'bootstrap' (additionally allows
 * adding entries for rules that no file lists yet). Returns the next `files` map or throws.
 * @param {Record<string, Record<string, number>>} counts
 * @param {Record<string, Record<string, number>>} allowFiles
 * @param {'update'|'bootstrap'} mode
 */
export function nextAllowlist(counts, allowFiles, mode = 'update') {
  const knownRules = new Set(Object.values(allowFiles).flatMap((r) => Object.keys(r)));
  /** @type {Record<string, Record<string, number>>} */
  const next = {};
  for (const [f, c] of Object.entries(counts)) {
    /** @type {Record<string, number>} */
    const keep = {};
    for (const rule of RATCHETED) {
      const before = allowFiles?.[f]?.[rule];
      const now = c[rule] ?? 0;
      if (before !== undefined) {
        if (now > before) throw new Error(`refusing to raise ${rule} for ${f}: ${before} -> ${now}`);
      } else if (now > 0 && !(mode === 'bootstrap' && !knownRules.has(rule))) {
        throw new Error(`refusing to add new offender ${rule} for ${f}: 0 -> ${now}`);
      }
      if (now > 0) keep[rule] = now;
    }
    if (Object.keys(keep).length) next[f] = keep;
  }
  return next;
}

const rel = (p) => p.replace(/^\.\.\/\.\.\//, '');

export function countFile(src) {
  /** @type {Record<string, number>} */
  const out = {};
  for (const [rule, re] of Object.entries(RULES)) out[rule] = (src.match(re) ?? []).length;
  return out;
}

const counts = /** @type {Record<string, Record<string, number>>} */ ({});
for (const [p, src] of Object.entries(SRC)) counts[rel(p)] = countFile(/** @type {string} */ (src));

const _upd = /** @type {any} */ (process.env).UPDATE_UI_TOKEN_ALLOWLIST;
if (_upd === '1' || _upd === 'bootstrap') {
  const next = nextAllowlist(counts, /** @type {any} */ (allow).files ?? {}, _upd === 'bootstrap' ? 'bootstrap' : 'update');
  const out = fileURLToPath(new URL('./uiTokenGuards.allowlist.json', import.meta.url));
  writeFileSync(out, JSON.stringify({ files: next }, null, 2) + '\n');
}

describe('UI token guard ratchet (counts may only go down)', () => {
  for (const rule of RATCHETED) {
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
      .toEqual({ hex: 2, rgba: 1, zIndex: 1, tailwindHexText: 1, borderRadius: 0, boxShadow: 0, fontSize: 0, fontFamily: 0 });
  });

  it('HTML numeric entities are not counted as hex colours', () => {
    expect(countFile('&#123; &#x1F600; x').hex).toBe(0);
  });

  it('decoration rules count raw literals only (var()/none/0 are fine)', () => {
    const c = countFile('a{border-radius:6px;border-radius:var(--r);border-radius:0;box-shadow:0 1px #000;box-shadow:none;box-shadow:var(--s);font-size:12px;font-size:var(--f);font-family:Inter,sans;font-family:var(--ff)}');
    expect(c).toMatchObject({ borderRadius: 1, boxShadow: 1, fontSize: 1, fontFamily: 1 });
  });

  it('regeneration is shrink-only: never raises, never silently adds an offender', () => {
    const allow = { 'a.svelte': { hex: 3 } };
    expect(nextAllowlist({ 'a.svelte': { hex: 2 } }, allow)).toEqual({ 'a.svelte': { hex: 2 } });
    expect(() => nextAllowlist({ 'a.svelte': { hex: 4 } }, allow)).toThrow(/refusing to raise/);
    expect(() => nextAllowlist({ 'b.svelte': { hex: 1 } }, allow)).toThrow(/new offender/);
    expect(() => nextAllowlist({ 'a.svelte': { hex: 3, rgba: 1 } }, allow)).toThrow(/new offender/);
    // a brand-new rule can be bootstrapped exactly once (no file lists it yet) ...
    expect(nextAllowlist({ 'a.svelte': { hex: 3, boxShadow: 5 } }, allow, 'bootstrap')).toEqual({ 'a.svelte': { hex: 3, boxShadow: 5 } });
    // ... but bootstrap cannot add an offender for an already-ratcheted rule
    expect(() => nextAllowlist({ 'c.svelte': { hex: 1 } }, allow, 'bootstrap')).toThrow(/new offender/);
  });
});
