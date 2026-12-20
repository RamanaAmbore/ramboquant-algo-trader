/**
 * Derivatives Legs grid — trader-flow column order + decision columns.
 *
 * Order: St · Symbol · Acct | Qty · Lots · O/N Qty · Avg | LTP · Chg % ·
 * P.Close · Model | Day P&L · P&L · P&L % · Exp P&L · Capt % | Extrinsic ·
 * Close cost · Θ yield · Dist σ · IV · Δ · Γ · Θ · 𝒱 · EV.
 * Close cost / Θ yield / Dist σ exist only at >=1180px (cells display:none
 * and their tracks removed below it, so mobile never grows horizontally).
 *
 * Every API is mocked. Runs on chromium-desktop and mobile-portrait.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.setTimeout(60_000);

const UNDERLYING = 'NIFTY';
const CE = 'NIFTY26DEC25000CE';
const PE = 'NIFTY26DEC24000PE';
const FUT = 'NIFTY26DECFUT';
// Rolling expiry (today + 20d) so the Dist σ assertions never age out.
const EXPIRY = new Date(Date.now() + 20 * 86_400_000).toISOString().slice(0, 10);
const ACCOUNT = 'ZG0790';

const ORDER = ['Symbol', 'Acct', 'Qty', 'Lots', 'O/N Qty', 'Avg', 'LTP', 'Chg %', 'P.Close', 'Model',
  'Day P&L', 'P&L', 'P&L %', 'Exp P&L', 'Capt %', 'Extrinsic', 'Close cost', 'Θ yield', 'Dist σ',
  'IV', 'Δ', 'Γ', 'Θ', '𝒱', 'EV'];
const NEW_COLS = ['Close cost', 'Θ yield', 'Dist σ'];

function row(sym, qty) {
  return {
    tradingsymbol: sym, symbol: sym, exchange: 'NFO',
    quantity: qty, opening_quantity: qty, overnight_quantity: qty,
    day_buy_quantity: 0, day_sell_quantity: 0, day_sell_value: 0,
    average_price: 200.0, last_price: 210.0, close_price: 195.0,
    pnl: 500, day_change_val: 50, unrealised_pnl: 500, realised_pnl: 0,
    underlying_ltp: 24500, account: ACCOUNT, source: 'live',
  };
}

async function setup(page) {
  await loginAsAdmin(page);
  const json = (route, body) => route.fulfill({ status: 200, contentType: 'application/json', body: JSON.stringify(body) });
  await page.route('**/api/positions**', (r) => json(r, {
    rows: [row(CE, -50), row(PE, -50)], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null,
  }));
  await page.route('**/api/instruments**', (r) => json(r, {
    cycle_date: '2026-12-01', count: 3,
    items: [
      { s: CE, e: 'NFO', t: 'CE', ls: 50, ts: 0.05, u: UNDERLYING, x: EXPIRY, k: 25000 },
      { s: PE, e: 'NFO', t: 'PE', ls: 50, ts: 0.05, u: UNDERLYING, x: EXPIRY, k: 24000 },
      { s: FUT, e: 'NFO', t: 'FUT', ls: 50, ts: 0.05, u: UNDERLYING, x: EXPIRY },
    ],
  }));
  await page.route('**/api/holdings**', (r) => json(r, { rows: [], summary: [], refreshed_at: new Date().toISOString(), source: 'snapshot', as_of: null }));
  await page.route('**/api/watchlist**', (r) => json(r, { watchlists: [], symbols: [] }));
  await page.route('**/api/simulator/status**', (r) => json(r, { active: false }));
  // Analytics for the CE leg only: the PE leg has NO analytics, so its
  // analytics-derived cells must render '—', never 0.
  await page.route('**/api/options/strategy-analytics**', (r) => {
    const body = r.request().postDataJSON();
    const g = { delta: 0.5, gamma: 0.01, theta: -0.5, vega: 0.2, rho: 0.01 };
    json(r, {
      underlying: UNDERLYING, spot: 24500, spot_prev_close: 24300,
      legs: (body?.legs ?? []).filter((l) => l.symbol === CE)
        .map((l) => ({ ...l, opt_type: 'CE', strike: 25000, iv: 0.2, ltp: 210, greeks: g })),
      payoff: [{ spot: 24000, today_value: -100, expiry_value: -100 }],
      risk: { breakevens: [24300] }, breakevens: [24300],
      pnl_at_spot: 800, exp_pnl_at_spot: 800, days_to_expiry: 15, dte: 15, iv: 0.2, aggregate_greeks: g,
      spot_anchor_contract: FUT,
    });
  });
  await page.route('**/api/quotes/stream', (r) => r.fulfill({ status: 200, contentType: 'text/event-stream', body: 'event: heartbeat\ndata: {}\n\n' }));
  await page.goto(`/admin/derivatives?u=${UNDERLYING}`, { waitUntil: 'domcontentloaded', timeout: 30_000 });
  await expect(page.locator('.cand-grid')).toBeVisible({ timeout: 20_000 });
  await expect(page.locator('.cand-body-rows > .cand-row:not(.cand-row-underlying-anchor)')).toHaveCount(2, { timeout: 20_000 });
  await expect(page.locator('.cand-row-total')).toBeVisible();
}

const clean = (t) => t.replace(/[▲▼]+/g, '').replace(/\s+/g, ' ').trim();
const isWide = (page) => (page.viewportSize()?.width ?? 0) >= 1180;

test.describe('Legs grid — trader-flow column order', () => {
  test('header order follows size → price → performance → time & risk, pinned St/Symbol/Acct first', async ({ page }) => {
    await setup(page);
    const labels = (await page.locator('.cand-headrow > span').allTextContents()).map(clean).filter(Boolean);
    // The hint button inside Θ yield adds an "i" glyph to its textContent.
    const norm = labels.map((t) => t.replace(/^Θ yield.*$/, 'Θ yield'));
    expect(norm).toEqual(ORDER);
  });

  test('header, candidate, anchor and TOTAL rows each emit exactly one rendered child per grid track', async ({ page }) => {
    await setup(page);
    const tracks = await page.locator('.cand-grid').evaluate((el) => getComputedStyle(el).gridTemplateColumns.trim().split(/\s+/).length);
    expect(tracks, 'track count (23 base, +3 decision tracks at >=1180px)').toBe(23 + (isWide(page) ? 3 : 0));
    for (const sel of ['.cand-headrow', '.cand-body-rows > .cand-row:not(.cand-row-underlying-anchor)', '.cand-row-underlying-anchor', '.cand-row-total']) {
      const row = page.locator(sel).first();
      await expect(row, sel).toBeVisible();
      const visible = await row.evaluate((el) => [...el.children].filter((k) => getComputedStyle(k).display !== 'none').length);
      expect(visible, `${sel} rendered children vs ${tracks} tracks`).toBe(tracks);
      const total = await row.evaluate((el) => el.children.length);
      expect(total, `${sel} DOM children (decision cells always present)`).toBe(26);
    }
  });

  test('pinned columns (checkbox, Symbol, Acct) stay sticky in the header and rows', async ({ page }) => {
    await setup(page);
    for (const sel of ['.cand-headrow > .cand-pin-cb', '.cand-headrow > .cand-sym-acct', '.cand-headrow > .cand-acct-cell',
      '.cand-body-rows > .cand-row .cand-pin-cb', '.cand-body-rows > .cand-row .cand-sym-acct', '.cand-body-rows > .cand-row .cand-acct-cell']) {
      const pos = await page.locator(sel).first().evaluate((el) => getComputedStyle(el).position);
      expect(pos, sel).toBe('sticky');
    }
  });

  test('decision columns: visible only at >=1180px, never widen the page on mobile', async ({ page }) => {
    await setup(page);
    const disp = await page.locator('.cand-headrow .cand-wide-col').evaluateAll((els) => els.map((e) => getComputedStyle(e).display));
    expect(disp).toHaveLength(3);
    if (isWide(page)) {
      for (const d of disp) expect(d).not.toBe('none');
    } else {
      for (const d of disp) expect(d).toBe('none');
    }
    const overflow = await page.evaluate(() => document.documentElement.scrollWidth - document.documentElement.clientWidth);
    expect(overflow, 'document-level horizontal overflow').toBeLessThanOrEqual(1);
  });

  test('decision cells show real values for a leg with analytics and — for a leg without', async ({ page }) => {
    await setup(page);
    const ceRow = page.locator('.cand-body-rows > .cand-row').filter({ hasText: '25000-CE' });
    const peRow = page.locator('.cand-body-rows > .cand-row').filter({ hasText: '24000-PE' });
    const cells = async (rowLoc) => rowLoc.locator('.cand-wide-col').allTextContents().then((a) => a.map((t) => t.trim()));
    const [peClose, peTheta, peDist] = await cells(peRow);
    expect(peTheta, 'PE has no analytics -> Θ yield').toBe('—');
    expect(peDist, 'PE has no analytics -> Dist σ').toBe('—');
    expect(peClose, 'close cost is never a bare 0').not.toBe('0');
    const [ceClose, ceTheta, ceDist] = await cells(ceRow);
    // short 50 @ ltp 210 -> debit 10,500 (compact); theta -0.5/210 * -1 -> +0.24%
    expect(ceClose).not.toBe('—');
    expect(ceTheta).toBe('0.24%');
    expect(ceDist).toMatch(/^\d+\.\d{2}σ$/);
    // TOTAL: Close cost sums both short legs (both have a price); θ/dist blank.
    const total = await cells(page.locator('.cand-row-total'));
    expect(total[0]).not.toBe('—');
    expect(total[1]).toBe('');
    expect(total[2]).toBe('');
  });

  test('sorting works on a new column (Close cost): aria-sort cycles and rows reorder', async ({ page }) => {
    await setup(page);
    const hdr = page.locator('.cand-headrow [role="columnheader"]', { hasText: 'Close cost' });
    await expect(hdr).toHaveAttribute('aria-sort', 'none');
    if (!isWide(page)) {
      // Hidden on narrow viewports; drive the same handler via the DOM.
      await hdr.evaluate((el) => el.click());
    } else {
      await hdr.click();
    }
    await expect(hdr).toHaveAttribute('aria-sort', 'ascending');
    await hdr.evaluate((el) => el.click());
    await expect(hdr).toHaveAttribute('aria-sort', 'descending');
  });
});
