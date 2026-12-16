/**
 * order_ticket_exchange_and_market_notice.spec.js — order-ticket audit 2026-12-16.
 *
 * Operator symptoms: false margin-availability messages, "Market closed —
 * order will queue" while the market is open, futures price on/off while
 * placing an order. Real-browser checks import the shipped modules through
 * the dev server (no live API; every network call the page makes is mocked)
 * plus source pins for the Svelte wiring that cannot be driven without a
 * logged-in instruments cache.
 */
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';

const src = (p) => readFileSync(new URL(`../src/lib/${p}`, import.meta.url).pathname, 'utf8');

test.describe('order ticket audit — real modules in a browser', () => {
  test.beforeEach(async ({ page }) => {
    await page.route('**/api/**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
    await page.goto('/', { waitUntil: 'domcontentloaded' });
  });

  test('exchange hint mismatch resolves to the cache exchange; NCO-only keeps NCO', async ({ page }) => {
    const r = await page.evaluate(async () => {
      const m = await import('/src/lib/order/ticketSymbolScope.js');
      return [
        m.resolveExchangeHint(['MCX'], 'NSE'),
        m.resolveExchangeHint(['NCO', 'MCX'], 'NFO'),
        m.resolveExchangeHint(['NCO'], 'NCO'),
        m.resolveExchangeHint([], 'NSE'),
      ];
    });
    expect(r[0]).toEqual({ exchange: 'MCX', mismatch: true });
    expect(r[1].exchange).toBe('MCX');
    expect(r[2]).toEqual({ exchange: 'NCO', mismatch: false });
    expect(r[3]).toEqual({ exchange: 'NSE', mismatch: false });
  });

  // The stale-status BEHAVIOUR (ignore after 6 min, re-fetch after 2 min / session boundary, throttle)
  // is exercised with fake timers in src/lib/__tests__/marketHoursFreshness.test.js. marketHours.js
  // imports `$app/environment`, whose SvelteKit-injected globals are only defined by the real app
  // boot, so importing it inside a bare page is flaky (a different missing global each run); this
  // spec pins the wiring instead so the rule cannot be silently dropped.
  test('stale server market status: 6-minute fallback and 2-minute re-fetch are wired in marketHours.js', async () => {
    const mh = src('marketHours.js');
    expect(mh).toMatch(/MARKET_STATUS_FALLBACK_MS\s*=\s*6 \* 60 \* 1000/);
    expect(mh).toMatch(/MARKET_STATUS_REFETCH_MS\s*=\s*2 \* 60 \* 1000/);
    expect(mh).toMatch(/sessionBoundaryCrossedSince/);
    expect(mh).toMatch(/export (async )?function refreshMarketStatusIfStale/);
  });

  test('wording: live closed = rejected, never queued; unresolved exchange silent; blockers labelled', async ({ page }) => {
    const r = await page.evaluate(async () => {
      const m = await import('/src/lib/order/modalNotice.js');
      const base = { margin: null, mktExch: 'NFO', mktOpen: false, draft: false, mode: 'live' };
      return {
        live: m.buildModalNotice(base),
        paper: m.buildModalNotice({ ...base, mode: 'paper' }),
        unknown: m.buildModalNotice({ ...base, mktExch: '' }),
        lot: m.buildModalNotice({ ...base, margin: { blocked: [{ code: 'LOT_SIZE_UNKNOWN', reason: 'x' }] } }),
        inconclusive: m.buildModalNotice({ ...base, mktOpen: true, margin: { diagnostics: { margin_check_inconclusive: 'timeout' } } }),
        cash: m.resolveCashAvailable({ cash: 100000, liveCash: 2000, fundsAccount: 'ZG0790' }),
      };
    });
    expect(r.live.text).toMatch(/rejected/);
    expect(r.live.text).not.toMatch(/queue/i);
    expect(r.paper.text).toMatch(/paper/);
    expect(r.unknown).toBeNull();
    expect(r.lot.text).toContain('LOT_SIZE_UNKNOWN');
    expect(r.inconclusive.text).toMatch(/margin check unavailable/);
    expect(r.cash).toBe(2000);
  });

  test('margin guard: older preview cannot overwrite a newer one; depth keeps the last good quote', async ({ page }) => {
    const r = await page.evaluate(async () => {
      const { createLatestGuard } = await import('/src/lib/order/latestGuard.js');
      const { quoteIsUsable } = await import('/src/lib/order/quoteGuard.js');
      const g = createLatestGuard();
      const a = g.begin(); const b = g.begin();
      return {
        aLatest: g.isLatest(a), bLatest: g.isLatest(b),
        zero: quoteIsUsable({ ltp: 0, depth_buy: [], depth_sell: [] }),
        err: quoteIsUsable({ ltp: 5, error: 'x' }),
        good: quoteIsUsable({ ltp: 5 }),
      };
    });
    expect(r).toEqual({ aLatest: false, bLatest: true, zero: false, err: false, good: true });
  });
});

test.describe('order ticket audit — Svelte wiring pins', () => {
  const ot = src('order/OrderTicket.svelte');
  const sp = src('SymbolPanel.svelte');
  const od = src('order/OrderDepth.svelte');

  test('OrderTicket arbitrates the exchange hint through the instruments cache (both sites)', () => {
    expect((ot.match(/resolveExchangeHint\(listExchangesForSymbol\(sym\), exchange\)/g) || []).length).toBe(2);
    expect(ot).toMatch(/\[TICKET-EXCH-MISMATCH\]|warnExchangeMismatch/);
  });

  test('margin preview uses a generation guard, clears on symbol change, sends expect_lot_size', () => {
    expect(ot).toMatch(/_marginGuard\.begin\(\)/);
    expect(ot).toMatch(/_marginGuard\.isLatest\(_gen\)/);
    expect(ot).toMatch(/if \(_stale\) return;/);
    expect(ot).toMatch(/k !== _marginKey\) \{ _marginKey = k; _marginPreview = null; \}/);
    expect(ot).toMatch(/expect_lot_size: _rowLotSize/);
  });

  test('quote is keyed by exchange:symbol and cleared on a bare-root -> contract transition', () => {
    expect(ot).toMatch(/_quoteKey && k !== _quoteKey\) \{ _lastQuote = null/);
    expect(od).toMatch(/quoteIsUsable\(result\)/);
    expect(od).toMatch(/`\$\{exchange \|\| ''\}:\$\{symbol\}`/);
  });

  test('SymbolPanel: notice from the pure builder, chain notice scoped to the current root, no NFO guess, seeded sync', () => {
    expect(sp).toMatch(/buildModalNotice\(\{/);
    expect(src('order/modalNotice.js')).not.toMatch(/order will queue/);
    expect(sp).toMatch(/_legRoot === _curRoot/);
    expect(sp).not.toMatch(/resolved\?\.exchange \|\| 'NFO'/);
    expect(sp).toMatch(/let _chainMktOpen = \$state\(untrack\(\(\) => segmentOpenForExchange\(_chainMktExch\)\)\)/);
    expect(sp).toMatch(/resolveCashAvailable\(_chipMeta\)/);
  });

  test('chip meta carries live cash', () => {
    expect(ot).toMatch(/liveCash:/);
  });
});
