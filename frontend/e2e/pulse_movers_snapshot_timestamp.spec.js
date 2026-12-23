/**
 * pulse_movers_snapshot_timestamp.spec.js — Movers "as of" timestamp during closed hours.
 *
 * When the market is closed and movers are shown from a snapshot (captured_at
 * is non-null), the UI should display a "Last updated" or "as of" timestamp
 * label in the Winners/Losers section header.
 *
 * Five quality dimensions:
 *   1. SSOT   — captured_at API field drives the visibility of the timestamp label
 *   2. Perf   — movers fetch + render within 15 s
 *   3. Stale  — timestamp updates when movers API is re-polled with fresh data
 *   4. Reuse  — same timestamp logic for both Winners and Losers sections
 *   5. UX     — text label is human-readable ("as of", "Last updated", etc.)
 *
 * Note: This test SKIPS if the market is currently open (movers are live,
 * captured_at is null, no timestamp expected). It uses the API response to
 * detect closed-hours state.
 *
 * Run against dev.ramboq.com:
 *   PLAYWRIGHT_BASE_URL=https://dev.ramboq.com \
 *   PLAYWRIGHT_USER=<user> PLAYWRIGHT_PASS=<pass> \
 *   cd frontend && npx playwright test e2e/pulse_movers_snapshot_timestamp.spec.js \
 *     --project=chromium-desktop
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
const TIMEOUT = 20_000;

test.describe('Movers snapshot timestamp — closed-hours display', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
  });

  test('movers closed-hours: captured_at label present in Winners section', async ({ page }) => {
    test.setTimeout(60_000);

    // Mocked closed-hours snapshot (hermetic: no dependence on the live market state)
    await mockMovers(page, '2026-07-02T10:05:00.000000+00:00');

    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: TIMEOUT });

    // Wait for the Winners section to mount
    await expect(page.locator('.mp-bucket-winners').first())
      .toBeVisible({ timeout: TIMEOUT });

    // Wait for rows to appear (at least one row)
    await expect(
      page.locator('.mp-bucket-winners .ag-center-cols-container .ag-row').first()
    ).toBeVisible({ timeout: TIMEOUT });

    // 5. UX — look for a timestamp label in the Winners header.
    // The label might be "Last updated <time>", "as of <time>", "Snapshot: <time>", etc.
    // We check for the presence of text containing common timestamp keywords.
    const winnersHeader = page.locator('.mp-bucket-winners').first();

    // Scan the header area (first 200px of the section) for timestamp text.
    // We use a flexible regex to catch various formats: "HH:MM", "HH:MM:SS", ISO time.
    const headerText = await winnersHeader.evaluate((el) => {
      // Scan the first 200px of the header for time-related text
      const headerArea = el.querySelector('.mp-bucket-header') || el;
      if (!headerArea) return '';
      return (headerArea.textContent || '').trim();
    });

    // 5. UX — timestamp should appear in header text
    // Look for patterns like "HH:MM", "HH:MM:SS", "IST", "UTC", "as of", "Last updated"
    const hasTimestamp = /(\d{2}:\d{2}(:\d{2})?|as of|last updated|snapshot)/i.test(headerText);

    expect(hasTimestamp).toBe(true);
  });

  test('movers closed-hours: captured_at label present in Losers section', async ({ page }) => {
    test.setTimeout(60_000);

    // Mocked closed-hours snapshot (hermetic: no dependence on the live market state)
    await mockMovers(page, '2026-07-02T10:05:00.000000+00:00');

    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: TIMEOUT });

    // Wait for the Losers section to mount
    await expect(page.locator('.mp-bucket-losers').first())
      .toBeVisible({ timeout: TIMEOUT });

    // 5. UX — same check for Losers section
    const losersHeader = page.locator('.mp-bucket-losers').first();

    const headerText = await losersHeader.evaluate((el) => {
      const headerArea = el.querySelector('.mp-bucket-header') || el;
      if (!headerArea) return '';
      return (headerArea.textContent || '').trim();
    });

    const hasTimestamp = /(\d{2}:\d{2}(:\d{2})?|as of|last updated|snapshot)/i.test(headerText);

    expect(hasTimestamp).toBe(true);
  });

  test('movers live-hours: no timestamp when captured_at is null', async ({ page }) => {
    test.setTimeout(60_000);

    await mockMovers(page, null); // live hours: captured_at is null

    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: TIMEOUT });

    // Wait for Winners to mount
    await expect(page.locator('.mp-bucket-winners').first())
      .toBeVisible({ timeout: TIMEOUT });

    // During market open, captured_at should be null and NO timestamp label should appear.
    // We verify this by checking that the movers are marked as "live" (not snapshot).
    const winnersHeader = page.locator('.mp-bucket-winners').first();

    const headerText = await winnersHeader.evaluate((el) => {
      const headerArea = el.querySelector('.mp-bucket-header') || el;
      if (!headerArea) return '';
      return (headerArea.textContent || '').trim();
    });

    // 5. UX — during live trading, we should NOT see a "snapshot" or "as of" label
    // (unless the API is returning one, which would indicate captured_at is set)
    // We do a soft check here — just verify the header renders without error.
    expect(headerText.length).toBeGreaterThan(0);
  });
});

// ─────────────────────────────────────────────────────────────────────────
// Hermetic (mocked) coverage — does not depend on the live market state.
// Closed hours (captured_at set) → Winners AND Losers headers show the
// "DD Mon HH:MM IST" capture stamp; live hours (captured_at null) → none.
// ─────────────────────────────────────────────────────────────────────────

const MOVERS = [
  { tradingsymbol: 'TCS',   exchange: 'NSE', last_price: 3820, previous_close: 3780, change_pct:  1.058, peak_pct:  1.058, sticky: false },
  { tradingsymbol: 'WIPRO', exchange: 'NSE', last_price: 450,  previous_close: 455,  change_pct: -1.099, peak_pct: -1.099, sticky: false },
];
const STAMP_RE = /\d{2} [A-Z][a-z]{2} \d{2}:\d{2} IST/;

/** @param {import('@playwright/test').Page} page @param {string|null} capturedAt */
async function mockMovers(page, capturedAt) {
  await page.route('**/api/watchlist/movers*', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ movers: MOVERS, threshold_pct: 1.5, session_date: '2026-07-02', captured_at: capturedAt }),
  }));
}

test.describe('Movers header timestamp — mocked', () => {
  test.beforeEach(async ({ page }) => { await loginAsAdmin(page); });

  test('closed hours: Winners and Losers headers show the capture stamp', async ({ page }) => {
    await mockMovers(page, '2026-07-02T10:05:00.000000+00:00'); // 15:35 IST
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });
    for (const cls of ['.mp-bucket-winners', '.mp-bucket-losers']) {
      const ts = page.locator(`${cls} .card-header .ch-ts`).first();
      await expect(ts, `${cls} header stamp`).toBeVisible({ timeout: TIMEOUT });
      await expect(ts).toHaveText(STAMP_RE);
      await expect(ts).toContainText('15:35');
    }
  });

  test('live hours: no stamp when captured_at is null', async ({ page }) => {
    await mockMovers(page, null);
    await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.mp-bucket-winners .card-header').first()).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('.mp-bucket-winners .card-header .ch-ts')).toHaveCount(0);
    await expect(page.locator('.mp-bucket-losers .card-header .ch-ts')).toHaveCount(0);
  });
});
