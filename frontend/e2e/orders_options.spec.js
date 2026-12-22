/**
 * Order placement from /admin/derivatives — the multi-leg strategy
 * workspace.
 *
 * The chain picker (where +CE / +PE / +FUT pills land legs) is gated
 * behind "exactly one account selected" — the page disables the
 * `+` toggle until the operator narrows to a single account so every
 * leg has an unambiguous routing target.
 *
 * Test scope:
 *   1. Page mounts with the picker bar (Account / Underlying / Expiry).
 *   2. Picking a single account enables the chain-picker toggle.
 *   3. (Optional) Opening the chain picker exposes pill / info
 *      buttons. The chain takes 1-2 broker round-trips to render; we
 *      skip when no contracts surface within the timeout — it usually
 *      indicates a Kite outage or an expired session, not a UI bug.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin }  from './fixtures/auth.js';
import { mockDerivativesApi } from './fixtures/derivMock.js';

// Retired: the derivatives page dropped its Chain button in 0e31eee0e (the
// page-header Order icon opens OrderTicket, the canonical chain path). The
// removed chain-picker tests ('account selection enables the chain picker' and
// 'opening the chain picker exposes +/- buy/sell pills') are covered by
// order_entry_tabs.spec.js (Chain-tab basket add) and chain_place_mode.spec.js.
const TIMEOUT = 30_000;

test.describe('Order placement · /admin/derivatives', () => {

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockDerivativesApi(page);
    await page.goto('/admin/derivatives');
    await expect(page.locator('#opt-und')).toBeVisible({ timeout: TIMEOUT });
  });

  test('picker bar mounts (account / underlying / expiry)', async ({ page }) => {
    // Three Select triggers identified by stable ids.
    await expect(page.locator('#opt-acct')).toBeVisible();
    await expect(page.locator('#opt-und')).toBeVisible();
    await expect(page.locator('#opt-exp')).toBeVisible();
  });
});
