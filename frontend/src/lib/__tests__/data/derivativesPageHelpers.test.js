import { describe, it, expect, vi } from 'vitest';
import { MCX_UNDERLYINGS, sumHintKeydown, downloadBlob } from '$lib/data/derivativesPageHelpers.js';

describe('derivativesPageHelpers', () => {
  it('MCX set holds commodity roots', () => {
    expect(MCX_UNDERLYINGS.has('GOLDM')).toBe(true);
    expect(MCX_UNDERLYINGS.has('NIFTY')).toBe(false);
  });
  it('sumHintKeydown fires on Enter/Space only', () => {
    const fn = vi.fn();
    const pd = vi.fn();
    sumHintKeydown(/** @type {any} */ ({ key: 'Enter', preventDefault: pd }), fn);
    sumHintKeydown(/** @type {any} */ ({ key: ' ', preventDefault: pd }), fn);
    sumHintKeydown(/** @type {any} */ ({ key: 'a', preventDefault: pd }), fn);
    expect(fn).toHaveBeenCalledTimes(2);
    expect(pd).toHaveBeenCalledTimes(2);
  });
  it('downloadBlob clicks an anchor and revokes later', () => {
    vi.useFakeTimers();
    const click = vi.fn();
    const a = { click, remove: vi.fn() };
    vi.stubGlobal('document', { createElement: () => a, body: { appendChild: vi.fn() } });
    URL.createObjectURL = vi.fn(() => 'blob:x');
    URL.revokeObjectURL = vi.fn();
    downloadBlob(new Blob(['x']), 'f.mp4');
    expect(a.download).toBe('f.mp4');
    expect(click).toHaveBeenCalled();
    expect(URL.revokeObjectURL).not.toHaveBeenCalled();
    vi.advanceTimersByTime(60_000);
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:x');
    vi.unstubAllGlobals(); vi.useRealTimers();
  });
});
