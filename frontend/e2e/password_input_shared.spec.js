// PasswordInput is the single Show/Hide password control for /signin,
// /auth/reset and /auth/change-password. Asserts the rendered result.
import { test, expect } from '@playwright/test';

async function check(page, ids) {
  for (const id of ids) {
    const input = page.locator(`#${id}`);
    await expect(input).toBeVisible();
    await expect(input).toHaveAttribute('type', 'password');
    expect(await input.evaluate((el) => getComputedStyle(el).paddingRight)).toBe('51.2px');
    const toggle = input.locator('xpath=following-sibling::button[contains(@class,"pw-toggle")]');
    await expect(toggle).toHaveText('Show');
    const st = await toggle.evaluate((el) => {
      const c = getComputedStyle(el);
      return { pos: c.position, fw: c.fontWeight, color: c.color, bg: c.backgroundColor };
    });
    expect(st.pos).toBe('absolute');
    expect(st.fw).toBe('600');
    expect(st.color).toBe('rgb(90, 112, 144)');
    // toggle sits inside the input box on the right edge
    const ib = await input.boundingBox();
    const tb = await toggle.boundingBox();
    expect(tb.x).toBeGreaterThan(ib.x + ib.width / 2);
    expect(tb.x + tb.width).toBeLessThanOrEqual(ib.x + ib.width);
    // retry the click until hydration has attached the handler
    await expect(async () => {
      await toggle.click();
      await expect(input).toHaveAttribute('type', 'text', { timeout: 500 });
    }).toPass();
    await expect(toggle).toHaveText('Hide');
    await toggle.click();
    await expect(input).toHaveAttribute('type', 'password');
  }
}

test.beforeEach(async ({ page }) => {
  await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
});

test('signin: sign-in password field', async ({ page }) => {
  await page.goto('/signin');
  await check(page, ['s-pass']);
});

test('signin: register password + confirm fields are required', async ({ page }) => {
  await page.goto('/signin');
  await expect(async () => {
    await page.getByRole('tab', { name: 'Register' }).click();
    await expect(page.locator('#r-pass')).toBeVisible({ timeout: 500 });
  }).toPass();
  await check(page, ['r-pass', 'r-confirm']);
  await expect(page.locator('#r-pass')).toHaveAttribute('aria-required', 'true');
});

test('auth/reset: new + confirm', async ({ page }) => {
  await page.goto('/auth/reset?token=abc');
  await check(page, ['new-pw', 'confirm-pw']);
});
