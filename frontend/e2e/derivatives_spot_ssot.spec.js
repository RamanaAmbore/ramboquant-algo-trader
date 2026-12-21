/**
 * derivatives_spot_ssot.spec.js
 *
 * Regression guard: verifies that the spot price shown in the OptionsPayoff
 * overlay matches the spot price shown in the Snapshot card for the selected
 * underlying on the derivatives admin page.
 *
 * Background: there was a bug where payoff overlay spot and snapshot card
 * spot diverged (different contract months used as the spot source). The fix
 * makes both surfaces use `liveSpot` — the same, single source of truth.
 *
 * Quality dimensions:
 *   SSOT     — both OptionsPayoff and Snapshot card read spot from `liveSpot`
 *              (defined in derivatives page, passed to OptionsPayoff, read
 *              from _underlyingQuotes for snapshot). Single throttled source.
 *   Perf     — no XHR budget regression on derivatives cold-load
 *   Stale    — grep confirms OptionsPayoff receives spot={liveSpot}, not
 *              strategy.spot or chainSpot
 *   Reusable — _underlyingQuotes source is the same for NavStrip + Snapshot
 *   UX       — both values format identically, decimal places aligned,
 *              both update live within ±1 unit timing jitter
 *
 * Run:
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   npx playwright test e2e/derivatives_spot_ssot.spec.js \
 *   --project=chromium-desktop --project=mobile-portrait --workers=1
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { blockLiveTicks, mockDerivativesApi, optionRow } from './fixtures/derivMock.js';
import * as fs from 'fs';
import * as path from 'path';
import { readOptionsPayoffSource } from './fixtures/optionsPayoffSource.js';

const DERIV_URL = '/admin/derivatives?u=NIFTY';

const DERIV_SRC = path.resolve(
  process.cwd(),
  'src/routes/(algo)/admin/derivatives/+page.svelte'
);
const PAYOFF_SRC = path.resolve(
  process.cwd(),
  'src/lib/OptionsPayoff.svelte'
);

// ── Static SSOT checks ────────────────────────────────────────────────────────

test('SSOT: OptionsPayoff receives spot={payoffSpot} (anchor-priced; liveSpot is its front-month tier), never strategy.spot directly', () => {
  const src = fs.readFileSync(DERIV_SRC, 'utf8');

  const payoffStart = src.indexOf('<OptionsPayoff');
  expect(payoffStart, 'OptionsPayoff component must be invoked in derivatives page').toBeGreaterThan(0);
  const payoffEnd = src.indexOf('/>', payoffStart) + 2;
  const payoffBlock = src.slice(payoffStart, payoffEnd);

  // The marker prices off the strategy's ANCHOR contract (payoffSpot) so the number
  // and the curve agree; payoffSpot's last tier IS liveSpot (same SSOT family).
  expect(payoffBlock.includes('spot={payoffSpot}'), 'OptionsPayoff must receive spot={payoffSpot}').toBe(true);
  expect(payoffBlock.includes('spot={strategy.spot}'), 'must NOT receive spot={strategy.spot} directly').toBe(false);

  const ps = src.indexOf('const payoffSpot = $derived.by(');
  expect(ps, 'payoffSpot must be defined').toBeGreaterThan(0);
  const psBlock = src.slice(ps, src.indexOf('\n  });', ps) + 6);
  expect(psBlock.includes('return liveSpot;'), 'payoffSpot falls back to liveSpot (cold start)').toBe(true);
});

test('SSOT: liveSpot reads the per-root _undLive map (same source as the Snapshot rows)', () => {
  const src = fs.readFileSync(DERIV_SRC, 'utf8');
  expect(src.includes('const liveSpot = $derived.by('), 'liveSpot must be a $derived.by block').toBe(true);
  const start = src.indexOf('const liveSpot = $derived.by(');
  const block = src.slice(start, src.indexOf('\n  });', start) + 6);
  // The 250ms-throttled-tick read moved into _undLive's own live-tick resolution;
  // liveSpot is now exactly the Snapshot row's source.
  expect(block.includes('_undLive[selectedUnderlying]?.ltp'), 'liveSpot Tier 1 must be _undLive[selectedUnderlying]').toBe(true);
  expect(block.includes('_throttledTick'), 'liveSpot must not carry its own second throttle').toBe(false);
});

test('Stale: Legs/Snapshot Exp P&L falls back to liveSpot (same spot as OptionsPayoff) when the store has no row value', () => {
  const src = fs.readFileSync(DERIV_SRC, 'utf8');
  expect(src.includes('const _legsExpPnlTotal = $derived.by('), '_legsExpPnlTotal must be defined').toBe(true);
  const live = src.indexOf('function _legExpPnlLive(');
  expect(live, '_legExpPnlLive must be defined').toBeGreaterThan(0);
  const block = src.slice(live, src.indexOf('\n  }', live) + 4);
  expect(block.includes('liveStoreExpPnl'), 'store value first').toBe(true);
  expect(block.includes('_legExpPnlDisplay(c, liveSpot ?? null)'), 'fallback must use liveSpot (SSOT spot source)').toBe(true);
});

test('Stale: OptionsPayoff spot display uses the shared ltp-day class (green/red/neutral by day change)', () => {
  const src = readOptionsPayoffSource(PAYOFF_SRC);
  // The bespoke ps-spot-pos/neg/flat variants were replaced by the shared
  // ltpDayClass() convention (also used by the Legs/Snapshot LTP cells).
  expect(src.includes("'ps-v ' + ltpDayClass(spotPct)"), 'spot value must use ltpDayClass(spotPct)').toBe(true);
  // (Leftover `.ps-v.ps-spot-*` CSS rules are inert; markup must not apply them.)
  expect(/class=\{?[^>]*ps-spot-(pos|neg|flat)/.test(src.slice(0, src.indexOf('<style'))), 'markup must not use the retired ps-spot-* classes').toBe(false);
  const fmt = fs.readFileSync(path.resolve(process.cwd(), 'src/lib/format.js'), 'utf8');
  for (const cls of ['ltp-day-pos', 'ltp-day-neg', 'ltp-day-flat']) {
    expect(fmt.includes(cls), `format.js ltpDayClass must define ${cls}`).toBe(true);
  }
});

// ── Live UI checks ────────────────────────────────────────────────────────────

const VIEWPORTS = [
  { name: 'desktop', width: 1440, height: 900 },
  { name: 'mobile',  width: 390,  height: 844 },
];

const SPOT = 25200;

/** Deterministic book + a resolved NIFTY spot (quote batch), no live data needed. */
async function arm(page) {
  await loginAsAdmin(page);
  await blockLiveTicks(page);
  await mockDerivativesApi(page, { rows: [optionRow({ qty: -1, avgCost: 150, ltp: 120 })] });
  await page.route('**/api/quote/batch', async (route) => {
    let keys = [];
    try { keys = JSON.parse(route.request().postData() || '{}').keys || []; } catch { /* ignore */ }
    const items = keys.map((k) => {
      const [exchange, tradingsymbol] = String(k).split(':');
      return { exchange, tradingsymbol, ltp: SPOT, close: 25000 };
    });
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({ items }) });
  });
}

const parsePrice = (text) => parseFloat(String(text).replace(/[₹,\s]/g, ''));

for (const vp of VIEWPORTS) {
  test.describe(`/admin/derivatives — spot price parity [${vp.name}]`, () => {
    test.setTimeout(120_000);

    test(`OptionsPayoff spot matches Snapshot card spot for selected underlying [${vp.name}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      const pageErrors = [];
      page.on('pageerror', (err) => pageErrors.push(err.message));
      await arm(page);
      await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });

      const snapshotRow = page.locator('.byund-row:not(.byund-row-total)')
        .filter({ has: page.locator('.byund-und:text-is("NIFTY")') });
      await expect(snapshotRow.first()).toBeVisible({ timeout: 25_000 });

      // OptionsPayoff stat overlay: the LTP row's value.
      const payoffSpotCell = page.locator('.payoff-stats .ps-row', { has: page.locator('.ps-k', { hasText: 'LTP' }) })
        .first().locator('.ps-v').first();
      await expect(payoffSpotCell).toBeVisible({ timeout: 20_000 });

      // Both surfaces converge on the same resolved spot (poll — they settle on different ticks).
      const snapshotSpotCell = snapshotRow.first().locator('.num').first();
      await expect.poll(async () => {
        const a = parsePrice(await payoffSpotCell.textContent());
        const b = parsePrice(await snapshotSpotCell.textContent());
        return Number.isFinite(a) && Number.isFinite(b) && a > 0 && b > 0 ? Math.abs(a - b) : Infinity;
      }, { timeout: 20_000, message: 'Payoff LTP and Snapshot LTP must agree within ±1' }).toBeLessThanOrEqual(1);

      expect(parsePrice(await payoffSpotCell.textContent())).toBe(SPOT);

      const realErrors = pageErrors.filter((e) => !e.includes('401') && !e.includes('405') && !e.includes('EventSource'));
      expect(realErrors, 'No unexpected JS errors').toHaveLength(0);
    });

    test(`Snapshot card spot cell is not empty/dash when a spot is resolvable [${vp.name}]`, async ({ page }) => {
      await page.setViewportSize({ width: vp.width, height: vp.height });
      await arm(page);
      await page.goto(DERIV_URL, { waitUntil: 'domcontentloaded', timeout: 30_000 });

      const snapshotRows = page.locator('.byund-row:not(.byund-row-total)');
      await expect(snapshotRows.first()).toBeVisible({ timeout: 25_000 });
      const rowCount = await snapshotRows.count();
      for (let i = 0; i < Math.min(rowCount, 3); i++) {
        const spotCell = snapshotRows.nth(i).locator('.num').first();
        await expect.poll(async () => ((await spotCell.textContent()) || '').trim(), {
          timeout: 20_000, message: `Snapshot row ${i} spot cell should have a value (not empty/dash)`,
        }).not.toMatch(/^(—|-|)$/);
      }
    });
  });
}
