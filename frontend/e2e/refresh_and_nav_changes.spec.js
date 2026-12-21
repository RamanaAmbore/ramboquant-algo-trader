// Verifies the bundle of UI changes:
//   • .algo-ts timestamp colour is sky-300 (#7dd3fc) — distinct from
//     the amber page-title chip.
//   • /automation header no longer carries a History pill (Activity
//     lives on /activity?tab=agent). /admin/alerts was removed
//     (2026-10 nav restructure) — folded into LogPanel's 'alerts' tab.
//   • /pulse toolbar carries a refresh icon button.
//   • /pulse sparkline column header reads "5d" (renamed from "Curve").
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockGroupCBookEnv } from './fixtures/groupC_strictEnv.js';
import { mockBrokerHealthEnv } from './fixtures/brokerHealthMock.js';

test.setTimeout(120000);

test('UI bundle: ts colour + automation header + pulse refresh + 5d header', async ({ page }) => {
  await loginAsAdmin(page);
  await mockGroupCBookEnv(page);
  // Refresh button title reads the broker-account roll-up; without it the
  // title is the API-unreachable state, not the refresh copy under test.
  await mockBrokerHealthEnv(page);

  // /automation — the History pill was removed; the timestamp computes to sky-300.
  await page.goto('/automation', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('a.history-pill')).toHaveCount(0);

  const ts = page.locator('.ats-now').first();
  await expect(ts).toBeVisible();
  const tsColor = await ts.evaluate((el) => getComputedStyle(el).color);
  console.log(`[/automation] .algo-ts color = ${tsColor}`);
  // The clock must paint with the info token. Resolve the token through a
  // probe element so the spec follows the palette rather than a hardcoded value.
  const infoToken = await page.evaluate(() => {
    const probe = document.createElement('span');
    probe.style.color = 'var(--c-info)';
    document.body.appendChild(probe);
    const c = getComputedStyle(probe).color;
    probe.remove();
    return c;
  });
  expect(tsColor).toBe(infoToken);

  // /pulse — toolbar refresh icon, and the 5d column header.
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await page.locator('.ag-row').first().waitFor({ timeout: 20000 });

  const refresh = page.locator('.rf-btn').first();
  await expect(refresh).toBeVisible();
  const refreshTitle = await refresh.getAttribute('title');
  console.log(`[/pulse] refresh button title = "${refreshTitle}"`);
  expect(refreshTitle).toMatch(/Refresh/);

  const fiveDHeader = page.locator('.ag-header-cell-text', { hasText: '5d' }).first();
  await expect(fiveDHeader).toBeVisible({ timeout: 10000 });

  // 5d column width pinned at 44 px (SVG 32 + 6 px padding each side).
  await page.setViewportSize({ width: 360, height: 800 });
  await page.waitForTimeout(800);
  const sparkCol = page.locator('[col-id="sparkline"]').first();
  const sparkBox = await sparkCol.boundingBox();
  console.log(`[/pulse mobile] sparkline col width = ${sparkBox?.width}`);
  expect(sparkBox?.width).toBe(44);

  // LTP column pinned at 77 px so five-digit instrument prices have
  // breathing room.
  const ltpCol = page.locator('[col-id="ltp"]').first();
  const ltpBox = await ltpCol.boundingBox();
  console.log(`[/pulse mobile] LTP col width = ${ltpBox?.width}`);
  expect(ltpBox?.width).toBe(77);
});
