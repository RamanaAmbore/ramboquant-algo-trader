/**
 * console_event_token_submit.spec.js — Sprint 14 (fully mocked, 2026-12-17)
 *
 * Drives the real Automation → Console CLI editor (`/automation?tab=console`)
 * through its two submit paths and asserts the REQUEST each one sends:
 *
 *   1. `WHEN log(tag=…, min_level=…) DO alert(telegram), render(render=…)`
 *      shows a "Create agent" button; clicking it POSTs one `kind:'event'`
 *      agent to `/api/agents/`, and the textarea clears on success.
 *   2. `token(kind=condition) pnl@positions.total <= -50000 #name="…"`
 *      shows a "Create token" button; clicking it POSTs one
 *      `kind:'template'` row (a Token is an Agent(kind='template')).
 *   3. A retired `token(kind=notify)` statement offers no submit button.
 *
 * Mocking (no live writes, no networkidle):
 *   - `/api/admin/grammar/tokens` → `fixtures/consoleCliCatalog.js`
 *   - `/api/agents/` GET → `[]`; POST → recorded, answered 200 with the slug
 *   - `/api/market/status` → pinned (`mockMarketStatus`)
 *   - `/api/admin/execution/mode` GET → paper
 *   - `/api/quotes/stream` aborted (no live ticks)
 * Auth is the cached-token `loginAsAdmin` fixture; no real agent is created.
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockConsoleCliCatalog } from './fixtures/consoleCliCatalog.js';

test.use({ projects: ['chromium-desktop'] });

const TIMEOUT = 20_000;

/**
 * Records every POST to `/api/agents/` and answers it. The GET list is
 * answered empty so nothing from the shared dev database can leak in.
 * @param {import('@playwright/test').Page} page
 */
async function mockAgentsApi(page) {
  const posts = [];
  await page.route((url) => new URL(url).pathname === '/api/agents/', async (route) => {
    const req = route.request();
    if (req.method() === 'POST') {
      const body = req.postDataJSON();
      posts.push(body);
      return route.fulfill({
        status: 200, contentType: 'application/json',
        body: JSON.stringify({ ok: true, slug: body.slug, ...body }),
      });
    }
    if (req.method() === 'GET') {
      return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
    }
    return route.fallback();
  });
  return posts;
}

/** @param {import('@playwright/test').Page} page */
async function mockConsolePage(page) {
  await mockMarketStatus(page);
  await page.route('**/api/quotes/stream', (route) => route.abort());
  await page.route((url) => new URL(url).pathname === '/api/admin/execution/mode', (route) => {
    if (route.request().method() !== 'GET') return route.fallback();
    return route.fulfill({
      status: 200, contentType: 'application/json',
      body: JSON.stringify({ mode: 'paper', allowed_modes: ['paper', 'live', 'shadow', 'sim', 'replay'], branch: 'dev' }),
    });
  });
  await mockConsoleCliCatalog(page);
}

/** Opens the Console tab and waits for the mocked catalog to land, so the
 *  first compile runs against the full fixture grammar (never a half-loaded one). */
async function gotoConsole(page) {
  const catalogLoaded = page.waitForResponse((r) => new URL(r.url()).pathname === '/api/admin/grammar/tokens');
  await page.goto('/automation?tab=console', { waitUntil: 'domcontentloaded' });
  await catalogLoaded;
  await expect(page.locator('.agent-cli-textarea')).toBeVisible({ timeout: TIMEOUT });
}

test.describe('console — event-agent and Token submission (Sprint 14 audit gap)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsAdmin(page);
    await mockConsolePage(page);
  });

  test('typing a WHEN log(...) DO render(...) (event-agent) statement shows "Create agent" and POSTs a kind:event agent', async ({ page }) => {
    const posts = await mockAgentsApi(page);
    await gotoConsole(page);

    const uniqueName = `ZZZ Console E2E Event ${Date.now()}`;
    // tag= must be a real catalog tag; 'error' is a built-in tag.
    const statement = `WHEN log(tag=error, min_level=ERROR) DO alert(telegram), render(render=error) #name="${uniqueName}"`;

    const cliTextarea = page.locator('.agent-cli-textarea');
    await cliTextarea.fill(statement);

    const createAgentBtn = page.locator('.console-agent-cli-btn', { hasText: 'Create agent' });
    await expect(createAgentBtn).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('.agent-cli-preview-json')).toContainText('"kind": "event"');

    const postReq = page.waitForRequest((r) => r.url().includes('/api/agents/') && r.method() === 'POST');
    await createAgentBtn.click();
    await postReq;

    // Submit clears the textarea on success.
    await expect(cliTextarea).toHaveValue('', { timeout: TIMEOUT });

    expect(posts).toHaveLength(1);
    expect(posts[0].kind).toBe('event');
    expect(posts[0].name).toBe(uniqueName);
    expect(posts[0].slug).toContain('zzz-console-e2e-event');
    expect(posts[0].cli_source).toBe(statement);
    expect(posts[0].events.length).toBeGreaterThan(0);
  });

  test('typing a token(kind=condition) statement shows "Create token" and POSTs a kind:template row', async ({ page }) => {
    const posts = await mockAgentsApi(page);
    await gotoConsole(page);

    const uniqueName = `zzz-console-e2e-token-${Date.now()}`;
    const statement = `token(kind=condition) pnl@positions.total <= -50000 #name="${uniqueName}"`;

    const cliTextarea = page.locator('.agent-cli-textarea');
    await cliTextarea.fill(statement);

    const createTokenBtn = page.locator('.console-agent-cli-btn', { hasText: 'Create token' });
    await expect(createTokenBtn).toBeVisible({ timeout: TIMEOUT });

    const postReq = page.waitForRequest((r) => r.url().includes('/api/agents/') && r.method() === 'POST');
    await createTokenBtn.click();
    await postReq;
    await expect(cliTextarea).toHaveValue('', { timeout: TIMEOUT });

    expect(posts).toHaveLength(1);
    expect(posts[0].kind).toBe('template');
    expect(posts[0].slug).toBe(uniqueName);
    expect(posts[0].events).toEqual([]);
    expect(posts[0].actions).toEqual([]);
    expect(posts[0].conditions).toBeTruthy();
  });

  test('a removed token(kind=notify) statement offers no "Create token" submit and POSTs nothing', async ({ page }) => {
    const posts = await mockAgentsApi(page);
    await gotoConsole(page);

    const statement = 'token(kind=notify) telegram #name="zzz-console-e2e-notify-removed"';
    await page.locator('.agent-cli-textarea').fill(statement);

    // The compiler rejects the removed kind; the editor surfaces that as an
    // error block once the 150ms compile debounce settles.
    await expect(page.locator('.agent-cli-errors')).toBeVisible({ timeout: TIMEOUT });
    await expect(page.locator('.console-agent-cli-btn', { hasText: 'Create token' })).toHaveCount(0);
    expect(posts).toHaveLength(0);
  });
});
