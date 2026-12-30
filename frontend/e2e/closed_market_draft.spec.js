/**
 * Exchange closed: the ticket's LTP, default limit, cost estimate and saved
 * draft all come from the stored close-time price (batch quote route), and a
 * draft stays fully usable. All APIs mocked. Chain cells and chain drafts are
 * covered by order_ticket_draft_issue24.spec.js.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockDrafts } from './fixtures/draftsMock.js';
import { openOrdersTicket, pickSideAndQty, TICKET_SYM } from './fixtures/ticketEnv.js';
import { mockChainInstruments } from './fixtures/chainInstruments.js';

test.setTimeout(90_000);

const SNAP = 25050;   // stored close; the /quote mock answers 25100

test('closed market: snapshot LTP fills the ticket, the bar and the draft', async ({ page }) => {
  await mockMarketStatus(page, { nse_open: false, mcx_open: false });
  await page.route('**/api/quote/batch', (r) => {
    const keys = r.request().postDataJSON()?.keys || [];
    return r.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ items: keys.map((k) => {
        const [exchange, tradingsymbol] = k.split(':');
        return { exchange, tradingsymbol, ltp: SNAP };
      }) }),
    });
  });
  const drafts = await mockDrafts(page, []);
  const orders = [];
  page.on('request', (r) => {
    if (r.method() !== 'GET' && /\/api\/orders\/(ticket|basket$|place)/.test(r.url())) orders.push(r.url());
  });
  await loginAsAdmin(page);
  await mockChainInstruments(page);
  const submit = await openOrdersTicket(page);

  await expect(page.getByTestId('depth-closed')).toContainText('25,050');
  await pickSideAndQty(page, 'BUY');
  await expect(page.locator('#ot-price')).toHaveValue(String(SNAP));

  const cb = page.locator('.ot-draft-toggle input[type="checkbox"]').first();
  await cb.check();
  await expect(submit).toBeEnabled();
  // A draft asks no broker: a price x quantity estimate, or the no-check line.
  await expect(page.locator('.oes-margin-pill, .oes-cold-prompt').first()).toContainText(/Draft: no margin check|Est\. (cost|credit)/);
  await submit.click();
  await expect.poll(() => drafts.rows.length).toBe(1);
  expect(drafts.rows[0].price).toBe(SNAP);
  expect(orders, 'no broker order for a draft').toEqual([]);
  expect(JSON.stringify(drafts.rows[0])).toContain(TICKET_SYM);
});
