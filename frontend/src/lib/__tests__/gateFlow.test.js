import { describe, it, expect } from 'vitest';
import { runGateFlow } from '../../../e2e/gate-flow.mjs';
import { classifyFailures, gateTimeouts, formatTiming, buildRecord, parsePlaywrightJson } from '../../../e2e/gate-compare.mjs';

const mk = ({ base = {}, retry = {}, ...rest }) => {
  const calls = { base: [], retry: [] };
  const args = {
    firstFailed: [], strict: new Set(), newSpecs: new Set(), cachedBase: {}, retrySlots: 2, baseSlots: 2,
    measureBase: async (s) => { calls.base.push(s); return base[s] ?? 'pass'; },
    retryOne: async (s) => { calls.retry.push(s); return retry[s] ?? 'failed'; },
    ...rest,
  };
  return { args, calls };
};
const classify = (flow, o = {}) => classifyFailures({
  failed: flow.failed, strict: o.strict || new Set(), newSpecs: o.newSpecs || new Set(),
  baseResults: { ...(o.cached || {}), ...flow.freshBase },
});

describe('runGateFlow', () => {
  it('failing at base -> preexisting without any retry', async () => {
    const { args, calls } = mk({ firstFailed: ['e2e/a.spec.js'], base: { 'e2e/a.spec.js': 'fail' } });
    const f = await runGateFlow(args);
    expect(calls.retry).toEqual([]);
    expect(f.skippedAtBase).toEqual(['e2e/a.spec.js']);
    expect(classify(f).preexisting_failures).toEqual(['e2e/a.spec.js']);
    expect(classify(f).new_failures).toEqual([]);
  });
  it('passes at base + fails retries -> new failure', async () => {
    const { args, calls } = mk({ firstFailed: ['e2e/b.spec.js'], base: { 'e2e/b.spec.js': 'pass' } });
    const f = await runGateFlow(args);
    expect(calls.retry).toEqual(['e2e/b.spec.js']);
    expect(classify(f).new_failures).toEqual(['e2e/b.spec.js']);
  });
  it('slow pass recovers via the full-timeout retry -> flaky_recovered', async () => {
    const { args } = mk({ firstFailed: ['e2e/c.spec.js'], base: { 'e2e/c.spec.js': 'pass' }, retry: { 'e2e/c.spec.js': 'recovered' } });
    const f = await runGateFlow(args);
    expect(f.flakyRecovered).toEqual(['e2e/c.spec.js']);
    expect(f.failed).toEqual([]);
  });
  it('strict spec failing at base is still retried and still blocks', async () => {
    const s = 'e2e/order_x.spec.js';
    const { args, calls } = mk({ firstFailed: [s], strict: new Set([s]), base: { [s]: 'fail' } });
    const f = await runGateFlow(args);
    expect(calls.retry).toEqual([s]);
    const c = classify(f, { strict: new Set([s]) });
    expect(c.new_failures).toEqual([s]);
    expect(c.strict_failing_at_base).toEqual([s]);
  });
  it('strict spec that recovers on retry is flaky_recovered', async () => {
    const s = 'e2e/order_x.spec.js';
    const { args } = mk({ firstFailed: [s], strict: new Set([s]), base: { [s]: 'pass' }, retry: { [s]: 'recovered' } });
    expect((await runGateFlow(args)).flakyRecovered).toEqual([s]);
  });
  it('cache hit skips the base run entirely', async () => {
    const { args, calls } = mk({ firstFailed: ['e2e/d.spec.js', 'e2e/e.spec.js'], cachedBase: { 'e2e/d.spec.js': 'fail', 'e2e/e.spec.js': 'pass' } });
    const f = await runGateFlow(args);
    expect(calls.base).toEqual([]);
    expect(calls.retry).toEqual(['e2e/e.spec.js']);
    expect(f.skippedAtBase).toEqual(['e2e/d.spec.js']);
    expect(f.freshBase).toEqual({});
  });
  it('spec absent at base is retried, never base-measured, and blocks if red', async () => {
    const s = 'e2e/new.spec.js';
    const { args, calls } = mk({ firstFailed: [s], newSpecs: new Set([s]) });
    const f = await runGateFlow(args);
    expect(calls.base).toEqual([]);
    expect(classify(f, { newSpecs: new Set([s]) }).new_failures).toEqual([s]);
  });
  it('unavailable base is retried and counted as new when still red; never cached', async () => {
    const s = 'e2e/u.spec.js';
    const { args, calls } = mk({ firstFailed: [s], base: { [s]: 'unavailable' } });
    const f = await runGateFlow(args);
    expect(calls.retry).toEqual([s]);
    expect(f.baseUnavailable).toEqual([s]);
    expect(f.freshBase).toEqual({});
  });
  it('base measure throwing fails closed (unavailable)', async () => {
    const s = 'e2e/t.spec.js';
    const { args } = mk({ firstFailed: [s], measureBase: async () => { throw new Error('x'); } });
    expect((await runGateFlow(args)).baseUnavailable).toEqual([s]);
  });
  it('reclassify mode (retries off) measures base only', async () => {
    const { args, calls } = mk({ firstFailed: ['e2e/a.spec.js'], retries: false, base: { 'e2e/a.spec.js': 'fail' } });
    const f = await runGateFlow(args);
    expect(calls.retry).toEqual([]);
    expect(f.freshBase).toEqual({ 'e2e/a.spec.js': 'fail' });
    expect(f.failed).toEqual([]);
  });
});

describe('gateTimeouts / formatTiming / record', () => {
  it('defaults 40s main, 90s full', () => {
    expect(gateTimeouts({})).toMatchObject({ mainMs: 40000, fullMs: 90000, warnings: [] });
  });
  it('env overrides, clamping and invalid values', () => {
    expect(gateTimeouts({ E2E_MAIN_TIMEOUT_MS: '30000' }).mainMs).toBe(30000);
    expect(gateTimeouts({ E2E_MAIN_TIMEOUT_MS: '200000' }).mainMs).toBe(90000);
    expect(gateTimeouts({ E2E_MAIN_TIMEOUT_MS: '0' }).mainMs).toBe(90000);
    const bad = gateTimeouts({ E2E_MAIN_TIMEOUT_MS: 'abc' });
    expect(bad.mainMs).toBe(40000); expect(bad.warnings.length).toBe(1);
  });
  it('timing line carries every field', () => {
    const l = formatTiming({ mainSec: 10.4, retryBusySec: 20, baseBusySec: 30, postMainWallSec: 25, failWorkerMs: 120000, skippedAtBase: 3 });
    expect(l).toMatch(/main pass 10s.*retries 20s.*base 30s.*wall 25s.*worker-minutes 2\.0.*skipped \(fail at base\) 3/);
  });
  it('buildRecord carries gate info and keeps status semantics', () => {
    const r = buildRecord({ treeHash: 't', head: 'h', base: 'b', changedSrc: [], affected: [], smoke: 0, specs: 0, counts: {}, newFailures: [], preexisting: ['x'], flakyRecovered: [], strict: new Set(), ts: 'z', gate: { main_timeout_ms: 40000 } });
    expect(r.status).toBe('pass'); expect(r.gate.main_timeout_ms).toBe(40000);
  });
  it('parsePlaywrightJson captures per-test duration', () => {
    const p = parsePlaywrightJson({ suites: [{ file: 'a.spec.js', specs: [{ title: 't', file: 'a.spec.js', tests: [{ projectName: 'p', status: 'unexpected', results: [{ duration: 4000, error: { message: 'x' } }] }] }] }] });
    expect(p.results[0].durationMs).toBe(4000);
  });
});
