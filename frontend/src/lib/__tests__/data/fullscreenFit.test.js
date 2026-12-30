// @ts-nocheck - reads the source tree with node APIs
import { describe, it, expect, beforeAll, beforeEach, afterAll, vi } from 'vitest';
import { readFileSync, readdirSync } from 'node:fs';
import path from 'node:path';
import {
  fitColumnsWhileFullscreen, stretchedRowHeights, stretchRowsWhileFullscreen,
} from '$lib/data/fullscreenFit.js';

beforeAll(() => {
  vi.stubGlobal('requestAnimationFrame', (fn) => { fn(); return 1; });
  vi.stubGlobal('cancelAnimationFrame', () => {});
});
afterAll(() => vi.unstubAllGlobals());

const store = new Map();
beforeAll(() => vi.stubGlobal('localStorage', {
  getItem: (k) => store.get(k) ?? null,
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
}));
beforeEach(() => store.clear());

function fakeApi(room = 800) {
  const defs = { icon: { width: 28 }, sym: { width: 100 }, ltp: { width: 70 } };
  const state = Object.entries(defs).map(([colId, d]) => ({ colId, width: d.width }));
  state[1].sort = 'asc';
  const listeners = {};
  const cols = state.map((st) => ({
    getColId: () => st.colId,
    getColDef: () => defs[st.colId],
    getPinned: () => null,
    getActualWidth: () => st.width,
  }));
  const api = {
    fits: [],
    listeners,
    state,
    getColumn: (id) => cols.find((c) => c.getColId() === id) ?? null,
    getColumns: () => cols,
    getAllDisplayedColumns: () => cols,
    applyColumnState: ({ state: next }) => {
      for (const n of next) Object.assign(state.find((s) => s.colId === n.colId), n);
    },
    sizeColumnsToFit: ({ columnLimits }) => {
      api.fits.push(columnLimits);
      for (const s of state) s.width = Math.min(s.width * 3, columnLimits.find((l) => l.key === s.colId)?.maxWidth ?? Infinity);
    },
    addEventListener: (e, f) => { listeners[e] = f; },
    removeEventListener: (e) => { delete listeners[e]; },
    isDestroyed: () => false,
  };
  const el = /** @type {any} */ ({ dataset: { colw: 'g' }, clientWidth: room, querySelector: () => ({ clientWidth: room }) });
  return { api, el };
}
const widths = (api) => api.state.map((s) => s.width);

describe('fitColumnsWhileFullscreen', () => {
  it('stretches underfilled columns, not icon columns, and restores defaults keeping sort', () => {
    const { api, el } = fakeApi(800);
    const restore = fitColumnsWhileFullscreen(api, el);
    expect(widths(api)).toEqual([28, 300, 210]);
    api.listeners.gridSizeChanged();
    expect(widths(api), 'a resize refits from the base widths, not cumulatively').toEqual([28, 300, 210]);
    restore();
    expect(widths(api)).toEqual([28, 100, 70]);
    expect(api.state[1].sort).toBe('asc');
    expect(api.listeners.gridSizeChanged).toBeUndefined();
  });

  it('holds a user-sized column and restores it on exit', () => {
    store.set('rbq.colw.g', '{"sym":150}');
    const { api, el } = fakeApi(800);
    const restore = fitColumnsWhileFullscreen(api, el);
    expect(widths(api)).toEqual([28, 150, 210]);
    restore();
    expect(widths(api)).toEqual([28, 150, 70]);
  });

  it('leaves columns alone when they already overflow', () => {
    const { api, el } = fakeApi(150);
    fitColumnsWhileFullscreen(api, el)();
    expect(api.fits).toEqual([]);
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

describe('stretchedRowHeights', () => {
  it('shares the room between few rows, spreading the remainder', () => {
    expect(stretchedRowHeights(3, 26, 302)).toEqual([101, 101, 100]);
    expect(stretchedRowHeights(1, 26, 600)).toEqual([600]);
  });
  it('leaves base heights when rows fill the room or there are none', () => {
    expect(stretchedRowHeights(40, 26, 600)).toBeNull();
    expect(stretchedRowHeights(0, 26, 600)).toBeNull();
    expect(stretchedRowHeights(2, 0, 600)).toBeNull();
  });
});

describe('stretchRowsWhileFullscreen', () => {
  const setup = (layout) => {
    const nodes = [0, 1].map(() => ({ rowHeight: 26, setRowHeight(h) { this.rowHeight = h; } }));
    let count = 2;
    const listeners = {};
    const options = { domLayout: layout, rowHeight: 26 };
    const api = {
      isDestroyed: () => false,
      getGridOption: (k) => options[k],
      setGridOption: (k, v) => { options[k] = v; },
      getDisplayedRowCount: () => count,
      getDisplayedRowAtIndex: (i) => nodes[i],
      addEventListener: (n, f) => { listeners[n] = f; },
      removeEventListener: (n) => { delete listeners[n]; },
      onRowHeightChanged: () => {},
      resetRowHeights: () => nodes.forEach((n) => { n.rowHeight = 26; }),
    };
    const classes = new Set();
    const el = {
      querySelector: () => ({ clientHeight: 400 }),
      classList: { add: (c) => classes.add(c), remove: (c) => classes.delete(c), contains: (c) => classes.has(c) },
      style: { getPropertyValue: () => '', setProperty: () => {}, removeProperty: () => {} },
    };
    return { api, el, nodes, options, listeners, setCount: (n) => { count = n; } };
  };
  // The node environment has no animation frames.
  beforeEach(() => {
    vi.stubGlobal('requestAnimationFrame', (f) => setTimeout(f, 0));
    vi.stubGlobal('cancelAnimationFrame', (id) => clearTimeout(id));
  });
  const frame = () => new Promise((r) => setTimeout(r, 1));

  it('grows rows and restores rows and layout', async () => {
    const t = setup('autoHeight');
    const undo = stretchRowsWhileFullscreen(t.api, t.el);
    await frame();
    expect(t.options.domLayout).toBe('normal');
    expect(t.nodes.map((n) => n.rowHeight)).toEqual([200, 200]);
    expect(t.el.classList.contains('fs-rows-tall')).toBe(true);
    undo();
    expect(t.nodes.map((n) => n.rowHeight)).toEqual([26, 26]);
    expect(t.options.domLayout).toBe('autoHeight');
    expect(t.el.classList.contains('fs-rows-tall')).toBe(false);
    expect(t.listeners).toEqual({});
  });

  it('goes back to base heights when a refresh brings many rows', async () => {
    const t = setup('normal');
    stretchRowsWhileFullscreen(t.api, t.el);
    await frame();
    t.setCount(100);
    t.listeners.modelUpdated();
    await frame();
    expect(t.nodes[0].rowHeight).toBe(26);
  });
});
