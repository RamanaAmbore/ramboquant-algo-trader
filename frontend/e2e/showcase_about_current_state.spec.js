// showcase_about_current_state.spec.js — the algo About page (/showcase)
// renders the current-state feature inventory, with the operator copy rules
// intact, no console errors and no horizontal overflow at 360 and 1280.
// Every /api call is mocked; no live backend is used.
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { blockLiveTicks } from './fixtures/derivMock.js';
import { stripChipsText } from '../src/lib/data/authorProfile.js';

const FACTS = JSON.parse(readFileSync(
  new URL('../src/lib/generated/platformFacts.json', import.meta.url).pathname, 'utf8'));

test.setTimeout(60_000);

const TITLES = [
  'Execution ladder, mode pill and HALT',
  'Market Pulse, NavStrip and closed-hours snapshots',
  'Dashboard, NAV and performance',
  'Derivatives analytics and payoff chart',
  'Proxy hedges',
  'Order ticket, baskets, chase, draft and hedge',
  'Chart workspace',
  'Declarative agents, event agents and alert routing',
  'Unified activity log and in-app alerting',
  'Chat-driven research and agent building (MCP)',
  'Multi-broker layer and two-process isolation',
  'History, statements and broker back-fill',
  'Market Update and Outlook',
  'Production deployment',
  'Built to be safe',
];

async function open(page, errors) {
  page.on('pageerror', (e) => errors.push(`UNCAUGHT: ${e.message}`));
  page.on('console', (m) => {
    if (m.type() !== 'error') return;
    const t = m.text();
    // Mocked API fallbacks and aborted requests are not page defects.
    if (/Failed to load resource|net::ERR|favicon|WebSocket connection|\/api\//i.test(t)) return;
    errors.push(t);
  });
  await loginAsAdmin(page);
  await page.route('**/api/**', (r) =>
    r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
  // Registered after the catch-all so these take precedence: the quote SSE
  // stream must not be answered with a JSON body (EventSource rejects it),
  // and market status is pinned so the page never falls back to the clock.
  await blockLiveTicks(page);
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await page.goto('/showcase', { waitUntil: 'domcontentloaded' });
  await expect(page.locator('.show-card').first()).toBeVisible({ timeout: 15000 });
}

test.describe('/showcase — current-state About page', () => {
  test('renders every current section, creds and facts', async ({ page }) => {
    const errors = [];
    await open(page, errors);

    await expect(page).toHaveTitle(/Ramana R\. Ambore, FRM · RamboQuant \| About/);
    const titles = await page.locator('.show-card-title').allTextContents();
    expect(titles.map((t) => t.trim())).toEqual(TITLES);
    await expect(page.locator('.show-fact')).toHaveCount(6);

    const text = await page.locator('.show').innerText();
    // Operator copy rules.
    expect(text).toContain('Ramana R. Ambore, FRM');
    expect(text).toContain('Claude Certified Architect Professional (CCAP)');
    expect(text.indexOf('CFA Level 3')).toBeLessThan(text.indexOf('Claude Certified Architect'));
    expect(text.indexOf('Claude Certified Architect')).toBeLessThan(text.indexOf('PGCBM'));
    expect(text).not.toMatch(/founder|designated partner|Anthropic\)/i);
    // Stale claims are gone.
    expect(text).not.toMatch(/~80k|DH3747|ZJ6294|69\.62\.78\.136|100k\+\/yr/);
    expect(text).not.toMatch(/flip navbar to PAPER/);
    // New capabilities are represented.
    for (const k of ['HALT', 'Chart workspace', 'Market Update', 'Day Mdl P&L', 'ntfy']) {
      expect(text).toContain(k);
    }
    expect(errors).toEqual([]);
  });

  test('facts strip and MCP card show the generated registry counts', async ({ page }) => {
    await open(page, []);
    const vals = (await page.locator('.show-fact-val').allTextContents()).map((t) => t.trim());
    expect(vals).toEqual([
      String(FACTS.brokerAdapters.count),
      String(FACTS.executionModes.count),
      String(FACTS.mcpTools.total),
      '2',
      String(FACTS.chartLibraries.count),
      '1',
    ]);
    const mcpCard = page.locator('.show-card', { hasText: 'Chat-driven research' });
    await expect(mcpCard).toContainText(
      `${FACTS.mcpTools.total} MCP tools: ${FACTS.mcpTools.read} read, ${FACTS.mcpTools.persist} persist`);
    await expect(mcpCard).toContainText(`${FACTS.mcpTools.gated} gated writes`);
  });

  test("What's new strip is dated, newest first and ties each item to a commit", async ({ page }) => {
    await open(page, []);
    const items = page.locator('.show-new-item');
    const n = await items.count();
    expect(n).toBeGreaterThanOrEqual(4);
    expect(n).toBeLessThanOrEqual(6);
    const dates = await page.locator('.show-new-date').allTextContents();
    for (const d of dates) expect(d).toMatch(/^2026-12-\d{2}$/);
    expect([...dates].sort().reverse()).toEqual(dates);
    for (const r of await page.locator('.show-new-ref').allTextContents()) {
      expect(r).toMatch(/^commit [0-9a-f]{7,}$/);
    }
  });

  test('Built to be safe card lists every rule with its evidence pointer', async ({ page }) => {
    await open(page, []);
    const card = page.locator('#sec-safe');
    await expect(card).toContainText('Built to be safe');
    const rules = card.locator('.show-card-bullets li');
    await expect(rules).toHaveCount(7);
    for (const li of await rules.all()) {
      await expect(li.locator('.show-safe-evidence')).toHaveText(/^(tests|code): \S+/);
    }
    for (const k of ['No broker calls while markets are closed', 'Accounts are masked',
      'Production is LIVE or HALT only', 'HALT is read fresh', 'A margin estimate is advisory',
      'Stale or fallback data is flagged, never cached']) {
      await expect(card).toContainText(k);
    }
  });

  test('tour CTA opens the tour modal', async ({ page }) => {
    await open(page, []);
    await page.getByRole('button', { name: /take the.*tour/i }).click();
    await expect(page.locator('.tour-modal')).toBeVisible();
    await expect(page.locator('#tour-title')).toContainText(/Two-process broker layer/i);
  });

  test('jump-list is a sticky chip row on a phone and jumps below the header', async ({ page }) => {
    await page.setViewportSize({ width: 360, height: 780 });
    await open(page, []);
    const jump = page.locator('.show-jump');
    await expect(jump).toBeVisible();
    await expect(jump.locator('.show-jump-chip')).toHaveCount(15);
    await jump.getByRole('button', { name: 'Safety' }).click();
    const target = page.locator('#sec-safe');
    await expect.poll(async () => {
      const t = (await target.boundingBox()).y;
      const j = await jump.boundingBox();
      return t >= j.y + j.height - 2 && t < 400;
    }, { timeout: 5000 }).toBe(true);
    // Still pinned after scrolling to the end of the page.
    const j2 = await jump.boundingBox();
    const hdr = await page.locator('.page-header').boundingBox();
    expect(j2.y).toBeGreaterThanOrEqual(hdr.y + hdr.height - 2);
    expect(j2.y).toBeLessThan(200);
  });

  test('jump-list is hidden on desktop', async ({ page }) => {
    await page.setViewportSize({ width: 1280, height: 900 });
    await open(page, []);
    await expect(page.locator('.show-jump')).toBeHidden();
  });

  test('landing trust strip shows CCAP third, from the shared module, without overflow', async ({ page }) => {
    for (const [w, h] of [[360, 780], [1280, 900]]) {
      await page.setViewportSize({ width: w, height: h });
      await page.goto('/', { waitUntil: 'domcontentloaded' });
      const creds = page.locator('.trust-creds');
      await expect(creds).toBeVisible();
      await expect(creds).toHaveText(stripChipsText());
      expect((await creds.innerText()).split(' · ')[2]).toBe('CCAP');
      const over = await page.evaluate(() => {
        const d = document.documentElement;
        return Math.max(d.scrollWidth, document.body.scrollWidth) - d.clientWidth;
      });
      expect(over, `landing overflow at ${w}px`).toBeLessThanOrEqual(1);
    }
  });

  for (const [w, h] of [[360, 780], [1280, 900]]) {
    test(`no horizontal overflow at ${w}px`, async ({ page }) => {
      await page.setViewportSize({ width: w, height: h });
      await open(page, []);
      const over = await page.evaluate(() => {
        const d = document.documentElement;
        return Math.max(d.scrollWidth, document.body.scrollWidth) - d.clientWidth;
      });
      expect(over).toBeLessThanOrEqual(1);
      const cardOver = await page.evaluate(() =>
        [...document.querySelectorAll('.show-card')]
          .filter((c) => c.scrollWidth > c.clientWidth + 1).length);
      expect(cardOver).toBe(0);
    });
  }
});
