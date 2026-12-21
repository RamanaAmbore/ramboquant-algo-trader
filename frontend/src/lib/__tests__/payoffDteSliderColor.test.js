import { describe, it, expect } from 'vitest';
import PARENT from '../OptionsPayoff.svelte?raw';
import DTE_CHILD from '../payoff/PayoffChartDteSlider.svelte?raw';

// The DTE slider shell + its scoped CSS moved into PayoffChartDteSlider.svelte.
const SRC = PARENT + '\n' + DTE_CHILD;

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

describe('Payoff DTE spinner has no idle placeholder', () => {
  it('renders only while a slider-triggered refresh is pending', () => {
    expect(DTE_CHILD).toContain('{#if _spin.pending}');
    expect(DTE_CHILD).not.toContain('payoff-dte-spin-idle');
  });
});
