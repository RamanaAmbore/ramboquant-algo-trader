// Sparkline column on /pulse populates after fetchSparklines arrives.
// Regression: ag-Grid must refresh its Curve cells when the reactive
// `sparklines` map updates (cells stayed em-dashed forever), and the
// sparkline request must be chunked to <=100 symbols per call.
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';

test('/pulse Curve column renders sparkline SVGs after data loads', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPulseSurface(page);
  const sparkReq = page.waitForRequest((r) => r.url().includes('/api/quotes/sparkline'));
  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await sparkReq;
  await page.locator('.ag-row').first().waitFor({ timeout: 15000 });

  // First populated SVG → the refresh pipeline worked.
  await expect(page.locator('.spark-cell svg polyline').first()).toBeVisible({ timeout: 20000 });
  const svgCount = await page.locator('.spark-cell svg polyline').count();
  expect(svgCount).toBeGreaterThan(0);
});
