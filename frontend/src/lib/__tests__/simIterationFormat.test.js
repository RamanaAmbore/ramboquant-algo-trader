import { describe, it, expect } from 'vitest';
import { iterDuration, iterSummaryPnl, endReasonClass } from '$lib/utils/simIterationFormat';

describe('simIterationFormat', () => {
  it('iterDuration', () => {
    expect(iterDuration(null, '2026-01-01T00:00:10Z')).toBe('—');
    expect(iterDuration('2026-01-01T00:00:10Z', '2026-01-01T00:00:00Z')).toBe('—');
    expect(iterDuration('2026-01-01T00:00:00Z', '2026-01-01T00:00:42Z')).toBe('42s');
    expect(iterDuration('2026-01-01T00:00:00Z', '2026-01-01T00:03:05Z')).toBe('3m 5s');
  });
  it('iterSummaryPnl', () => {
    expect(iterSummaryPnl(null)).toBe('—');
    expect(iterSummaryPnl({ total_pnl_remaining: 'x' })).toBe('—');
    expect(iterSummaryPnl({ total_pnl_remaining: 1500 })).toBe('2K');
  });
  it('endReasonClass', () => {
    expect(endReasonClass(null)).toBe('er-pending');
    expect(endReasonClass('book_empty')).toBe('er-ok');
    expect(endReasonClass('scenario_complete')).toBe('er-ok');
    expect(endReasonClass('time_limit')).toBe('er-warn');
    expect(endReasonClass('stopped')).toBe('er-warn');
    expect(endReasonClass('failed')).toBe('er-err');
    expect(endReasonClass('weird')).toBe('er-other');
  });
});
