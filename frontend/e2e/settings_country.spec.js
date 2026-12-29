// The country dropdown on the settings page: before the settings it scopes, no edit
// carried across countries, and the chosen country sent with a save.
import { test, expect } from '@playwright/test';
import { loginAsRole } from './fixtures/auth.js';

const row = (id, key, value, scope) => ({
  id, category: key.split('.')[0], key, value_type: 'string', value, default_value: value,
  description: key, schema: null, units: null, updated_at: '', scope,
});
const rowsFor = (country) => [
  row(1, 'expiry.close_hold_minutes', country === 'IN' ? '09:30' : '', 'country'),
  row(2, 'perf.window_minutes', '15', 'global'),
];

for (const width of [1400, 375]) {
  test(`country dropdown scopes saves at ${width}px`, async ({ page }) => {
    await page.setViewportSize({ width, height: 900 });
    const writes = [];
    const reads = [];
    await page.route((url) => url.pathname.startsWith('/api/admin/settings'), (route) => {
      const url = new URL(route.request().url());
      const country = url.searchParams.get('country') || 'IN';
      if (url.pathname.endsWith('/countries')) return route.fulfill({ json: ['IN', 'XX'] });
      if (route.request().method() === 'PATCH') {
        writes.push(url.pathname + url.search);
        return route.fulfill({ json: row(1, 'expiry.close_hold_minutes', '10:00', 'country') });
      }
      reads.push(country);
      return route.fulfill({ json: rowsFor(country) });
    });
    await loginAsRole(page, 'designated');
    await page.goto('/admin/settings');

    const picker = page.getByTestId('settings-country');
    await expect(picker).toBeVisible();
    const scoped = page.locator('.settings-row', { hasText: 'expiry.close_hold_minutes' });
    const global = page.locator('.settings-row', { hasText: 'perf.window_minutes' });
    await expect(scoped.getByTestId('country-chip')).toHaveText('IN');
    await expect(global.getByTestId('country-chip')).toHaveCount(0);
    expect((await picker.boundingBox()).y).toBeLessThan((await scoped.boundingBox()).y);

    await scoped.locator('input').fill('11:11');       // unsaved, for IN
    await global.locator('input').fill('20');
    await picker.getByRole('button').first().click();
    await page.getByRole('option', { name: 'XX' }).click();

    await expect(scoped.getByTestId('country-chip')).toHaveText('XX: not set');
    await expect(scoped.locator('input')).toHaveValue('');
    await expect(global.locator('input')).toHaveValue('20');
    await expect(scoped.getByRole('button', { name: 'Reset' })).toBeDisabled();
    expect(reads).toContain('XX');

    await scoped.locator('input').fill('10:00');
    await scoped.getByRole('button', { name: 'Save' }).click();
    await expect.poll(() => writes).toEqual(['/api/admin/settings/expiry.close_hold_minutes?country=XX']);
    await expect(page.getByTestId('schedule-country')).toBeVisible();
  });
}
