// Agents workspace layout on /automation — local server, mocked APIs.
//
// The Agents workspace moved from /agents to /automation (AutomationTabs +
// the "Agent kind" dropdown). Checks:
//   1. The page-header carries the tab strip, and the title sits above it (Y).
//   2. Each agent row exposes a DisclosureChevron that toggles the row.
//   3. Edit on an expanded row decompiles it into the Console tab, armed in
//      edit mode ("Editing … — Save will update, not create"). The CLI text
//      replaces the old structured form (long_name / trade_mode / debounce /
//      tags / blackout fields no longer exist as form inputs).
//
// No live login form and no live backend: the cached-token fixture is used,
// /api/auth/whoami is mocked for caps, and every /api call the page makes is
// answered locally. Unmocked /api routes return 404 instead of reaching a host.

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { agentKindTrigger, pickAgentKind } from './fixtures/agentKind.js';

const TIMEOUT = 20_000;
const CYCLE_NAME = 'Mock Loss Guard';
const CYCLE_ROW = {
  id: 501, slug: 'mock-loss-guard', name: CYCLE_NAME, long_name: null, description: 'Mocked cycle agent',
  conditions: { metric: 'pnl', scope: 'positions.total', op: '<=', value: -50000 }, events: [{ channel: 'telegram', enabled: true }], actions: [], scope: 'total', schedule: 'market_hours',
  cooldown_minutes: 30, fire_at_time: null, status: 'active', last_triggered_at: null,
  trigger_count: 0, last_error: null, is_system: false, lifespan_type: 'persistent',
  lifespan_max_fires: null, lifespan_expires_at: null, debounce_minutes: 0, tags: [],
  blackout_windows: [], trade_mode: 'paper', kind: 'cycle', tier: 'medium', topic: 'general',
  group: null, cli_source: null, has_explicit_alert: false,
};

// Minimal condition catalog so the decompiler can render the row's stored
// threshold back to CLI text (metric `pnl`, scope `positions.total`).
const CONDITION_CATALOG = [
  {
    id: 9101, grammar_kind: 'condition', token_kind: 'metric', token: 'pnl', value_type: 'number',
    units: 'INR', description: 'Mocked P&L metric', resolver: 'mock.pnl', params_schema: {},
  },
  {
    id: 9102, grammar_kind: 'condition', token_kind: 'scope', token: 'positions.total', value_type: 'void',
    units: null, description: 'Mocked positions total scope', resolver: 'mock.scope', params_schema: {},
  },
];

const NOTIFY_CATALOG = [
  {
    id: 9103, grammar_kind: 'notify', token_kind: 'channel', token: 'telegram', value_type: 'void',
    units: null, description: 'Mocked telegram channel', resolver: 'mock.telegram', params_schema: {},
  },
];

/** @param {import('@playwright/test').Page} page */
async function mockAgentWorkspace(page) {
  // Admin caps, so the workspace renders for any account.
  await page.route('**/api/auth/whoami', (route) => route.fulfill({
    status: 200,
    contentType: 'application/json',
    body: JSON.stringify({
      username: 'rambo', role: 'admin', display_name: 'Test Operator',
      caps: ['manage_grammar_tokens', 'manage_settings'],
    }),
  }));
  // Live ticker sockets are held open but never answered.
  await page.routeWebSocket(/\/ws\//, () => {});
  await page.route('**/api/**', (route) => {
    const { pathname } = new URL(route.request().url());
    const json = (body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
    if (pathname === '/api/agents/' && route.request().method() === 'GET') return json([CYCLE_ROW]);
    if (pathname === '/api/agents/renderers') return json([]);
    if (pathname === '/api/admin/grammar/tokens') {
      const grammar = new URL(route.request().url()).searchParams.get('grammar');
      if (grammar === 'condition') return json(CONDITION_CATALOG);
      if (grammar === 'notify') return json(NOTIFY_CATALOG);
      return json([]);
    }
    if (pathname === '/api/simulator/status') return json({ enabled: false, running: false });
    return route.fulfill({ status: 404, contentType: 'application/json', body: '{"detail":"not mocked"}' });
  });
}

/** Load /automation on the agents tab and wait for the mocked row to render. */
async function openAgentsWorkspace(page) {
  const agentsLoaded = page.waitForResponse((r) => r.url().includes('/api/agents/') && r.request().method() === 'GET');
  await page.goto('/automation', { waitUntil: 'domcontentloaded' });
  await agentsLoaded;
  await expect(agentKindTrigger(page)).toBeVisible({ timeout: TIMEOUT });
  await pickAgentKind(page, 'agents');
  const row = page.locator('[role="listitem"]').filter({ hasText: CYCLE_NAME });
  await expect(row).toBeVisible({ timeout: TIMEOUT });
  return row;
}

test.describe('agents workspace layout', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockAgentWorkspace(page);
  });

  test('agents workspace: title sits above tab strip', async ({ page }) => {
    await openAgentsWorkspace(page);
      const header = page.locator('.page-header').first();
    // The tab strip sits in the workspace body, below the page title.
    const tabs = page.locator('.aw-tabs-wrap').first();
    await expect(header).toBeVisible();
    await expect(tabs).toBeVisible();
    const hBox = await header.boundingBox();
    const tBox = await tabs.boundingBox();
    expect(hBox).not.toBeNull();
    expect(tBox).not.toBeNull();
    expect(hBox.y).toBeLessThan(tBox.y);
  });

  test('agent row uses DisclosureChevron and toggles on click', async ({ page }) => {
    const row = await openAgentsWorkspace(page);
    const chevron = row.locator('.disclosure-chevron').first();
    await expect(chevron).toBeVisible();
    await expect(row.getByRole('button', { name: /Expand row/ }).first()).toBeVisible();
    await row.locator('[role="button"]').first().click();
    await expect(row.getByRole('button', { name: /Collapse row/ }).first()).toBeVisible();
  });

  test('Edit on an agent row decompiles it into the Console in edit mode', async ({ page }) => {
    const row = await openAgentsWorkspace(page);
    await row.locator('[role="button"]').first().click();
    await row.getByRole('button', { name: 'Edit', exact: true }).click();

    // Edit arms the Console tab: the banner names the row and says Save updates it.
    await expect(page.getByText(new RegExp(`Editing .+"${CYCLE_NAME}" — Save will update, not create\\.`)))
      .toBeVisible({ timeout: TIMEOUT });
  });
});
