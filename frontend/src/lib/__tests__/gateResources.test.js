import { describe, it, expect } from 'vitest';
import { planResources, runPool, GB } from '../../../e2e/gate-resources.mjs';

const base = { specCount: 200, env: {} };
describe('planResources', () => {
  it('4-core 16GB idle -> 2 workers', () => {
    const p = planResources({ ...base, cores: 4, totalMemBytes: 16 * GB, loadAvg1: 0 });
    expect(p.workers).toBe(2);
    expect(p.retrySlots).toBe(1);
    expect(p.baseSlots).toBe(1);
  });
  it('18-core 64GB idle -> 9 workers, retries scale', () => {
    const p = planResources({ ...base, cores: 18, totalMemBytes: 64 * GB, loadAvg1: 0 });
    expect(p.workers).toBe(9);
    expect(p.retrySlots).toBe(5);
    expect(p.baseSlots).toBe(4);
  });
  it('caps at 12 workers on huge machines', () => {
    const p = planResources({ ...base, cores: 64, totalMemBytes: 256 * GB, loadAvg1: 0 });
    expect(p.workers).toBe(12);
    expect(p.retrySlots).toBeLessThanOrEqual(6);
  });
  it('low memory bounds workers and retry slots', () => {
    const p = planResources({ ...base, cores: 18, totalMemBytes: 5 * GB, loadAvg1: 0 });
    expect(p.workers).toBe(3);
    expect(p.retrySlots).toBe(1);
    const q = planResources({ ...base, cores: 18, totalMemBytes: 2 * GB, loadAvg1: 0 });
    expect(q.workers).toBe(1);
  });
  it('high load leaves headroom, never below 1', () => {
    const p = planResources({ ...base, cores: 18, totalMemBytes: 64 * GB, loadAvg1: 10.2 });
    expect(p.workers).toBe(3); // (18-11)/2
    const q = planResources({ ...base, cores: 4, totalMemBytes: 16 * GB, loadAvg1: 40 });
    expect(q.workers).toBe(1);
  });
  it('never more workers than specs', () => {
    expect(planResources({ ...base, specCount: 2, cores: 18, totalMemBytes: 64 * GB, loadAvg1: 0 }).workers).toBe(2);
    expect(planResources({ ...base, specCount: 1, cores: 18, totalMemBytes: 64 * GB, loadAvg1: 0 }).workers).toBe(1);
  });
  it('missing/NaN inputs fall back to 3 workers', () => {
    expect(planResources({ ...base, cores: NaN, totalMemBytes: 8 * GB, loadAvg1: 0 }).workers).toBe(3);
    expect(planResources({ ...base, cores: 8, totalMemBytes: undefined }).workers).toBe(3);
    expect(planResources({}).workers).toBe(3);
    expect(planResources({ specCount: 2, cores: NaN, totalMemBytes: NaN }).workers).toBe(2);
  });
  it('NaN load is treated as idle', () => {
    expect(planResources({ ...base, cores: 8, totalMemBytes: 16 * GB, loadAvg1: NaN }).workers).toBe(4);
  });
  it('env overrides win and are validated', () => {
    const o = (env, extra = {}) => planResources({ ...base, cores: 18, totalMemBytes: 64 * GB, loadAvg1: 0, env, ...extra });
    expect(o({ E2E_WORKERS: '5' }).workers).toBe(5);
    expect(o({ E2E_WORKERS: '20' }).workers).toBe(20);
    expect(o({ E2E_MAX_PARALLEL: '4' }).workers).toBe(4);
    expect(o({ E2E_RETRY_SLOTS: '2' }).retrySlots).toBe(2);
    const bad = o({ E2E_WORKERS: 'abc', E2E_RETRY_SLOTS: '-1', E2E_MAX_PARALLEL: '0' });
    expect(bad.workers).toBe(9);
    expect(bad.warnings).toHaveLength(3);
    expect(o({ E2E_WORKERS: '2.5' }).warnings).toHaveLength(1);
  });
});

describe('runPool', () => {
  it('never exceeds the slot count and uses stable slot indexes', async () => {
    let inflight = 0; let peak = 0; const slotsSeen = new Set();
    const res = await runPool([1, 2, 3, 4, 5, 6], 2, async (n, slot) => {
      inflight++; peak = Math.max(peak, inflight); slotsSeen.add(slot);
      await new Promise((r) => setTimeout(r, 5)); inflight--; return n * 2;
    });
    expect(peak).toBe(2);
    expect([...slotsSeen].sort()).toEqual([0, 1]);
    expect(res.sort((a, b) => a - b)).toEqual([2, 4, 6, 8, 10, 12]);
  });
  it('handles empty input', async () => { expect(await runPool([], 3, async () => 1)).toEqual([]); });
});
