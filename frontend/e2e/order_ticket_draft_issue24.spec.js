/**
 * order_ticket_draft_issue24.spec.js
 *
 * Issue #24 - Draft mode in the order ticket and the option chain creates a
 * DRAFT POSITION (never a broker order, never a chase), also outside market
 * hours (priced at the last LTP). Mocked browser tests, desktop + mobile.
 *
 * Items asserted (all with mocked APIs, market OPEN and CLOSED):
 *   1. Draft submit creates a draft row (POST /api/orders/drafts) and no
 *      broker order: no /orders/ticket, /orders/basket POST.   [ticket + chain]
 *   2. Chase never applies: no request to any chase endpoint.
 *   3/4. Price = live LTP (open) / last LTP (closed), source labelled.
 *   5. Submit is enabled the moment Draft is on even with no depth.
 *   6. Chain, market closed: last LTP shown instead of bid/ask.
 *   7. Ticket, market closed: price = last LTP, no depth ladder.
 *   1b. Staging a leg then switching Draft on turns it into a draft.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockDrafts } from './fixtures/draftsMock.js';
import { openOrdersTicket, mockTicketEnv, pickSideAndQty } from './fixtures/ticketEnv.js';
import { mockChainInstruments } from './fixtures/chainInstruments.js';
import { mockChainEnv, openOrdersChain } from './fixtures/chainEnv.js';
import { fixtureOption } from './fixtures/chainInstruments.js';

test.setTimeout(90_000);

/** Record every order-ish / chase request so a draft can be proven broker-free. */
function watchBrokerAndChase(page) {
  const hits = [];
  page.on('request', (r) => {
    if (r.method() === 'GET') return;
    const u = r.url();
    if (/\/api\/orders\/(ticket|basket|chase|place)/.test(u) || /chase/i.test(new URL(u).pathname)) hits.push(`${r.method()} ${new URL(u).pathname}`);
  });
  return hits;
}

/** The draft POST bodies (the mock records rows with their price). */
const lastDraft = (drafts) => drafts.rows[drafts.rows.length - 1];

async function draftOn(page) {
  const cb = page.locator('.oes-modal .ot-draft-toggle input[type="checkbox"], .ot-draft-toggle input[type="checkbox"]').first();
  await expect(cb).toBeVisible({ timeout: 15_000 });
  await cb.check();
}

test.describe('Ticket - draft position, market open', () => {
  test('creates a draft at the live LTP, no broker order, no chase; depth ladder visible', async ({ page }) => {
    await mockMarketStatus(page, { nse_open: true, mcx_open: true });
    const drafts = await mockDrafts(page, []);
    const hits = watchBrokerAndChase(page);
    await loginAsAdmin(page);
    await mockChainInstruments(page);
    const submit = await openOrdersTicket(page);
    await expect(page.locator('.ot-depth-grid').first()).toBeVisible();
    await expect(page.getByTestId('depth-closed')).toHaveCount(0);

    await pickSideAndQty(page, 'BUY');
    await draftOn(page);
    await expect(submit).toBeEnabled();
    await expect(submit).toHaveClass(/draft-d-prefix/);
    await submit.click();

    await expect.poll(() => drafts.rows.length, { message: 'draft row created' }).toBe(1);
    expect(lastDraft(drafts).transaction_type).toBe('BUY');
    expect(lastDraft(drafts).price).toBe(25100);
    await expect(page.getByText(/in payoff @ live LTP 25100/)).toBeVisible();
    expect(hits, 'no broker order and no chase call for a draft').toEqual([]);
  });
});

test.describe('Ticket - draft position, market closed', () => {
  async function closedTicket(page) {
    await mockMarketStatus(page, { nse_open: false, mcx_open: false });
    const drafts = await mockDrafts(page, []);
    const hits = watchBrokerAndChase(page);
    await loginAsAdmin(page);
    await mockChainInstruments(page);
    const submit = await openOrdersTicket(page);
    return { drafts, hits, submit };
  }

  test('shows no depth ladder, selects the last LTP, and drafts at the last LTP', async ({ page }) => {
    const { drafts, hits, submit } = await closedTicket(page);
    await expect(page.getByTestId('depth-closed')).toContainText('last LTP');
    await expect(page.getByTestId('depth-closed')).toContainText('25,100');
    await expect(page.locator('.ot-depth-grid')).toHaveCount(0);
    // The quote mock carries bid 25099.5 / ask 25100.5: the price field takes the LTP, not a depth side.
    await pickSideAndQty(page, 'BUY');
    await expect(page.locator('#ot-price')).toHaveValue('25100');

    await draftOn(page);
    await expect(submit).toBeEnabled();
    await submit.click();
    await expect.poll(() => drafts.rows.length).toBe(1);
    expect(lastDraft(drafts).price).toBe(25100);
    await expect(page.getByText(/in payoff @ last LTP 25100/)).toBeVisible();
    expect(hits).toEqual([]);
  });

  test('Submit is enabled the moment Draft is on even when no quote/depth exists', async ({ page }) => {
    await mockMarketStatus(page, { nse_open: false, mcx_open: false });
    const drafts = await mockDrafts(page, []);
    const hits = watchBrokerAndChase(page);
    await loginAsAdmin(page);
    await mockTicketEnv(page);
    await mockChainInstruments(page);
    // The quote API fails: no depth, no LTP, nothing a normal order could use.
    await page.route(/\/api\/quote\/?\?/, (route) => route.fulfill({ status: 500, contentType: 'application/json', body: '{}' }));
    const submit = await openOrdersTicket(page, { mock: false });
    await pickSideAndQty(page, 'BUY');
    await expect(submit, 'a normal order is blocked while depth is pending').toBeDisabled();

    await draftOn(page);
    await expect(submit, 'draft needs no depth, margin or open market').toBeEnabled();
    await submit.click();
    await expect.poll(() => drafts.rows.length).toBe(1);
    // No LTP anywhere: the draft is created unpriced - never a fabricated 0.
    expect(lastDraft(drafts).price == null).toBe(true);
    expect(hits).toEqual([]);
  });
});

test.describe('Chain - draft position, market closed vs open', () => {
  const CE_LTP = 111.5;
  const PE_LTP = 77.25;

  /** Replace the chain-quotes mock with one carrying last LTPs. */
  async function chainQuotes(page, { closed }) {
    const expiry = fixtureOption('NIFTY', 0, 24000, 'CE').x;
    await page.route('**/api/options/chain-quotes**', (route) => route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({
        underlying: 'NIFTY', expiry, exchange: 'NFO', stale: closed,
        message: closed ? 'Market closed — showing last known prices' : '',
        rows: Array.from({ length: 161 }, (_, i) => 20000 + i * 50).map((k) => {
          const ce = fixtureOption('NIFTY', 0, k, 'CE');
          const pe = fixtureOption('NIFTY', 0, k, 'PE');
          return {
            k: String(k), exchange: 'NFO',
            ce_sym: ce.s, ce_ls: ce.ls, ce_bid: 120.5, ce_ask: 121, ce_ltp: CE_LTP, ce_depth_available: true,
            pe_sym: pe.s, pe_ls: pe.ls, pe_bid: 85, pe_ask: 85.5, pe_ltp: PE_LTP, pe_depth_available: true,
          };
        }),
      }),
    }));
  }

  async function openChain(page, { closed }) {
    await mockMarketStatus(page, { nse_open: !closed, mcx_open: !closed });
    await loginAsAdmin(page);
    await mockChainEnv(page);
    await chainQuotes(page, { closed });
    const drafts = await mockDrafts(page, []);
    const hits = watchBrokerAndChase(page);
    await openOrdersChain(page);
    await expect(page.locator('.chain-td-ce').first()).toBeVisible({ timeout: 15_000 });
    return { drafts, hits };
  }

  test('market closed: last LTP replaces bid/ask in the cells, with an honest header label', async ({ page }) => {
    await openChain(page, { closed: true });
    await expect(page.getByTestId('chain-closed-label').first()).toContainText('last LTP');
    const atmCe = page.locator('.chain-row-atm .chain-td-ce').first();
    await expect(atmCe.getByTestId('chain-ltp')).toHaveText(CE_LTP.toFixed(2));
    await expect(atmCe.locator('.chain-cell-bid')).toHaveCount(0);
    await expect(page.locator('.chain-row-atm .chain-td-pe').getByTestId('chain-ltp')).toHaveText(PE_LTP.toFixed(2));
  });

  test('market open: bid/ask shown, no LTP cells, no closed label', async ({ page }) => {
    await openChain(page, { closed: false });
    const atmCe = page.locator('.chain-row-atm .chain-td-ce').first();
    await expect(atmCe.locator('.chain-cell-bid')).toHaveText('120.50');
    await expect(page.getByTestId('chain-ltp')).toHaveCount(0);
    await expect(page.getByTestId('chain-closed-label')).toHaveCount(0);
  });

  test('closed + Draft: staged leg submits as a draft priced at the last LTP; no basket order, no chase', async ({ page }) => {
    const { drafts, hits } = await openChain(page, { closed: true });
    await draftOn(page);
    await page.locator('.chain-row-atm .chain-td-ce .chain-btn-buy').first().click();
    await expect(page.locator('.oes-basket-pill').first()).toBeVisible({ timeout: 5_000 });
    const submit = page.locator('.oes-common-submit').first();
    await expect(submit, 'Submit enabled the moment Draft is on').toBeEnabled();
    await expect(submit).toHaveClass(/draft-d-prefix/);
    // The bar estimates with the very price the draft is saved at.
    const cost = CE_LTP * fixtureOption('NIFTY', 0, 24000, 'CE').ls;
    await expect(page.locator('.oes-margin-pill').first()).toContainText('Est. cost');
    await expect(page.locator('.oes-margin-pill').first()).toContainText(cost.toLocaleString('en-IN', { maximumFractionDigits: 0 }));
    await submit.click();
    await expect.poll(() => drafts.rows.length).toBe(1);
    expect(lastDraft(drafts).transaction_type).toBe('BUY');
    expect(lastDraft(drafts).price).toBe(CE_LTP);
    await expect(page.locator('.rbq-toast-msg').filter({ hasText: /added to payoff \(last LTP\)/ }).first()).toBeVisible();
    expect(hits).toEqual([]);
  });

  test('market closed, Draft OFF: a staged leg is sent to the basket priced at the last LTP (behaviour change, real-order path)', async ({ page }) => {
    const { hits } = await openChain(page, { closed: true });
    /** @type {any[]} */
    const baskets = [];
    await page.route('**/api/orders/basket', (route) => {
      const body = route.request().postDataJSON();
      baskets.push(body);
      return route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ groups: (body?.groups || []).map((g) => ({
          account: g.account, basket_id: 'b1',
          results: (g.legs || []).map((_, i) => ({ leg_index: i, order_id: `T${i}`, status: 'OPEN', error: null })),
        })) }),
      });
    });
    await page.locator('.chain-row-atm .chain-td-ce .chain-btn-buy').first().click();
    await expect(page.locator('.oes-basket-pill').first()).toBeVisible({ timeout: 5_000 });
    const submit = page.locator('.oes-common-submit').first();
    await expect(submit).not.toHaveClass(/draft-d-prefix/);
    await submit.click();
    const confirm = page.getByRole('button', { name: /confirm|place|yes/i }).first();
    if (await confirm.isVisible({ timeout: 2_000 }).catch(() => false)) await confirm.click();
    await expect.poll(() => baskets.length, { timeout: 10_000 }).toBeGreaterThanOrEqual(1);
    const leg = baskets[0].groups[0].legs[0];
    expect(Number(leg.price ?? leg.limit_price ?? leg.limit), 'priced at the shown last LTP, not a stale ask').toBe(CE_LTP);
    expect(hits.filter((h) => /chase/i.test(h)), 'no chase call').toEqual([]);
  });

  test('a leg staged BEFORE Draft is switched on becomes a draft on Submit (market open: live path priced from the chain)', async ({ page }) => {
    const { drafts, hits } = await openChain(page, { closed: false });
    await page.locator('.chain-row-atm .chain-td-ce .chain-btn-buy').first().click();
    await expect(page.locator('.oes-basket-pill').first()).toBeVisible({ timeout: 5_000 });
    await draftOn(page);
    const submit = page.locator('.oes-common-submit').first();
    await expect(submit).toBeEnabled();
    await expect(submit).toHaveClass(/draft-d-prefix/);
    await submit.click();
    await expect.poll(() => drafts.rows.length, { message: 'the staged leg became a draft' }).toBe(1);
    // Open + no live tick in the mock: the polled chain-row LTP (quoteLtp) is the entry price.
    expect(lastDraft(drafts).price).toBe(CE_LTP);
    expect(hits, 'the staged order never reached the broker').toEqual([]);
  });
});
