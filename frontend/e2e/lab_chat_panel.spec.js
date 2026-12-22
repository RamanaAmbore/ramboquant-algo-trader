import { test, expect } from '@playwright/test';
import { loginAsAdmin, loginAsRole } from './fixtures/auth.js';

const CHAT_TEXTAREA = 'section[aria-label="MCP chat"] textarea, textarea[aria-label="Message"]';

/**
 * Open /admin/mcp with the research thread lists mocked empty (no backend).
 * The chat box renders for a designated login; the access-denied panel for admin.
 */
async function openLab(page) {
  await page.route('**/api/research/threads**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }));
  await page.route('**/api/research/drafts**', (route) =>
    route.fulfill({ status: 200, contentType: 'application/json', body: '[]' }));
  await page.goto('/admin/mcp', { waitUntil: 'domcontentloaded' });
}

test.describe('Lab chat panel — visibility by capability', () => {
  test('panel is absent for a non-designated login', async ({ page }) => {
    await loginAsAdmin(page);
    await openLab(page);
    // Admin lacks view_research: the page shows its access-denied panel and no chat.
    await expect(page.getByText('Access denied').first()).toBeVisible({ timeout: 15_000 });
    await expect(page.locator(CHAT_TEXTAREA)).toHaveCount(0);
    await expect(page.locator('section[aria-label="MCP chat"]')).toHaveCount(0);
  });

  test('panel is present for a designated login', async ({ page }) => {
    await loginAsRole(page, 'designated');
    await openLab(page);
    await expect(page.locator(CHAT_TEXTAREA)).toBeVisible({ timeout: 15_000 });
  });
});

test.describe('Lab chat panel — behaviour (designated login)', () => {
  test.beforeEach(async ({ page }) => {
    await loginAsRole(page, 'designated');
    await openLab(page);
  });

  test('textarea and Send are visible', async ({ page }) => {
    await expect(page.locator(CHAT_TEXTAREA)).toBeVisible();
    await expect(page.getByRole('button', { name: 'Send', exact: true })).toBeVisible();
  });

  test('Send posts the message and renders the 200 reply as text', async ({ page }) => {
    let postedBody = null;
    await page.route('**/api/research/chat', async (route) => {
      postedBody = route.request().postDataJSON();
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({
          reply: 'Line one\n<b>not bold</b>',
          duration_ms: 420,
        }),
      });
    });

    await page.locator(CHAT_TEXTAREA).fill('  what is my P&L?  ');
    await page.getByRole('button', { name: 'Send', exact: true }).click();

    const reply = page.locator('.lab-chat-reply');
    await expect(reply).toBeVisible();
    await expect(reply).toContainText('Line one');
    // Reply is plain text: the HTML tag must appear literally, not render as markup.
    await expect(reply).toContainText('<b>not bold</b>');
    await expect(reply.locator('b')).toHaveCount(0);

    expect(postedBody).toEqual({ message: 'what is my P&L?' });
  });

  test('a mocked 503 shows its detail text', async ({ page }) => {
    const detail = 'Claude is not configured on this server.';
    await page.route('**/api/research/chat', (route) =>
      route.fulfill({
        status: 503,
        contentType: 'application/json',
        body: JSON.stringify({ detail }),
      })
    );

    await page.locator(CHAT_TEXTAREA).fill('hello');
    await page.getByRole('button', { name: 'Send', exact: true }).click();

    await expect(page.locator('.lab-chat-info')).toContainText(detail);
    await expect(page.locator('.lab-chat-reply')).toHaveCount(0);
  });

  test('Send is disabled and Thinking shows while pending', async ({ page }) => {
    let release;
    const gate = new Promise((resolve) => { release = resolve; });
    await page.route('**/api/research/chat', async (route) => {
      await gate;
      await route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify({ reply: 'done', duration_ms: 1 }),
      });
    });

    const send = page.getByRole('button', { name: 'Send', exact: true });
    await page.locator(CHAT_TEXTAREA).fill('slow question');
    await send.click();

    await expect(page.locator('.lab-chat-thinking')).toHaveText('Thinking…');
    await expect(send).toBeDisabled();

    release();
    await expect(page.locator('.lab-chat-reply')).toContainText('done');
    await expect(send).toBeEnabled();
    await expect(page.locator('.lab-chat-thinking')).toHaveCount(0);
  });
});
