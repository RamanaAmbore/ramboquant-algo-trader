/**
 * columnWidths.js — user-adjustable column widths, shared by every grid.
 *
 * A grid opts in with `data-colw="<id>"` on its container. ag-Grid instances
 * are wired by `attachColumnWidths()`; hand-rolled tables and CSS grids by
 * the `resizableColumns` action ($lib/actions/resizableColumns.js).
 * Only the columns the user resized are stored, per grid and column, under
 * `rbq.colw.<id>` (deliberately not `rbq.cache.*`, which expires).
 * See docs/reference/frontend-ui.md "Column widths".
 */

const PREFIX = 'rbq.colw.';
export const MIN_COL_W = 32;
export const MAX_COL_W = 900;

/** el -> () => void : restore that grid's default widths. */
const _resetters = new WeakMap();

/** @returns {Record<string, number>} */
export function loadWidths(id) {
  try {
    const raw = JSON.parse(localStorage.getItem(PREFIX + id) || '{}');
    if (!raw || typeof raw !== 'object') return {};
    return Object.fromEntries(Object.entries(raw).filter(([, w]) => Number.isFinite(w) && Number(w) > 0));
  } catch { return {}; }
}

function _write(id, map) {
  try {
    if (Object.keys(map).length) localStorage.setItem(PREFIX + id, JSON.stringify(map));
    else localStorage.removeItem(PREFIX + id);
  } catch { /* private mode / quota: widths stay in-session only */ }
}

export function saveWidth(id, key, width) {
  _write(id, { ...loadWidths(id), [key]: Math.round(width) });
}

export function removeWidth(id, key) {
  const map = loadWidths(id);
  delete map[key];
  _write(id, map);
}

export function clearWidths(id) { _write(id, {}); }

/** Clamp a width to [MIN_COL_W, max]; applied when used, never when stored. */
export function clampWidth(width, max = MAX_COL_W) {
  return Math.round(Math.min(Math.max(width, MIN_COL_W), Math.max(max, MIN_COL_W)));
}

export const MIN_PINNED_W = 56;

/**
 * Ceiling for a pinned column: all pinned columns together may take 62% of
 * the container, so the scrolling columns stay reachable on a phone.
 * @param {number} containerWidth
 * @param {number} [otherPinned] total width of the other pinned columns
 */
export function pinnedMax(containerWidth, otherPinned = 0) {
  return containerWidth > 0 ? Math.max(containerWidth * 0.62 - otherPinned, MIN_PINNED_W) : MAX_COL_W;
}

/** Stable column key from header text: sort glyphs and extra spaces removed. */
export function headerKey(text) {
  return String(text ?? '')
    .replace(/[\u25B2\u25BC\u25B4\u25BE\u2191\u2193\u2195\u21C5]/g, '')
    .trim().replace(/\s+/g, ' ').toLowerCase();
}

export function registerReset(el, fn) { _resetters.set(el, fn); }
export function unregisterReset(el) { _resetters.delete(el); }

/** Restore default widths on every grid inside `root` (card "Default size"). */
export function resetColumnWidthsWithin(root) {
  if (!root) return;
  const els = [...root.querySelectorAll('[data-colw]')];
  if (root.matches?.('[data-colw]')) els.push(root);
  for (const el of els) _resetters.get(el)?.();
}

/**
 * Drop `maxWidth` so a user can widen a column past its designed cap. Flex
 * columns keep it: there it also shapes the default layout.
 * @param {any[]} columnDefs
 */
export function liftMaxWidth(columnDefs) {
  return columnDefs.map((c) => {
    if (c.flex || c.maxWidth == null) return c;
    const { maxWidth, ...rest } = c;
    return rest;
  });
}

function defaultState(col) {
  const def = col.getColDef();
  return { colId: col.getColId(), width: def.width ?? def.initialWidth ?? 200, flex: def.flex ?? null };
}

function applyStored(api, el, id) {
  const state = [];
  for (const [colId, width] of Object.entries(loadWidths(id))) {
    const col = api.getColumn(colId);
    if (!col) continue;
    let max = MAX_COL_W;
    if (col.getPinned?.()) {
      const others = api.getColumns().filter((c) => c !== col && c.getPinned() && c.isVisible());
      max = pinnedMax(el.clientWidth, others.reduce((sum, c) => sum + c.getActualWidth(), 0));
    }
    state.push({ colId, width: clampWidth(width, max), flex: null });
  }
  if (state.length) api.applyColumnState({ state });
}

/** Put every column back to the user's stored width, else its default. */
export function restoreColumnWidths(api, el) {
  api.applyColumnState({ state: api.getColumns().map(defaultState) });
  if (el?.dataset?.colw) applyStored(api, el, el.dataset.colw);
}

/** Grid container -> ag-Grid api, so full screen can reach any grid from its card. */
const gridApis = new WeakMap();
/** @param {Element} el */
export const gridApiFor = (el) => gridApis.get(el);

/**
 * Persist + restore user column widths for one ag-Grid instance.
 * Data refreshes never touch widths; a columnDefs reset re-applies them.
 * @param {any} api - ag-Grid api returned by createGrid
 * @param {HTMLElement} el - container carrying data-colw
 * @returns {any} the same api
 */
export function attachColumnWidths(api, el) {
  if (el && api) gridApis.set(el, api);
  const id = el?.dataset?.colw;
  if (!id || !api?.addEventListener) return api;

  const apply = () => applyStored(api, el, id);
  const restore = (cols) => {
    if (!cols.length || api.isDestroyed?.()) return;
    api.applyColumnState({ state: cols.map(defaultState) });
  };

  // Width when the handle was pressed: an unchanged width is a click, not a drag.
  const pressed = new Map();
  const onPress = (ev) => {
    const target = /** @type {HTMLElement} */ (ev.target);
    if (!target.closest?.('.ag-header-cell-resize')) return;
    const colId = target.closest('.ag-header-cell')?.getAttribute('col-id');
    const col = colId ? api.getColumn(colId) : null;
    if (col) pressed.set(colId, col.getActualWidth());
  };
  el.addEventListener('pointerdown', onPress, true);

  api.addEventListener('columnResized', (e) => {
    if (!e.finished || e.source !== 'uiColumnResized') return;
    for (const col of e.columns ?? (e.column ? [e.column] : [])) {
      // ag-Grid delivers events late: a click on the handle (or the two of a
      // double-click) can arrive after the column is back to its default.
      if (pressed.get(col.getColId()) === col.getActualWidth()) continue;
      const { width, flex } = defaultState(col);
      if (col.getFlex?.() || (!flex && col.getActualWidth() === width)) removeWidth(id, col.getColId());
      else saveWidth(id, col.getColId(), col.getActualWidth());
    }
  });
  api.addEventListener('newColumnsLoaded', apply);

  // Double-click resets that column (ag-Grid's default would auto-size it).
  const onDblClick = (ev) => {
    const target = /** @type {HTMLElement} */ (ev.target);
    if (!target.closest?.('.ag-header-cell-resize')) return;
    ev.stopPropagation();
    ev.preventDefault();
    const colId = target.closest('.ag-header-cell')?.getAttribute('col-id');
    const col = colId ? api.getColumn(colId) : null;
    if (!col) return;
    removeWidth(id, colId);
    restore([col]);
  };
  el.addEventListener('dblclick', onDblClick, true);
  registerReset(el, () => {
    const cols = Object.keys(loadWidths(id)).map((c) => api.getColumn(c)).filter(Boolean);
    clearWidths(id);
    restore(cols);
  });
  api.addEventListener('gridPreDestroyed', () => {
    el.removeEventListener('dblclick', onDblClick, true);
    el.removeEventListener('pointerdown', onPress, true);
    unregisterReset(el);
  });
  apply();
  return api;
}
