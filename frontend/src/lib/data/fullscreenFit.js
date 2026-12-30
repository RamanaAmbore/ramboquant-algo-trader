/**
 * Full screen column fit, shared by every ag-Grid shown in a full-screen card.
 *
 * Height is handled by CSS (`.fs-fill` in app.css). Width is not: ag-Grid sizes
 * columns in pixels, so a wide screen left an empty band to the right. While
 * the card is full screen this stretches the columns when they underfill the
 * grid; the returned function puts back the user's stored widths, else the
 * defaults (`columnWidths.js`). Columns the user sized are never stretched.
 */
import { loadWidths, restoreColumnWidths } from './columnWidths.js';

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
