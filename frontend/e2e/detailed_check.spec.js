// Dashboard Capital card: the margin table and the Cash row render their labelled
// figures. The card opens on the NAV tab; the Capital tab shows the margin
// utilisation table. Mocked behind the dead proxy (chart page env: book, funds,
// dashboard feeds). Desktop only: at narrower widths the Capital card stacks and the
// early return applies (in-spec, not a skip).
import { test, expect } from '@playwright/test';
import { mockChartPageEnv } from './fixtures/chartPageEnv.js';
import { LABELS } from '../src/lib/data/columnLabels.js';

test('dashboard Capital tab renders the margin table with labelled figures', async ({ page }) => {
  if (page.viewportSize().width < 1200) return;
  await mockChartPageEnv(page);
  await page.goto('/dashboard', { waitUntil: 'domcontentloaded' });

  await page.getByText('Capital', { exact: true }).first().click();

  await expect(page.locator('.bucket-subheader', { hasText: 'Cash & Funds' }).first(), 'the Cash & Funds panel must render').toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.bucket-subheader', { hasText: /margin utilisation/i }).first(), 'the margin utilisation table heading').toBeVisible();
  await expect(page.locator(':visible', { hasText: /^ZG0790$/ }).first(), 'the margin table lists the account').toBeVisible({ timeout: 15_000 });
  // The cash column is named from the shared label source since #206.
  await expect(page.getByText(LABELS.liveCash, { exact: true }).first(), 'the cash column label').toBeVisible();
});
