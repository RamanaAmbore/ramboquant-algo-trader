/**
 * automation_agent_run_priority.spec.js (#197)
 *
 * /automation: an agent row shows `P<n>` when its run_priority is not 5, and
 * the expanded row has a 1-9 field that saves only `run_priority`. All API
 * calls used here are mocked.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockGrammarCatalog } from './fixtures/grammarCatalogYaml.js';
import { agentKindTrigger, pickAgentKind } from './fixtures/agentKind.js';

const TIMEOUT = 20_000;

const row = (id, name, extra = {}) => ({
  id, slug: `prio-${id}`, name, long_name: null, description: '',
  conditions: { metric: 'pnl', scope: 'positions.total', op: '<=', value: -50000 },
  events: [{ channel: 'telegram', enabled: true }], actions: [],
  scope: 'total', schedule: 'market_hours', cooldown_minutes: 30, fire_at_time: null,
  status: 'active', last_triggered_at: null, trigger_count: 0, last_error: null,
  is_system: false, lifespan_type: 'persistent', lifespan_max_fires: null,
  lifespan_expires_at: null, debounce_minutes: 0, tags: [], blackout_windows: [],
  trade_mode: 'paper', kind: 'cycle', tier: 'medium', topic: 'general', group: null,
  cli_source: null, run_priority: 5, ...extra,
});

/** Mock list + update; returns the captured PUT bodies. */
async function setup(page, { putStatus = 200 } = {}) {
  const rows = [row(401, 'Urgent Stop E2E', { run_priority: 1 }), row(402, 'Default Agent E2E')];
  const puts = [];
  await loginAsAdmin(page);
  await mockGrammarCatalog(page);
  await page.route('**/api/agents/', (route) => (route.request().method() === 'GET'
    ? route.fulfill({ json: rows }) : route.fallback()));
  await page.route('**/api/agents/prio-*', (route) => {
    if (route.request().method() !== 'PUT') return route.fallback();
    const body = route.request().postDataJSON();
    const slug = route.request().url().split('/').pop();
    puts.push({ slug, body });
    if (putStatus !== 200) return route.fulfill({ status: putStatus, json: { detail: 'refused' } });
    const target = rows.find((r) => r.slug === slug);
    Object.assign(target, body);
    return route.fulfill({ json: target });
  });
  await page.goto('/automation', { waitUntil: 'domcontentloaded' });
  await expect(agentKindTrigger(page)).toBeVisible({ timeout: TIMEOUT });
  await pickAgentKind(page, 'agents');
  return puts;
}

const item = (page, name) => page.locator('[role="listitem"]').filter({ hasText: name });

async function expand(page, name) {
  const li = item(page, name);
  await li.locator('[role="button"]').first().click();
  await expect(li.getByTestId('agent-priority-input')).toBeVisible({ timeout: TIMEOUT });
  return li;
}

async function enter(li, value) {
  const input = li.getByTestId('agent-priority-input');
  await input.fill(value);
  await input.blur();
  return input;
}

test.describe('Automation agent run priority', () => {
  test('list shows the priority only when it is not 5, also without a description', async ({ page }) => {
    await setup(page);
    await expect(item(page, 'Urgent Stop E2E').getByTestId('agent-priority-badge')).toHaveText('P1');
    await expect(item(page, 'Default Agent E2E')).toBeVisible();
    await expect(item(page, 'Default Agent E2E').getByTestId('agent-priority-badge')).toHaveCount(0);
  });

  test('field saves only run_priority and the badge follows', async ({ page }) => {
    const puts = await setup(page);
    const li = await expand(page, 'Default Agent E2E');
    await expect(li.getByTestId('agent-priority-input')).toHaveValue('5');
    await enter(li, '2');
    await expect(li.getByTestId('agent-priority-badge')).toHaveText('P2', { timeout: TIMEOUT });
    expect(puts).toEqual([{ slug: 'prio-402', body: { run_priority: 2 } }]);
  });

  test('values outside 1-9 are refused without a request', async ({ page }) => {
    const puts = await setup(page);
    const li = await expand(page, 'Urgent Stop E2E');
    for (const bad of ['0', '10', '1.5', '']) {
      const input = await enter(li, bad);
      await expect(input).toHaveValue('1');
    }
    expect(puts).toEqual([]);
  });

  test('a refused save restores the stored value', async ({ page }) => {
    const puts = await setup(page, { putStatus: 403 });
    const li = await expand(page, 'Urgent Stop E2E');
    const input = await enter(li, '7');
    await expect(input).toHaveValue('1', { timeout: TIMEOUT });
    await expect(li.getByTestId('agent-priority-badge')).toHaveText('P1');
    expect(puts).toHaveLength(1);
  });
});
