/**
 * Full screen fit, shared by every ag-Grid shown in a full-screen card.
 *
 * The grid box is sized by CSS (`.fs-fill` in app.css). Columns and rows are
 * not: ag-Grid lays them out in pixels, so a large screen left empty bands.
 * While the card is full screen, columns stretch when they underfill the grid
 * (never ones the user sized) and rows grow to share the height when they
 * underfill it. Leaving full screen puts both back.
 */
import { gridApiFor, loadWidths, restoreColumnWidths } from './columnWidths.js';

/** Columns this narrow or narrower are icon columns and are not stretched. */
export const ICON_COL_MAX = 48;

/**
 * @param {any} api - ag-Grid api
 * @param {HTMLElement | null | undefined} el - the grid's container
 * @returns {() => void} restore
 */
export function fitColumnsWhileFullscreen(api, el) {
  if (!api || !el) return () => {};

  const fit = () => {
    if (api.isDestroyed()) return;
    const room = el.querySelector('.ag-body-viewport')?.clientWidth ?? 0;
    if (!room) return; // hidden tab
    restoreColumnWidths(api, el);
    const shown = api.getAllDisplayedColumns();
    if (room <= shown.reduce((sum, c) => sum + c.getActualWidth(), 0) + 4) return;
    const stored = el.dataset?.colw ? loadWidths(el.dataset.colw) : {};
    const columnLimits = [];
    for (const c of shown) {
      const key = c.getColId();
      const width = c.getActualWidth();
      if (stored[key]) columnLimits.push({ key, minWidth: width, maxWidth: width });
      else if (width <= ICON_COL_MAX) columnLimits.push({ key, maxWidth: width });
    }
    api.sizeColumnsToFit({ columnLimits });
  };
  api.addEventListener('gridSizeChanged', fit);
  const frame = requestAnimationFrame(fit);

  return () => {
    cancelAnimationFrame(frame);
    if (api.isDestroyed()) return;
    api.removeEventListener('gridSizeChanged', fit);
    restoreColumnWidths(api, el);
  };
}

/**
 * Row heights that share `room` px between `count` rows, or null when the rows
 * already fill it (they then keep the base height and scroll).
 * @param {number} count @param {number} base @param {number} room
 */
export function stretchedRowHeights(count, base, room) {
  if (count <= 0 || base <= 0 || count * base >= room) return null;
  const each = Math.floor(room / count);
  const extra = room - each * count;
  return Array.from({ length: count }, (_, i) => each + (i < extra ? 1 : 0));
}

/**
 * @param {any} api - ag-Grid api
 * @param {HTMLElement} el - the grid's container
 * @returns {() => void} restore
 */
export function stretchRowsWhileFullscreen(api, el) {
  if (!api || !el) return () => {};
  const layout = api.getGridOption('domLayout');
  // An auto-height grid is as tall as its rows; it takes the card's height instead.
  if (layout === 'autoHeight') api.setGridOption('domLayout', 'normal');
  let frame = 0;
  let applied = false;

  const reset = () => {
    applied = false;
    el.classList.remove('fs-rows-tall');
    el.style.removeProperty('--fs-row-h');
    api.resetRowHeights();
  };
  const apply = () => {
    frame = 0;
    if (api.isDestroyed()) return;
    const room = el.querySelector('.ag-body-viewport')?.clientHeight ?? 0;
    if (!room) return; // hidden tab
    const base = api.getGridOption('rowHeight') || parseFloat(el.style.getPropertyValue('--ag-row-height')) || 26;
    const count = api.getDisplayedRowCount();
    const heights = stretchedRowHeights(count, base, room);
    if (!heights) { if (applied) reset(); return; }
    let changed = false;
    heights.forEach((h, i) => {
      const node = api.getDisplayedRowAtIndex(i);
      if (node && node.rowHeight !== h) { node.setRowHeight(h); changed = true; }
    });
    applied = true;
    el.classList.add('fs-rows-tall');
    el.style.setProperty('--fs-row-h', `${heights[heights.length - 1]}px`);
    if (changed) api.onRowHeightChanged();
  };
  const schedule = () => { frame ||= requestAnimationFrame(apply); };
  api.addEventListener('modelUpdated', schedule);
  api.addEventListener('gridSizeChanged', schedule);
  schedule();

  return () => {
    cancelAnimationFrame(frame);
    if (api.isDestroyed()) return;
    api.removeEventListener('modelUpdated', schedule);
    api.removeEventListener('gridSizeChanged', schedule);
    reset();
    if (layout === 'autoHeight') api.setGridOption('domLayout', 'autoHeight');
  };
}

/**
 * Fits every grid inside a full-screen card, including ones mounted later.
 * @param {Element | null | undefined} card
 * @returns {() => void} restore
 */
export function fitCardWhileFullscreen(card) {
  if (!card) return () => {};
  const live = new Map();
  const sync = () => {
    for (const el of /** @type {NodeListOf<HTMLElement>} */ (card.querySelectorAll('[class*="ag-theme"]'))) {
      const api = gridApiFor(el);
      if (!api || api.isDestroyed() || live.get(el)?.api === api) continue;
      live.get(el)?.undo();
      const columns = fitColumnsWhileFullscreen(api, el);
      const rows = stretchRowsWhileFullscreen(api, el);
      live.set(el, { api, undo: () => { rows(); columns(); } });
    }
  };
  const observer = new MutationObserver(sync);
  observer.observe(card, { childList: true, subtree: true });
  sync();
  return () => {
    observer.disconnect();
    for (const { undo } of live.values()) undo();
    live.clear();
  };
}

/**
 * Svelte action for a two-column `.fs-rows` list: keeps `--fs-half` (rows per
 * column) so the first column fills before the second.
 * @param {HTMLElement} node
 */
export function halfRows(node) {
  const set = () => node.style.setProperty('--fs-half', String(Math.max(1, Math.ceil(node.childElementCount / 2))));
  const observer = new MutationObserver(set);
  observer.observe(node, { childList: true });
  set();
  return { destroy: () => observer.disconnect() };
}
