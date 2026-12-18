// Verify the dashboard's Intraday/Performance tabbed card + the
// Capital/Equity header-timestamp removal + the chart x-axis label
// removal.
//
// Fully mocked (2026-12-17): the pulse book + pinned market status come from
// fixtures/pulseEnv.js, and the intraday equity buffer is served from a fixed
// in-test series. No live dev.ramboq.com reads, no networkidle, no fixed sleeps.

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

/** Two intraday points inside the current session, so the chart always has data. */
function intradayPoints() {
  const now = Date.now();
  return [
    { ts: new Date(now - 40 * 60_000).toISOString(), pnl: 1000 },
    { ts: new Date(now - 20 * 60_000).toISOString(), pnl: 3000 },
  ];
}

/** @param {import('@playwright/test').Page} page */
async function mockDashboard(page) {
  await mockPulseEnv(page, { marketOpen: true });
  await page.route((url) => new URL(url).pathname === '/api/charts/intraday-equity', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ points: intradayPoints() }),
    });
  });
}

/** The Trend card's own tab strip (NAV is the default tab). */
function trendTabs(page) {
  return page.locator('.row1-col-chart').first().getByRole('tab');
}

/** The Intraday panel — the card-body that owns the intraday equity SVG. */
function intradayPanel(page) {
  return page.locator('.row1-col-chart').first().locator('.card-body').nth(1);
}

test('dashboard tabbed chart + header cleanup', async ({ page }) => {
  await loginAsAdmin(page);
  await mockDashboard(page);
  await page.setViewportSize({ width: 1440, height: 1000 });
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

  // (a) The Trend card's header tab strip holds NAV | Intraday | Performance,
  //     with NAV the default (operator: NAV is the default chart tab).
  const chartCard = page.locator('.row1-col-chart').first();
  await expect(chartCard).toBeVisible({ timeout: 20_000 });
  const tabs = trendTabs(page);
  await expect(tabs).toHaveCount(3);
  await expect(tabs.nth(0)).toHaveText('NAV');
  await expect(tabs.nth(1)).toHaveText('Intraday');
  await expect(tabs.nth(2)).toHaveText('Performance');
  await expect(tabs.nth(0)).toHaveAttribute('aria-selected', 'true');

  // (b) Intraday tab — the mocked series renders the equity SVG.
  await tabs.nth(1).click();
  const eqSvg = intradayPanel(page).locator('svg.eq-svg').first();
  await expect(eqSvg).toBeVisible({ timeout: 20_000 });

  // (c) Performance tab — PnlAnalysis renders; the standalone old
  //     .dash-pnl-details card is gone.
  await tabs.nth(2).click();
  await expect(chartCard.locator('.card-body').nth(2)).toBeVisible();
  await expect(page.locator('.dash-pnl-details')).toHaveCount(0);

  // (d) Back to Intraday.
  await tabs.nth(1).click();
  await expect(eqSvg).toBeVisible();

  // (e) Capital/Equity card header — bucket-refresh-chip is GONE.
  const capEqCard = page.locator('.cap-eq-tabbed').first();
  await expect(capEqCard).toBeVisible();
  await expect(capEqCard.locator('.bucket-refresh-chip')).toHaveCount(0);

  // (f) Intraday SVG: no x-axis HH:MM text labels (y-axis labels are
  //     text-anchor="start" on the right edge, so they do not count).
  await expect(eqSvg.locator('text[text-anchor="middle"]')).toHaveCount(0);
});

// 2026-12-01 operator report: the equity curve's rightmost point must agree
// with the live "P&L TODAY" stat. Hovering the right edge shows a ΔH+ΔP
// tooltip value matching the stat, on desktop and mobile viewports.
for (const vp of [
  { name: 'desktop', width: 1440, height: 1000 },
  { name: 'mobile',  width: 390,  height: 844 },
]) {
  test(`dashboard intraday chart right-edge matches live P&L TODAY stat — ${vp.name}`, async ({ page }) => {
    await loginAsAdmin(page);
    await mockDashboard(page);
    await page.setViewportSize({ width: vp.width, height: vp.height });
    await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

    const chartCard = page.locator('.row1-col-chart').first();
    await trendTabs(page).nth(1).click();
    const eqSvg = intradayPanel(page).locator('svg.eq-svg').first();
    await expect(eqSvg).toBeVisible({ timeout: 20_000 });

    const statVal = chartCard
      .locator('.eq-stat', { has: page.locator('.eq-stat-k', { hasText: 'P&L TODAY' }) })
      .locator('.eq-stat-v')
      .first();
    await expect(statVal).not.toHaveText('—');
    const statText = (await statVal.innerText()).trim();
    const statNum = Number(statText.replace(/[₹,+]/g, ''));
    expect(Number.isFinite(statNum), `P&L TODAY stat parses as a number: "${statText}"`).toBe(true);

    const box = await eqSvg.boundingBox();
    expect(box, 'eq-svg has a bounding box').toBeTruthy();
    // Hover 1px inside the right edge — maps to the domain's tMax, which is
    // always the live tail point.
    await page.mouse.move(box.x + box.width - 1, box.y + box.height / 2);

    const tooltipRow = chartCard.locator('.chart-tooltip-row', {
      has: page.locator('.chart-tooltip-label', { hasText: 'ΔH+ΔP' }),
    }).first();
    await expect(tooltipRow).toBeVisible();
    const tooltipText = (await tooltipRow.locator('.chart-tooltip-value').innerText()).trim();
    const tooltipNum = Number(tooltipText.replace(/[₹,+]/g, ''));
    expect(Number.isFinite(tooltipNum), `tooltip value parses as a number: "${tooltipText}"`).toBe(true);

    // Both are ₹-rounded integers off the same live figure.
    expect(Math.abs(tooltipNum - statNum), 'chart right-edge matches P&L TODAY stat').toBeLessThanOrEqual(5);
  });
}
