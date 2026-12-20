// Display helpers shared by the simulator iterations list and detail pages.
import { aggCompact } from '$lib/format';

/** "—" | "42s" | "3m 5s" between two ISO timestamps. */
export function iterDuration(start, end) {
  if (!start || !end) return '—';
  const ms = new Date(end).getTime() - new Date(start).getTime();
  if (!isFinite(ms) || ms <= 0) return '—';
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  return `${m}m ${s % 60}s`;
}

/** Compact hung-position P&L of an iteration summary, "—" when absent. */
export function iterSummaryPnl(s) {
  if (!s) return '—';
  const v = Number(s.total_pnl_remaining ?? 0);
  if (!isFinite(v)) return '—';
  return aggCompact(v);
}

/** CSS class (global `.er-*` in app.css) for an iteration end reason. */
export function endReasonClass(reason) {
  if (!reason) return 'er-pending';
  if (reason === 'book_empty' || reason === 'scenario_complete') return 'er-ok';
  if (reason === 'time_limit' || reason === 'stopped') return 'er-warn';
  if (reason === 'failed') return 'er-err';
  return 'er-other';
}
