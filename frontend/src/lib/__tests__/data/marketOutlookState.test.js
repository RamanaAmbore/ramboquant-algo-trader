import { describe, it, expect } from 'vitest';
import { resolveOutlookState, outlookUnavailableSub } from '$lib/data/marketOutlookState';

describe('outlookUnavailableSub', () => {
  it('singular / plural / zero', () => {
    expect(outlookUnavailableSub(1)).toBe('Last updated 1 day ago');
    expect(outlookUnavailableSub(3)).toBe('Last updated 3 days ago');
    expect(outlookUnavailableSub(0)).toBe('Last updated 0 days ago');
  });
  it('null/undefined -> never generated', () => {
    expect(outlookUnavailableSub(null)).toBe('Market outlook has not been generated yet.');
    expect(outlookUnavailableSub(undefined)).toBe('Market outlook has not been generated yet.');
  });
});

describe('resolveOutlookState', () => {
  it('unavailable with days', () => {
    const s = resolveOutlookState({ status: 'unavailable', unavailable_days: 2, content: '' });
    expect(s.kind).toBe('unavailable');
    expect(s.title).toBe('Market outlook is temporarily unavailable');
    expect(s.sub).toBe('Last updated 2 days ago');
    expect(s.hasContent).toBe(false);
  });
  it('unavailable with null days', () => {
    expect(resolveOutlookState({ status: 'unavailable', unavailable_days: null }).sub)
      .toBe('Market outlook has not been generated yet.');
  });
  it('unavailable keeps stale real content flagged', () => {
    expect(resolveOutlookState({ status: 'unavailable', unavailable_days: 1, content: '# Old' }).hasContent).toBe(true);
  });
  it('pending', () => {
    expect(resolveOutlookState({ status: 'pending', content: 'Market outlook has not been generated yet.' }).kind).toBe('pending');
  });
  it('ok and legacy (no status) with content', () => {
    expect(resolveOutlookState({ status: 'ok', content: '# T' }).kind).toBe('ok');
    expect(resolveOutlookState({ content: '# T', stale: true }).kind).toBe('ok');
  });
  it('legacy placeholder without status -> pending', () => {
    expect(resolveOutlookState({ content: 'Market outlook has not been generated yet...' }).kind).toBe('pending');
  });
  it('null data -> ok/no content', () => {
    const s = resolveOutlookState(null);
    expect(s.kind).toBe('ok'); expect(s.hasContent).toBe(false);
  });
});
