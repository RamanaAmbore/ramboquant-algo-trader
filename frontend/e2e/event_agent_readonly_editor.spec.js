/**
 * event_agent_readonly_editor.spec.js — /automation, event-kind (Alerts) rows.
 *
 * Current contract (Sprint C, 2026-10 "Automation redesign"): the old in-row
 * Structured-JSON editor (eventEditorBody / EVENT_CHANNELS / saveEventEdit)
 * is retired. An event agent's renderer is fixed at creation and is shown as
 * a read-only badge on the expanded row. Edit decompiles the live JSON into
 * the Console tab's CLI text, and Save routes through the real UPDATE path.
 *
 * Covers, in the real browser with /api/agents/ and /api/agents/renderers
 * mocked (deterministic, no dev-DB dependency):
 *   1. Expanded Alerts row shows the renderer as a fixed, non-editable badge
 *      (label resolved from the renderer catalog, tooltip explains it is fixed).
 *   2. The renderer badge is not an input control — no form field inside the
 *      row's expanded body carries the renderer value.
 *   3. Edit on the event row opens the Console tab with its CLI text (the
 *      fields the operator may change — condition/channels — live there).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { agentKindTrigger, pickAgentKind } from './fixtures/agentKind.js';
import { mockGrammarCatalog } from './fixtures/grammarCatalogYaml.js';

test.use({ projects: ['chromium-desktop'] });

const TIMEOUT = 20_000;

const EVENT_ROW = {
  id: 402, slug: 'readonly-editor-alert-e2e', name: 'Readonly Editor Alert E2E', long_name: null,
  description: 'Surfaces any ERROR log line',
  conditions: { log: { tag: 'error', min_level: 'ERROR' } },
  events: [{ channel: 'telegram', enabled: true }],
  actions: [{ type: 'render', render: 'error' }], scope: 'total', schedule: 'market_hours',
  cooldown_minutes: 30, fire_at_time: null, status: 'active', last_triggered_at: null,
  trigger_count: 0, last_error: null, is_system: false, lifespan_type: 'persistent',
  lifespan_max_fires: null, lifespan_expires_at: null, debounce_minutes: 0, tags: [],
  blackout_windows: [], trade_mode: 'paper', kind: 'event', tier: 'medium', topic: 'general',
  group: null, cli_source: null,
};

const RENDERERS = [
  { key: 'error', label: 'Error log line', description: 'Renders an ERROR log record.' },
];

async function openEventRow(/** @type {import('@playwright/test').Page} */ page) {
  // Edit decompiles through the agent CLI grammar catalog (GET /api/admin/grammar/tokens).
  await mockGrammarCatalog(page);
  await page.route('**/api/agents/', async (route) => {
    if (route.request().method() !== 'GET') { await route.continue(); return; }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify([EVENT_ROW]) });
  });
  await page.route('**/api/agents/renderers', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(RENDERERS) }));

  // domcontentloaded, not networkidle — the page's WS reconnect loop keeps the
  // network non-idle indefinitely.
  await page.goto('/automation', { waitUntil: 'domcontentloaded' });
  await expect(agentKindTrigger(page)).toBeVisible({ timeout: TIMEOUT });
  await pickAgentKind(page, 'alerts');
  const row = page.locator('[role="listitem"]').filter({ hasText: 'Readonly Editor Alert E2E' });
  await expect(row).toBeVisible({ timeout: TIMEOUT });
  await row.locator('[role="button"]').first().click();
  await expect(row.getByText('Last fire:')).toBeVisible({ timeout: TIMEOUT });
  return row;
}

test.beforeEach(async ({ page }) => {
  await loginAsAdmin(page);
});

test.describe('automation — event agents: renderer is a fixed, read-only badge', () => {
  test('expanded event row shows the renderer label as a fixed badge', async ({ page }) => {
    const row = await openEventRow(page);

    const badge = row.locator('.topic-badge[title="Fixed render template, set at creation."]');
    await expect(badge).toBeVisible();
    await expect(badge).toHaveText('renderer: Error log line');
  });

  test('renderer is not an editable control inside the event row', async ({ page }) => {
    const row = await openEventRow(page);
    await expect(row.locator('.topic-badge', { hasText: 'renderer:' })).toBeVisible();

    // The only editable control in the expanded body is the run-priority
    // number (#197); nothing edits the renderer.
    await expect(row.getByTestId('agent-priority-input')).toHaveCount(1);
    const editable = row.locator('input:not([data-testid="agent-priority-input"]), select, textarea');
    await expect(editable).toHaveCount(0);
  });

  test('Edit on the event row opens the Console tab with its CLI text', async ({ page }) => {
    const row = await openEventRow(page);
    await row.getByRole('button', { name: 'Edit', exact: true }).first().click();

    await expect(page.locator('.console-edit-banner')).toContainText('Readonly Editor Alert E2E', { timeout: TIMEOUT });
    const cli = page.locator('.agent-cli-textarea');
    await expect(cli).toHaveValue(/^WHEN log\(tag=error, min_level=ERROR\)/, { timeout: TIMEOUT });
  });
});
