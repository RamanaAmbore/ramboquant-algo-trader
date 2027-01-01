/**
 * GAP-79 (#25): the UI market gates follow the trading window the backend
 * resolves for today (`/api/market/status` -> `sessions`), so a special session
 * (Muhurat, early close) is not contradicted by a second copy of the hours.
 *
 * The status booleans are authoritative while fresh, so the window only shows
 * once the status is stale (>6 min) and the IST-clock fallback takes over. The
 * clock is controlled: status lands at 15:28 IST, then the page clock is
 * fast-forwarded 22 min (15:50 IST). Default closes are 15:30 (cash) and 15:45
 * (equity F&O, #140), the mocked special window closes 16:00. Every API is
 * mocked; no networkidle.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const BASE = process.env.PLAYWRIGHT_BASE_URL || 'http://localhost:5174';
// Tuesday 2026-12-15 15:28 IST
const START = new Date('2026-12-15T09:58:00Z');

async function mockStatusOnce(page, sessions) {
  let n = 0;
  await page.route('**/api/market/status', (route) => {
    n += 1;
    if (n > 1) return route.fulfill({ status: 500, contentType: 'application/json', body: '{}' });
    const body = { nse_open: true, mcx_open: true, any_open: true, is_holiday: false, checked_at: START.toISOString() };
    if (sessions) body.sessions = sessions;
    return route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  });
}

async function openAndGoStale(page) {
  await page.clock.install({ time: START });
  await loginAsAdmin(page);
  await page.goto(`${BASE}/pulse`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  const pill = page.locator('[data-testid="algo-ts-market-badge-any"]').first();
  await expect(pill).toHaveClass(/ats-mkt-open\b/, { timeout: 15_000 });   // fresh status: both open
  await page.clock.fastForward('22:00');                                    // 15:50 IST, status 22 min old
  return pill;
}

test.describe('market gate follows the server session window (stale status)', () => {
  test('special window to 16:00: stocks still open at 15:50 -> pill stays "M"', async ({ page }) => {
    await mockStatusOnce(page, {
      nse: { open: '14:20', close: '16:00', special: true },
      nfo: { open: '14:20', close: '16:00', special: true },
      mcx: { open: '09:00', close: '23:55', special: false },
    });
    const pill = await openAndGoStale(page);
    await expect(pill).toHaveClass(/ats-mkt-open\b/, { timeout: 10_000 });
    await expect(pill).toHaveText('M');
  });

  test('no sessions in the payload: default 15:30 / 15:45 closes apply -> stocks closed, pill "MCX"', async ({ page }) => {
    await mockStatusOnce(page, null);
    const pill = await openAndGoStale(page);
    await expect(pill).toHaveClass(/ats-mkt-mcx-only/, { timeout: 10_000 });
    await expect(pill).toHaveText('MCX');
  });
});
