/**
 * automation_export_cli_source.spec.js — Sprint 21 (execution-mode rework).
 *
 * "Export CLI source" row action on /automation — lets an operator who
 * validated an agent on dev get its real, pasteable CLI/DSL text, to
 * recreate it by hand on prod (separate DB, no sync path, deliberately
 * no cross-environment API call).
 *
 * Covers:
 *   1. The Export CLI action appears on an agent row, next to Edit.
 *   2. Clicking it opens a read-only copy box showing the agent's REAL
 *      decompiled CLI text — built live from conditions/events/actions,
 *      NEVER from the row's stored `cli_source` (which this spec
 *      deliberately makes stale, mirroring the confirmed
 *      `agent ai refine`/`agent config` staleness bug — see the Vitest
 *      round-trip coverage in agentsDecompiler.test.js for the
 *      decompiler-level proof; this spec is the UI-level proof that the
 *      page actually wires the live-decompile path, not `row.cli_source`,
 *      into the modal).
 *   3. The trade_mode safety-warning copy is visible.
 *   4. Export makes no network write — it is purely client-side.
 *   5. Closing the modal and using Copy both work without throwing.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { agentKindTrigger, pickAgentKind } from './fixtures/agentKind.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockConsoleCliCatalog } from './fixtures/consoleCliCatalog.js';

const TIMEOUT = 20_000;

// Deliberately STALE `cli_source` (describes a -30000 threshold) against
// a REAL `conditions.value` of -50000 — the exact shape the confirmed
// `agent ai refine`/`agent config` staleness bug produces (see CLAUDE.md
// "cli_source ... can genuinely go stale" + exportRow()'s own doc in
// +page.svelte). An export that read `cli_source` directly would show
// -30000; the correct, live-decompiled export shows -50000.
const STALE_SOURCE_ROW = {
  id: 201, slug: 'export-stale-source-e2e', name: 'Export Stale Source E2E', long_name: null,
  description: '', conditions: { metric: 'day_val', scope: 'positions.any_acct', op: '<=', value: -50000 },
  events: [{ channel: 'telegram', enabled: true }, { channel: 'log', enabled: true }], actions: [],
  scope: 'total', schedule: 'market_hours', cooldown_minutes: 30, fire_at_time: null, status: 'active',
  last_triggered_at: null, trigger_count: 0, last_error: null, is_system: false,
  lifespan_type: 'persistent', lifespan_max_fires: null, lifespan_expires_at: null,
  debounce_minutes: 0, tags: [], blackout_windows: [], trade_mode: 'live', kind: 'cycle',
  tier: 'medium', topic: 'general', group: null, has_explicit_alert: true,
  cli_source: 'WHEN day_val<=-30000 @positions.any_acct\nDO\nalert(telegram, log)\n#name=export-stale-source-e2e',
};

async function mockAgentsList(page, rows) {
  await page.route('**/api/agents/', async (route) => {
    if (route.request().method() !== 'GET') { await route.continue(); return; }
    await route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(rows) });
  });
}

async function openCardAndRow(page, cardId, name) {
  await page.goto('/automation', { waitUntil: 'domcontentloaded' });
  await expect(agentKindTrigger(page)).toBeVisible({ timeout: TIMEOUT });
  await pickAgentKind(page, cardId);
  const row = page.locator('[role="listitem"]').filter({ hasText: name });
  await expect(row).toBeVisible({ timeout: TIMEOUT });
  await row.locator('[role="button"]').first().click();
  return row;
}

test.beforeEach(async ({ page }) => {
  // Pin every shared read the /automation page makes so no load lands on the
  // live dev backend (its latency is what made these specs time out under a
  // 2-worker run). The agents list itself is set per test by mockAgentsList.
  await mockMarketStatus(page);
  // The stale row's condition references `day_val` and `positions.any_acct`;
  // the export decompiles against the catalog, so the fixture carries both.
  await mockConsoleCliCatalog(page, [
    { grammar_kind: 'condition', token_kind: 'metric', token: 'day_val', value_type: 'number', params_schema: null },
    { grammar_kind: 'condition', token_kind: 'scope', token: 'positions.any_acct', params_schema: null },
  ]);
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.route((url) => new URL(url).pathname === '/api/admin/execution/mode', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', allowed_modes: ['paper', 'sim', 'replay'], branch: 'dev' }),
    });
  });
  await loginAsAdmin(page);
});

test('Export CLI shows the real live-decompiled text, never the stale cli_source value, and makes no write', async ({ page }) => {
  await mockAgentsList(page, [STALE_SOURCE_ROW]);

  // Plain request listener, not another `page.route` — a second route
  // registered against an overlapping glob would shadow the collection
  // GET handler registered by `mockAgentsList` above (Playwright
  // dispatches to the MOST RECENTLY registered matching handler only;
  // see automation_edit_decompile_resave.spec.js's own comment on this),
  // which would make the row list fall through to the real network
  // instead of the mock. A listener observes without intercepting.
  let anyWriteCalled = false;
  page.on('request', (req) => {
    const m = req.method();
    if ((m === 'PUT' || m === 'POST' || m === 'PATCH' || m === 'DELETE') && req.url().includes('/api/agents')) {
      anyWriteCalled = true;
    }
  });

  const row = await openCardAndRow(page, 'agents', 'Export Stale Source E2E');

  const exportBtn = row.getByRole('button', { name: 'Export CLI' });
  await expect(exportBtn).toBeVisible({ timeout: TIMEOUT });
  // Edit is the established neighbor action this feature was asked to
  // sit beside — confirm both are present side by side.
  await expect(row.getByRole('button', { name: 'Edit' })).toBeVisible();

  await exportBtn.click();

  const modal = page.locator('.aw-export-modal');
  await expect(modal).toBeVisible({ timeout: TIMEOUT });
  await expect(modal).toContainText('Export Stale Source E2E');

  const textarea = modal.locator('.aw-export-textarea');
  const text = await textarea.inputValue();
  // The REAL, current threshold — never the stale cli_source's -30000.
  expect(text).toMatch(/-50000/);
  expect(text).not.toMatch(/-30000/);
  expect(text).toMatch(/^WHEN /);

  // Safety-warning copy is visible.
  await expect(modal).toContainText('trade_mode: live');
  await expect(modal).toContainText('HALT');

  // Export never writes anything to the backend.
  expect(anyWriteCalled).toBe(false);
});

test('Export CLI: Copy button copies without throwing, Close dismisses the modal', async ({ page, context }) => {
  await mockAgentsList(page, [STALE_SOURCE_ROW]);
  await context.grantPermissions(['clipboard-read', 'clipboard-write']);

  const row = await openCardAndRow(page, 'agents', 'Export Stale Source E2E');
  await row.getByRole('button', { name: 'Export CLI' }).click();

  const modal = page.locator('.aw-export-modal');
  await expect(modal).toBeVisible({ timeout: TIMEOUT });

  await modal.locator('.aw-export-copy-btn').click();
  await expect(page.locator('.rbq-toast').filter({ hasText: /copied/i }).first()).toBeVisible({ timeout: TIMEOUT });

  await modal.locator('.aw-export-close-btn').click();
  await expect(modal).toHaveCount(0);
});
