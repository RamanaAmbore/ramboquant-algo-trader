// #147: a `settings_changed` frame refreshes the settings page and keeps unsaved edits.
import { test, expect } from '@playwright/test';
import { loginAsRole } from './fixtures/auth.js';

const row = (id, key, value) => ({
  id, category: 'performance', key, value_type: 'int', value, default_value: value,
  description: key, schema: null, units: null, updated_at: '',
});

test('a saved setting reaches an open page without reload', async ({ page }) => {
  let rows = [row(1, 'performance.refresh_interval', '5'),
              row(2, 'performance.close_summary_offset_min', '15')];
  let socket = null;
  await page.routeWebSocket(/\/ws\/performance/, (ws) => { socket = ws; });
  await page.route(/\/api\/admin\/settings\/?(\?.*)?$/, (route) => route.fulfill({ json: rows }));
  await loginAsRole(page, 'designated');   // editing settings needs manage_settings
  await page.goto('/admin/settings');
  const inputs = page.locator('input[type="number"]');
  await expect(inputs.first()).toBeVisible();
  const before = await inputs.evaluateAll((els) => els.map((e) => e.value));
  expect(before).toEqual(expect.arrayContaining(['5', '15']));
  await inputs.nth(before.indexOf('15')).fill('20');          // unsaved edit

  rows = [row(1, 'performance.refresh_interval', '9'), rows[1]];
  await expect.poll(() => socket !== null).toBe(true);
  socket.send(JSON.stringify({ event: 'settings_changed', keys: ['performance.refresh_interval'] }));

  await expect.poll(() => inputs.evaluateAll((els) => els.map((e) => e.value)))
    .toEqual(expect.arrayContaining(['9', '20']));
});
