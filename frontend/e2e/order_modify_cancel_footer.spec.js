/**
 * order_modify_cancel_footer.spec.js
 *
 * Issue #24 (modify defect): in the Modify modal the shared footer used to
 * show only a bare BUY/SELL submit - no "Modify Order" label and no Cancel
 * Order button - because SymbolPanel hides OrderTicket's own footer
 * (actionsHidden = actionsHidden || showCommonActions) and the shared
 * SymbolPanelFooter had no modify branch.
 *
 * Mocked browser spec (no live API): opens the ticket through the dev
 * __stores hook with action='modify', asserts the label, the Cancel Order
 * button, that Cancel fires DELETE /api/orders/<id> exactly once and closes
 * the modal, that Modify fires PUT, and that no draft D prefix ever shows.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockTicketEnv, TICKET_SYM } from './fixtures/ticketEnv.js';
import { mockChainInstruments } from './fixtures/chainInstruments.js';

/** The Modify modal's submit: the one sharing a footer row with Cancel Order. */
const MODAL_SUBMIT = (page) => page.locator('.oes-common-actions:has(.oes-common-cancel-order) .oes-common-submit');

const MODIFY_DETAIL = {
  order_id: 'ORD1', tradingsymbol: TICKET_SYM, exchange: 'NFO',
  transaction_type: 'BUY', quantity: 75, price: 25100, trigger_price: 0,
  product: 'NRML', order_type: 'LIMIT', account: 'ZG0790',
};

/** Open the Modify modal the way the pencil does: the Activity card's
 *  `lp:modify-order` event on the /orders page. */
async function openModify(page) {
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await mockTicketEnv(page);
  await mockChainInstruments(page);
  await loginAsAdmin(page);
  await page.goto('/orders', { waitUntil: 'domcontentloaded' });
  const card = page.locator('.bucket-card-activity').first();
  await expect(card).toBeVisible({ timeout: 15_000 });
  await page.evaluate((detail) => {
    document.querySelector('.bucket-card-activity')
      ?.dispatchEvent(new CustomEvent('lp:modify-order', { bubbles: true, detail }));
  }, MODIFY_DETAIL);
  // The /orders page also carries an inline entry shell; the Modify modal is
  // the one holding the Cancel Order button.
  await expect(page.locator('.oes-common-cancel-order')).toBeVisible({ timeout: 8_000 });
}

test.describe('Modify modal footer - Modify Order label + Cancel Order', () => {
  test('shows "Modify Order" and a Cancel Order button, never the draft D prefix', async ({ page }) => {
    await openModify(page);
    const submit = MODAL_SUBMIT(page);
    await expect(submit).toBeVisible({ timeout: 8_000 });
    await expect(submit).toContainText('Modify Order');
    const label = (await submit.textContent()) || '';
    expect(label).not.toMatch(/^\s*(BUY|SELL)\s*$/i);
    expect(label).not.toMatch(/^Modify\s*·/);
    await expect(page.locator('.oes-common-cancel-order')).toBeVisible();
    await expect(page.locator('.oes-common-cancel-order')).toContainText('Cancel Order');
    expect((await submit.getAttribute('class')) || '').not.toContain('draft-d-prefix');
    // Both buttons stay inside the viewport (mobile-first).
    const vw = page.viewportSize().width;
    for (const sel of ['.oes-common-cancel-order', '.oes-common-submit']) {
      const b = await page.locator(sel === '.oes-common-submit' ? '.oes-common-actions:has(.oes-common-cancel-order) .oes-common-submit' : sel).first().boundingBox();
      expect(b.x).toBeGreaterThanOrEqual(0);
      expect(b.x + b.width).toBeLessThanOrEqual(vw);
    }
  });

  test('Cancel Order fires one DELETE for the order and closes the modal', async ({ page }) => {
    const deletes = [];
    await page.route('**/api/orders/ORD1**', async (route) => {
      if (route.request().method() === 'DELETE') {
        deletes.push(route.request().url());
        return route.fulfill({ status: 200, contentType: 'application/json', body: '{"status":"ok"}' });
      }
      return route.fallback();
    });
    await openModify(page);
    await page.locator('.oes-common-cancel-order').click();
    await expect.poll(() => deletes.length, { message: 'one DELETE issued' }).toBe(1);
    expect(deletes[0]).toContain('/api/orders/ORD1');
    await expect(page.locator('.oes-common-cancel-order'), 'modal closed after cancel').toHaveCount(0, { timeout: 8_000 });
  });

  test('Modify Order submits a PUT for the order, not a new placement', async ({ page }) => {
    const puts = [];
    const posts = [];
    await page.route('**/api/orders/**', async (route) => {
      const m = route.request().method();
      if (m === 'PUT') {
        puts.push(route.request().url());
        return route.fulfill({ status: 200, contentType: 'application/json', body: '{"order_id":"ORD1","status":"ok"}' });
      }
      if (m === 'POST') { posts.push(route.request().url()); }
      return route.fallback();
    });
    await openModify(page);
    const submit = MODAL_SUBMIT(page);
    await expect(submit).toBeEnabled({ timeout: 8_000 });
    await submit.click();
    await expect.poll(() => puts.length, { message: 'one PUT issued' }).toBe(1);
    expect(puts[0]).toContain('/api/orders/ORD1');
    expect(posts.filter((u) => /\/orders\/(ticket|basket)/.test(u))).toHaveLength(0);
  });

  test('a slow modify is waited for, and one with no answer never reads as modified', async ({ page }) => {
    await page.clock.install();
    let puts = 0;
    await page.route('**/api/orders/ORD1**', async (route) => {
      if (route.request().method() !== 'PUT') return route.fallback();
      puts += 1; // never answered
    });
    await openModify(page);
    const submit = MODAL_SUBMIT(page);
    await expect(submit).toBeEnabled({ timeout: 8_000 });
    await submit.click();
    await expect.poll(() => puts).toBe(1);
    const failed = page.getByText('Modify not confirmed (timed out)').first();
    await page.clock.fastForward(60_000); // past the 15 s default
    await expect(failed).toHaveCount(0);
    await page.clock.fastForward(61_000);
    await expect(failed).toBeVisible({ timeout: 8_000 });
    await expect(page.getByText('Order #ORD1 modified')).toHaveCount(0);
  });

  for (const status of [502, 504]) {
    test(`a proxy ${status} on modify reads as not confirmed`, async ({ page }) => {
      await page.route('**/api/orders/ORD1**', async (route) => {
        if (route.request().method() !== 'PUT') return route.fallback();
        return route.fulfill({ status, contentType: 'text/html', body: '<html></html>' });
      });
      await openModify(page);
      await MODAL_SUBMIT(page).click();
      await expect(page.getByText('Modify not confirmed (timed out)').first()).toBeVisible({ timeout: 8_000 });
      await expect(page.getByText('Order #ORD1 modified')).toHaveCount(0);
    });
  }
});
