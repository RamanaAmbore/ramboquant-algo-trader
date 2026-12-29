/**
 * /admin/mcp text entry on phones + full screen and download on the single
 * ask-and-reply card (issues #151, #158). Every API the assertions depend on is mocked (dead proxy).
 */
import { test, expect } from '@playwright/test';
import { loginAsRole } from './fixtures/auth.js';
import { capsForRole } from '../src/lib/rbac.js';

const ENTRY = 'section[aria-label="MCP chat"] textarea';
const json = (body, status = 200) => ({
  status, contentType: 'application/json', body: JSON.stringify(body),
});
const who = (role) => json({ role, caps: capsForRole(role) });

async function mockPage(page) {
  await page.route('**/api/research/threads**', (r) => r.fulfill(json([])));
  await page.route('**/api/research/drafts**', (r) => r.fulfill(json([])));
  await page.route('**/api/charts/paper-status**', (r) => r.fulfill(json({ branch: 'main' })));
}

async function open(page) {
  await mockPage(page);
  await page.goto('/admin/mcp', { waitUntil: 'domcontentloaded' });
  await expect(page.locator(ENTRY)).toBeVisible({ timeout: 20_000 });
}

/** True when the element's centre is on screen and nothing paints over it. */
function uncovered(locator) {
  return locator.evaluate((el) => {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    if (r.width < 40 || r.height < 16 || r.bottom > innerHeight + 1 || r.right > innerWidth + 1) return false;
    const hit = document.elementFromPoint(x, y);
    return !!hit && (hit === el || el.contains(hit));
  });
}

test.describe('text entry is present for a designated login', () => {
  test('after browsing anonymously and then signing in, without a reload', async ({ page }) => {
    await mockPage(page);
    await page.route('**/api/auth/whoami', (r) =>
      r.fulfill(who(r.request().headers().authorization ? 'designated' : 'demo')));
    await page.route('**/api/auth/login', (r) => r.fulfill(json({
      access_token: 'e2e.fake.token', username: 'e2e', role: 'designated', display_name: 'E2E',
    })));

    await page.goto('/admin/mcp', { waitUntil: 'domcontentloaded' });
    await expect(page.locator('.lab-rail')).toBeVisible({ timeout: 20_000 });
    await expect(page.locator(ENTRY)).toHaveCount(0); // demo: read-only page

    // Every step below is in-app navigation: a reload would hide the defect.
    await page.evaluate(() => { window.__sameDocument = true; });
    const go = (href) => page.evaluate((h) => {
      const a = document.createElement('a');
      a.href = h;
      document.body.appendChild(a);
      a.click();
      a.remove();
    }, href);
    await go('/signin');
    await page.locator('#s-user, input[name="username"]').first().fill('e2e');
    await page.locator('input[type="password"]').first().fill('not-a-real-password');
    await page.locator('button.btn-primary').first().click();
    await page.waitForURL(/\/admin\/derivatives/);
    await go('/admin/mcp');

    await expect(page.locator(ENTRY)).toBeVisible({ timeout: 20_000 });
    expect(await page.evaluate(() => window.__sameDocument)).toBe(true);
  });

  test('after the first whoami call fails', async ({ page }) => {
    await loginAsRole(page, 'designated');
    // A signed-in tab always has the user record; the token alone is a fixture shortcut.
    await page.addInitScript(() => sessionStorage.setItem('ramboq_user',
      JSON.stringify({ username: 'e2e', role: 'designated', display_name: 'E2E' })));
    let calls = 0;
    await page.route('**/api/auth/whoami', (r) =>
      r.fulfill(++calls === 1 ? json({ detail: 'restarting' }, 502) : who('designated')));
    await open(page);
  });

  for (const [width, height] of [[320, 568], [320, 667], [375, 667], [390, 667], [390, 844]]) {
    test(`is on screen and uncovered at ${width}x${height}`, async ({ page }) => {
      await page.setViewportSize({ width, height });
      await loginAsRole(page, 'designated');
      await open(page);
      await expect.poll(() => uncovered(page.locator(ENTRY))).toBe(true);
      await expect.poll(() => uncovered(page.getByRole('button', { name: 'Send', exact: true }))).toBe(true);
    });
  }
});

test.describe('the ask-and-reply card goes full screen and back', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsRole(page, 'designated');
    await page.route('**/api/research/chat', (r) =>
      r.fulfill(json({ reply: `Answer line\n\n${'more text '.repeat(200)}`, duration_ms: 1 })));
    await open(page);
  });

  const card = (page, name) => page.locator(`section[aria-label="${name}"]`);

  test('one card holds the question and a tall reply', async ({ page }) => {
    await page.locator(ENTRY).fill('q');
    await page.getByRole('button', { name: 'Send', exact: true }).click();
    const reply = card(page, 'MCP chat').locator('.lab-chat-reply');
    await expect(reply).toContainText('Answer line');
    await expect(card(page, 'MCP output')).toHaveCount(0);
    const { height } = page.viewportSize();
    await expect.poll(async () => (await reply.boundingBox()).height).toBeGreaterThan(height * 0.44);
  });

  test('backgrounds are the same in normal and full screen', async ({ page }) => {
    await page.locator(ENTRY).fill('q');
    await page.getByRole('button', { name: 'Send', exact: true }).click();
    const c = card(page, 'MCP chat');
    await expect(c.locator('.lab-chat-reply')).toContainText('Answer line');
    const paint = () => c.evaluate((el) => [el, el.querySelector('textarea'), el.querySelector('.lab-chat-reply')]
      .map((n) => { const s = getComputedStyle(n); return `${s.backgroundColor} ${s.backgroundImage}`; }));
    const normal = await paint();
    await c.getByRole('button', { name: 'Expand Ask Claude to fullscreen' }).click();
    await expect(c).toHaveClass(/fs-card-on/);
    expect(await paint()).toEqual(normal);
    expect(normal[0]).toContain('gradient');
  });

  test('in full screen the reply fills the height that is left', async ({ page }) => {
    await page.route('**/api/research/chat', (r) => r.fulfill(json({ reply: 'Short answer', duration_ms: 1 })));
    await page.locator(ENTRY).fill('q');
    await page.getByRole('button', { name: 'Send', exact: true }).click();
    const c = card(page, 'MCP chat');
    await expect(c.locator('.lab-chat-reply')).toContainText('Short answer');
    await c.getByRole('button', { name: 'Expand Ask Claude to fullscreen' }).click();
    const { height } = page.viewportSize();
    await expect.poll(async () => {
      const b = await c.locator('.lab-chat-reply').boundingBox();
      return height - (b.y + b.height);
    }).toBeLessThan(40);
  });

  for (const [name, label] of [['MCP chat', 'Ask Claude']]) {
    test(`${label}: toggle keeps the typed text and the reply`, async ({ page }) => {
      await page.locator(ENTRY).fill('first question');
      await page.getByRole('button', { name: 'Send', exact: true }).click();
      await expect(page.locator('.lab-chat-reply')).toContainText('Answer line');
      await page.locator(ENTRY).fill('half typed follow-up');

      const c = card(page, name);
      await expect(c.locator('.card-header')).toBeVisible();
      const before = await c.boundingBox();
      await c.getByRole('button', { name: `Expand ${label} to fullscreen` }).click();
      await expect(c).toHaveClass(/fs-card-on/);
      const view = page.viewportSize();
      await expect.poll(async () => (await c.boundingBox()).width).toBeGreaterThan(view.width - 2);
      await expect.poll(async () => {
        const b = await c.boundingBox();
        return b.y + b.height;
      }).toBeGreaterThan(view.height - 2);
      await expect(page.locator(ENTRY)).toHaveValue('half typed follow-up');
      await expect(page.locator('.lab-chat-reply')).toContainText('Answer line');

      await c.getByRole('button', { name: `Restore ${label} to default size` }).click();
      await expect(c).not.toHaveClass(/fs-card-on/);
      await expect.poll(async () => Math.round((await c.boundingBox()).width)).toBe(Math.round(before.width));
      await expect(page.locator(ENTRY)).toHaveValue('half typed follow-up');
      await expect(page.locator('.lab-chat-reply')).toContainText('Answer line');
    });
  }

  for (const size of [null, [320, 568], [375, 667], [390, 844]]) {
    const at = size ? size.join('x') : 'the project viewport';
    test(`full-screen entry stays above an on-screen keyboard at ${at} @mobile-only`, async ({ page }) => {
      if (size) await page.setViewportSize({ width: size[0], height: size[1] });
      const { width, height } = page.viewportSize();
      const c = card(page, 'MCP chat');
      await c.getByRole('button', { name: 'Expand Ask Claude to fullscreen' }).click();
      await page.locator(ENTRY).fill('typing');
      // A keyboard covers the lower half of a tall screen. A short (landscape)
      // viewport shrinks with the keyboard, so there the fold is the limit.
      const keyboardTop = height > 500 ? height / 2 : height;
      for (const el of [page.locator(ENTRY), page.getByRole('button', { name: 'Send', exact: true })]) {
        await expect.poll(async () => {
          const b = await el.boundingBox();
          return b.y + b.height;
        }).toBeLessThanOrEqual(keyboardTop);
        const b = await el.boundingBox();
        expect(b.x + b.width).toBeLessThanOrEqual(width);
        expect(await uncovered(el)).toBe(true);
      }
      // Under 16px iOS zooms the page when the box takes focus.
      const px = await page.locator(ENTRY).evaluate((el) => parseFloat(getComputedStyle(el).fontSize));
      expect(px).toBeGreaterThanOrEqual(16);
    });
  }

  test('Download saves the reply and is disabled before there is one', async ({ page }) => {
    const btn = card(page, 'MCP chat').getByRole('button', { name: /Download the reply/ });
    await expect(btn).toBeDisabled();
    await page.locator(ENTRY).fill('q');
    await page.getByRole('button', { name: 'Send', exact: true }).click();
    await expect(btn).toBeEnabled();
    const [dl] = await Promise.all([page.waitForEvent('download'), btn.click()]);
    expect(dl.suggestedFilename()).toBe('mcp-reply.md');
  });
});
