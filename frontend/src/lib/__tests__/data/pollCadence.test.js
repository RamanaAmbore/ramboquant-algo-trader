/** #99 / CFG-37: poll periods come from data/cadence.js, never a literal at the call. */
// @ts-ignore
import { describe, it, expect } from 'vitest';
import * as cadence from '$lib/data/cadence.js';

const sources = /** @type {Record<string,string>} */ (// @ts-ignore
  import.meta.glob(
  ['../../../**/*.{js,svelte}', '!../../../**/__tests__/**'],
  { query: '?raw', import: 'default', eager: true },
  ));

// A countdown that steps one second at a time is not a poll.
const ONE_SECOND = /^1_?000$/;
const LITERAL = /^[\d_]+(\s*\*\s*[\d_]+)*$/;

/** Top-level arguments of the call whose "(" ends at `start`. */
function args(/** @type {string} */ src, /** @type {number} */ start) {
  const out = [];
  let depth = 1, last = start, quote = '';
  for (let i = start; i < src.length && depth; i++) {
    const c = src[i];
    if (quote) { if (c === '\\') i++; else if (c === quote) quote = ''; }
    else if (c === '/' && src[i + 1] === '/') i = src.indexOf('\n', i);
    else if (c === "'" || c === '"' || c === '`') quote = c;
    else if ('([{'.includes(c)) depth++;
    else if (')]}'.includes(c)) { if (--depth === 0) out.push(src.slice(last, i)); }
    else if (c === ',' && depth === 1) { out.push(src.slice(last, i)); last = i + 1; }
  }
  return out.map((a) => a.trim()).filter(Boolean);
}

function literalPolls() {
  const bad = [];
  let calls = 0;
  for (const [file, src] of Object.entries(sources)) {
    for (const m of src.matchAll(/\b(?:visibleInterval|marketAwareInterval)\(/g)) {
      const line = src.slice(src.lastIndexOf('\n', m.index) + 1, m.index);
      if (/^\s*(\/\/|\*|\/\*|<!--)/.test(line) || line.includes('`')) continue;
      calls++;
      for (const a of args(src, m.index + m[0].length).slice(1)) {
        if (LITERAL.test(a) && !ONE_SECOND.test(a)) bad.push(`${file}: ${a}`);
      }
    }
    for (const m of src.matchAll(/\bpollMs\s*=\s*\{?\s*(\d[\d_ *]*)[,}]/g)) bad.push(`${file}: pollMs ${m[1]}`);
  }
  return { bad, calls };
}

describe('poll periods', () => {
  it('no poll passes a literal period', () => {
    const { bad, calls } = literalPolls();
    expect(calls).toBeGreaterThan(40); // the scan really saw the pollers
    expect(bad).toEqual([]);
  });
  it('the named periods keep the values the screens ran with', () => {
    expect([
      cadence.POLL_INTRADAY_MS, cadence.POLL_SIM_MS, cadence.POLL_LIVE_MS, cadence.POLL_MEDIUM_MS,
      cadence.POLL_SLOW_MS, cadence.POLL_MINUTE_MS, cadence.POLL_HEADLINES_MS, cadence.POLL_CALENDAR_MS,
      cadence.POLL_NEWS_MS, cadence.POLL_REPORT_MS,
    ]).toEqual([3000, 4000, 5000, 15000, 30000, 60000, 120000, 300000, 600000, 1800000]);
  });
});
