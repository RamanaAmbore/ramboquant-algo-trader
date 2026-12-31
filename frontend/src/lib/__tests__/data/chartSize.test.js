import { describe, it, expect, afterEach, vi } from 'vitest';
import { chartSize, fitLabels, labelWidth } from '$lib/actions/chartSize.js';

describe('fitLabels', () => {
  it('keeps every label when there is room', () => {
    expect(fitLabels([{ x: 0, w: 30 }, { x: 100, w: 30 }])).toEqual([true, true]);
  });
  it('drops the lower-ranked of two overlapping labels', () => {
    expect(fitLabels([{ x: 100, w: 40, rank: 1 }, { x: 120, w: 40, rank: 0 }])).toEqual([false, true]);
  });
  it('honours the text anchor', () => {
    expect(fitLabels([{ x: 0, w: 40, anchor: 'start' }, { x: 80, w: 40, anchor: 'end' }])).toEqual([true, false]);
    expect(fitLabels([{ x: 0, w: 40, anchor: 'start' }, { x: 90, w: 40, anchor: 'end' }])).toEqual([true, true]);
  });
  it('widens with text length and size', () => {
    expect(labelWidth('25,000', 10)).toBeCloseTo(37.2);
  });
});

describe('chartSize', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('reports each new non-empty box once and disconnects on destroy', () => {
    let emit = /** @type {(w: number, h: number) => void} */ (() => {});
    const disconnect = vi.fn();
    vi.stubGlobal('ResizeObserver', class {
      constructor(cb) { emit = (width, height) => cb([{ contentRect: { width, height } }]); }
      observe() {}
      disconnect() { disconnect(); }
    });
    const onSize = vi.fn();
    const action = chartSize(/** @type {any} */ ({}), onSize);
    emit(0, 0);        // hidden tab
    emit(300.004, 200);
    emit(300, 200);    // unchanged
    emit(600, 200);
    expect(onSize.mock.calls).toEqual([[300, 200], [600, 200]]);
    action.destroy();
    expect(disconnect).toHaveBeenCalled();
  });

  it('does nothing without ResizeObserver', () => {
    vi.stubGlobal('ResizeObserver', undefined);
    expect(chartSize(/** @type {any} */ ({}), vi.fn())).toEqual({});
  });
});
