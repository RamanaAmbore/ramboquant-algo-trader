import { describe, it, expect } from 'vitest';
import { resolveMarketUpdateState, marketUpdateAgeText, DIGEST_BADGE } from '$lib/data/marketUpdateState';

describe('marketUpdateAgeText', () => {
  it.each([[1, '1 day old'], [0, '0 days old'], [3, '3 days old'], [2.4, '2 days old'],
    [null, 'older than expected'], [undefined, 'older than expected'], ['x', 'older than expected'], [NaN, 'older than expected']])
  ('%j -> %s', (d, t) => expect(marketUpdateAgeText(d)).toBe(t));
});

describe('resolveMarketUpdateState', () => {
  it('ok/ai: no banner, no badge', () => {
    expect(resolveMarketUpdateState({ status: 'ok', age_days: 0, generated_by: 'ai' }))
      .toEqual({ kind: 'ok', banner: null, badge: null });
  });
  it('stale plural', () => {
    const s = resolveMarketUpdateState({ status: 'stale', age_days: 5, generated_by: 'ai' });
    expect(s.kind).toBe('stale');
    expect(s.banner.title).toBe('Market update is 5 days old — fresh analysis temporarily unavailable');
    expect(s.badge).toBeNull();
  });
  it('stale singular', () => {
    expect(resolveMarketUpdateState({ status: 'stale', age_days: 1 }).banner.title)
      .toBe('Market update is 1 day old — fresh analysis temporarily unavailable');
  });
  it('stale with null age', () => {
    expect(resolveMarketUpdateState({ status: 'stale', age_days: null }).banner.title)
      .toBe('Market update is older than expected — fresh analysis temporarily unavailable');
  });
  it('digest badge, never claims AI', () => {
    const s = resolveMarketUpdateState({ status: 'ok', generated_by: 'digest' });
    expect(s.badge).toBe(DIGEST_BADGE);
    expect(s.banner).toBeNull();
  });
  it('stale + digest => both', () => {
    const s = resolveMarketUpdateState({ status: 'stale', age_days: 2, generated_by: 'digest' });
    expect(s.banner).not.toBeNull();
    expect(s.badge).toBe(DIGEST_BADGE);
  });
  it('pending: no banner', () => {
    expect(resolveMarketUpdateState({ status: 'pending', generated_by: null }))
      .toEqual({ kind: 'pending', banner: null, badge: null });
  });
  it.each([[null], [undefined], [{}], [{ content: 'x', stale: true }]])('legacy %j behaves as ok', (d) => {
    expect(resolveMarketUpdateState(d)).toEqual({ kind: 'ok', banner: null, badge: null });
  });
});
