/**
 * Public /market — Daily Market Report tab status states (route-mocked).
 */
import { test, expect } from '@playwright/test';

const BODY = '### Headline\n\nIndices closed mixed.';

async function open(page, body) {
  await page.route('**/api/market/', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) }));
  await page.goto('/market', { waitUntil: 'domcontentloaded' });
  const panel = page.locator('#summary-panel');
  await expect(panel).toBeVisible({ timeout: 15_000 });
  return panel;
}

const base = { content: BODY, cycle_date: '2026-12-10', refreshed_at: '10 Dec 2026, 08:30 IST', stale: false, source: 'db' };

test.describe('Market Update tab — status states (mocked)', () => {
  test('ok: no banner, no badge', async ({ page }) => {
    const panel = await open(page, { ...base, status: 'ok', age_days: 0, generated_by: 'ai' });
    await expect(panel.locator('.market-report')).toContainText('Indices closed mixed.');
    await expect(panel.getByTestId('market-stale-banner')).toHaveCount(0);
    await expect(panel.getByTestId('market-digest-badge')).toHaveCount(0);
  });

  test('stale N days: banner + as-of date', async ({ page }) => {
    const panel = await open(page, { ...base, status: 'stale', age_days: 6, stale: true, generated_by: 'ai' });
    await expect(panel.getByTestId('market-stale-banner'))
      .toHaveText('Market update is 6 days old — fresh analysis temporarily unavailable');
    await expect(page.getByTestId('market-asof')).toContainText('As of 10 Dec 2026, 08:30 IST');
    await expect(panel.locator('.market-report')).toContainText('Indices closed mixed.');
  });

  test('stale 1 day: singular', async ({ page }) => {
    const panel = await open(page, { ...base, status: 'stale', age_days: 1, stale: true });
    await expect(panel.getByTestId('market-stale-banner')).toContainText('1 day old');
  });

  test('stale with unknown age', async ({ page }) => {
    const panel = await open(page, { ...base, status: 'stale', age_days: null, stale: true });
    await expect(panel.getByTestId('market-stale-banner')).toContainText('older than expected');
  });

  test('digest: badge shown, never says AI analysis', async ({ page }) => {
    const panel = await open(page, { ...base, status: 'ok', age_days: 0, generated_by: 'digest' });
    await expect(panel.getByTestId('market-digest-badge'))
      .toHaveText('Auto-generated snapshot — AI summary temporarily unavailable');
    await expect(panel.getByTestId('market-stale-banner')).toHaveCount(0);
  });

  test('pending: friendly text, no banner', async ({ page }) => {
    const panel = await open(page, { ...base, content: 'Market report is temporarily unavailable.', status: 'pending', age_days: null, generated_by: null });
    await expect(panel.getByText("Today's market report isn't ready yet.")).toBeVisible();
    await expect(panel.getByTestId('market-stale-banner')).toHaveCount(0);
  });

  test('legacy payload without new fields: unchanged', async ({ page }) => {
    const panel = await open(page, base);
    await expect(panel.locator('.market-report')).toContainText('Indices closed mixed.');
    await expect(panel.getByTestId('market-stale-banner')).toHaveCount(0);
    await expect(panel.getByTestId('market-digest-badge')).toHaveCount(0);
    await expect(page.getByText('Refreshed at 10 Dec 2026, 08:30 IST')).toBeVisible();
  });

  test('stale + digest on mobile: no horizontal overflow', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile-portrait', 'mobile-portrait only');
    const panel = await open(page, { ...base, status: 'stale', age_days: 12, stale: true, generated_by: 'digest' });
    await expect(panel.getByTestId('market-stale-banner')).toBeVisible();
    await expect(panel.getByTestId('market-digest-badge')).toBeVisible();
    const overflow = await page.evaluate(() => {
      const el = document.scrollingElement || document.documentElement;
      return el.scrollWidth - el.clientWidth;
    });
    expect(overflow).toBeLessThanOrEqual(0);
  });
});
