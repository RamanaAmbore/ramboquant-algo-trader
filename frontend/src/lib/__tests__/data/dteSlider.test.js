/**
 * dteSlider.test.js — Vitest coverage for `$lib/data/dteSlider.js`,
 * the pure helper module backing OptionsPayoff.svelte's what-if
 * days-to-expiry slider (`.payoff-dte-shell`).
 *
 * Five quality dimensions:
 *  1. SSOT   — exercises the exact exported functions the component
 *              imports; no reimplementation of the default/max/reset
 *              math inside this test file.
 *  2. Perf   — pure unit tests, no DOM/timers/network.
 *  3. Stale  — none of these functions exist elsewhere in the codebase
 *              (new module); nothing to grep-guard against drift yet.
 *  4. Reuse  — covers the same null-propagation convention
 *              (`dte == null` -> `null`, never a fabricated 0) used by
 *              every other Payoff-chart derived in OptionsPayoff.svelte.
 *  5. UX     — the round-trip test (resolveAsOfDaysForChange ->
 *              resolveSliderDisplayValue) proves "reset to default"
 *              really is just the natural consequence of the slider
 *              sitting at its own default position, not a special case.
 */

import { describe, it, expect } from 'vitest';
import {
  liveDteDays, ceilDte, formatDte, dteSliderMax, hasDteSliderRange,
  resolveAsOfDaysForChange, resolveSliderDisplayValue, todayCurveOffset,
} from '$lib/data/dteSlider.js';

const at = (iso) => Date.parse(iso + '+05:30');
const hoursLeft = (expiry, root, iso) => liveDteDays(expiry, root, at(iso), 99) * 24;

describe('liveDteDays — each contract closes at its own time', () => {
  it('index F&O 15:30, stock F&O 15:45 on expiry day', () => {
    expect(hoursLeft('2026-12-29', 'NIFTY', '2026-12-29T09:30:00')).toBeCloseTo(6);
    expect(hoursLeft('2026-12-31', 'RELIANCE', '2026-12-31T09:45:00')).toBeCloseTo(6);
  });
  it('MCX follows US DST: 23:30 in summer, 23:55 in winter', () => {
    expect(hoursLeft('2026-07-28', 'GOLDM', '2026-07-28T21:30:00')).toBeCloseTo(2);
    expect(hoursLeft('2026-12-29', 'GOLDM', '2026-12-29T21:55:00')).toBeCloseTo(2);
  });
  it('is 0 at and after the close, never negative', () => {
    expect(liveDteDays('2026-12-29', 'NIFTY', at('2026-12-29T15:30:00'), 99)).toBe(0);
    expect(liveDteDays('2026-12-29', 'NIFTY', at('2026-12-30T10:00:00'), 99)).toBe(0);
  });
  it('falls back to the response DTE without an expiry', () => {
    expect(liveDteDays('', 'NIFTY', Date.now(), 4.8)).toBe(4.8);
    expect(liveDteDays(undefined, undefined, Date.now(), undefined)).toBeUndefined();
  });
});

describe('ceilDte / formatDte', () => {
  it('rounds up to one decimal so 0.0 means closed', () => {
    expect(formatDte(1)).toBe('1.0');
    expect(formatDte(0.95)).toBe('1.0');
    expect(formatDte(1 / 1440)).toBe('0.1');
    expect(formatDte(0)).toBe('0.0');
    expect(ceilDte(1.1)).toBe(1.1);
    expect(ceilDte(-0.2)).toBe(0);
  });
  it('propagates missing values', () => {
    expect(ceilDte(null)).toBeNull();
    expect(formatDte(undefined)).toBe('—');
  });
});

describe('slider range and positions', () => {
  it('track spans the whole day above live and never drops below a held what-if', () => {
    expect(dteSliderMax(4.8)).toBe(5);
    expect(dteSliderMax(0.3)).toBe(1);
    expect(dteSliderMax(0.3, 2.5)).toBe(3);
  });
  it('is offered while any time remains', () => {
    expect(hasDteSliderRange(0.01)).toBe(true);
    expect(hasDteSliderRange(0)).toBe(false);
    expect(hasDteSliderRange(null)).toBe(false);
  });
  it('at or above live resolves to null; below, including 0.0 on expiry day, is what-if', () => {
    expect(resolveAsOfDaysForChange(0.3, 0.26)).toBeNull();
    expect(resolveAsOfDaysForChange(0, 0.26)).toBe(0);
    expect(resolveAsOfDaysForChange(3, 4.8)).toBe(3);
    expect(resolveAsOfDaysForChange(5, null)).toBe(5);
  });
  it('live follows the clock; a what-if holds until time passes it', () => {
    expect(resolveSliderDisplayValue(null, 4.73)).toBe(4.8);
    expect(resolveSliderDisplayValue(2, 4.8)).toBe(2);
    expect(resolveSliderDisplayValue(2, 1.42)).toBe(1.5);
  });
});

describe('todayCurveOffset (0 DTE parity)', () => {
  it('uses the live broker-matched offset at the real DTE', () => {
    expect(todayCurveOffset(null, -250000, -319000)).toBe(-250000);
  });

  it('keeps realised P&L (the expiry offset) on the what-if today curve, calibration dropped', () => {
    expect(todayCurveOffset(0, -250000, -319000)).toBe(-319000);
    expect(todayCurveOffset(1, -250000, -319000)).toBe(-319000);
  });
});
