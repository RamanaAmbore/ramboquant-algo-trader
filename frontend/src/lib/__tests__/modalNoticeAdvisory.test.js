import { describe, it, expect } from 'vitest';
import { buildModalNotice } from '../order/modalNotice.js';

const base = { mktExch: 'MCX', mktOpen: true, draft: false, mode: 'live' };

describe('margin advisory notice', () => {
  it('advisory is an info notice, never an error', () => {
    const n = buildModalNotice({ ...base, margin: { diagnostics: { margin_advisory: 'Estimate: x' } } });
    expect(n.level).toBe('info');
    expect(n.text).toMatch(/broker has final say/);
  });
  it('a real blocker still wins over an advisory', () => {
    const n = buildModalNotice({ ...base, margin: { blocked: [{ code: 'MARGIN_SHORTFALL', reason: 'Required margin 1 exceeds available 0' }], diagnostics: { margin_advisory: 'x' } } });
    expect(n.level).toBe('err');
  });
});
