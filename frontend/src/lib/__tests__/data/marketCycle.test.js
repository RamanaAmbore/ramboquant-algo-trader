import { describe, it, expect } from 'vitest';
import { STATUS_LABELS, csvRows, fmtTime, matchesTask, stageLabel, statusLabel, taskLabel,
  taskNote } from '../../data/marketCycle';

const DAY = '2026-12-28';
const task = (over) => ({ key: 'pnl_kite', status: 'done', detail: null, last_error: null, ...over });

describe('market cycle labels', () => {
  it('names stages and tasks in plain words', () => {
    expect(taskLabel('pnl_kite')).toBe('P&L Kite');
    expect(taskLabel('prev_close_marker')).toBe('Prev close marker');
    expect(stageLabel('0800-all-open')).toBe('All markets open');
    expect(stageLabel('2330-mcx-close')).toBe('MCX close');
    expect(stageLabel('something-else')).toBe('something-else');
  });

  it('labels all nine statuses differently', () => {
    const labels = Object.keys(STATUS_LABELS).map(statusLabel);
    expect(new Set(labels).size).toBe(9);
  });

  it('shows IST clock time, with the date only off the cycle date', () => {
    expect(fmtTime('2026-12-28T00:01:00+00:00', DAY)).toBe('05:31');
    expect(fmtTime('2026-12-29T02:00:00+05:30', DAY)).toBe('29 Dec 02:00');
    expect(fmtTime(null, DAY)).toBe('never');
    expect(fmtTime('not a date', DAY)).toBe('never');
  });

  it('says why a task is where it is', () => {
    expect(taskNote(task({ status: 'failed', last_error: 'boom' }), DAY)).toBe('boom');
    expect(taskNote(task({ status: 'missed', detail: 'window closed' }), DAY)).toBe('window closed');
    expect(taskNote(task({ status: 'waiting', wait_reason: 'retry', last_error: 'timeout',
      next_attempt_at: '2026-12-28T09:00:00+05:30' }), DAY)).toBe('Waiting to retry · timeout · next try 09:00');
    expect(taskNote(task({ status: 'waiting', wait_reason: 'after',
      detail: 'waiting for pnl_kite to settle' }), DAY)).toBe('Waiting for P&L Kite');
    expect(taskNote(task({ status: 'blocked', blocked_by: 'pnl_kite' }), DAY)).toBe('Held back by P&L Kite');
    expect(taskNote(task({ status: 'done', last_error: 'old' }), DAY)).toBe('');
  });

  it('searches names, statuses and errors', () => {
    expect(matchesTask(task({}), '0800-all-open', '')).toBe(true);
    expect(matchesTask(task({}), '0800-all-open', 'p&l')).toBe(true);
    expect(matchesTask(task({ last_error: 'Timeout' }), '0800-all-open', 'timeout')).toBe(true);
    expect(matchesTask(task({}), '0800-all-open', 'mcx')).toBe(false);
  });

  it('flattens days, stages and tasks for CSV', () => {
    const rows = csvRows({ days: [{ cycle_date: DAY, stages: [{ key: '0800-all-open',
      tasks: [task({ last_started_at: 'x' })] }] }] });
    expect(rows).toHaveLength(1);
    expect(rows[0]).toMatchObject({ cycle_date: DAY, stage: '0800-all-open', task: 'pnl_kite',
      last_run: 'x', last_success: '' });
    expect(csvRows(null)).toEqual([]);
  });
});
