import { describe, it, expect } from 'vitest';
import { fmtStrike } from '../../data/strikeFmt.js';

describe('fmtStrike', () => {
  it('keeps fractional strikes (ADANIPOWER 187.5, not 188)', () => {
    expect(fmtStrike(187.5)).toBe('187.5');
  });
  it('339.75 and 340 render distinct labels', () => {
    expect(fmtStrike(339.75)).toBe('339.75');
    expect(fmtStrike(340)).toBe('340');
    expect(fmtStrike(339.75)).not.toBe(fmtStrike(340));
  });
  it('EURINR 97.5 / 97.75 distinct', () => {
    expect([fmtStrike(97.5), fmtStrike(97.75)]).toEqual(['97.5', '97.75']);
  });
  it('integers and 126000.0 have no trailing .0', () => {
    expect(fmtStrike(126000.0)).toBe('126000');
    expect(fmtStrike('126000.0')).toBe('126000');
  });
  it('strips float noise, handles empties', () => {
    expect(fmtStrike(97.75000000000001)).toBe('97.75');
    expect(fmtStrike(null)).toBe('');
    expect(fmtStrike(undefined)).toBe('');
  });
});
