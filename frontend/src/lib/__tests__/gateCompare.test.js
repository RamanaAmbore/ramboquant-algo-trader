import { describe, it, expect } from 'vitest';
import {
  isStrictPath, strictSpecs, parsePlaywrightJson, resolveRetries, classifyFailures,
  mergeBaseCache, buildRecord, classifyBaseRun, checkAuthState, jwtExpMs, planReclassify, executedCount, unreportedSpecs, soloOutcome, bypassBaseCache, pruneQueue, updateQueue, summarizeNightly, renderLogEntry, firstErrorLine,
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

describe('base run availability', () => {
  const parsed = (results, extra = {}) => ({ results, ...extra });
  const r = (spec, status) => ({ spec, status });
  it('a base run that died at global-setup makes everything unavailable, never pass', () => {
    const dead = parsePlaywrightJson({ suites: [], errors: [{ message: 'global-setup: Auth failed 502' }] });
    expect(dead.setupError).toBe(true);
    const c = classifyBaseRun({ requested: ['e2e/a.spec.js'], parsed: dead, failedFinal: [] });
    expect(c.results).toEqual({});
    expect(c.unavailable).toEqual(['e2e/a.spec.js']);
    expect(classifyBaseRun({ requested: ['e2e/a.spec.js'], parsed: parsed([], { crashed: true }) }).unavailable).toHaveLength(1);
  });
  // runPw's result when no report appears: it lists every requested spec as failed, but nothing ran.
  it('a crashed base run is unavailable, not a base failure, so the change failure blocks (#159)', () => {
    const A = 'e2e/a.spec.js';
    const crashed = { counts: { passed: 0, failed: 1, skipped: 0, flaky: 0 }, failedSpecs: [A], results: [], crashed: true };
    const c = classifyBaseRun({ requested: [A], parsed: crashed, failedFinal: crashed.failedSpecs });
    expect(c.results).toEqual({});
    expect(c.unavailable).toEqual([A]);
    const cls = classifyFailures({ failed: [A], baseResults: { [A]: 'unavailable' } });
    expect(cls.new_failures).toEqual([A]);
    expect(buildRecord({ newFailures: cls.new_failures, strict: new Set() }).status).toBe('fail');
  });
  it('tests listed but never started (setup failed): change run executed nothing, base is unavailable (#159)', () => {
    const A = 'e2e/a.spec.js';
    const listed = parsePlaywrightJson({
      suites: [{ file: 'a.spec.js', specs: [{ file: 'a.spec.js', title: 'x', tests: [{ projectName: 'chromium-desktop', status: 'skipped', results: [] }] }] }],
      errors: [{ message: 'global-setup: Auth failed 502' }],
    });
    expect(executedCount(listed)).toBe(0);
    expect(classifyBaseRun({ requested: [A], parsed: listed }).unavailable).toEqual([A]);
  });
  it('a spec that never ran at base is unavailable; ran+ok is pass; failedFinal is fail', () => {
    const p = parsed([r('e2e/a.spec.js', 'passed'), r('e2e/b.spec.js', 'failed')]);
    const c = classifyBaseRun({ requested: ['e2e/a.spec.js', 'e2e/b.spec.js', 'e2e/c.spec.js'], parsed: p, failedFinal: ['e2e/b.spec.js'] });
    expect(c.results).toEqual({ 'e2e/a.spec.js': 'pass', 'e2e/b.spec.js': 'fail' });
    expect(c.unavailable).toEqual(['e2e/c.spec.js']);
  });
  it('unavailable base counts as a new failure and is reported', () => {
    const cls = classifyFailures({ failed: ['e2e/a.spec.js', 'e2e/b.spec.js'], baseResults: { 'e2e/a.spec.js': 'unavailable', 'e2e/b.spec.js': 'fail' } });
    expect(cls.new_failures).toEqual(['e2e/a.spec.js']);
    expect(cls.base_unavailable).toEqual(['e2e/a.spec.js']);
    expect(cls.preexisting_failures).toEqual(['e2e/b.spec.js']);
    expect(cls.unresolved).toEqual([]);
  });
  it('record carries base_unavailable', () => {
    const rec = buildRecord({ treeHash: 't', head: 'h', base: 'b', changedSrc: [], affected: [], smoke: 0, specs: 0, counts: {}, newFailures: ['x'], preexisting: [], flakyRecovered: [], strict: new Set(), ts: 'z', baseUnavailable: ['x'] });
    expect(rec.base_unavailable).toEqual(['x']);
    expect(rec.status).toBe('fail');
  });
});

describe('auth state expiry guard', () => {
  const now = Date.parse('2026-12-20T12:00:00Z');
  const jwt = (expSec) => `h.${/** @type {any} */ (globalThis).Buffer.from(JSON.stringify({ exp: expSec })).toString('base64url')}.s`;
  const h = 3600e3;
  it('fresh cached_at is ok', () => {
    expect(checkAuthState({ token: 'x', cached_at: new Date(now - 2 * h).toISOString() }, now).action).toBe('ok');
  });
  it('old cached_at with a long-lived JWT is refreshed', () => {
    const st = { token: jwt((now + 10 * h) / 1000), cached_at: new Date(now - 19 * h).toISOString() };
    expect(jwtExpMs(st.token)).toBe(now + 10 * h);
    expect(checkAuthState(st, now).action).toBe('refresh');
  });
  it('old cached_at with a soon-expiring or opaque JWT fails fast with a message', () => {
    const old = new Date(now - 19 * h).toISOString();
    const soon = checkAuthState({ token: jwt((now + 2 * h) / 1000), cached_at: old }, now);
    expect(soon.action).toBe('fail'); expect(soon.reason).toMatch(/expires too soon/);
    expect(checkAuthState({ token: 'opaque', cached_at: old }, now).action).toBe('fail');
    expect(checkAuthState({ cached_at: old }, now).action).toBe('fail');
    expect(checkAuthState({ token: 'x' }, now).action).toBe('fail'); // no cached_at, opaque
  });
});

describe('strict specs and base verdicts', () => {
  const A = 'e2e/a.spec.js'; const B = 'e2e/b.spec.js';
  it('strict spec failing at base is still blocking by default but reported as strict_failing_at_base', () => {
    const c = classifyFailures({ failed: [A, B], strict: new Set([A]), baseResults: { [A]: 'fail', [B]: 'fail' } });
    expect(c.new_failures).toEqual([A]);
    expect(c.strict_failing_at_base).toEqual([A]);
    expect(c.preexisting_failures).toEqual([B]);
  });
  it('strictBaseAware opt-in lets a strict spec that also fails at base be preexisting', () => {
    const c = classifyFailures({ failed: [A], strict: new Set([A]), baseResults: { [A]: 'fail' }, strictBaseAware: true });
    expect(c.new_failures).toEqual([]);
    expect(c.preexisting_failures).toEqual([A]);
  });
  it('strict spec that passes at base, or has no base verdict, stays NEW', () => {
    expect(classifyFailures({ failed: [A], strict: new Set([A]), baseResults: { [A]: 'pass' }, strictBaseAware: true }).new_failures).toEqual([A]);
    expect(classifyFailures({ failed: [A], strict: new Set([A]), baseResults: {}, strictBaseAware: true }).new_failures).toEqual([A]);
  });
  it('a spec added by the change is never base-excused', () => {
    expect(classifyFailures({ failed: [A], newSpecs: new Set([A]), baseResults: { [A]: 'fail' }, strictBaseAware: true }).new_failures).toEqual([A]);
  });
  it('a spec failing in ANY project at base is a base failure (parse + classify)', () => {
    const rep = { suites: [
      { file: 'a.spec.js', specs: [{ file: 'a.spec.js', title: 't', tests: [{ projectName: 'chromium-desktop', status: 'expected', results: [{}] }, { projectName: 'mobile-portrait', status: 'unexpected', results: [{ error: { message: 'x' } }] }] }] },
    ] };
    const parsed = parsePlaywrightJson(rep);
    expect(parsed.failedSpecs).toEqual([A]);
    expect(classifyBaseRun({ requested: [A], parsed, failedFinal: parsed.failedSpecs }).results).toEqual({ [A]: 'fail' });
  });
});

describe('--reclassify guards', () => {
  const rec = { frontend_tree: 'tree1', base: 'b1', new_failures: ['e2e/n.spec.js'], preexisting_failures: ['e2e/p.spec.js', 'e2e/n.spec.js'], flaky_recovered: ['e2e/f.spec.js'], strict_specs: ['e2e/n.spec.js'] };
  it('refuses on tree mismatch, missing record or base', () => {
    expect(planReclassify({ record: rec, currentTree: 'tree2' })).toMatchObject({ ok: false });
    expect(planReclassify({ record: rec, currentTree: 'tree2' }).reason).toMatch(/tree1.*tree2|re-run the full gate/);
    expect(planReclassify({ record: null, currentTree: 'tree1' }).ok).toBe(false);
    expect(planReclassify({ record: { ...rec, base: '' }, currentTree: 'tree1' }).ok).toBe(false);
  });
  it('uses the record failed set (new ∪ preexisting, deduped), base, flaky and strict', () => {
    const p = planReclassify({ record: rec, currentTree: 'tree1' });
    expect(p.ok).toBe(true);
    expect(p.failed).toEqual(['e2e/n.spec.js', 'e2e/p.spec.js']);
    expect(p.base).toBe('b1');
    expect(p.flakyRecovered).toEqual(['e2e/f.spec.js']);
    expect([...p.strict]).toEqual(['e2e/n.spec.js']);
  });
  it('bypassBaseCache drops cached verdicts for the re-measured specs only, without mutating', () => {
    const cache = { b1: { 'e2e/p.spec.js': 'pass', 'e2e/other.spec.js': 'fail' }, b2: { 'e2e/p.spec.js': 'pass' } };
    const out = bypassBaseCache(cache, 'b1', ['e2e/p.spec.js']);
    expect(out.b1).toEqual({ 'e2e/other.spec.js': 'fail' });
    expect(out.b2).toEqual(cache.b2);
    expect(cache.b1['e2e/p.spec.js']).toBe('pass');
  });
});

describe('a run that executed nothing is never a pass (#159)', () => {
  const dead = parsePlaywrightJson({ suites: [], errors: [{ message: 'Auth failed 401' }] });
  const unstarted = parsePlaywrightJson({ suites: [t('a.spec.js', 'chromium-desktop', 'skipped')] });

  it('counts only executed tests', () => {
    expect(executedCount(dead)).toBe(0);
    expect(executedCount(unstarted)).toBe(0);
    expect(executedCount(parsePlaywrightJson(report))).toBe(4);
  });
  it('a solo re-run passes only when something ran and nothing failed', () => {
    expect(soloOutcome(dead)).toBe('fail');
    expect(soloOutcome(unstarted)).toBe('fail');
    expect(soloOutcome({ ...parsePlaywrightJson({ suites: [t('a.spec.js', 'chromium-desktop', 'expected')] }), crashed: true })).toBe('fail');
    expect(soloOutcome(parsePlaywrightJson({ suites: [t('a.spec.js', 'chromium-desktop', 'expected')] }))).toBe('pass');
  });
  it('a spec missing from a report with load errors counts as failed', () => {
    const partial = parsePlaywrightJson({ suites: [t('a.spec.js', 'chromium-desktop', 'expected')], errors: [{ message: 'SyntaxError' }] });
    expect(unreportedSpecs(partial, ['e2e/a.spec.js', 'e2e/z.spec.js'])).toEqual(['e2e/z.spec.js']);
    expect(unreportedSpecs({ ...partial, setupError: false }, ['e2e/z.spec.js'])).toEqual([]);
  });
  it('a record without spec verdicts cannot be reclassified into a pass', () => {
    const record = { frontend_tree: 't', base: 'b', status: 'fail', reason: 'no-tests-ran', new_failures: [] };
    expect(planReclassify({ record, currentTree: 't' }).ok).toBe(false);
  });
});
