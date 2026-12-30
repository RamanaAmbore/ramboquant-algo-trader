/**
 * Source guard: help and count captions live behind InfoHint / a tooltip, never
 * as their own line or footer (operator rule; docs/reference/frontend-ui.md
 * "Hard rules"). Lists the captions removed on 2026-12-30 so they do not return.
 */
import { describe, it, expect } from 'vitest';

const SRC = import.meta.glob('../../**/*.svelte', { query: '?raw', import: 'default', eager: true });
const all = Object.entries(SRC).map(([p, s]) => ({ path: p, src: String(s) }));

/** Caption classes that were removed with their text. */
const GONE_CLASSES = [
  'nav-bd-caption', 'ncb-caption', 'perf-nav-caption"', 'perf-strategy-meta', 'tab-hint', 'upload-hint',
  'summary-meta', 'table-footer', 'cw-fetch-sub', 'bh-footer-note', 'sc-foot', 'act-events-hint',
  'sim-collapsible-hint', 'sim-payoff-meta', 'exec-tab-subtitle', 'run-meta', 'lab-drafts-hint',
  'audit-hint', 'mint-hint', 'jwt-note', 'author-approve-hint', 'bf-hint',
];

/** Sentences that may appear only inside an InfoHint (or a title attribute). */
const HINT_ONLY = [
  'Polls every 30 s',
  'Letters are case-insensitive',
  'The contract is added to the watchlist',
  'Top by |total',
  'Export from Kite Console',
  'Net Balance is an account-wide running total',
  'Forensic trail of every MCP-initiated',
  'Encryption: secrets are Fernet-encrypted',
  'Statements cover closed months only',
  'Showing the last {',
  'Showing the last $',
];

/** Markup with InfoHint elements and attribute values removed. */
const visible = (/** @type {string} */ s) => s
  .replace(/<script[\s\S]*?<\/script>|<style[\s\S]*?<\/style>|<!--[\s\S]*?-->/g, '')
  // self-closing: braces may hold `>` (comparisons), so skip them whole
  .replace(/<InfoHint\b(?:\{(?:[^{}]|\{(?:[^{}]|\{[^{}]*\})*\})*\}|"[^"]*"|'[^']*'|[^>{"'])*?\/>/g, '')
  .replace(/<InfoHint\b[\s\S]*?<\/InfoHint>/g, '')
  .replace(/\btitle=(\{`[^`]*`\}|"[^"]*")/g, '');

describe('no static help or count captions', () => {
  it('scans source (sanity)', () => {
    expect(all.length).toBeGreaterThan(100);
  });

  it.each(GONE_CLASSES)('caption class %s is gone', (cls) => {
    const re = new RegExp(`class="[^"]*(?<![\\w-])${cls.replace('"', '(?=["\\s])')}(?![\\w-])`);
    expect(all.filter((f) => re.test(f.src)).map((f) => f.path)).toEqual([]);
  });

  it.each(HINT_ONLY)('"%s" is not rendered as static text', (text) => {
    expect(all.filter((f) => visible(f.src).includes(text)).map((f) => f.path)).toEqual([]);
  });
});
