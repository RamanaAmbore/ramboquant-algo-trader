// Dashboard Portfolio card: P&L | Capital | Equity tab strip, and the intraday
// equity curve must show real variation (not a flat line).
// Deterministic: the intraday-equity series is mocked with a known swing.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

function intradaySeries() {
  // 40 samples: H and P lifetime P&L swing between about -2000 and +3000.
  const points = [];
  for (let i = 0; i < 40; i++) {
    const phase = Math.sin(i / 4);
    points.push({
      ts: new Date(Date.UTC(2026, 11, 22, 3, 45 + i)).toISOString(),
      day_pnl: Math.round(800 * phase),
      cum_pnl: Math.round(1200 * phase),
      h_pnl: Math.round(2500 * phase + 500),
      p_pnl: Math.round(-1500 * phase - 200),
      h_day: Math.round(300 * phase),
      p_day: Math.round(-250 * phase),
    });
  }
  return { points };
}

test('dashboard: P&L/Capital/Equity tab strip, curve has variation', async ({ page }) => {
  await page.setViewportSize({ width: 1440, height: 1200 });
  await loginAsAdmin(page);
  await mockPulseEnv(page);
  await page.route('**/api/charts/intraday-equity**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(intradaySeries()) }));
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

  const card = page.locator('.cap-eq-tabbed').first();
  await expect(card).toBeVisible({ timeout: 20_000 });
  const tabs = card.locator('.algo-tab');
  await expect(tabs.nth(0)).toContainText('P&L');
  await expect(tabs.nth(1)).toContainText('Capital');
  await expect(tabs.nth(2)).toContainText('Equity');

  await tabs.nth(2).click();
  await expect(tabs.nth(2)).toHaveAttribute('aria-selected', 'true');
  await tabs.nth(1).click();
  await expect(tabs.nth(1)).toHaveAttribute('aria-selected', 'true');
  await tabs.nth(0).click();
  await expect(tabs.nth(0)).toHaveAttribute('aria-selected', 'true');

  const poly = page.locator('svg.eq-svg polyline').first();
  await expect(poly).toHaveAttribute('points', /\S/, { timeout: 15_000 });
  const pts = (await poly.getAttribute('points')).trim().split(/\s+/).map((s) => s.split(',').map(Number));
  const ys = pts.map(([, y]) => y);
  const ySpan = Math.max(...ys) - Math.min(...ys);
  // The chart is ~180px tall; a live-scaled curve must occupy a real fraction of it.
  expect(ySpan).toBeGreaterThan(15);
});
