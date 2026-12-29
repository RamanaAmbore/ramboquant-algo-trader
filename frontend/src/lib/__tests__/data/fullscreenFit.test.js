// @ts-nocheck - reads the source tree with node APIs
import { describe, it, expect, beforeAll, afterAll, vi } from 'vitest';
import { readFileSync, readdirSync } from 'node:fs';
import path from 'node:path';
import { uncapWidths, fitColumnsWhileFullscreen } from '$lib/data/fullscreenFit.js';

beforeAll(() => {
  vi.stubGlobal('requestAnimationFrame', (fn) => { fn(); return 1; });
  vi.stubGlobal('cancelAnimationFrame', () => {});
});
afterAll(() => vi.unstubAllGlobals());

const DEFS = [
  { colId: 'icon', width: 28, maxWidth: 28 },
  { colId: 'sym', width: 100, maxWidth: 110 },
  { headerName: 'g', children: [{ colId: 'ltp', width: 70, maxWidth: 96 }] },
];

function fakeApi(room = 800) {
  let defs = DEFS;
  let state = [{ colId: 'icon', width: 28 }, { colId: 'sym', width: 100, sort: 'asc' }, { colId: 'ltp', width: 70 }];
  const listeners = {};
  const api = {
    fits: 0,
    listeners,
    getGridOption: () => defs,
    setGridOption: (_k, v) => { defs = v; },
    getColumnState: () => state.map((s) => ({ ...s })),
    applyColumnState: ({ state: next }) => {
      state = state.map((s) => ({ ...s, ...next.find((n) => n.colId === s.colId) }));
    },
    getAllDisplayedColumns: () => state.map((s) => ({ getActualWidth: () => s.width })),
    sizeColumnsToFit: () => { api.fits += 1; state = state.map((s) => ({ ...s, width: s.width * 3 })); },
    addEventListener: (e, f) => { listeners[e] = f; },
    removeEventListener: (e) => { delete listeners[e]; },
    isDestroyed: () => false,
    defs: () => defs,
  };
  const el = /** @type {any} */ ({ querySelector: () => ({ clientWidth: room }) });
  return { api, el };
}

describe('uncapWidths', () => {
  it('drops maxWidth except on icon columns, including inside groups', () => {
    const out = uncapWidths(DEFS);
    expect(out[0].maxWidth).toBe(28);
    expect(out[1]).not.toHaveProperty('maxWidth');
    expect(out[2].children[0]).not.toHaveProperty('maxWidth');
    expect(DEFS[1].maxWidth).toBe(110);
  });
});

describe('fitColumnsWhileFullscreen', () => {
  it('stretches underfilled columns and restores definitions, widths and keeps sort', () => {
    const { api, el } = fakeApi(800);
    const restore = fitColumnsWhileFullscreen(api, el);
    expect(api.fits).toBe(1);
    expect(api.defs()[1]).not.toHaveProperty('maxWidth');
    api.listeners.gridSizeChanged();
    expect(api.getColumnState()[1].width, 'a resize refits from the saved widths, not cumulatively').toBe(300);
    restore();
    expect(api.defs()).toBe(DEFS);
    expect(api.getColumnState().map((s) => s.width)).toEqual([28, 100, 70]);
    expect(api.getColumnState()[1].sort).toBe('asc');
    expect(api.listeners.gridSizeChanged).toBeUndefined();
  });

  it('leaves columns alone when they already overflow', () => {
    const { api, el } = fakeApi(150);
    fitColumnsWhileFullscreen(api, el)();
    expect(api.fits).toBe(0);
  });

  it('does nothing without a grid', () => {
    expect(() => fitColumnsWhileFullscreen(undefined, null)()).not.toThrow();
  });
});

describe('full-screen sizing is implemented by the shared classes', () => {
  const SRC = path.resolve(__dirname, '../../..');
  const files = readdirSync(SRC, { recursive: true })
    .map(String)
    .filter((f) => f.endsWith('.svelte'))
    .map((f) => ({ f, src: readFileSync(path.join(SRC, f), 'utf8').replace(/<!--[\s\S]*?-->|\/\*[\s\S]*?\*\//g, '') }));

  it('every full-screen card marks its content with fs-fill, fs-pass or a shared card component', () => {
    // McpChat keeps its own rules (phone keyboard); the /orders section only wraps OrderBook.
    const SPECIAL = ['lib/McpChat.svelte', 'routes/(algo)/orders/+page.svelte'];
    const cards = files.filter(({ src }) => src.includes('class:fs-card-on='));
    expect(cards.length).toBeGreaterThan(5);
    const bare = cards
      .filter(({ f, src }) => !SPECIAL.includes(f.split(path.sep).join('/'))
        && !/\bfs-(fill|pass)\b|<PriceChart\b/.test(src))
      .map(({ f }) => f);
    expect(bare).toEqual([]);
  });

  it('no component sizes content from the viewport height in full screen', () => {
    const offenders = files.filter(({ src }) =>
      /fs-card-on[^{}]*\{[^}]*(?<![-\w])(min-|max-)?height:\s*calc\(100d?vh/.test(src)).map(({ f }) => f);
    expect(offenders).toEqual([]);
  });
});
