/**
 * Column resizing for hand-rolled tables and CSS grids. ag-Grid has its own
 * path (attachColumnWidths); both share the store in $lib/data/columnWidths.
 *
 * - `<table data-colw="id">`: headers are the first thead row, keyed by
 *   `data-col` or header text.
 * - CSS grid `data-colw="id"`: headers are descendants with `data-col="k"`,
 *   and the stylesheet track is `var(--cw-k, <default track>)`.
 *
 * Drag the right edge of a header (mouse or touch); double-click resets.
 */
import {
  loadWidths, saveWidth, removeWidth, clearWidths, clampWidth, pinnedMax,
  headerKey, registerReset, unregisterReset, MAX_COL_W,
} from '$lib/data/columnWidths.js';

const HANDLE = 'colw-handle';

/** @param {HTMLElement} node */
export function resizableColumns(node) {
  const id = node.dataset.colw;
  if (!id) return { destroy() {} };
  const isTable = node.tagName === 'TABLE';
  let signature = '';
  let frame = 0;
  let dragging = false;

  const headers = () => /** @type {HTMLElement[]} */ (Array.from(node.querySelectorAll(
    isTable ? ':scope > thead > tr:first-child > th' : '[data-col]')));

  /** Keys for the current header cells; duplicates get a suffix. */
  function keyed() {
    const seen = new Map();
    return headers().map((th, i) => {
      th.dataset.colwKey ||= th.dataset.col || headerKey(th.textContent) || `col${i}`;
      const base = th.dataset.colwKey;
      const n = seen.get(base) || 0;
      seen.set(base, n + 1);
      return { th, key: n ? `${base}#${n}` : base };
    });
  }

  const isPinned = (el) => {
    const cs = getComputedStyle(el);
    return cs.position === 'sticky' && cs.left !== 'auto';
  };
  const maxFor = (th) => {
    if (!isPinned(th)) return MAX_COL_W;
    const others = headers().filter((h) => h !== th && isPinned(h));
    return pinnedMax(node.parentElement?.clientWidth ?? 0,
      others.reduce((sum, h) => sum + h.getBoundingClientRect().width, 0));
  };

  // ── <table> backend ──────────────────────────────────────────────────
  const cols = () => /** @type {HTMLElement[]} */ (Array.from(node.querySelectorAll(':scope > colgroup > col')));

  function unlockTable() {
    for (const p of ['table-layout', 'width', 'min-width', 'max-width']) node.style.removeProperty(p);
    for (const el of [...headers(), ...cols()]) el.style.removeProperty('width');
  }

  /** Freeze every column at `widths` px so one column can change alone. */
  function lockTable(widths) {
    const ths = headers();
    const sum = widths.reduce((a, b) => a + b, 0);
    node.style.tableLayout = 'fixed';
    node.style.width = node.style.minWidth = `${sum}px`;
    node.style.maxWidth = 'none';
    const colEls = cols();
    ths.forEach((th, i) => {
      th.style.boxSizing = 'border-box';
      th.style.width = `${widths[i]}px`;
      if (colEls.length === ths.length) colEls[i].style.width = `${widths[i]}px`;
    });
    const wrap = node.parentElement;
    if (wrap && getComputedStyle(wrap).overflowX === 'visible') wrap.style.overflowX = 'auto';
  }

  function setActive(on) {
    if (on) node.setAttribute('data-colw-active', '');
    else node.removeAttribute('data-colw-active');
  }

  function apply() {
    const stored = loadWidths(id);
    const list = keyed();
    const any = list.some(({ key }) => stored[key]);
    if (isTable) {
      unlockTable();
      // Hidden tables measure 0; the ResizeObserver applies when shown.
      if (any && node.offsetWidth > 0) {
        const natural = list.map(({ th }) => th.getBoundingClientRect().width);
        lockTable(list.map(({ th, key }, i) => (stored[key] ? clampWidth(stored[key], maxFor(th)) : natural[i])));
        setActive(true);
      } else setActive(false);
      return;
    }
    for (const { th, key } of list) {
      if (stored[key]) node.style.setProperty(`--cw-${th.dataset.col}`, `${clampWidth(stored[key], maxFor(th))}px`);
      else node.style.removeProperty(`--cw-${th.dataset.col}`);
    }
    setActive(any);
  }

  function addHandle(th) {
    if (th.querySelector(`:scope > .${HANDLE}`)) return;
    if (getComputedStyle(th).position === 'static') th.style.position = 'relative';
    const handle = document.createElement('span');
    handle.className = HANDLE;
    handle.setAttribute('aria-hidden', 'true');
    handle.title = 'Drag to resize, double-click to reset';
    // The header itself sorts on click / key: keep handle gestures to ourselves.
    handle.addEventListener('click', (e) => { e.preventDefault(); e.stopPropagation(); });
    handle.addEventListener('dblclick', (e) => {
      e.preventDefault();
      e.stopPropagation();
      const hit = keyed().find((h) => h.th === th);
      if (!hit) return;
      removeWidth(id, hit.key);
      apply();
    });
    handle.addEventListener('pointerdown', (e) => startDrag(e, handle, th));
    th.prepend(handle); // first: the header's own controls paint above it
  }

  function startDrag(e, handle, th) {
    e.preventDefault();
    e.stopPropagation();
    const list = keyed();
    const index = list.findIndex((h) => h.th === th);
    if (index < 0) return;
    const widths = list.map((h) => h.th.getBoundingClientRect().width);
    const startX = e.clientX;
    const startW = widths[index];
    const max = Math.max(maxFor(th), startW);
    let width = 0;
    dragging = true;
    try { handle.setPointerCapture(e.pointerId); } catch { /* synthetic event */ }
    const move = (ev) => {
      if (!width && Math.abs(ev.clientX - startX) < 2) return;
      width = clampWidth(startW + ev.clientX - startX, max);
      if (isTable) lockTable(widths.map((w, i) => (i === index ? width : w)));
      else node.style.setProperty(`--cw-${th.dataset.col}`, `${width}px`);
      setActive(true);
    };
    const end = () => {
      dragging = false;
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', end);
      handle.removeEventListener('pointercancel', end);
      if (width) saveWidth(id, list[index].key, width);
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', end);
    handle.addEventListener('pointercancel', end);
  }

  /** Add handles, and re-apply when the set of columns changes. */
  function scan() {
    frame = 0;
    if (dragging) return;
    const list = keyed();
    for (const { th } of list) addHandle(th);
    const next = list.map((h) => h.key).join('|');
    if (next !== signature) { signature = next; apply(); }
  }

  const mo = new MutationObserver(() => { frame ||= requestAnimationFrame(scan); });
  mo.observe(node, { childList: true, subtree: true });
  const ro = isTable ? new ResizeObserver(() => {
    if (!dragging && !node.hasAttribute('data-colw-active') && node.offsetWidth > 0
      && keyed().some(({ key }) => loadWidths(id)[key])) apply();
  }) : null;
  ro?.observe(node);
  registerReset(node, () => { clearWidths(id); apply(); });
  scan();

  return {
    destroy() {
      mo.disconnect();
      ro?.disconnect();
      if (frame) cancelAnimationFrame(frame);
      unregisterReset(node);
    },
  };
}

/**
 * Root action: runs `resizableColumns` on every hand-rolled `[data-colw]`
 * element under `root`, as pages mount and unmount. Applied once, on body,
 * so a new table only needs the attribute.
 * @param {HTMLElement} root
 */
export function autoColumnWidths(root) {
  /** @type {Map<HTMLElement, {destroy(): void}>} */
  const live = new Map();
  let frame = 0;
  function sync() {
    frame = 0;
    for (const [el, action] of live) {
      if (!el.isConnected) { action.destroy(); live.delete(el); }
    }
    for (const el of /** @type {NodeListOf<HTMLElement>} */ (root.querySelectorAll('[data-colw]'))) {
      // ag-Grid containers are wired by attachColumnWidths instead.
      if (!live.has(el) && !el.matches('[class*="ag-theme"]')) live.set(el, resizableColumns(el));
    }
  }
  const mo = new MutationObserver(() => { frame ||= requestAnimationFrame(sync); });
  mo.observe(root, { childList: true, subtree: true });
  sync();
  return {
    destroy() {
      mo.disconnect();
      if (frame) cancelAnimationFrame(frame);
      for (const action of live.values()) action.destroy();
      live.clear();
    },
  };
}
