/**
 * Order placement from /orders — LIVE backend round trip (not gate-eligible).
 *
 * Posts a real paper ticket through page.request (not interceptable by
 * page.route) and reads the AlgoOrder row back. This needs the dev backend's
 * own broker session and instrument master, so it cannot run behind the
 * dead-proxy gate. Paper-ticket persistence is also covered by
 * backend/tests/test_paper_ticket_tp_basket_persistence.py (pytest).
 * The UI submit path is covered by order_placement_from_orders.spec.js (mocked).
 */

import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

async function authOnce(page) {
  await loginAsAdmin(page);
}

async function pickNiftyOption(page) {
  const r = await page.request.get('/api/instruments');
  if (!r.ok()) return null;
  const inst = await r.json();
  const items = inst.items || [];
  const ces = items.filter((x) => x.t === 'CE' && x.u === 'NIFTY');
  if (!ces.length) return null;
  const mid = ces[Math.floor(ces.length / 2)];
  return { tradingsymbol: mid.s, exchange: mid.e || 'NFO', lot_size: mid.ls || 50 };
}

test.describe('Order placement from /orders — live round trip', () => {
  // Real backend round trip: POST /api/orders/ticket, then an AlgoOrder row read back.
  test('2: POST /api/orders/ticket mode=paper → AlgoOrder(mode=paper) row', async ({ page }) => {
    await authOnce(page);

    const opt = await pickNiftyOption(page);
    expect(opt, 'a NIFTY CE option must exist in the live instrument master').toBeTruthy();

    const brR = await page.request.get('/api/admin/brokers');
    expect(brR.ok(), 'brokers endpoint must answer').toBe(true);
    const brokers = await brR.json();
    const acct = (Array.isArray(brokers) ? brokers : (brokers.rows || []))
      .find((b) => b.loaded)?.account;
    expect(acct, 'a loaded broker account must exist').toBeTruthy();

    const beforeR = await page.request.get('/api/orders/algo/recent?mode=paper&limit=200');
    const beforeIds = new Set(((beforeR.ok() ? await beforeR.json() : []) || []).map((o) => o.id));

    const payload = {
      mode: 'paper', side: 'BUY',
      tradingsymbol: opt.tradingsymbol, exchange: opt.exchange,
      product: 'NRML', order_type: 'LIMIT', variety: 'regular',
      // v2 API (2026-07-08): qty is LOTS for F&O — 1 lot.
      quantity: 1, lot_size_hint: opt.lot_size,
      price: 1.0, trigger_price: null, account: acct,
    };
    const placeR = await page.request.post('/api/orders/ticket', { data: payload });
    // Dev's execution mode is shared mutable state. In `idle` the ticket route refuses every
    // order (403) — that refusal IS the contract there, so assert it instead of assuming paper.
    const modeR = await page.request.get('/api/admin/execution/mode');
    const execMode = modeR.ok() ? (await modeR.json()).mode : null;
    if (execMode === 'idle') {
      expect(placeR.status(), 'idle mode must refuse manual tickets').toBe(403);
      return;
    }
    expect([200, 201].includes(placeR.status()),
      `ticket route returned ${placeR.status()}`).toBe(true);

    let newRow = null;
    for (let i = 0; i < 10; i++) {
      await new Promise((r) => setTimeout(r, 1500));
      const r2 = await page.request.get('/api/orders/algo/recent?mode=paper&limit=20');
      if (!r2.ok()) continue;
      const rows = await r2.json();
      newRow = (rows || []).find((o) => !beforeIds.has(o.id) && o.symbol === opt.tradingsymbol);
      if (newRow) break;
    }
    expect(newRow, `no new paper AlgoOrder for ${opt.tradingsymbol}`).toBeTruthy();
    expect(newRow.mode).toBe('paper');
    expect(['OPEN', 'FILLED', 'REJECTED', 'UNFILLED']).toContain(newRow.status);
    expect(newRow.symbol).toBe(opt.tradingsymbol);
    expect(newRow.transaction_type).toBe('BUY');
    console.log(`[order_placement_from_orders] new row id=${newRow.id} status=${newRow.status}`);
  });
});
