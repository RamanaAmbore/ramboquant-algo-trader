// showcase_about_current_state.spec.js — the algo About page (/showcase)
// renders the current-state feature inventory, with the operator copy rules
// intact, no console errors and no horizontal overflow at 360 and 1280.
// Every /api call is mocked; no live backend is used.
import { test, expect } from '@playwright/test';
import { readFileSync } from 'fs';
import { loginAsAdmin } from './fixtures/auth.js';

const FACTS = JSON.parse(readFileSync(
  new URL('../src/lib/generated/platformFacts.json', import.meta.url).pathname, 'utf8'));

test.setTimeout(60_000);

const TITLES = [
  'Execution ladder, mode pill and HALT',
  'Pulse, NavStrip and closed-hours snapshots',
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
    for (const k of ['HALT', 'Chart workspace', 'Market Update', 'Model P&L', 'ntfy']) {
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

  test('tour CTA opens the tour modal', async ({ page }) => {
    await open(page, []);
    await page.getByRole('button', { name: /take the.*tour/i }).click();
    await expect(page.locator('.tour-modal')).toBeVisible();
    await expect(page.locator('#tour-title')).toContainText(/Two-process broker layer/i);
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
