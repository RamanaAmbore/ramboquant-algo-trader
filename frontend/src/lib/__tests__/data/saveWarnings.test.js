import { describe, it, expect, vi, beforeEach } from 'vitest';

const warning = vi.fn();
vi.mock('$lib/data/toastStore.svelte.js', () => ({ toast: { warning: (...a) => warning(...a) } }));
import { surfaceWarnings } from '$lib/data/saveWarnings.js';

describe('surfaceWarnings (GAP-71)', () => {
  beforeEach(() => warning.mockClear());

  it('toasts every warning and returns the response unchanged', () => {
    const resp = { detail: 'ok', warnings: ['a passed', 'b passed'] };
    expect(surfaceWarnings(resp)).toBe(resp);
    expect(warning).toHaveBeenCalledTimes(2);
    expect(warning).toHaveBeenCalledWith('a passed');
  });

  it('is silent without warnings and tolerates null / odd shapes', () => {
    expect(surfaceWarnings({ detail: 'ok' })).toEqual({ detail: 'ok' });
    expect(surfaceWarnings(null)).toBeNull();
    surfaceWarnings({ warnings: 'not an array' });
    surfaceWarnings({ warnings: [''] });
    expect(warning).not.toHaveBeenCalled();
  });
});
