/**
 * stale_badge.spec.js (2026-12-22)
 *
 * The shared `S@HH:MM` stale badge (StaleBadge.svelte, one signal source in
 * data/staleSignal.js) mounted before the page-header button group. Every API
 * is mocked (market status, book, holdings); the "feed is down" case is a 503
 * on /api/positions. Desktop + mobile-portrait.
 *
 *   1. open market + failing positions feed -> badge, `S@HH:MM`, popup names
 *      "Positions: last good ... retrying"
 *   2. the header button group does not move when the badge appears, and on a
 *      phone the page never overflows horizontally (badge overlaps, never wraps)
 *   3. closed market -> NO badge for the same failing feed (frozen-snapshot rule)
 *   4. healthy feeds -> no badge
 *   5. tokens only (no raw colour in the new component / signal module)
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';
import { GROUPC_FUNDS } from './fixtures/groupC_strictEnv.js';

const BADGE = '[data-testid="stale-badge"]';

async function boot(page, { marketOpen, failPositions }) {
  await loginAsAdmin(page);
  await mockPulseEnv(page, { marketOpen });
  // funds is not in mockPulseEnv; unmocked it 500s on the dead proxy and the badge (correctly) blames funds.
  await page.route('**/api/funds**', (route) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(GROUPC_FUNDS) }));
  if (failPositions) {
    await page.route('**/api/positions**', (route) => route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":"down"}' }));
  }
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.pha-wrap').first()).toBeVisible({ timeout: 30_000 });
}

test.describe('shared stale badge S@HH:MM', () => {
  test('open market + failing positions feed shows the badge with a per-item popup', async ({ page }) => {
    await boot(page, { marketOpen: true, failPositions: true });
    const badge = page.locator(BADGE).first();
    await expect(badge).toBeVisible({ timeout: 60_000 });
    await expect(badge).toHaveText(/^S@(\d\d:\d\d|--:--)\s*$/);
    await expect(badge).toHaveAttribute('data-reasons', /positions/);
    await badge.click();
    await expect(page.locator('[role="tooltip"]').filter({ hasText: /Positions: last good (\d\d:\d\d|--:--) · retrying/ })).toBeVisible();
    await page.keyboard.press('Escape');
    // Old scattered badges are gone.
    await expect(page.locator('.rf-tick-stale-badge, [data-testid="payoff-spot-stale-badge"], [data-testid="tick-stale-indicator"]')).toHaveCount(0);
  });

  test('the button group never moves or overflows when the badge shows', async ({ page }) => {
    await boot(page, { marketOpen: true, failPositions: false });
    await expect(page.locator(BADGE)).toHaveCount(0);
    const group = page.locator('.pha-wrap .pha-btn').first();
    const before = await group.boundingBox();
    // Same page, feed now failing -> badge appears; group box must be identical.
    await page.route('**/api/positions**', (route) => route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":"down"}' }));
    await page.reload({ waitUntil: 'domcontentloaded' });
    await expect(page.locator(BADGE).first()).toBeVisible({ timeout: 60_000 });
    const after = await group.boundingBox();
    expect(Math.round(after.x)).toBe(Math.round(before.x));
    expect(Math.round(after.y)).toBe(Math.round(before.y));
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth + 1);
    expect(overflow).toBe(true);
    // Pill is fully on screen and legible (solid background).
    const box = await page.locator(BADGE).first().boundingBox();
    expect(box.x).toBeGreaterThanOrEqual(0);
    expect(box.x + box.width).toBeLessThanOrEqual((page.viewportSize()?.width ?? 1400) + 1);
    const bg = await page.locator(BADGE).first().evaluate((el) => getComputedStyle(el).backgroundColor);
    expect(bg).not.toBe('rgba(0, 0, 0, 0)');
  });

  test('the badge never covers a header button: no overlap and Refresh stays clickable', async ({ page }) => {
    await boot(page, { marketOpen: true, failPositions: true });
    const badge = page.locator(BADGE).first();
    await expect(badge).toBeVisible({ timeout: 60_000 });
    await page.waitForTimeout(800); // buttons mount, then the badge re-anchors
    const bb2 = await badge.boundingBox();
    const btns = page.locator('.page-header button:not(.ats-group)');
    const n = await btns.count();
    for (let i = 0; i < n; i++) {
      const b = await btns.nth(i).boundingBox();
      if (!b) continue;
      const overlap = bb2.x < b.x + b.width && bb2.x + bb2.width > b.x && bb2.y < b.y + b.height && bb2.y + bb2.height > b.y;
      expect(overlap, `badge overlaps header button #${i}`).toBe(false);
    }
    await page.locator('.page-header .rf-btn').first().click({ timeout: 5_000 });
  });

  test('closed market never shows the badge, even with a failing feed', async ({ page }) => {
    // Pin a Sunday: the closed-market gate also reads the wall clock, so an unpinned run is flaky inside real market hours.
    await page.clock.install({ time: new Date('2026-12-20T06:00:00Z') });
    await boot(page, { marketOpen: false, failPositions: true });
    await page.waitForTimeout(3_000);
    await expect(page.locator(BADGE)).toHaveCount(0);
  });

  test('healthy feeds show no badge', async ({ page }) => {
    await boot(page, { marketOpen: true, failPositions: false });
    await page.waitForTimeout(2_000);
    await expect(page.locator(BADGE)).toHaveCount(0);
  });

  test('new modules use theme tokens only (no raw colours)', async () => {
    const fs = await import('node:fs');
    for (const f of ['src/lib/StaleBadge.svelte', 'src/lib/data/staleSignal.js', 'src/lib/derivatives/staleReasons.js']) {
      expect(fs.readFileSync(f, 'utf8'), f).not.toMatch(/#[0-9a-fA-F]{3,8}\b|rgba?\(/);
    }
  });
});

test.describe('shared stale badge shows the real last-good time', () => {
  test('good load, then the feed fails: S@11:3x (IST time of the good load)', async ({ page }) => {
    // Pin wall time inside NSE hours: 2026-12-22 11:30 IST (06:00Z), weekday.
    await page.clock.install({ time: new Date('2026-12-22T06:00:00Z') });
    await boot(page, { marketOpen: true, failPositions: false });
    await expect(page.locator(BADGE)).toHaveCount(0);
    // Let the good positions load land (store.lastFetch = pinned time), then fail the feed.
    await page.waitForTimeout(1_500);
    await page.route('**/api/positions**', (route) => route.fulfill({ status: 503, contentType: 'application/json', body: '{"detail":"down"}' }));
    await page.locator('.page-header-actions .rf-btn').first().click({ force: true });
    const badge = page.locator(BADGE).first();
    await expect(badge).toHaveText(/^S@11:3\d\s*$/, { timeout: 60_000 });
    await badge.click();
    await expect(page.locator('[role="tooltip"]').filter({ hasText: /Positions: last good 11:3\d · retrying/ })).toBeVisible();
  });
});
