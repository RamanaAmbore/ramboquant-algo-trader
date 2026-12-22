/**
 * trading_critical_toasts.spec.js
 *
 * Trading-critical errors now ALSO surface a short-lived in-app toast
 * (operator audit, 2026-09-30) — on top of, not instead of, the existing
 * inline error banners / logs / backend alerts, which are unchanged.
 * Scope is deliberately narrow per the operator's own framing ("trading-
 * critical only", not a blanket app-wide error-popup policy):
 *
 *  a) Order placement failure — a ticket submit that fails (network
 *     error, 4xx/5xx, or a preflight block) now also fires
 *     `toast.error(...)` from OrderTicket.svelte's submit() catch
 *     branch, in addition to the existing `.ot-err` inline banner.
 *     Covers every SymbolPanel/OrderTicket mount (this spec drives the
 *     dashboard's `.pha-order` modal entry point — same code path as
 *     /orders, /admin/derivatives, /console, /charts).
 *
 *  b) Chase-failure alerts — SKIPPED. No backend event for
 *     `_ch_exhaust_max_attempts` / `_ch_cancel_and_capture` reaches the
 *     frontend today (chase.py never calls the shared `_ws_broadcast`
 *     helper; only orders_postback.py does, for fills). Wiring a toast
 *     off a signal that doesn't exist would be a silent no-op, so this
 *     is intentionally not implemented here — see the task report.
 *
 *  c) Template-attach stall — REMOVED 2026-11 (Track 3, T3.4,
 *     Bracket/Template/GTT removal). `templateAttachToast.js` and its
 *     test suite are deleted; `template_id`/`attached_gtts_json` can
 *     never be populated by any live code path anymore, since the
 *     Bracket/template-attach engine itself (backend) is gone.
 *
 * Five quality dimensions:
 *  1. SSOT   — drives the real submit() catch-path / poll-loop paths,
 *              not a source-grep proxy for either surface.
 *  2. Perf   — no added polling; toast auto-dismiss timing unchanged
 *              from toastStore.svelte.js's own defaults.
 *  3. Stale  — (c) explicitly asserts NO toast before the threshold and
 *              exactly ONE after, across multiple poll ticks of the same
 *              failed-attach order — guards both the false-positive and
 *              the toast-per-poll spam regressions.
 *  4. Reuse  — both wirings call the existing `toast` API from
 *              toastStore.svelte.js; no parallel toast system invented.
 *  5. UX     — (a) asserts the existing inline `.ot-err` banner is
 *              STILL present (the toast is additive, not a replacement).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockOrderModalEnv } from './fixtures/groupA_orderModal.js';
import { pickSideAndQty } from './fixtures/ticketEnv.js';

test.describe('(a) Order placement failure — toast + inline banner both fire', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test('a rejected ticket POST shows an error toast AND keeps the inline banner', async ({ page }) => {
    await mockOrderModalEnv(page);
    // Boot mode on localhost defaults to 'idle' until the layout's first
    // /admin/execution/mode poll "upgrades" it — mock that poll so the
    // ticket's pre-submit idle-gate doesn't short-circuit before this
    // spec's actual target (the submit()-catch → toast wiring).
    await page.route('**/api/admin/execution/mode', (route) =>
      route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ mode: 'paper', allowed_modes: ['paper', 'live', 'shadow', 'sim', 'replay'], branch: 'dev' }),
      })
    );
    // Instruments + quote are mocked so the symbol picker and OrderDepth
    // don't depend on a live broker/instruments cache — this spec only
    // cares about the submit()-catch → toast wiring, not real market data.
    // Preflight (margin preview, fired on field change) must resolve —
    // otherwise it hangs against the (absent in this sandbox) real
    // backend and the submit button's debounced preview never settles.
    await page.route('**/api/orders/preflight', (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          ok: true, blocked: [],
          diagnostics: { basket_margin_used: 1000, available_margin: 500_000, margin_shortfall: 0 },
        }),
      })
    );
    await page.route('**/api/orders/ticket', (route) =>
      route.fulfill({
        status: 400,
        contentType: 'application/json',
        body: JSON.stringify({ detail: 'Margin insufficient for this order' }),
      })
    );

    await loginAsAdmin(page);
    await page.goto('/pulse', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.ag-root-wrapper').first()).toBeVisible({ timeout: 20_000 });
    await page.locator('button.pha-order').first().click();

    const modal = page.locator('.oes-modal').first();
    await expect(modal, 'order ticket modal must open').toBeVisible({ timeout: 8_000 });

    // The ticket is seeded with the recent symbol by mockOrderModalEnv, so side,
    // limit price and quantity are the only inputs this spec drives.
    await pickSideAndQty(page, 'BUY');

    const priceInput = page.locator('#ot-price').first();
    await expect(priceInput, 'limit price input must render for a LIMIT order').toBeVisible({ timeout: 8_000 });
    await priceInput.fill('2950');

    const submitBtn = page.locator('.oes-common-submit').first();
    await expect(submitBtn, 'submit must enable once side and price are set').toBeEnabled({ timeout: 15_000 });
    await submitBtn.click();

    // Existing inline error banner — unchanged behaviour, must still
    // appear (the toast is additive).
    const inlineErr = page.locator('.ot-err').first();
    await expect(inlineErr).toBeVisible({ timeout: 10_000 });
    await expect(inlineErr).toContainText(/margin/i);

    // NEW: a short-lived error toast fires alongside it.
    const errorToast = page.locator('.rbq-toast[role="alert"]').first();
    await expect(errorToast).toBeVisible({ timeout: 5_000 });
    await expect(errorToast).toContainText(/order failed/i);
  });
});
