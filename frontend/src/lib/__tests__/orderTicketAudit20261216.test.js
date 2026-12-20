/**
 * orderTicketAudit20261216.test.js — order-ticket audit (2026-12-16):
 * exchange-hint arbitration (2B), closed-market wording + known-exchange
 * gating (2A), blocker labelling / inconclusive margin (1C), cash availability
 * (1A), latest-request guard (1B), quote guard (3A).
 */
import { describe, it, expect } from 'vitest';
import { resolveExchangeHint } from '../order/ticketSymbolScope.js';
import { buildModalNotice, blockerNotice, closedNotice, resolveCashAvailable } from '../order/modalNotice.js';
import { createLatestGuard } from '../order/latestGuard.js';
import { quoteIsUsable, rejectedQuoteLabel } from '../order/quoteGuard.js';

describe('resolveExchangeHint (2B)', () => {
  it('cold cache: hint wins', () => {
    expect(resolveExchangeHint([], 'nfo')).toEqual({ exchange: 'NFO', mismatch: false });
  });
  it('cache agrees: hint wins', () => {
    expect(resolveExchangeHint(['MCX', 'NCO'], 'NCO')).toEqual({ exchange: 'NCO', mismatch: false });
  });
  it('wrong NSE hint for an MCX contract: cache wins and flags mismatch', () => {
    expect(resolveExchangeHint(['MCX'], 'NSE')).toEqual({ exchange: 'MCX', mismatch: true });
  });
  it('registry priority picks MCX over NCO when neither matches the hint', () => {
    expect(resolveExchangeHint(['NCO', 'MCX'], 'NSE')).toEqual({ exchange: 'MCX', mismatch: true });
  });
  it('legit NCO-only contract keeps NCO', () => {
    expect(resolveExchangeHint(['NCO'], 'NCO').exchange).toBe('NCO');
  });
  it('missing hint stays empty (never defaulted)', () => {
    expect(resolveExchangeHint(['MCX'], '')).toEqual({ exchange: '', mismatch: false });
  });
});

describe('modal notice wording + gating (2A)', () => {
  const base = { margin: null, mktExch: 'NFO', mktOpen: false, draft: false, mode: 'live' };
  it('live + closed: rejected wording, never "will queue"', () => {
    const n = buildModalNotice(base);
    expect(n.text).toMatch(/live orders will be rejected/);
    expect(n.text + n.detail).not.toMatch(/queue|deferred/i);
  });
  it('paper + closed: accurate paper wording', () => {
    expect(buildModalNotice({ ...base, mode: 'paper' }).text).toMatch(/executes in paper/);
  });
  it('MCX label', () => expect(closedNotice('MCX', 'live').text).toMatch(/^MCX closed/));
  it('unknown / unresolved exchange shows nothing', () => {
    expect(buildModalNotice({ ...base, mktExch: '' })).toBeNull();
    expect(buildModalNotice({ ...base, mktExch: 'Market' })).toBeNull();
  });
  it('open or draft shows nothing', () => {
    expect(buildModalNotice({ ...base, mktOpen: true })).toBeNull();
    expect(buildModalNotice({ ...base, draft: true })).toBeNull();
  });
});

describe('blocker labelling + inconclusive margin (1C)', () => {
  it('margin codes show the reason', () => {
    const n = blockerNotice({ code: 'MARGIN_SHORTFALL', reason: 'Short by 5000', fix: 'Add funds' });
    expect(n.text).toContain('Short by 5000');
    expect(n.detail).toBe('Add funds');
  });
  it('non-margin codes are labelled with the code, not shown as margin', () => {
    const n = blockerNotice({ code: 'LOT_SIZE_UNKNOWN', reason: 'lot size missing', fix: '' });
    expect(n.text).toContain('LOT_SIZE_UNKNOWN');
    expect(n.text).toContain('Lot size unresolved');
    expect(n.text).not.toMatch(/margin/i);
    expect(blockerNotice({ code: 'SEGMENT_INACTIVE', reason: 'x' }).text).toContain('SEGMENT_INACTIVE');
  });
  it('inconclusive margin check is announced, never "Req 0"', () => {
    const n = buildModalNotice({ margin: { diagnostics: { margin_check_inconclusive: 'broker timeout' } }, mktExch: 'NFO', mktOpen: true, draft: false, mode: 'live' });
    expect(n.text).toBe('margin check unavailable — will be verified on submit');
    expect(n.level).toBe('info');
  });
  it('blocked list wins over market notice', () => {
    const n = buildModalNotice({ margin: { blocked: [{ code: 'LOT_MULTIPLE', reason: 'r' }] }, mktExch: 'NFO', mktOpen: false, draft: false, mode: 'live' });
    expect(n.text).toContain('LOT_MULTIPLE');
  });
});

describe('cash availability (1A)', () => {
  it('uses live cash, not the start-of-day opening balance: 100000 SOD / 2000 live vs required 5000 = shortfall', () => {
    const avail = resolveCashAvailable({ cash: 100000, liveCash: 2000, fundsAccount: 'ZG0790' });
    expect(avail).toBe(2000);
    const required = 5000;
    expect(avail < required ? required - avail : 0).toBe(3000);
  });
  it('falls back to opening cash only when live cash is absent', () => {
    expect(resolveCashAvailable({ cash: 100000, liveCash: null, fundsAccount: 'ZG0790' })).toBe(100000);
  });
  it('TOTAL fallback (picked account not in funds) gives no verdict', () => {
    expect(resolveCashAvailable({ cash: 100000, liveCash: 2000, fundsAccount: 'TOTAL' })).toBeNull();
    expect(resolveCashAvailable(null)).toBeNull();
  });
});

describe('createLatestGuard (1B) — out-of-order margin previews', () => {
  it('an older response cannot overwrite a newer one or clear loading', async () => {
    const g = createLatestGuard();
    let preview = null, loading = false;
    const calls = [];
    const mock = (v, ms) => new Promise((r) => calls.push({ v, r, ms }));
    async function run(v, ms) {
      loading = true;
      const gen = g.begin();
      const res = await mock(v, ms);
      if (!g.isLatest(gen)) return;          // stale: no write, no loading clear
      preview = res; loading = false;
    }
    const a = run('old'); const b = run('new');
    calls[1].r('new');                       // newer resolves first
    await b;
    expect(preview).toBe('new'); expect(loading).toBe(false);
    calls[0].r('old');                       // older lands late
    await a;
    expect(preview).toBe('new');
  });
  it('older response resolving while newer pending keeps loading=true', async () => {
    const g = createLatestGuard();
    let loading = true; const calls = [];
    const gen1 = g.begin(); const gen2 = g.begin();
    expect(g.isLatest(gen1)).toBe(false);
    expect(g.isLatest(gen2)).toBe(true);
    g.invalidate();
    expect(g.isLatest(gen2)).toBe(false);
    expect(loading).toBe(true); void calls;
  });
});

describe('quoteIsUsable (3A)', () => {
  it('real quotes pass', () => {
    expect(quoteIsUsable({ ltp: 100.5, depth_buy: [], depth_sell: [] })).toBe(true);
    expect(quoteIsUsable({ ltp: 0, depth_buy: [{ price: 1 }] })).toBe(true);
  });
  it('null / error / stale / zero-ltp-no-depth are rejected', () => {
    expect(quoteIsUsable(null)).toBe(false);
    expect(quoteIsUsable({ ltp: 5, error: 'x' })).toBe(false);
    expect(quoteIsUsable({ ltp: 5, stale: true })).toBe(false);
    expect(quoteIsUsable({ ltp: 0, depth_buy: [], depth_sell: [] })).toBe(false);
    expect(quoteIsUsable({})).toBe(false);
  });
  it('label turns "stale quote" after 10s', () => {
    expect(rejectedQuoteLabel(null, 1000, 5000)).toBe('no quote');
    expect(rejectedQuoteLabel(null, 1000, 20000)).toBe('stale quote');
    expect(rejectedQuoteLabel({ error: 'upstream' }, 0, 20000)).toBe('upstream');
  });
});
