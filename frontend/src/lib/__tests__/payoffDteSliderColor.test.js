import { describe, it, expect } from 'vitest';
import SRC from '../OptionsPayoff.svelte?raw';

const rule = (sel) => {
  const i = SRC.indexOf(sel + ' {');
  expect(i).toBeGreaterThan(-1);
  return SRC.slice(i, SRC.indexOf('}', i));
};

describe('Payoff DTE slider colour (matches scrollbar amber, less intense)', () => {
  it('rests on the 85% amber token (brighter than the 55% scrollbar thumb, still toned down), not the bright literal', () => {
    const r = rule('.payoff-dte-slider');
    expect(r).toContain('accent-color: var(--algo-amber-85)');
    expect(r).not.toMatch(/#fbbf24/i);
  });
  it('goes to full amber on hover / active / focus-visible', () => {
    const i = SRC.indexOf('.payoff-dte-slider:hover');
    expect(i).toBeGreaterThan(-1);
    const block = SRC.slice(i, SRC.indexOf('}', i));
    expect(block).toContain('.payoff-dte-slider:active');
    expect(block).toContain('.payoff-dte-slider:focus-visible');
    expect(block).toContain('accent-color: var(--algo-amber)');
  });
});
