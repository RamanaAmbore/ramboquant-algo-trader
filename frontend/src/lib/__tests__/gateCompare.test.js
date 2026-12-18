import { describe, it, expect } from 'vitest';
import {
  isStrictPath, strictSpecs, parsePlaywrightJson, resolveRetries, classifyFailures,
  mergeBaseCache, buildRecord, pruneQueue, updateQueue, summarizeNightly, renderLogEntry, firstErrorLine,
} from '../../../e2e/gate-compare.mjs';

const t = (file, project, status, msg) => ({
  file, specs: [{ file, title: 'x', tests: [{ projectName: project, status, results: [{ error: msg ? { message: msg } : undefined }] }] }],
});
const report = {
  suites: [
    t('a.spec.js', 'chromium-desktop', 'expected'),
    t('b.spec.js', 'chromium-desktop', 'unexpected', '\u001b[31mExpected 1\u001b[39m\nReceived 2'),
    t('b.spec.js', 'mobile-portrait', 'unexpected', 'boom'),
    t('c.spec.js', 'mobile-portrait', 'flaky'),
    t('d.spec.js', 'mobile-portrait', 'skipped'),
  ],
};

describe('strict-path rule', () => {
  it('flags order/pnl/nav/position/chase/margin paths', () => {
    expect(isStrictPath('frontend/src/lib/OrderTicket.svelte')).toBe(true);
    expect(isStrictPath('frontend/src/lib/data/pnl.js')).toBe(true);
    expect(isStrictPath('backend/api/routes/positions.py')).toBe(true);
    expect(isStrictPath('frontend/src/lib/Footer.svelte')).toBe(false);
    expect(isStrictPath('docs/orders.md')).toBe(false);
  });
  it('collects only specs of strict changed files', () => {
    const m = { 'frontend/src/lib/NavStrip.svelte': ['e2e/n.spec.js'], 'frontend/src/lib/Footer.svelte': ['e2e/f.spec.js'] };
    expect([...strictSpecs(m, Object.keys(m))]).toEqual(['e2e/n.spec.js']);
  });
});

describe('report parsing', () => {
  const p = parsePlaywrightJson(report);
  it('counts and failing specs', () => {
    expect(p.counts).toEqual({ passed: 1, failed: 2, skipped: 1, flaky: 1 });
    expect(p.failedSpecs).toEqual(['e2e/b.spec.js']);
  });
  it('first error line strips ANSI', () => {
    expect(p.results.find((r) => r.project === 'chromium-desktop' && r.spec === 'e2e/b.spec.js').error).toBe('Expected 1');
    expect(firstErrorLine('')).toBe('');
  });
});

describe('retry + classification', () => {
  it('any pass on a solo re-run recovers', () => {
    expect(resolveRetries(['fail', 'pass'])).toBe('recovered');
    expect(resolveRetries(['fail', 'fail'])).toBe('failed');
  });
  it('new vs preexisting vs unresolved vs strict vs new-spec', () => {
    const r = classifyFailures({
      failed: ['e2e/a.js', 'e2e/b.js', 'e2e/c.js', 'e2e/s.js', 'e2e/n.js'],
      strict: new Set(['e2e/s.js']), newSpecs: new Set(['e2e/n.js']),
      baseResults: { 'e2e/a.js': 'pass', 'e2e/b.js': 'fail', 'e2e/s.js': 'fail', 'e2e/n.js': 'fail' },
    });
    expect(r.preexisting_failures).toEqual(['e2e/b.js']);
    expect(r.new_failures.sort()).toEqual(['e2e/a.js', 'e2e/c.js', 'e2e/n.js', 'e2e/s.js']);
    expect(r.unresolved).toEqual(['e2e/c.js']);
  });
  it('base cache is keyed per base commit and merges', () => {
    let c = mergeBaseCache({}, 'abc', { 'e2e/a.js': 'fail' });
    c = mergeBaseCache(c, 'abc', { 'e2e/b.js': 'pass' });
    c = mergeBaseCache(c, 'def', { 'e2e/a.js': 'pass' });
    expect(c.abc).toEqual({ 'e2e/a.js': 'fail', 'e2e/b.js': 'pass' });
    expect(c.def['e2e/a.js']).toBe('pass');
  });
  it('record status is pass iff no new failures', () => {
    /** @type {any} */
    const base = { treeHash: 't', head: 'h', base: 'b', changedSrc: [], affected: [], smoke: 1, specs: 1, counts: {}, preexisting: ['x'], flakyRecovered: [], strict: new Set(), ts: 'now' };
    expect(buildRecord({ ...base, newFailures: [] }).status).toBe('pass');
    expect(buildRecord({ ...base, newFailures: ['y'] }).status).toBe('fail');
    expect(buildRecord({ ...base, newFailures: [] }).preexisting_failures).toEqual(['x']);
  });
});

describe('nightly summary + queue', () => {
  it('queue tracks first-seen and consecutive nights, drops fixed specs', () => {
    let q = updateQueue([], ['e2e/a.js', 'e2e/b.js'], '2026-12-18');
    q = updateQueue(q, ['e2e/a.js'], '2026-12-19');
    expect(q).toEqual([{ spec: 'e2e/a.js', first_seen: '2026-12-18', last_seen: '2026-12-19', consecutive_nights: 2 }]);
    expect(updateQueue(q, ['e2e/a.js'], '2026-12-19')[0].consecutive_nights).toBe(2);
  });
  it('summary reports delta and increase vs previous night', () => {
    const parsed = parsePlaywrightJson(report);
    const prev = { date: '2026-12-17', counts: { failed: 1 } };
    const { summary, queue } = summarizeNightly({ date: '2026-12-18', commit: 'abcdef1234567', parsed, prevSummary: prev, queue: [] });
    expect(summary.delta_failed).toBe(1);
    expect(summary.increased).toBe(true);
    expect(summary.failing_specs[0]).toEqual({ spec: 'e2e/b.spec.js', error: 'Expected 1' });
    const md = renderLogEntry(summary, queue, 0);
    expect(md).toContain('+1 vs 2026-12-17');
    expect(md).toContain('final queue size after fix phase: 0');
  });
  it('first run has no delta', () => {
    const { summary } = summarizeNightly({ date: 'd', commit: 'c', parsed: parsePlaywrightJson(report), prevSummary: null, queue: [] });
    expect(summary.delta_failed).toBeNull();
    expect(summary.increased).toBe(false);
  });
  it('verify pass prunes fixed specs and keeps the rest untouched', () => {
    const q = [{ spec: 'e2e/a.js', consecutive_nights: 3 }, { spec: 'e2e/b.js', consecutive_nights: 1 }];
    expect(pruneQueue(q, ['e2e/b.js'])).toEqual([{ spec: 'e2e/b.js', consecutive_nights: 1 }]);
    expect(pruneQueue(q, [])).toEqual([]);
  });
});
