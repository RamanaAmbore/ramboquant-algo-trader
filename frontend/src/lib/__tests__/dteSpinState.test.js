import { describe, it, expect } from 'vitest';
import { dteSpinReduce, DTE_SPIN_IDLE } from '../payoff/dteSpinState.js';

const run = (evs, s = DTE_SPIN_IDLE) => evs.reduce(dteSpinReduce, s);

describe('dteSpinReduce', () => {
  it('ignores routine refreshes when nothing was armed', () => {
    expect(run([{ type: 'refreshing', value: true }, { type: 'refreshing', value: false }]).pending).toBe(false);
  });
  it('shows from arm until the triggered refresh settles', () => {
    let s = run([{ type: 'arm' }]);
    expect(s.pending).toBe(true);
    s = run([{ type: 'refreshing', value: true }], s);
    expect(s.pending).toBe(true);
    s = run([{ type: 'refreshing', value: false }], s);
    expect(s.pending).toBe(false);
  });
  it('does not clear on refreshing=false before any request started', () => {
    const s = run([{ type: 'arm' }, { type: 'refreshing', value: false }]);
    expect(s.pending).toBe(true);
  });
  it('times out when no request ever started (no-op move)', () => {
    expect(run([{ type: 'arm' }, { type: 'timeout' }]).pending).toBe(false);
  });
  it('timeout never cuts a request already in flight', () => {
    const s = run([{ type: 'arm' }, { type: 'refreshing', value: true }, { type: 'timeout' }]);
    expect(s.pending).toBe(true);
  });
  it('re-arm restarts the cycle', () => {
    const s = run([{ type: 'arm' }, { type: 'refreshing', value: true }, { type: 'arm' }]);
    expect(s).toEqual({ pending: true, saw: false });
  });
});
