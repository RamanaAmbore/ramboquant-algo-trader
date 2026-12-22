/**
 * Movers snapshot timestamp on /pulse, on the mocked surface.
 *
 * Originally a live-market check that skipped whenever the live market state did not
 * match the test (open vs closed). Rewritten 2026-12-23: the state is set explicitly by
 * the mocked /api/watchlist/movers payload (captured_at null = live, a timestamp =
 * closed-hours snapshot), so every case runs and asserts in the dead-proxy gate.
 *
 * Intended behaviour (docs: market-close snapshot must show when it was captured):
 *  - Closed hours (captured_at set): the Winners and Losers headers carry a capture
 *    timestamp.
 *  - Live hours (captured_at null): the headers carry no capture timestamp, and render.
 *
 * DEFECT (product, not fixed here): MarketPulse.svelte computes `_moversAsOf` from
 * `moversSnapshotAt` and binds it out through the `moversAsOf` prop, but nothing in the
 * app consumes that prop, so the closed-hours "as of" label is never rendered. The two
 * closed-hours tests below assert the intended behaviour and are expected to fail until
 * the label is rendered in the bucket headers.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface, DEFAULT_MOVERS } from './fixtures/pulseSurface.js';

/** Mock /pulse with the movers payload stamped with the given captured_at (null = live). */
async function mockMoversState(page, capturedAt) {
  await loginAsAdmin(page);
  await mockPulseSurface(page, { movers: DEFAULT_MOVERS, rows: [] });
  // Registered after mockPulseSurface so this captured_at is the one the page receives.
  await page.route('**/api/watchlist/movers', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      movers: DEFAULT_MOVERS,
      threshold_pct: 1.5,
      session_date: '2026-12-22',
      captured_at: capturedAt,
    }),
  }));
}

/** Text of a bucket's header area (the first header block, else the bucket itself). */
async function headerTextOf(page, bucketClass) {
  return page.locator(`.${bucketClass}`).first().evaluate((el) => {
    const headerArea = el.querySelector('.mp-bucket-header') || el;
    return (headerArea.textContent || '').trim();
  });
}

const TIMESTAMP_RE = /(\d{2}:\d{2}(:\d{2})?|as of|last updated|snapshot)/i;

test.describe('Movers snapshot timestamp — closed-hours display', () => {
  test('movers closed-hours: capture timestamp present in the Winners header', async ({ page }) => {
    await mockMoversState(page, '2026-12-22T10:00:00+05:30');
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.mp-bucket-winners .ag-row').first()).toBeVisible({ timeout: 20_000 });

    const headerText = await headerTextOf(page, 'mp-bucket-winners');
    expect(TIMESTAMP_RE.test(headerText), `Winners header must carry the snapshot capture time (text: "${headerText.slice(0, 100)}")`).toBe(true);
  });

  test('movers closed-hours: capture timestamp present in the Losers header', async ({ page }) => {
    await mockMoversState(page, '2026-12-22T10:00:00+05:30');
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.mp-bucket-losers').first()).toBeVisible({ timeout: 20_000 });

    const headerText = await headerTextOf(page, 'mp-bucket-losers');
    expect(TIMESTAMP_RE.test(headerText), `Losers header must carry the snapshot capture time (text: "${headerText.slice(0, 100)}")`).toBe(true);
  });

  test('movers live-hours: buckets render with no snapshot timestamp (captured_at null)', async ({ page }) => {
    await mockMoversState(page, null);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.mp-bucket-winners').first()).toBeVisible({ timeout: 20_000 });

    // Live movers carry no capture stamp; the header renders and is not empty.
    const headerText = await headerTextOf(page, 'mp-bucket-winners');
    expect(headerText.length).toBeGreaterThan(0);
    expect(TIMESTAMP_RE.test(headerText), 'live headers must not show a snapshot capture time').toBe(false);
  });
});
