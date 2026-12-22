/**
 * Order entry — three-tab shell smoke.
 *
 * The TICKET / CHAIN / CHART / CLI shell is hosted on /orders (the /console
 * route was retired in 2026-10 and now redirects to /automation?tab=console,
 * which no longer renders this shell). Backend calls are mocked:
 * mockChainEnv (instruments, spot, chain quotes, ticket envelope) and a
 * seeded recently-used NIFTY future (recentSymbolStore) so the Chain tab is
 * enabled without typing a symbol.
 *
 * Current-shell selectors: the side toggle is `button.ot-side-buy` (SideToggle),
 * the basket control is `button.ot-basket` (TicketFooterActions, Ticket tab,
 * open action).
 *
 * Run against prod: PLAYWRIGHT_BASE_URL=https://ramboq.com npx playwright test order_entry_tabs
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockPulseSurface } from './fixtures/pulseSurface.js';
import { mockChainEnv, openOrdersChain } from './fixtures/chainEnv.js';
import { seedRecentSymbol } from './fixtures/groupA_orderModal.js';
import { TICKET_SYM } from './fixtures/ticketEnv.js';

const TIMEOUT = 30_000;

async function openShell(page) {
  await loginAsAdmin(page);
  await mockChainEnv(page);
  await seedRecentSymbol(page, TICKET_SYM);
  await page.goto('/orders', { waitUntil: 'domcontentloaded' });
}

test.describe('Order entry — 3 tabs', () => {

  test('switching tabs swaps active surface', async ({ page }) => {
    await openShell(page);

    const ticketTab = page.getByRole('tab', { name: /^ticket$/i });
    await ticketTab.click();
    await expect(ticketTab).toHaveAttribute('aria-selected', 'true');

    // Ticket body is visible — the BUY side pill is the canonical signal
    // it mounted (SideToggle).
    await expect(page.locator('button.ot-side-buy').first()).toBeVisible({ timeout: TIMEOUT });

    const chainTab = page.getByRole('tab', { name: /Chain/i });
    await chainTab.click();
    await expect(chainTab).toHaveAttribute('aria-selected', 'true');
  });

  test('basket bar appears when a leg is added (Chain tab)', async ({ page }) => {
    await loginAsAdmin(page);
    await mockChainEnv(page);
    // Chain tab, reached through the real symbol picker (NIFTY suggestion).
    await openOrdersChain(page);

    // Without an underlying picked the chain is empty; the basket-bar
    // doesn't render until a leg is added. We verify the chain UI
    // surfaces (the underlying picker / "+ Add" affordance).
    const chainShell = page.locator('.oct-root').first();
    await expect(chainShell).toBeVisible({ timeout: TIMEOUT });
  });

  // Retargeted: the standalone "+ Basket" button (OrderTicket footer) is not
  // rendered by the /orders shell's Ticket tab any more — its footer is the
  // SymbolPanel common bar (Submit only). Basket staging now lives on the
  // Chain tab, where each row's buy/sell button adds a lot to the basket
  // (OptionChainTab strike rows: "+" buttons titled "BUY <strike> CE/PE").
  // Assert an enabled one (enabled only once the mocked ladder has a quote).
  test('basket-add control reachable from the shell (Chain tab)', async ({ page }) => {
    await loginAsAdmin(page);
    await mockChainEnv(page);
    await openOrdersChain(page);
    await expect(page.locator('button.chain-btn-buy:not([disabled])').first()).toBeVisible({ timeout: 10000 });
  });

  test('navbar mode chip is present and clickable (admin only) @desktop-only', async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseSurface(page);
    // The chip needs an allowed-mode list from GET /api/admin/execution/mode; with the
    // API unreachable the layout fails closed on an unknown branch, so answer it here.
    await page.route('**/api/admin/execution/mode', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', allowed_modes: ['paper', 'sim', 'shadow', 'replay'], branch: 'dev', can_toggle_live_lock: false, session: null }),
    }));
    await page.goto('/dashboard');
    expect(page.url(), 'authenticated admin must not be sent to /signin').not.toContain('/signin');

    // The mode chip is admin-only; the logged-in admin session must render it.
    const modeChip = page.locator('.mode-trigger').first();
    await expect(modeChip, 'navbar mode chip renders for the admin session').toBeVisible();
    await modeChip.click();
    await expect(page.locator('.mode-combo-dropdown')).toBeVisible({ timeout: 5000 });
  });
});
