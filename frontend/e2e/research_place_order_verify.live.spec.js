// Verify Phase 3 — confirm-token mint + gated place_order, and the Settings
// Mint form on /admin/mcp.
//
// Critical safety properties (backend contract):
//   1. Mint requires valid body → 400 on missing fields
//   2. Token is single-use (replay → 403)
//   3. Mismatched purpose hash (token + different order) → 403
//   4. Missing token → 403
//   5. Expired token → 403 (60s window; not exercised here, too slow)
//   6. Valid mint + matching order → forwards through ticket pipeline
//
// Properties 1-4 and 6 are REAL backend round trips (page.request against
// /api/auth/login, /api/mcp/confirm-token and /api/mcp/place-order). The
// browser suite runs behind a dead API proxy, so those tests are documented
// skips. Their token-store contract is pinned by
// backend/tests/test_mcp_confirm_token_gate_2026_12_22.py (mint validation,
// single-use replay, purpose binding, user binding, missing token). Only the
// Settings Mint-form UI is exercised here, with route mocks.

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const REAL_BACKEND_SKIP =
  'real backend round trip (page.request to live /api/mcp/*, unreachable behind the dead API proxy); ' +
  'token contract pinned by backend/tests/test_mcp_confirm_token_gate_2026_12_22.py';

// Cache token across tests — rate limit kicks in around 3-4 logins
// per minute on dev. Single login per spec keeps us under the cap.
let _cachedToken = null;
async function login(page) {
  if (!_cachedToken) {
    for (const u of ['ambore', 'rambo']) {
      const r = await page.request.post('/api/auth/login', {
        data: { username: u, password: process.env.PLAYWRIGHT_PASS || 'admin1234' },
      });
      if (r.ok()) { _cachedToken = (await r.json()).access_token; break; }
    }
    if (!_cachedToken) throw new Error('login failed against the configured baseURL');
  }
  await page.context().addInitScript((t) => { sessionStorage.setItem('ramboq_token', t); }, _cachedToken);
  await page.context().setExtraHTTPHeaders({ Authorization: `Bearer ${_cachedToken}` });
  return _cachedToken;
}

test.describe('MCP confirm-token gate (Phase 3)', () => {
  test('mint endpoint validates inputs', async ({ page }) => {
    test.skip(true, REAL_BACKEND_SKIP);
    const tok = await login(page);
    const headers = { Authorization: `Bearer ${tok}`, 'Content-Type': 'application/json' };

    // Missing required fields → 400
    const bad1 = await page.request.post('/api/mcp/confirm-token', {
      data: { account: '', tradingsymbol: 'NIFTY25APRFUT', side: 'BUY', quantity: 1 },
      headers,
    });
    expect(bad1.status(), `empty account: ${await bad1.text()}`).toBe(400);

    // Invalid side → 400
    const bad2 = await page.request.post('/api/mcp/confirm-token', {
      data: { account: 'ZG0790', tradingsymbol: 'NIFTY25APRFUT', side: 'FOO', quantity: 1 },
      headers,
    });
    expect(bad2.status()).toBe(400);

    // Valid input → 200 + token + expires_in
    const ok = await page.request.post('/api/mcp/confirm-token', {
      data: {
        account: 'ZG0790', tradingsymbol: 'NIFTY25APRFUT',
        side: 'SELL', quantity: 50, mode: 'paper',
        order_type: 'LIMIT', price: 22150.5,
      },
      headers,
    });
    expect(ok.ok(), `mint ok: ${ok.status()}`).toBe(true);
    const j = await ok.json();
    expect(j.token).toMatch(/^[0-9a-f]{32}$/);
    expect(j.expires_in).toBeGreaterThan(50);
    expect(j.expires_in).toBeLessThanOrEqual(60);
    expect(j.purpose).toContain('SELL 50 NIFTY25APRFUT');
    console.log(`minted: ${j.purpose} | expires_in=${j.expires_in}s`);
  });

  test('place_order without token → 403', async ({ page }) => {
    test.skip(true, REAL_BACKEND_SKIP);
    const tok = await login(page);
    const headers = { Authorization: `Bearer ${tok}`, 'Content-Type': 'application/json' };

    const r = await page.request.post('/api/mcp/place-order', {
      data: {
        confirm_token: '',
        account: 'ZG0790', tradingsymbol: 'NIFTY25APRFUT',
        side: 'SELL', quantity: 50, mode: 'paper',
        order_type: 'LIMIT', price: 22150.5,
      },
      headers,
    });
    expect(r.status(), 'empty token must be 403').toBe(403);
    const body = await r.json();
    expect(body.detail).toContain('token');
  });

  test('place_order with mismatched purpose → 403', async ({ page }) => {
    test.skip(true, REAL_BACKEND_SKIP);
    const tok = await login(page);
    const headers = { Authorization: `Bearer ${tok}`, 'Content-Type': 'application/json' };

    // Mint a token for SELL 50 NIFTY @22150
    const mint = await page.request.post('/api/mcp/confirm-token', {
      data: {
        account: 'ZG0790', tradingsymbol: 'NIFTY25APRFUT',
        side: 'SELL', quantity: 50, mode: 'paper',
        order_type: 'LIMIT', price: 22150.5,
      },
      headers,
    });
    const { token } = await mint.json();

    // Try to use it for BUY 50 @22150 — DIFFERENT side
    const bad = await page.request.post('/api/mcp/place-order', {
      data: {
        confirm_token: token,
        account: 'ZG0790', tradingsymbol: 'NIFTY25APRFUT',
        side: 'BUY', quantity: 50, mode: 'paper',     // ← side changed
        order_type: 'LIMIT', price: 22150.5,
      },
      headers,
    });
    expect(bad.status(), 'swapped side must be 403').toBe(403);
    const detail = (await bad.json()).detail;
    console.log(`mismatch: ${detail}`);
    expect(detail).toMatch(/match|purpose/i);
  });

  test('place_order valid token + matching order forwards', async ({ page }) => {
    test.skip(true, REAL_BACKEND_SKIP);
    const tok = await login(page);
    const headers = { Authorization: `Bearer ${tok}`, 'Content-Type': 'application/json' };

    // Use a real account loaded on dev so the underlying ticket
    // pipeline can validate it. ZG0790 is in the broker registry.
    const mintBody = {
      account: 'ZG0790', tradingsymbol: 'NIFTY25APRFUT',
      side: 'SELL', quantity: 50, mode: 'paper',
      order_type: 'LIMIT', price: 99999.95,
    };
    const mint = await page.request.post('/api/mcp/confirm-token', {
      data: mintBody, headers,
    });
    expect(mint.ok()).toBe(true);
    const { token } = await mint.json();

    // Submit with matching purpose. Dev branch forces paper anyway, so
    // mode='paper' here is also what gets executed. The ticket pipeline
    // will write an AlgoOrder row (paper, OPEN) with our wild limit
    // price — won't fill (price miles above market), engine will let
    // it sit until chase cap then mark UNFILLED. Safe for verification.
    const res = await page.request.post('/api/mcp/place-order', {
      data: { confirm_token: token, ...mintBody },
      headers,
    });
    console.log(`place result: status=${res.status()}`);
    if (res.ok()) {
      const j = await res.json();
      console.log(`order placed: id=${j.order_id} mode=${j.mode} status=${j.status}`);
      expect(j.mode).toBe('paper');   // dev branch enforcement
      expect(j.order_id).toBeTruthy();
    } else {
      // The ticket pipeline may reject for downstream reasons (e.g.
      // basket_margin check, instrument not in cache). The Phase 3
      // gate already passed — that's what we're verifying here.
      const body = await res.text();
      console.log(`ticket pipeline rejected (expected on stale dev): ${body.slice(0, 200)}`);
    }

    // Replay attack — same token should now return 403 (used)
    const replay = await page.request.post('/api/mcp/place-order', {
      data: { confirm_token: token, ...mintBody },
      headers,
    });
    expect(replay.status(), 'replay → 403').toBe(403);
    const replayDetail = (await replay.json()).detail;
    expect(replayDetail).toMatch(/used|unknown|already/i);
    console.log(`replay denied: ${replayDetail}`);
  });

  test('Lab Settings tab — Mint form renders', async ({ page }) => {
    await loginAsAdmin(page);

    // The MCP page gates on view_research, which the admin role does not hold
    // (backend/api/rbac.py: view_research = designated, trader, risk, demo).
    // Mock the whoami response for `designated`, which holds every cap the page
    // uses (view_research, manage_research_threads, mint_mcp_token). Caps come
    // from the same FALLBACK_CAPS table the frontend uses, never invented here.
    const { capsForRole } = await import('../src/lib/rbac.js');
    await page.route('**/api/auth/whoami', (route) => route.fulfill({
      status: 200,
      contentType: 'application/json',
      body: JSON.stringify({ role: 'designated', caps: capsForRole('designated') }),
    }));
    // Research list reads fire on mount; empty lists keep the page deterministic.
    await page.route(/\/api\/research\/(threads|drafts)(\?.*)?$/, (route) => {
      if (route.request().method() !== 'GET') return route.fallback();
      return route.fulfill({ status: 200, contentType: 'application/json', body: '[]' });
    });

    await page.setViewportSize({ width: 1440, height: 1000 });
    await page.goto('/admin/mcp', { waitUntil: 'domcontentloaded' });

    // Clicks before hydration attaches handlers are silently dropped, so retry
    // the tab click until the Settings cards appear.
    // The Settings cards only: the MCP chat panel is also a .lab-card, but it
    // sits above the tab strip on every tab.
    const cards = page.locator('.lab-settings .lab-card');
    await expect(async () => {
      await page.getByRole('tab', { name: 'Settings' }).click();
      await expect(cards).toHaveCount(5, { timeout: 3000 });
    }).toPass({ timeout: 30_000 });

    // 5 cards now (Mint + JWT + .mcp.json + Tools + Safety).
    await expect(cards).toHaveCount(5);
    // The Mint card is the first Settings card (the lab-card-mint class was retired).
    await expect(cards.first()).toContainText('Mint a confirm token');
    await expect(cards.first()).toBeVisible();
    // The form grid is present
    await expect(page.locator('.mint-grid')).toBeVisible();
    // Mint button present
    await expect(page.locator('.mint-btn')).toHaveText('Mint token');
    // Tool inventory shows place_order
    await expect(page.locator('.tools-table tbody tr', { hasText: 'place_order' })).toBeVisible();

    await page.screenshot({ path: 'test-results/research-mint-settings.png' });
  });
});
