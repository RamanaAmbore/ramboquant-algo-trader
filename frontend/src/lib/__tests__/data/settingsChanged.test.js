/** #147: the shared performance socket publishes `settings_changed` to `settingsChanged`. */
import { describe, it, expect, vi } from 'vitest';

let cb = null;
vi.mock('$lib/ws', () => ({
  createPerformanceSocket: (fn) => { cb = fn; return () => { cb = null; }; },
}));

import { get } from 'svelte/store';
import { bookChanged, settingsChanged, startBookChangedBus } from '../../data/bookChanged.js';

describe('settings_changed frames', () => {
  it('publishes the keys, one new value per frame, without bumping the book', () => {
    startBookChangedBus();
    bookChanged.set(0);
    cb({ event: 'settings_changed', keys: ['polling.slow_ms'] });
    const first = get(settingsChanged);
    cb({ event: 'settings_changed', keys: ['polling.slow_ms'] });
    expect(first.keys).toEqual(['polling.slow_ms']);
    expect(get(settingsChanged).n).toBe(first.n + 1);
    expect(get(bookChanged)).toBe(0);
  });
});
