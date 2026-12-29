// #137 — the market cycle card on /admin/health. Every API call is mocked; the payload in
// fixtures/marketCycle.json is the real route's output over an in-memory run store.
import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import { loginAsRole } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';

const PAYLOAD = JSON.parse(readFileSync(new URL('./fixtures/marketCycle.json', import.meta.url), 'utf8'));
const HEALTH = { branch: 'dev', broker_accounts: [], cache: { key_count: 0, keys: [] }, db: {},
  paper: {}, sim: {}, ticker: {}, persistence: { stores: {} } };

async function open(page, { role = 'admin', cycle = PAYLOAD, status = 200, health = 200,
  reconcile = { started: true, reason: null } } = {}) {
  const calls = { reads: [], posts: [] };
  await loginAsRole(page, role);
  await mockMarketStatus(page);
  await page.route('**/api/admin/health', (r) => r.fulfill({ status: health, json: health === 200 ? HEALTH : { detail: 'down' } }));
  await page.route((url) => url.pathname.startsWith('/api/admin/market-cycle'), (route) => {
    const url = new URL(route.request().url());
    if (route.request().method() === 'POST') {
      calls.posts.push(url.pathname);
      return route.fulfill({ status: 202, json: reconcile });
    }
    calls.reads.push(url.search);
    return route.fulfill({ status, json: status === 200 ? cycle : { detail: 'store unreadable' } });
  });
  await page.goto('/admin/health', { waitUntil: 'domcontentloaded' });
  return calls;
}

const card = (page) => page.getByTestId('market-cycle-card');
const taskRow = (page, key) => card(page).getByTestId(`mc-task-${key}`).first();

const noOverflow = async (page) => expect(await page.evaluate(() =>
  document.documentElement.scrollWidth - document.documentElement.clientWidth)).toBeLessThanOrEqual(0);

for (const width of [1400, 375]) {
  test.describe(`market cycle card at ${width}px`, () => {
    test.use({ viewport: { width, height: 900 } });

    test('shows stages in time order and every status distinctly', async ({ page }) => {
      const calls = await open(page);
      await expect(card(page)).toBeVisible();
      expect(calls.reads[0]).toBe('?days=2');

      const titles = await card(page).getByTestId('mc-day').first().locator('.mc-stage-title').allTextContents();
      expect(titles.map((t) => t.replace(/\s+/g, ' ').trim())).toEqual([
        '05:30 All markets day start', '08:00 All markets open', '15:30 NSE close', '15:45 F&O close',
        '17:00 Currency close', '23:30 MCX close', '29 Dec 02:00 All markets maintenance',
      ]);

      const want = {
        calendar_refresh: ['done', 'Done'], content_news: ['skipped', 'Skipped'],
        market_status_report: ['failed', 'Failed'], ticker_connect: ['running', 'Running'],
        pnl_kite: ['waiting', 'Waiting'], entry_baseline: ['blocked', 'Blocked'],
        nav_interim: ['missed', 'Missed'], price_close_mcx: ['pending', 'Pending'],
        sim_cleanup: ['not_applicable', 'Not needed'],
      };
      for (const [key, [state, label]] of Object.entries(want)) {
        await expect(taskRow(page, key)).toHaveAttribute('data-status', state);
        await expect(taskRow(page, key).locator('.mc-pill')).toHaveText(label);
      }
      await expect(taskRow(page, 'calendar_refresh')).toContainText('Last run 05:31');
      await expect(taskRow(page, 'calendar_refresh')).toContainText('Last success 05:32');
      await expect(taskRow(page, 'pnl_kite')).toContainText('Attempts 2/5');
      await expect(taskRow(page, 'pnl_kite')).toContainText('Waiting to retry · timeout after 2700s · next try 09:00');
      await expect(taskRow(page, 'market_status_report')).toContainText('interrupted, outcome unknown');
      await expect(taskRow(page, 'entry_baseline')).toContainText('Held back by P&L Kite');
      await expect(taskRow(page, 'nav_interim')).toContainText('window closed, never started');

      // missed, waiting, blocked and failed differ in colour, not only in words
      const colours = [];
      for (const key of ['nav_interim', 'pnl_kite', 'entry_baseline', 'market_status_report']) {
        colours.push(await taskRow(page, key).locator('.mc-pill').evaluate((el) => getComputedStyle(el).color));
      }
      expect(new Set(colours).size).toBe(4);
      // no reset action: the server would accept it for a send
      await expect(card(page).getByRole('button', { name: /^reset$/i })).toHaveCount(0);
      await noOverflow(page);
    });

    test('reconcile now posts once and reads again', async ({ page }) => {
      const calls = await open(page);
      await expect(taskRow(page, 'pnl_kite')).toBeVisible();
      const before = calls.reads.length;
      await card(page).getByTestId('mc-reconcile').click();
      await expect(page.getByText('Reconcile pass started.')).toBeVisible();
      expect(calls.posts).toEqual(['/api/admin/market-cycle/reconcile']);
      await expect.poll(() => calls.reads.length, { timeout: 10000 }).toBeGreaterThan(before);
    });

    test('empty cycle', async ({ page }) => {
      const empty = { ...PAYLOAD, days: PAYLOAD.days.map((d) => ({ ...d,
        stages: d.stages.map((s) => ({ ...s, counts: {}, tasks: [] })) })) };
      await open(page, { cycle: empty });
      await expect(card(page).getByTestId('mc-empty').first()).toHaveText('No runs recorded for this cycle yet.');
      await expect(card(page).getByTestId('mc-stage')).toHaveCount(0);
      await noOverflow(page);
    });

    test('read error is shown, also when the health snapshot fails', async ({ page }) => {
      await open(page, { status: 500, health: 500 });
      await expect(card(page).getByRole('alert')).toContainText('Market cycle unavailable');
      await expect(card(page).getByTestId('mc-empty')).toHaveCount(0);
      await noOverflow(page);
    });
  });
}

for (const [reason, text] of [['busy', 'A reconcile pass is already running.'],
  ['starting', 'The market cycle is still starting; try again shortly.']]) {
  test(`a refused reconcile says why: ${reason}`, async ({ page }) => {
    await open(page, { reconcile: { started: false, reason } });
    await card(page).getByTestId('mc-reconcile').click();
    await expect(page.getByText(text)).toBeVisible();
  });
}

test('card buttons: search narrows the tasks, download and full screen work', async ({ page }) => {
  await open(page);
  await expect(taskRow(page, 'calendar_refresh')).toBeVisible();
  const download = page.waitForEvent('download');
  await card(page).getByRole('button', { name: /download/i }).click();
  expect((await download).suggestedFilename()).toBe('market-cycle.csv');
  await card(page).getByRole('button', { name: 'Toggle Market cycle symbol filter' }).click();
  await card(page).getByRole('textbox').fill('blocked');
  await expect(taskRow(page, 'entry_baseline')).toBeVisible();
  await expect(card(page).getByTestId('mc-task-calendar_refresh')).toHaveCount(0);
  await card(page).getByRole('button', { name: /full ?screen/i }).click();
  await expect(card(page)).toHaveClass(/fs-card-on/);
});

test('a risk user gets no card and no market cycle call', async ({ page }) => {
  const calls = await open(page, { role: 'risk' });
  await expect(page.getByText('Deployment', { exact: true })).toBeVisible();
  await expect(card(page)).toHaveCount(0);
  expect(calls.reads).toEqual([]);
});
