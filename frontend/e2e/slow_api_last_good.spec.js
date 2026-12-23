/**
 * slow_api_last_good.spec.js (2026-12-21)
 *
 * Prod defect: when the API is slow (>15s) the browser aborted GETs, the
 * swallowed timeout parsed to an EMPTY book, and /admin/derivatives showed
 * "Legs (0)" / "No candidates" / a flat payoff with no Day curve, then
 * re-polled immediately (retry storm).
 *
 * Mocked APIs only (no live backend). Asserts:
 *   (a) first load OK, later polls 5xx / abort -> grids keep last data with
 *       a stale indicator, never "No candidates";
 *   (b) a genuine empty book still shows the empty message;
 *   (c) at most 1 in-flight request per endpoint URL while the server is slow;
 *   (d) the payoff curve (incl. the amber Day/today curve) persists on a
 *       failed refresh.
 * Plus /pulse keeps its rows when a refresh fails.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';
import { mockMarketStatus } from './fixtures/marketStatus.js';
import { mockDerivativesApi, blockLiveTicks, positionsBody } from './fixtures/derivMock.js';
import { mockPulseEnv } from './fixtures/pulseEnv.js';

test.setTimeout(120_000);

const TODAY_PATH = 'svg path[stroke="var(--algo-amber)"]';

/** Layer a controllable failure mode over the positions + strategy mocks. */
async function installFailureControl(page) {
  const ctl = { mode: 'ok', hits: 0, stratHits: 0, inflight: new Map(), maxInflight: 0 };
  const gate = async (route, kind) => {
    if (ctl.mode === 'ok') return route.fallback();
    if (kind === 'positions') ctl.hits += 1; else ctl.stratHits += 1;
    if (ctl.mode === '503') {
      return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'Server busy' }) });
    }
    if (ctl.mode === 'abort') return route.abort('timedout');
    if (ctl.mode === 'slow') {
      const url = route.request().url();
      const n = (ctl.inflight.get(url) || 0) + 1;
      ctl.inflight.set(url, n);
      ctl.maxInflight = Math.max(ctl.maxInflight, n);
      await new Promise((r) => setTimeout(r, 9000));
      ctl.inflight.set(url, (ctl.inflight.get(url) || 1) - 1);
      return route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'Server busy' }) });
    }
    return route.fallback();
  };
  await page.route('**/api/positions**', (route) => gate(route, 'positions'));
  await page.route('**/api/options/strategy-analytics**', (route) => gate(route, 'strategy'));
  return ctl;
}

async function openDerivatives(page, { rows } = {}) {
  await loginAsAdmin(page);
  await mockMarketStatus(page, { nse_open: true, mcx_open: true });
  await blockLiveTicks(page);
  await mockDerivativesApi(page, rows ? { rows } : {});
  const ctl = await installFailureControl(page);
  await page.goto('/admin/derivatives?u=NIFTY', { waitUntil: 'domcontentloaded', timeout: 30_000 });
  return ctl;
}

const pathD = (page) => page.locator(TODAY_PATH).first().getAttribute('d');

test.describe('slow API — last-good data stays on screen', () => {
  for (const mode of ['503', 'abort']) {
    test(`(a)(d) poll ${mode} after a good load keeps legs, payoff and Day curve + stale indicator`, async ({ page }) => {
      const ctl = await openDerivatives(page);
      await expect(page.locator('#opt-legs-view')).toContainText('Legs (1)', { timeout: 30_000 });
      await expect.poll(async () => (await pathD(page)) || '', { timeout: 30_000 }).toMatch(/^M/);
      const dayCurve = await pathD(page);

      ctl.mode = mode;
      // Stale indicator: the shared badge names positions after 2 consecutive failures;
      // the old separate "Positions delayed" line is gone (the badge is enough).
      await expect(page.locator('[data-testid="stale-badge"][data-reasons~="positions"]').first())
        .toBeVisible({ timeout: 45_000 });
      await expect(page.getByText('Positions delayed')).toHaveCount(0);
      expect(ctl.hits).toBeGreaterThan(0);

      // Last-good retained: grid not cleared, no empty-state, payoff intact.
      await expect(page.locator('#opt-legs-view')).toContainText('Legs (1)');
      await expect(page.getByText('No candidates', { exact: false })).toHaveCount(0);
      expect(await pathD(page)).toBe(dayCurve);
      await expect(page.locator('[data-testid="stale-badge"][data-reasons~="strategy"]').first()).toContainText(/^S@/, { timeout: 30_000 });
    });
  }

  test('(b) a genuine empty book still shows the empty message', async ({ page }) => {
    await loginAsAdmin(page);
    await mockMarketStatus(page);
    await blockLiveTicks(page);
    await mockDerivativesApi(page, { rows: [] });
    await page.route('**/api/positions**', (route) => route.fulfill({
      status: 200, contentType: 'application/json', body: JSON.stringify(positionsBody([])),
    }));
    await page.goto('/admin/derivatives', { waitUntil: 'domcontentloaded', timeout: 30_000 });
    await expect(page.getByText('Data delayed — retrying…')).toHaveCount(0);
    await expect(page.getByText('No positions or holdings in the book.')).toBeVisible({ timeout: 30_000 });
  });

  test('(c) a slow server never has more than 1 in-flight request per endpoint', async ({ page }) => {
    const ctl = await openDerivatives(page);
    await expect(page.locator('#opt-legs-view')).toContainText('Legs (1)', { timeout: 30_000 });
    ctl.mode = 'slow';
    ctl.hits = 0;
    await page.waitForTimeout(30_000); // fixed observation window: several 5s poll periods
    expect(ctl.maxInflight).toBeLessThanOrEqual(1);
    // 9s responses over 30s: <= 4 sequential requests, never a storm.
    expect(ctl.hits).toBeLessThanOrEqual(6);
    await expect(page.locator('#opt-legs-view')).toContainText('Legs (1)');
  });
});

test.describe('slow API — /pulse keeps last-good rows', () => {
  test('a failing refresh does not blank the Pulse grids', async ({ page }) => {
    await loginAsAdmin(page);
    await mockPulseEnv(page);
    let fail = false;
    await page.route('**/api/positions**', (route) => (fail
      ? route.fulfill({ status: 503, contentType: 'application/json', body: JSON.stringify({ detail: 'Server busy' }) })
      : route.fallback()));
    await page.goto('/pulse', { waitUntil: 'domcontentloaded', timeout: 30_000 });
    const rows = page.locator('.ag-row');
    await expect.poll(() => rows.count(), { timeout: 30_000 }).toBeGreaterThan(0);
    // Let the grids finish hydrating: sample once the row count is stable.
    let before = -1;
    await expect.poll(async () => { const c = await rows.count(); const stable = c === before; before = c; return stable; },
      { timeout: 30_000, intervals: [1500] }).toBe(true);
    fail = true;
    await page.waitForTimeout(15_000); // >= 2 poll periods of failures
    expect(await rows.count()).toBeGreaterThanOrEqual(before);
  });
});
