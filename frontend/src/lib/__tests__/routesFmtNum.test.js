import { describe, it, expect } from 'vitest';
import { fmtNum } from '../../routes/(algo)/admin/metrics/fmtNum.js';

describe('metrics fmtNum (shared by metrics page + PerfRuntimeTab)', () => {
  it('dash for null/undefined and non-finite numbers', () => {
    expect(fmtNum(null)).toBe('—');
    expect(fmtNum(undefined)).toBe('—');
    expect(fmtNum(NaN)).toBe('—');
    expect(fmtNum(Infinity)).toBe('—');
  });
  it('integers use en-IN grouping, others 2 dp', () => {
    expect(fmtNum(1234567)).toBe('12,34,567');
    expect(fmtNum(0)).toBe('0');
    expect(fmtNum(3.14159)).toBe('3.14');
    expect(fmtNum(-2.5)).toBe('-2.50');
  });
  it('non-number values are stringified', () => {
    expect(fmtNum(/** @type {any} */ ('n/a'))).toBe('n/a');
  });
});
