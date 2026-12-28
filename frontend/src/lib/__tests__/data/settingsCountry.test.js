import { describe, it, expect } from 'vitest';
import { countryQuery, countryList, dropScopedEdits, hasNoDefault }
  from '$lib/data/settingsCountry.js';

describe('settingsCountry', () => {
  it('leaves default-country URLs unchanged', () => {
    expect(countryQuery(undefined)).toBe('');
    expect(countryQuery('IN')).toBe('');
    expect(countryQuery('XX')).toBe('?country=XX');
    expect(countryQuery({ type: 'click' })).toBe('');
  });
  it('falls back to the default for anything but a list of codes', () => {
    expect(countryList(['IN', 'XX'])).toEqual(['IN', 'XX']);
    expect(countryList([{ key: 'a' }])).toEqual(['IN']);
    expect(countryList(null)).toEqual(['IN']);
  });
  it('drops unsaved scoped edits on a switch and keeps global ones', () => {
    const rows = [{ key: 'a', scope: 'country' }, { key: 'b', scope: 'global' }];
    expect(dropScopedEdits({ a: '1', b: '2' }, rows)).toEqual({ b: '2' });
  });
  it('knows which rows have no default', () => {
    expect(hasNoDefault({ scope: 'country' }, 'XX')).toBe(true);
    expect(hasNoDefault({ scope: 'country' }, 'IN')).toBe(false);
    expect(hasNoDefault({ scope: 'global' }, 'XX')).toBe(false);
  });
});
