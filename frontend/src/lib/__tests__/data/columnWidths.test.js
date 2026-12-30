// @ts-nocheck
import { describe, it, expect, beforeEach } from 'vitest';
import { readFileSync, readdirSync, statSync } from 'node:fs';
import { join } from 'node:path';
import {
  loadWidths, saveWidth, removeWidth, clearWidths, clampWidth, pinnedMax, headerKey,
  liftMaxWidth, attachColumnWidths, resetColumnWidthsWithin, MIN_COL_W, MAX_COL_W,
} from '$lib/data/columnWidths.js';

const store = new Map();
globalThis.localStorage = /** @type {any} */ ({
  getItem: (k) => store.get(k) ?? null,
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: (k) => store.delete(k),
});

beforeEach(() => store.clear());

describe('width store', () => {
  it('stores only resized columns, per grid', () => {
    saveWidth('a', 'ltp', 90.6);
    saveWidth('b', 'qty', 50);
    expect(loadWidths('a')).toEqual({ ltp: 91 });
    expect(loadWidths('b')).toEqual({ qty: 50 });
    expect([...store.keys()]).toEqual(['rbq.colw.a', 'rbq.colw.b']);
  });
  it('remove and clear drop the key entirely', () => {
    saveWidth('a', 'ltp', 90);
    removeWidth('a', 'ltp');
    expect(store.size).toBe(0);
    saveWidth('a', 'ltp', 90);
    clearWidths('a');
    expect(store.size).toBe(0);
  });
  it('ignores corrupt or non-numeric entries', () => {
    store.set('rbq.colw.a', '{bad');
    expect(loadWidths('a')).toEqual({});
    store.set('rbq.colw.a', '{"x":"wide","y":-1,"z":40}');
    expect(loadWidths('a')).toEqual({ z: 40 });
  });
});

describe('helpers', () => {
  it('clamps to the allowed range', () => {
    expect(clampWidth(2)).toBe(MIN_COL_W);
    expect(clampWidth(5000)).toBe(MAX_COL_W);
    expect(clampWidth(500, pinnedMax(300))).toBe(186);
  });
  it('header keys ignore sort glyphs and spacing', () => {
    expect(headerKey('  Win %  \u25B2 ')).toBe('win %');
    expect(headerKey('Win % \u25BC')).toBe('win %');
  });
  it('pinned columns share one ceiling', () => {
    expect(pinnedMax(300)).toBeCloseTo(186);
    expect(pinnedMax(300, 100)).toBeCloseTo(86);
    expect(pinnedMax(300, 400)).toBe(56);
    expect(pinnedMax(0, 100)).toBe(MAX_COL_W);
  });
  it('lifts maxWidth on fixed columns only', () => {
    const [fixed, flex] = liftMaxWidth([{ width: 58, maxWidth: 72 }, { flex: 1, maxWidth: 90 }]);
    expect(fixed).toEqual({ width: 58 });
    expect(flex.maxWidth).toBe(90);
  });
});

describe('attachColumnWidths', () => {
  function fakeGrid() {
    const handlers = {};
    const applied = [];
    const cols = Object.fromEntries(['ltp', 'qty'].map((id) => [id, {
      getColId: () => id,
      getPinned: () => null,
      getColDef: () => (id === 'ltp' ? { width: 77 } : { width: 56, flex: 1 }),
      getActualWidth: () => 130,
    }]));
    const api = {
      addEventListener: (n, fn) => { handlers[n] = fn; },
      getColumn: (id) => cols[id] ?? null,
      applyColumnState: (s) => applied.push(s.state),
      isDestroyed: () => false,
    };
    const el = { dataset: { colw: 'g' }, clientWidth: 400, addEventListener() {}, removeEventListener() {}, matches: () => true, querySelectorAll: () => [] };
    return { api, el, handlers, applied, cols };
  }

  it('restores stored widths with flex cleared, and again after a columnDefs reset', () => {
    saveWidth('g', 'ltp', 140);
    saveWidth('g', 'gone', 99);
    const { api, el, handlers, applied } = fakeGrid();
    attachColumnWidths(api, /** @type {any} */ (el));
    expect(applied[0]).toEqual([{ colId: 'ltp', width: 140, flex: null }]);
    handlers.newColumnsLoaded();
    expect(applied).toHaveLength(2);
  });
  it('saves only a finished user drag', () => {
    const { api, el, handlers, cols } = fakeGrid();
    attachColumnWidths(api, /** @type {any} */ (el));
    handlers.columnResized({ finished: true, source: 'flex', columns: [cols.qty] });
    handlers.columnResized({ finished: false, source: 'uiColumnResized', columns: [cols.qty] });
    expect(loadWidths('g')).toEqual({});
    handlers.columnResized({ finished: true, source: 'uiColumnResized', columns: [cols.qty] });
    expect(loadWidths('g')).toEqual({ qty: 130 });
  });
  it('a click on the handle (width unchanged) stores nothing', () => {
    const { api, el, handlers, cols } = fakeGrid();
    const dom = {};
    el.addEventListener = (n, fn) => { dom[n] = fn; };
    attachColumnWidths(api, /** @type {any} */ (el));
    dom.pointerdown({ target: { closest: (s) => (s === '.ag-header-cell' ? { getAttribute: () => 'qty' } : {}) } });
    handlers.columnResized({ finished: true, source: 'uiColumnResized', columns: [cols.qty] });
    expect(loadWidths('g')).toEqual({});
  });
  it('"Default size" restores defaults and forgets the widths', () => {
    saveWidth('g', 'qty', 200);
    const { api, el, applied } = fakeGrid();
    attachColumnWidths(api, /** @type {any} */ (el));
    resetColumnWidthsWithin(/** @type {any} */ (el));
    expect(applied.at(-1)).toEqual([{ colId: 'qty', width: 56, flex: 1 }]);
    expect(loadWidths('g')).toEqual({});
  });
  it('does nothing without a data-colw id', () => {
    const { api, handlers } = fakeGrid();
    attachColumnWidths(api, /** @type {any} */ ({ dataset: {} }));
    expect(Object.keys(handlers)).toHaveLength(0);
  });
});

describe('every grid is wired', () => {
  const SRC = join(__dirname, '../../..');
  const walk = (d) => readdirSync(d).flatMap((n) => {
    const p = join(d, n);
    if (statSync(p).isDirectory()) return n === '__tests__' ? [] : walk(p);
    return /\.(svelte|js)$/.test(n) ? [p] : [];
  });
  const files = walk(SRC).map((p) => [p.slice(SRC.length + 1), readFileSync(p, 'utf8')]);

  it('every <table> with a header row carries data-colw', () => {
    const missing = files.filter(([p]) => p.endsWith('.svelte')).flatMap(([p, s]) =>
      [...s.matchAll(/^[ \t]*<table\b([^>]*)>([\s\S]*?)<\/table>/gm)]
        .filter((m) => m[2].includes('<thead') && !m[1].includes('data-colw='))
        .map(() => p));
    expect(missing).toEqual([]);
  });

  it('every ag-Grid container carries data-colw', () => {
    const missing = files.filter(([p]) => p.endsWith('.svelte')).flatMap(([p, s]) =>
      [...s.matchAll(/<div\b[^<]*?bind:this=\{[^<]*?ag-theme-quartz[^<]*?>/g)]
        .filter((m) => !m[0].includes('data-colw=')).map(() => p));
    expect(missing).toEqual([]);
  });

  // The dashboard winners/losers factory is never mounted (no element binds it).
  const EXEMPT = ['routes/(algo)/dashboard/+page.svelte'];
  it('every ag-Grid creation is followed by the width helper', () => {
    const missing = files.filter(([p, s]) => /\b_?createGrid\(\w/.test(s) && !EXEMPT.includes(p))
      .filter(([, s]) => !/attachColumnWidths\(|syncGridRowHeightVar\(\w+, \w+\)/.test(s))
      .map(([p]) => p);
    expect(missing).toEqual([]);
  });
});
