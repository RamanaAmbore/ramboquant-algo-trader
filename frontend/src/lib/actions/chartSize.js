/**
 * Keeps a hand-rolled SVG chart at 1 user unit = 1 CSS px.
 *
 * A chart with a fixed viewBox is magnified with its box: text, strokes,
 * markers and hit areas grow in full screen and shrink on a phone. A chart
 * instead measures its box with `use:chartSize` and builds the viewBox and
 * geometry from that size, so only the plot area grows.
 *
 * Rule for the measured element: its CSS height must not come from the
 * viewBox's aspect ratio (give it a height, or an `aspect-ratio`), or the
 * size feeds back into itself. A 0x0 report (hidden tab) is ignored.
 *
 * @param {Element} node
 * @param {(w: number, h: number) => void} onSize
 */
export function chartSize(node, onSize) {
  if (typeof ResizeObserver === 'undefined') return {};
  let last = '';
  const ro = new ResizeObserver((entries) => {
    const box = entries[entries.length - 1].contentRect;
    const w = Math.round(box.width * 100) / 100;
    const h = Math.round(box.height * 100) / 100;
    if (!(w > 0 && h > 0) || `${w}x${h}` === last) return;
    last = `${w}x${h}`;
    onSize(w, h);
  });
  ro.observe(node);
  return { destroy: () => ro.disconnect() };
}

/** Approximate rendered width of an axis label in the numeric font. */
export function labelWidth(text, fontSize) {
  return String(text ?? '').length * fontSize * 0.62;
}

/**
 * Which axis labels fit side by side. Text keeps its size, so a narrow plot
 * shows fewer labels instead of overlapping ones.
 *
 * @param {Array<{x:number, w:number, anchor?:'start'|'middle'|'end', rank?:number}>} labels
 *   x in px, w = label width; lower rank is placed first (ties: array order).
 * @param {number} [gap] minimum clear space between two labels
 * @returns {boolean[]} same order as `labels`
 */
export function fitLabels(labels, gap = 4) {
  const spans = labels.map((l) => {
    const from = l.anchor === 'start' ? l.x : l.anchor === 'end' ? l.x - l.w : l.x - l.w / 2;
    return [from, from + l.w];
  });
  const order = labels.map((_, i) => i).sort((a, b) => (labels[a].rank ?? 0) - (labels[b].rank ?? 0) || a - b);
  const shown = labels.map(() => false);
  for (const i of order) {
    const [from, to] = spans[i];
    shown[i] = spans.every(([f, t], j) => !shown[j] || to + gap <= f || t + gap <= from);
  }
  return shown;
}
