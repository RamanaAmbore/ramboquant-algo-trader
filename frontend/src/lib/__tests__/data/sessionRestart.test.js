import { describe, it, expect } from 'vitest';
import { simRestartPayload, replayRestartPayload } from '../../data/sessionRestart.js';

describe('simRestartPayload', () => {
  it('maps a normal single-shot snapshot, converting spread_pct fraction back to percent', () => {
    const snap = {
      scenario: 'rally',
      rate_ms: 2000,
      seed_mode: 'live',
      only_agent_ids: [1, 2],
      positions_every_n_ticks: 3,
      market_state_preset: 'mid_session',
      spread_pct: 0.001,   // internal fraction, as stored by SimDriver
      run_active: false,
    };
    const plan = simRestartPayload(snap);
    expect(plan.ok).toBe(true);
    if (plan.ok === false) return;
    expect(plan.scenario).toBe('rally');
    expect(plan.rate_ms).toBe(2000);
    expect(plan.opts.seed_mode).toBe('live');
    expect(plan.opts.only_agent_ids).toEqual([1, 2]);
    expect(plan.opts.positions_every_n_ticks).toBe(3);
    expect(plan.opts.market_state_preset).toBe('mid_session');
    // The core correctness proof: 0.001 (fraction) -> 0.10 (percent UI unit).
    expect(plan.opts.spread_pct).toBeCloseTo(0.10, 6);
  });

  it('defaults seed_mode/rate_ms and nulls optional fields when absent', () => {
    const plan = simRestartPayload({ scenario: 'quiet-day' });
    expect(plan.ok).toBe(true);
    if (plan.ok === false) return;
    expect(plan.rate_ms).toBe(2000);
    expect(plan.opts.seed_mode).toBe('scripted');
    expect(plan.opts.only_agent_ids).toBeNull();
    expect(plan.opts.positions_every_n_ticks).toBeNull();
    expect(plan.opts.market_state_preset).toBeNull();
    expect(plan.opts.spread_pct).toBeNull();
  });

  it('refuses a multi-iteration (start-run) session — never silently drops iteration mode', () => {
    const plan = simRestartPayload({ scenario: 'rally', run_active: true });
    expect(plan.ok).toBe(false);
    if (plan.ok === true) return;
    expect(plan.reason).toMatch(/multi-iteration/i);
  });

  it('refuses when no scenario was recorded', () => {
    expect(simRestartPayload({ scenario: '' }).ok).toBe(false);
    expect(simRestartPayload({}).ok).toBe(false);
  });

  it('refuses a null/undefined snapshot', () => {
    expect(simRestartPayload(null).ok).toBe(false);
    expect(simRestartPayload(undefined).ok).toBe(false);
  });

  it('empty only_agent_ids array normalises to null, not []', () => {
    const plan = simRestartPayload({ scenario: 'rally', only_agent_ids: [] });
    expect(plan.ok).toBe(true);
    if (plan.ok === false) return;
    expect(plan.opts.only_agent_ids).toBeNull();
  });
});

describe('replayRestartPayload', () => {
  it('maps a normal snapshot verbatim', () => {
    const snap = {
      date_from: '2026-01-01',
      date_to: '2026-01-05',
      interval: '5minute',
      rate_ms: 100,
      agent_ids: [7],
      symbols: ['NIFTY26JANFUT'],
    };
    const plan = replayRestartPayload(snap);
    expect(plan.ok).toBe(true);
    if (plan.ok === false) return;
    expect(plan.payload).toEqual({
      symbols: ['NIFTY26JANFUT'],
      date_from: '2026-01-01',
      date_to: '2026-01-05',
      interval: '5minute',
      rate_ms: 100,
      agent_ids: [7],
    });
  });

  it('defaults interval/rate_ms and empty agent_ids/symbols when absent', () => {
    const plan = replayRestartPayload({ date_from: '2026-01-01', date_to: '2026-01-05' });
    expect(plan.ok).toBe(true);
    if (plan.ok === false) return;
    expect(plan.payload.interval).toBe('5minute');
    expect(plan.payload.rate_ms).toBe(100);
    expect(plan.payload.symbols).toEqual([]);
    expect(plan.payload.agent_ids).toBeUndefined();
  });

  it('refuses when no date range was recorded', () => {
    expect(replayRestartPayload({ date_from: null, date_to: null }).ok).toBe(false);
    expect(replayRestartPayload({}).ok).toBe(false);
  });

  it('refuses a null/undefined snapshot', () => {
    expect(replayRestartPayload(null).ok).toBe(false);
    expect(replayRestartPayload(undefined).ok).toBe(false);
  });
});
