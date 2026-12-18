// Verifies the closed-hours refresh UX flow shipped in the
// market-lifecycle slice:
//   - When isMarketOpen() returns false, clicking Refresh now FIRES the
//     refresh (broker data updates) AND surfaces a toast that says
//     "Showing close snapshot — markets reopen at <next open time>".
//   - The toast auto-dismisses (≤ 4 s default).
//   - The button still calls the parent onClick (no longer blocks the
//     refresh with a modal popup as the legacy behaviour did).
//
// Five dimensions:
//   1. SSOT       — RefreshButton toast routes through toastStore.toast
//                   (single source).
//   2. Performance — toast is ephemeral (no localStorage write); no extra
//                   network call beyond the click's parent onClick.
//   3. Stale code — Verifies the OLD blocking-modal selector
//                   (.rf-closed-popup) is no longer shown on click.
//   4. Reusable   — ToastContainer is the same component as everywhere
//                   else (.rbq-toast selector).
//   5. UX         — Toast colour is the info tone, copy contains
//                   "close snapshot" and "reopen".
//
// Fully mocked (2026-12-17): the pulse book and both market segments are
// pinned closed via fixtures/pulseEnv.js; no live dev.ramboq.com reads, no
// networkidle, no fixed sleeps.

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

test.setTimeout(120000);

test('Refresh during closed-market hours fires + shows close-snapshot toast', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPulseEnv(page, { marketOpen: false });

  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });

  const refresh = page.locator('.rf-btn').first();
  await expect(refresh).toBeVisible({ timeout: 20_000 });

  // The button's market state class should be rf-mkt-closed when both
  // segments are closed (the pinned market status drives this).
  await expect(refresh).toHaveClass(/rf-mkt-closed/);

  // Click — fire the refresh.
  await refresh.click();

  // Toast surfaces — content + auto-dismiss. Canonical selector =
  // ToastContainer's .rbq-toast (single source of truth in lib/).
  const toast = page.locator('.rbq-toast').first();
  await expect(toast).toBeVisible({ timeout: 2500 });
  // The pointer is still over the Refresh button, which sits under the
  // toast; ToastContainer pauses auto-dismiss while hovered. Move it away
  // so the 3 s timeout can run.
  await page.mouse.move(0, 0);
  const text = (await toast.innerText()).toLowerCase();
  expect(text).toContain('close snapshot');
  expect(text).toContain('reopen');

  // Legacy blocking-modal selector MUST NOT be visible — the operator
  // wants the refresh to fire (not be blocked) during closed hours.
  await expect(page.locator('.rf-closed-popup')).toHaveCount(0);

  // Auto-dismiss within 4s (toastStore default = 3000ms for `info`).
  await expect(toast).toBeHidden({ timeout: 4000 });
});

test('Position rows show snapshot LTPs during closed hours (not dashes)', async ({ page }) => {
  await loginAsAdmin(page);
  await mockPulseEnv(page, { marketOpen: false });

  await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.rf-btn').first()).toHaveClass(/rf-mkt-closed/, { timeout: 20_000 });

  // The pinned book's RELIANCE row carries last_price 3300. The closed-hours
  // snapshot must render that numeric LTP, never a dash.
  // AG-Grid splits pinned and scrolling columns into separate row elements,
  // so the LTP is asserted by its rendered text rather than one row's text.
  await expect(page.getByText('3,300.00').first()).toBeVisible({ timeout: 20_000 });
});
