// Plain-language view of GET /api/admin/market-cycle (cycle > stage > task) for the
// market cycle card. Pure functions only.

export const STATUS_LABELS = {
  pending: 'Pending', waiting: 'Waiting', running: 'Running', done: 'Done',
  skipped: 'Skipped', not_applicable: 'Not needed', blocked: 'Blocked',
  failed: 'Failed', missed: 'Missed',
};

const WAIT_LABELS = {
  need: 'Waiting for an earlier task',
  after: 'Waiting for an earlier task to finish',
  retry: 'Waiting to retry',
  gate: 'Conditions not met yet',
  calendar: 'Market calendar unknown',
  unknown_marker: 'Cannot read its completion marker',
  capacity: 'Waiting for a free slot',
};

const MARKETS = { all: 'All markets', nse: 'NSE', nfo: 'F&O', cds: 'Currency', mcx: 'MCX' };
const PHASES = { start: 'day start', open: 'open', close: 'close', maint: 'maintenance' };
const WORDS = { pnl: 'P&L', nse: 'NSE', nfo: 'F&O', cds: 'currency', mcx: 'MCX', nonmcx: 'non-MCX',
  nav: 'NAV', mcp: 'MCP', kite: 'Kite', dhan: 'Dhan', sim: 'simulator' };
const ZONES = { IN: 'Asia/Kolkata' };

/** `prev_close_marker` -> `Prev close marker`. */
export function taskLabel(key) {
  const text = String(key ?? '').split('_').map((w) => WORDS[w] ?? w).join(' ');
  return text.charAt(0).toUpperCase() + text.slice(1);
}

/** `0800-all-open` -> `All markets open`; an unfamiliar key is shown as it is. */
export function stageLabel(key) {
  const [, market, phase] = String(key ?? '').split('-');
  return MARKETS[market] && PHASES[phase] ? `${MARKETS[market]} ${PHASES[phase]}` : String(key ?? '');
}

export const statusLabel = (status) => STATUS_LABELS[status] ?? String(status ?? '');

function parts(iso, code) {
  const d = iso ? new Date(iso) : null;
  if (!d || Number.isNaN(d.getTime())) return null;
  const fmt = new Intl.DateTimeFormat('en-GB', { timeZone: ZONES[code] ?? 'UTC', day: '2-digit',
    month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23' });
  return Object.fromEntries(fmt.formatToParts(d).map((p) => [p.type, p.value]));
}

/** Clock time in the cycle's zone; the date is added when it is not `cycleDate`. */
export function fmtTime(iso, cycleDate, code = 'IN') {
  const p = parts(iso, code);
  if (!p) return 'never';
  const time = `${p.hour}:${p.minute}`;
  const onDate = cycleDate
    && new Date(`${p.day} ${p.month} ${p.year} 12:00 UTC`).toISOString().slice(0, 10) === cycleDate;
  return onDate ? time : `${p.day} ${p.month} ${time}`;
}

/** The one line that says why a task is where it is; empty when nothing needs saying. */
export function taskNote(task, cycleDate, code = 'IN') {
  const out = [];
  if (task.status === 'failed' || task.status === 'missed') {
    out.push(task.last_error || task.detail);
  } else if (task.status === 'waiting') {
    // the engine's detail for a parent wait is `waiting for <key>[ to settle]`: one plain line
    const parent = /^waiting for (\w+)/.exec(task.detail ?? '')?.[1];
    if (parent) out.push(`Waiting for ${taskLabel(parent)}`, task.last_error);
    else out.push(WAIT_LABELS[task.wait_reason] ?? task.wait_reason, task.detail, task.last_error);
    if (task.next_attempt_at) out.push(`next try ${fmtTime(task.next_attempt_at, cycleDate, code)}`);
  } else if (task.status === 'blocked') {
    if (task.blocked_by) out.push(`Held back by ${taskLabel(task.blocked_by)}`);
  } else {
    out.push(task.detail, task.status === 'done' ? null : task.last_error);
  }
  return out.filter(Boolean).join(' · ');
}

export function matchesTask(task, stageKey, query) {
  const q = String(query ?? '').trim().toLowerCase();
  if (!q) return true;
  return [task.key, taskLabel(task.key), stageLabel(stageKey), statusLabel(task.status),
    task.last_error, task.detail].some((v) => String(v ?? '').toLowerCase().includes(q));
}

export const CSV_COLUMNS = ['cycle_date', 'stage', 'task', 'status', 'last_run', 'last_success',
  'attempts', 'max_attempts', 'wait_reason', 'blocked_by', 'last_error', 'detail']
  .map((key) => ({ header: key, key }));

export function csvRows(data) {
  return (data?.days ?? []).flatMap((day) => day.stages.flatMap((stage) => stage.tasks.map((t) => ({
    ...t, cycle_date: day.cycle_date, stage: stage.key, task: t.key,
    last_run: t.last_started_at ?? '', last_success: t.last_success_at ?? '',
  }))));
}
