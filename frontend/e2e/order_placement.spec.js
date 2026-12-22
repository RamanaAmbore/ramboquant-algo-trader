/**
 * Order placement on /orders — ticket, chain and CLI submit paths.
 *
 * /console is retired (it redirects to /automation), so the order surface is
 * the /orders OrderEntryShell with its Ticket, Chain and CLI tabs. Every
 * order POST is mocked: each test asserts the request body the operator's
 * click produced, and the outcome toast the UI shows for it. No real broker
 * call is made.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockTicketEnv, openOrdersTicket, submitUntilSent, pickSideAndQty, TICKET_ACCT, TICKET_SYM } from './fixtures/ticketEnv.js';
import { mockChainEnv, openOrdersChain } from './fixtures/chainEnv.js';
import { mockInstrumentMaster, DEFAULT_INSTRUMENTS } from './fixtures/instrumentMaster.js';
import { draftInstrumentItems } from './fixtures/draftsMock.js';
import { mockConsoleCliCatalog } from './fixtures/consoleCliCatalog.js';

/** The grammar's place_order action row (mirrors agentsGrammar.test.js), so the CLI
 *  `order(...)` statement compiles against the mocked catalog. */
const PLACE_ORDER_ROW = {
  grammar_kind: 'action', token_kind: 'action_type', token: 'place_order',
  params_schema: {
    account: { type: 'string', required: true, token_ref_ok: true },
    symbol: { type: 'string', required: true },
    exchange: { type: 'enum', enum: ['NSE', 'BSE', 'NFO', 'CDS', 'MCX'], required: false, default: 'NFO' },
    side: { type: 'enum', enum: ['BUY', 'SELL'], required: true },
    qty: { type: 'number', required: true, token_ref_ok: true },
    order_type: { type: 'enum', enum: ['MARKET', 'LIMIT', 'SL', 'SL-M'], required: false, default: 'MARKET' },
    price: { type: 'number', required: false, token_ref_ok: true, required_if: { field: 'order_type', in: ['LIMIT', 'SL'] } },
    trigger_price: { type: 'number', required: false, token_ref_ok: true, required_if: { field: 'order_type', in: ['SL', 'SL-M'] } },
    product: { type: 'enum', enum: ['MIS', 'CNC', 'NRML'], required: false, default: 'MIS' },
  },
};

/** Capture every POST to the single-leg ticket endpoint and answer with `reply`. */
async function captureTicketPosts(page, reply) {
  const posts = [];
  await page.route('**/api/orders/ticket', async (route) => {
    if (route.request().method() !== 'POST') { await route.continue(); return; }
    posts.push(route.request().postDataJSON());
    await route.fulfill({ status: reply.status, contentType: 'application/json', body: JSON.stringify(reply.body) });
  });
  return posts;
}

test.describe('Order placement — /orders ticket, chain and CLI', () => {
  test.use({ viewport: { width: 1400, height: 900 } });

  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockTicketEnv(page);
    // The ticket opens on the NIFTY future next month, which the default master lacks.
    await mockInstrumentMaster(page, { items: [...DEFAULT_INSTRUMENTS, ...draftInstrumentItems([{ symbol: TICKET_SYM, exchange: 'NFO' }])] });
  });

  test('Ticket tab — a BUY submit posts the side and a broker reject shows the Order failed toast', async ({ page }) => {
    const posts = await captureTicketPosts(page, { status: 422, body: { detail: 'Insufficient margin for this order' } });
    const submit = await openOrdersTicket(page, { mock: false });
    await pickSideAndQty(page, 'BUY');
    await submitUntilSent(page, submit);

    await expect.poll(() => posts.length, { message: 'ticket POST must fire' }).toBe(1);
    expect(posts[0]?.side, 'posted side must be the picked BUY').toBe('BUY');
    expect(posts[0]?.account ?? TICKET_ACCT, 'posted account').toBe(TICKET_ACCT);
    await expect(page.getByText(/Order failed/).first(), 'reject must surface as the Order failed toast').toBeVisible({ timeout: 10_000 });
  });

  test('Chain tab — a staged BUY basket leg submits as one basket and confirms', async ({ page }) => {
    await mockChainEnv(page);
    const baskets = [];
    await page.route('**/api/orders/basket', async (route) => {
      if (route.request().method() !== 'POST') { await route.continue(); return; }
      baskets.push(route.request().postDataJSON());
      const legs = baskets.at(-1)?.groups?.[0]?.legs || [];
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
        groups: [{ account: TICKET_ACCT, basket_id: 1, results: legs.map(() => ({ order_id: 'MOCK-B-1', status: 'OPEN' })), margin_required: 0, margin_available: 400000 }],
      }) });
    });
    await openOrdersChain(page);

    const buyPill = page.locator('button.chain-btn.chain-btn-buy:not([disabled])').first();
    await expect(buyPill, 'a chain BUY pill must be enabled once its quote lands').toBeVisible({ timeout: 15_000 });
    await buyPill.click();
    await expect(page.locator('.oes-basket-bar').first(), 'the leg must stage in the basket bar').toBeVisible({ timeout: 10_000 });

    await page.locator('.oes-common-submit').first().click();
    await expect.poll(() => baskets.length, { message: 'basket submit must POST once' }).toBe(1);
    expect(baskets[0]?.groups?.[0]?.legs?.[0]?.transaction_type, 'posted basket leg side').toBe('BUY');
    await expect(page.getByText(/basket cleared/).first(), 'a placed basket confirms with the cleared message').toBeVisible({ timeout: 10_000 });
  });

  test('Chain tab — a rejected basket leg shows the Basket failed toast', async ({ page }) => {
    await mockChainEnv(page);
    const baskets = [];
    await page.route('**/api/orders/basket', async (route) => {
      if (route.request().method() !== 'POST') { await route.continue(); return; }
      baskets.push(route.request().postDataJSON());
      const legs = baskets.at(-1)?.groups?.[0]?.legs || [];
      await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify({
        groups: [{ account: TICKET_ACCT, basket_id: 2, results: legs.map(() => ({ status: 'REJECTED', error: 'Insufficient margin' })), margin_required: 0, margin_available: 0 }],
      }) });
    });
    await openOrdersChain(page);
    const buyPill = page.locator('button.chain-btn.chain-btn-buy:not([disabled])').first();
    await expect(buyPill).toBeVisible({ timeout: 15_000 });
    await buyPill.click();
    await page.locator('.oes-common-submit').first().click();
    await expect.poll(() => baskets.length, { message: 'basket submit must POST once' }).toBe(1);
    await expect(page.getByText(/Basket failed/).first(), 'a rejected basket leg shows the Basket failed toast').toBeVisible({ timeout: 10_000 });
  });

  test('CLI tab — an order statement posts the parsed leg and shows the Order placed toast', async ({ page }) => {
    const posts = await captureTicketPosts(page, { status: 200, body: { order_id: 'MOCK-CLI-1', mode: 'paper', status: 'OPEN' } });
    await mockConsoleCliCatalog(page, [PLACE_ORDER_ROW]);
    await page.goto('/orders', { waitUntil: 'domcontentloaded' });
    await page.getByRole('tab', { name: 'CLI', exact: true }).click();

    const cliInput = page.locator('textarea').first();
    await expect(cliInput).toBeVisible({ timeout: 15_000 });
    await cliInput.fill('order(account="ZG0790", symbol="RELIANCE", side="BUY", qty=1, order_type="MARKET")');

    await expect(page.locator('.agent-cli-errors'), 'the order statement must compile without errors').toHaveCount(0, { timeout: 10_000 });
    const placeBtn = page.locator('.agent-cli-place-order').first();
    await expect(placeBtn, 'a valid order statement must enable Place order').toBeVisible({ timeout: 15_000 });
    await placeBtn.click();

    await expect.poll(() => posts.length, { message: 'CLI order must POST one ticket' }).toBe(1);
    expect(posts[0]?.side, 'CLI statement posts side BUY').toBe('BUY');
    await expect(page.getByText('Order placed', { exact: true }).first(), 'CLI success toast').toBeVisible({ timeout: 10_000 });
  });
});
