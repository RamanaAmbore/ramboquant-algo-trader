/**
 * Full screen column fit, shared by every ag-Grid shown in a full-screen card.
 *
 * Height is handled by CSS (`.fs-fill` in app.css). Width is not: ag-Grid sizes
 * columns in pixels and most carry a `maxWidth`, so a wide screen left an empty
 * band to the right. While the card is full screen this lifts the caps and
 * stretches the columns when they underfill the grid; the returned function
 * puts the previous definitions and widths back. Sort and order are kept.
 */

/** Columns capped at or below this are icon columns and keep their cap. */
export const ICON_COL_MAX = 48;

/** Column definitions without `maxWidth` (except icon columns). */
export function uncapWidths(defs) {
  return defs.map((d) => {
    if (d.children) return { ...d, children: uncapWidths(d.children) };
    if (!(d.maxWidth > ICON_COL_MAX)) return d;
    const { maxWidth: _cap, ...rest } = d;
    return rest;
  });
}

/**
 * @param {any} api - ag-Grid api
 * @param {HTMLElement | null | undefined} el - the grid's container
 * @returns {() => void} restore
 */
export function fitColumnsWhileFullscreen(api, el) {
  const original = api && el && api.getGridOption('columnDefs');
  if (!original) return () => {};
  const widths = api.getColumnState().map(({ colId, width }) => ({ colId, width }));
  // A columnDefs update re-applies the defs' own width/sort, so re-apply the live state after it.
  const setDefs = (defs, state) => {
    api.setGridOption('columnDefs', defs);
    api.applyColumnState({ state, applyOrder: true });
  };
  setDefs(uncapWidths(original), api.getColumnState());

  const fit = () => {
    if (api.isDestroyed()) return;
    const room = el.querySelector('.ag-body-viewport')?.clientWidth ?? 0;
    if (!room) return; // hidden tab
    api.applyColumnState({ state: widths });
    const used = api.getAllDisplayedColumns().reduce((sum, c) => sum + c.getActualWidth(), 0);
    if (room > used + 4) api.sizeColumnsToFit();
  };
  api.addEventListener('gridSizeChanged', fit);
  const frame = requestAnimationFrame(fit);

  return () => {
    cancelAnimationFrame(frame);
    if (api.isDestroyed()) return;
    api.removeEventListener('gridSizeChanged', fit);
    const saved = new Map(widths.map((w) => [w.colId, w.width]));
    setDefs(original, api.getColumnState().map((s) => ({ ...s, width: saved.get(s.colId) ?? s.width })));
  };
}
