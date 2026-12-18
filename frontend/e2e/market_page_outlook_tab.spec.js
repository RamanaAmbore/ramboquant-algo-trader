/**
 * Public /market page — Market Outlook tab (third tab)
 *
 * No prior spec covered /market, so this file pins the tab the outlook
 * work added (alongside the existing Daily Market Report and News feed
 * tabs, same tablist/tabpanel pattern).
 *
 * Contract under test:
 *   - "Market Outlook" tab button switches the visible tabpanel to
 *     #outlook-panel and removes the other two panels from the DOM.
 *   - GET /api/market/outlook returns { content, cycle_date,
 *     refreshed_at, stale, source }.
 *   - Cold/empty state: content begins "Market outlook has not been
 *     generated yet..." and renders the .market-empty block with NO retry
 *     button (DB-only route, no live-Gemini fallback).
 *   - Otherwise content renders through renderMarkdown() into .market-report.
 *
 * The empty-vs-content state is data-dependent, so the assertions accept
 * whichever state the target actually serves rather than assuming one.
 * Public page — no login needed.
 */

import { test, expect } from '@playwright/test';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const OUTLOOK_EMPTY_TITLE = "Today's market outlook isn't ready yet.";

async function openOutlookTab(page) {
  await mockMarketStatus(page);
  await page.goto('/market');
  const tab = page.getByRole('tab', { name: 'Market Outlook' });
  await expect(tab).toBeVisible({ timeout: 15_000 });
  // SSR paints the tablist before Svelte hydrates; a click that lands in
  // that gap is dropped. Retry the click until the selection sticks.
  await expect(async () => {
    await tab.click();
    await expect(tab).toHaveAttribute('aria-selected', 'true', { timeout: 1_000 });
  }).toPass({ timeout: 15_000 });
  const panel = page.getByRole('tabpanel');
  await expect(panel).toHaveAttribute('id', 'outlook-panel');
  return panel;
}

// The outlook is generated once a day, so the live state (empty / content /
// unavailable) depends on when the spec runs. Pin the pending state for the
// structural tests below; the status-state describe further down covers every
// other state against its own mock.
const PENDING_OUTLOOK = {
  content: 'Market outlook has not been generated yet. Check back after 08:00 IST.',
  cycle_date: null, refreshed_at: '', stale: true, source: 'db', status: 'pending', unavailable_days: null,
};

test.describe('Public /market page — Market Outlook tab', () => {
  test.beforeEach(async ({ page }) => {
    await page.route('**/api/market/outlook', (route) => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify(PENDING_OUTLOOK),
    }));
  });

  test('tab button switches to the outlook tabpanel and hides the others', async ({ page }) => {
    await page.goto('/market');

    const summaryTab = page.getByRole('tab', { name: 'Daily Market Report' });
    const newsTab = page.getByRole('tab', { name: 'News feed' });
    const outlookTab = page.getByRole('tab', { name: 'Market Outlook' });
    await expect(summaryTab).toHaveAttribute('aria-selected', 'true');
    await expect(outlookTab).toHaveAttribute('aria-selected', 'false');

    // Retry the click until hydration has wired the handler (see openOutlookTab).
    await expect(async () => {
      await outlookTab.click();
      await expect(outlookTab).toHaveAttribute('aria-selected', 'true', { timeout: 1_000 });
    }).toPass({ timeout: 15_000 });

    await expect(summaryTab).toHaveAttribute('aria-selected', 'false');
    await expect(newsTab).toHaveAttribute('aria-selected', 'false');

    // Svelte {#if}/{:else} chain: only the active panel is mounted.
    await expect(page.getByRole('tabpanel')).toHaveCount(1);
    await expect(page.locator('#outlook-panel')).toBeVisible();
    await expect(page.locator('#summary-panel')).toHaveCount(0);
    await expect(page.locator('#news-panel')).toHaveCount(0);
  });

  test('pending outlook renders the not-yet-generated empty state once loaded', async ({ page }) => {
    const panel = await openOutlookTab(page);

    // Wait out the loading placeholder regardless of which state follows.
    await expect(panel.getByText('Loading market outlook…')).toHaveCount(0, { timeout: 15_000 });

    const emptyBlock = panel.locator('.market-empty');
    const contentBlock = panel.locator('.market-report');
    const noneBlock = panel.getByText('No market outlook available.');
    const errorBlock = panel.locator('[role="alert"]');

    // The pinned pending response must land in the empty placeholder; a
    // content, "no outlook" or error block here is a real regression.
    await expect(emptyBlock.getByText(OUTLOOK_EMPTY_TITLE)).toBeVisible({ timeout: 15_000 });
    await expect(contentBlock).toHaveCount(0);
    await expect(noneBlock).toHaveCount(0);
    await expect(errorBlock).toHaveCount(0);
  });

  test('outlook panel never shows a retry button, in either state', async ({ page }) => {
    const panel = await openOutlookTab(page);
    await expect(panel.getByText('Loading market outlook…')).toHaveCount(0, { timeout: 15_000 });

    // Empty state is DB-only and deliberately retry-less; content state has
    // no retry affordance either. Contrast: the summary tab's empty state
    // does carry .market-empty-retry.
    await expect(panel.locator('.market-empty-retry')).toHaveCount(0);
    await expect(panel.getByRole('button', { name: /retry/i })).toHaveCount(0);
  });

  test('GET /api/market/outlook returns the documented response shape', async ({ page }) => {
    const res = await page.request.get('/api/market/outlook');
    expect(res.ok()).toBeTruthy();
    const body = await res.json();
    expect(body).toHaveProperty('content');
    expect(body).toHaveProperty('cycle_date');
    expect(body).toHaveProperty('refreshed_at');
    expect(body).toHaveProperty('stale');
    expect(body).toHaveProperty('source');
    expect(typeof body.content).toBe('string');
  });

  test('mobile portrait: outlook tab renders without horizontal scroll', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile-portrait', 'mobile-portrait only');

    const panel = await openOutlookTab(page);
    await expect(panel.getByText('Loading market outlook…')).toHaveCount(0, { timeout: 15_000 });

    const overflow = await page.evaluate(() => {
      const el = document.scrollingElement || document.documentElement;
      return el.scrollWidth - el.clientWidth;
    });
    expect(overflow).toBeLessThanOrEqual(0);
  });
});

// ── Deterministic status states (route-mocked) ────────────────────────────
const PLACEHOLDER = 'Market outlook has not been generated yet. Check back after 08:00 IST.';

async function mockOutlook(page, body) {
  await page.route('**/api/market/outlook', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) }));
}

test.describe('Market Outlook tab — status states (mocked)', () => {
  test('ok: markdown renders, no unavailable notice', async ({ page }) => {
    await mockOutlook(page, { content: '## Thesis\n\nBody text.', cycle_date: '2026-12-15',
      refreshed_at: '15 Dec 2026, 08:30 IST', stale: false, source: 'db', status: 'ok', unavailable_days: null });
    const panel = await openOutlookTab(page);
    await expect(panel.locator('.market-report')).toContainText('Body text.', { timeout: 15_000 });
    await expect(panel.getByTestId('outlook-unavailable')).toHaveCount(0);
    await expect(panel.locator('.market-empty')).toHaveCount(0);
  });

  test('pending: friendly not-ready text', async ({ page }) => {
    await mockOutlook(page, { content: PLACEHOLDER, cycle_date: null, refreshed_at: '',
      stale: true, source: 'db', status: 'pending', unavailable_days: null });
    const panel = await openOutlookTab(page);
    await expect(panel.getByText(OUTLOOK_EMPTY_TITLE)).toBeVisible();
    await expect(panel.getByTestId('outlook-unavailable')).toHaveCount(0);
  });

  test('unavailable (3 days): notice + days ago', async ({ page }) => {
    await mockOutlook(page, { content: PLACEHOLDER, cycle_date: null, refreshed_at: '',
      stale: true, source: 'db', status: 'unavailable', unavailable_days: 3 });
    const panel = await openOutlookTab(page);
    await expect(panel.getByText('Market outlook is temporarily unavailable')).toBeVisible();
    await expect(panel.getByText('Last updated 3 days ago')).toBeVisible();
    await expect(panel.getByText(OUTLOOK_EMPTY_TITLE)).toHaveCount(0);
  });

  test('unavailable (1 day): singular', async ({ page }) => {
    await mockOutlook(page, { content: '', cycle_date: null, refreshed_at: '',
      stale: true, source: 'db', status: 'unavailable', unavailable_days: 1 });
    const panel = await openOutlookTab(page);
    await expect(panel.getByText('Last updated 1 day ago')).toBeVisible();
  });

  test('unavailable (null): has not been generated yet', async ({ page }) => {
    await mockOutlook(page, { content: '', cycle_date: null, refreshed_at: '',
      stale: true, source: 'db', status: 'unavailable', unavailable_days: null });
    const panel = await openOutlookTab(page);
    await expect(panel.getByText('Market outlook is temporarily unavailable')).toBeVisible();
    await expect(panel.getByText('Market outlook has not been generated yet.')).toBeVisible();
  });

  test('stale-but-present outlook renders content unchanged', async ({ page }) => {
    await mockOutlook(page, { content: '## Old thesis\n\nStale body.', cycle_date: '2026-12-10',
      refreshed_at: '10 Dec 2026', stale: true, source: 'db', status: 'ok', unavailable_days: null });
    const panel = await openOutlookTab(page);
    await expect(panel.locator('.market-report')).toContainText('Stale body.');
  });

  test('unavailable state has no horizontal overflow (mobile)', async ({ page }, testInfo) => {
    test.skip(testInfo.project.name !== 'mobile-portrait', 'mobile-portrait only');
    await mockOutlook(page, { content: '', cycle_date: null, refreshed_at: '',
      stale: true, source: 'db', status: 'unavailable', unavailable_days: 12 });
    const panel = await openOutlookTab(page);
    await expect(panel.getByTestId('outlook-unavailable')).toBeVisible();
    const overflow = await page.evaluate(() => {
      const el = document.scrollingElement || document.documentElement;
      return el.scrollWidth - el.clientWidth;
    });
    expect(overflow).toBeLessThanOrEqual(0);
  });
});
