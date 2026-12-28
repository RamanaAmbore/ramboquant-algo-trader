/**
 * #144 — /admin/settings Exchange Schedule saves through the real routes
 * (POST create, PUT /{id} replace, DELETE /{id}) with live gate names and
 * HH:MM:SS times. Every /api call is mocked.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

const base = { snapshot_time: null, snapshot_reset_time: '08:00:00', reason: null, source: 'system' };
const ROWS = [
  { ...base, id: 1, gate: 'NON-MCX', exchanges: ['NSE', 'BSE', 'NFO', 'BFO', 'CDS'], date: null,
    weekdays: [0, 1, 2, 3, 4], session_name: 'regular', is_open: true,
    open_time: '08:00:00', close_time: '15:30:00', deletable: false, editable: true },
  { ...base, id: 2, gate: 'MCX', exchanges: ['MCX', 'NCO'], date: null,
    weekdays: [0, 1, 2, 3, 4], session_name: 'regular', is_open: true,
    open_time: '08:00:00', close_time: '23:30:00', deletable: false, editable: true },
  { ...base, id: 7, gate: 'MCX', exchanges: ['MCX'], date: '2099-01-26', weekdays: null,
    session_name: 'closed', is_open: false, open_time: null, close_time: null,
    snapshot_reset_time: null, source: 'operator', deletable: true, editable: true },
];

/** Mocks every /api call; returns the list of schedule writes. */
async function open(page, { failWrites = false } = {}) {
  const writes = [];
  await loginAsAdmin(page);
  await page.routeWebSocket(/\/ws\//, () => {});
  await page.route((url) => url.pathname.startsWith('/api/'), async (route) => {
    const req = route.request();
    const path = new URL(req.url()).pathname.replace(/\/$/, '');
    if (path === '/api/auth/whoami') {
      // The schedule caps are not in the client fallback matrix, so name them.
      return route.fulfill({ json: { role: 'designated', caps: [
        'manage_settings', 'view_exchange_schedule', 'manage_exchange_schedule'] } });
    }
    if (!path.startsWith('/api/admin/exchange-schedule')) {
      return route.fulfill({ json: path.startsWith('/api/admin/settings') ? [] : {} });
    }
    if (req.method() === 'GET') return route.fulfill({ json: ROWS });
    writes.push({ method: req.method(), path, body: req.postDataJSON() });
    if (failWrites) return route.fulfill({ status: 409, json: { detail: 'close_time has passed' } });
    if (req.method() === 'DELETE') return route.fulfill({ status: 204 });
    return route.fulfill({ status: req.method() === 'POST' ? 201 : 200, json: ROWS[0] });
  });
  await page.goto('/admin/settings', { waitUntil: 'domcontentloaded' });
  await expect(page.getByRole('cell', { name: '2099-01-26' })).toBeVisible({ timeout: 30_000 });
  return writes;
}

const toast = (page, text) => page.locator('.rbq-toast-msg', { hasText: text });
const card = (page) => page.locator('section', { hasText: 'Exchange Schedule' });
const save = (page) => card(page).getByRole('button', { name: 'Save' }).click();
const row = (page, text) => card(page).getByRole('row').filter({ hasText: text });

test('add override: POST with the live gate, only the exchanges it owns and no weekdays', async ({ page }) => {
  const writes = await open(page);
  await card(page).getByRole('button', { name: '+ Add Override' }).click();
  for (const ex of ['NSE', 'BSE', 'NFO', 'BFO']) {
    await expect(card(page).getByRole('checkbox', { name: ex })).toBeChecked();
  }
  await expect(card(page).getByRole('checkbox', { name: 'CDS' })).not.toBeChecked();
  const rule = page.getByTestId('sched-replace-rule');
  await expect(rule).toContainText('exchanges not ticked are closed for that date');
  await expect(rule).toContainText('CDS follow the CURRENCY gate');
  await page.locator('#sched-date').fill('2099-03-10');
  await save(page);
  await expect(page.getByText('Schedule saved')).toBeVisible();
  expect(writes).toEqual([{ method: 'POST', path: '/api/admin/exchange-schedule', body: {
    gate: 'NON-MCX', exchanges: ['NSE', 'BSE', 'NFO', 'BFO'], date: '2099-03-10',
    weekdays: null, session_name: 'closed', is_open: false, open_time: null, close_time: null,
    snapshot_time: null, snapshot_reset_time: null, reason: null,
  } }]);
});

test('edit default session: PUT by id keeps weekdays and sends HH:MM:SS', async ({ page }) => {
  const writes = await open(page);
  await row(page, 'NON-MCX').getByRole('button', { name: '✏' }).click();
  await expect(page.locator('#sched-date')).toBeDisabled();
  await page.locator('#sched-close-time').fill('15:45');
  await save(page);
  await expect(page.getByText('Schedule saved')).toBeVisible();
  expect(writes).toEqual([{ method: 'PUT', path: '/api/admin/exchange-schedule/1', body: {
    gate: 'NON-MCX', exchanges: ['NSE', 'BSE', 'NFO', 'BFO', 'CDS'], date: null,
    weekdays: [0, 1, 2, 3, 4], session_name: 'regular', is_open: true,
    open_time: '08:00:00', close_time: '15:45:00', snapshot_time: null,
    snapshot_reset_time: '08:00:00', reason: null,
  } }]);
});

test('edit override: PUT by id; unticked gate exchange stays listed', async ({ page }) => {
  const writes = await open(page);
  await row(page, '2099-01-26').getByRole('button', { name: '✏' }).click();
  await expect(card(page).getByRole('checkbox', { name: 'MCX' })).toBeChecked();
  await expect(card(page).getByRole('checkbox', { name: 'NCO' })).not.toBeChecked();
  await page.locator('#sched-reason').fill('Holiday');
  await save(page);
  await expect(page.getByText('Schedule saved')).toBeVisible();
  expect(writes).toEqual([{ method: 'PUT', path: '/api/admin/exchange-schedule/7', body: {
    gate: 'MCX', exchanges: ['MCX'], date: '2099-01-26', weekdays: null, session_name: 'closed',
    is_open: false, open_time: null, close_time: null, snapshot_time: null,
    snapshot_reset_time: null, reason: 'Holiday',
  } }]);
});

test('switching the override gate ticks only what the new gate owns', async ({ page }) => {
  await open(page);
  await card(page).getByRole('button', { name: '+ Add Override' }).click();
  const choose = async (name) => {
    await page.locator('#sched-gate').click();
    await page.getByRole('option', { name, exact: true }).click();
  };
  await choose('MCX');
  await expect(card(page).getByRole('checkbox', { name: 'NCO' })).toBeChecked();
  await choose('NON-MCX');
  await expect(card(page).getByRole('checkbox', { name: 'CDS' })).not.toBeChecked();
  await expect(card(page).getByRole('checkbox', { name: 'NSE' })).toBeChecked();
});

test('delete override: DELETE by id', async ({ page }) => {
  const writes = await open(page);
  await row(page, '2099-01-26').getByRole('button', { name: '×' }).click();
  await expect(page.getByText('Override deleted')).toBeVisible();
  expect(writes).toEqual([{ method: 'DELETE', path: '/api/admin/exchange-schedule/7', body: null }]);
});

test('a refused save toasts the reason and keeps the form open', async ({ page }) => {
  await open(page, { failWrites: true });
  await row(page, 'NON-MCX').getByRole('button', { name: '✏' }).click();
  await save(page);
  await expect(toast(page, 'close_time has passed')).toBeVisible();
  await expect(page.getByTestId('sched-form')).toBeVisible();
});

test('a refused delete toasts', async ({ page }) => {
  await open(page, { failWrites: true });
  await row(page, '2099-01-26').getByRole('button', { name: '×' }).click();
  await expect(toast(page, 'close_time has passed')).toBeVisible();
});

test('an override with no date sends nothing', async ({ page }) => {
  const writes = await open(page);
  await card(page).getByRole('button', { name: '+ Add Override' }).click();
  await save(page);
  await expect(page.getByText('Pick a date for the override')).toBeVisible();
  expect(writes).toEqual([]);
});

test('the form fits a 375px viewport', async ({ page }) => {
  await page.setViewportSize({ width: 375, height: 812 });
  await open(page);
  await card(page).getByRole('button', { name: '+ Add Override' }).click();
  const form = page.getByTestId('sched-form');
  await form.scrollIntoViewIfNeeded();
  const over = await form.evaluate((el) => ({
    inner: el.scrollWidth - el.clientWidth,
    right: Math.max(...[...el.querySelectorAll('input, p, button')].map((n) => n.getBoundingClientRect().right)),
  }));
  expect(over.inner).toBeLessThanOrEqual(1);
  expect(over.right).toBeLessThanOrEqual(375);
  await page.screenshot({ path: test.info().outputPath('form-375.png') });
});
