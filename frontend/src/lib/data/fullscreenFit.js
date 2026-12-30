/**
 * Full screen fit, shared by every ag-Grid shown in a full-screen card.
 *
 * The grid box is sized by CSS (`.fs-fill` in app.css). Columns are not:
 * ag-Grid lays them out in pixels, so a large screen left empty bands. While
 * the card is full screen, columns stretch when they underfill the grid (never
 * ones the user sized). Rows keep their height; the grid box fills the card.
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
 * An auto-height grid is only as tall as its rows; full screen switches it to
 * normal layout so the grid box takes the card's height. Rows keep their size.
 * @param {any} api - ag-Grid api
 * @returns {() => void} restore
 */
export function fillGridWhileFullscreen(api) {
  if (!api || api.getGridOption('domLayout') !== 'autoHeight') return () => {};
  api.setGridOption('domLayout', 'normal');
  return () => { if (!api.isDestroyed()) api.setGridOption('domLayout', 'autoHeight'); };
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
      const body = fillGridWhileFullscreen(api);
      live.set(el, { api, undo: () => { body(); columns(); } });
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
