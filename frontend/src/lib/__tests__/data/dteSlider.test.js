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
  defaultDteSliderValue,
  dteSliderMax,
  hasDteSliderRange,
  resolveAsOfDaysForChange,
  resolveSliderDisplayValue,
  todayCurveOffset,
} from '$lib/data/dteSlider.js';

describe('defaultDteSliderValue', () => {
  it('rounds a fractional DTE to the nearest whole day', () => {
    expect(defaultDteSliderValue(4.8)).toBe(5);
    expect(defaultDteSliderValue(4.2)).toBe(4);
    expect(defaultDteSliderValue(4.5)).toBe(5); // Math.round ties up
  });

  it('clamps negative/zero-ish DTE to 0, never negative', () => {
    expect(defaultDteSliderValue(0)).toBe(0);
    expect(defaultDteSliderValue(0.3)).toBe(0);
    expect(defaultDteSliderValue(-0.2)).toBe(0);
  });

  it('propagates null/undefined/NaN as null, never a fabricated 0', () => {
    expect(defaultDteSliderValue(null)).toBeNull();
    expect(defaultDteSliderValue(undefined)).toBeNull();
    expect(defaultDteSliderValue(NaN)).toBeNull();
  });
});

describe('dteSliderMax', () => {
  it('ceils a fractional DTE so the rounded default is always reachable', () => {
    expect(dteSliderMax(4.2)).toBe(5);
    expect(dteSliderMax(4.8)).toBe(5);
    expect(dteSliderMax(5)).toBe(5);
  });

  it('clamps to 0, never negative', () => {
    expect(dteSliderMax(0)).toBe(0);
    expect(dteSliderMax(-1)).toBe(0);
  });

  it('propagates null/undefined/NaN as null', () => {
    expect(dteSliderMax(null)).toBeNull();
    expect(dteSliderMax(undefined)).toBeNull();
    expect(dteSliderMax(NaN)).toBeNull();
  });
});

describe('hasDteSliderRange', () => {
  it('is true once at least one whole day of range exists', () => {
    expect(hasDteSliderRange(1)).toBe(true);
    expect(hasDteSliderRange(0.1)).toBe(true); // ceils to 1
    expect(hasDteSliderRange(5.3)).toBe(true);
  });

  it('is false on a sub-day / expired DTE or missing data', () => {
    expect(hasDteSliderRange(0)).toBe(false);
    expect(hasDteSliderRange(null)).toBe(false);
    expect(hasDteSliderRange(undefined)).toBe(false);
  });
});

describe('resolveAsOfDaysForChange', () => {
  it('returns null (real-DTE no-op) when the value equals the default', () => {
    // dte=4.8 -> default 5
    expect(resolveAsOfDaysForChange(5, 4.8)).toBeNull();
  });

  it('returns the raw value for any non-default position, including 0', () => {
    expect(resolveAsOfDaysForChange(0, 4.8)).toBe(0);
    expect(resolveAsOfDaysForChange(3, 4.8)).toBe(3);
  });

  it('never resolves to null on a missing dte (default is unknowable)', () => {
    expect(resolveAsOfDaysForChange(5, null)).toBe(5);
  });
});

describe('resolveSliderDisplayValue', () => {
  it('mirrors the committed asOfDays value when non-null', () => {
    expect(resolveSliderDisplayValue(3, 4.8)).toBe(3);
    expect(resolveSliderDisplayValue(0, 4.8)).toBe(0);
  });

  it('falls back to the rounded dte default when asOfDays is null', () => {
    expect(resolveSliderDisplayValue(null, 4.8)).toBe(5);
  });

  it('falls back to 0 when both asOfDays and dte are unavailable', () => {
    expect(resolveSliderDisplayValue(null, null)).toBe(0);
  });
});

describe('round trip — reset is a consequence of equality, not a special case', () => {
  it('moving the slider back to the default resolves to the same display value as the original default', () => {
    const dte = 6.4; // default 6
    const def = defaultDteSliderValue(dte);
    // Operator drags away, then back to the default position.
    const requestAtDefault = resolveAsOfDaysForChange(def, dte);
    expect(requestAtDefault).toBeNull();
    // Parent stores whatever it was told (null) and feeds it back down.
    expect(resolveSliderDisplayValue(requestAtDefault, dte)).toBe(def);
  });

  it('moving to 0 is NOT treated as a reset unless 0 is the real default', () => {
    const dte = 6.4; // default 6, 0 is a genuine what-if position
    const request = resolveAsOfDaysForChange(0, dte);
    expect(request).toBe(0);
    expect(resolveSliderDisplayValue(request, dte)).toBe(0);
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
