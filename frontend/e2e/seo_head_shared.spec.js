// SeoHead is the single source of the public pages' title / description / Open Graph / Twitter tags.
// Expected values are the literals each page carried before the extraction. Every API is mocked.
import { test, expect } from '@playwright/test';

const PAGES = {
  "/about": {
    "title": "About RamboQuant | RamboQuant Analytics",
    "desc": "Learn about RamboQuant Analytics LLP — our investment philosophy, team, and partnership structure for accredited investors."
  },
  "/contact": {
    "title": "Contact Us | RamboQuant Analytics",
    "desc": "Get in touch with RamboQuant Analytics LLP — for partnership inquiries, support, or general questions."
  },
  "/faq": {
    "title": "Frequently Asked Questions | RamboQuant Analytics",
    "desc": "Answers to common questions about RamboQuant's investment strategies, partnership terms, fees, and operations."
  },
  "/market": {
    "title": "Daily Market Report | RamboQuant Analytics",
    "desc": "AI-generated daily reports on Indian equity markets, options activity, and macroeconomic events."
  },
  "/performance": {
    "title": "Live Portfolio Performance | RamboQuant Analytics",
    "desc": "Real-time view of RamboQuant's holdings, positions, and portfolio P&L."
  },
  "/signin": {
    "title": "Sign In | RamboQuant Analytics",
    "desc": "Sign in to your RamboQuant partner account."
  }
};
const IMG = 'https://ramboq.com/og-image-thumb.png?v=2';
const meta = (page, sel) => page.locator(`head meta[${sel}]`).last().getAttribute('content');

for (const width of [375, 1400]) {
  for (const [path, exp] of Object.entries(PAGES)) {
    test(`SeoHead tags on ${path} @${width}px`, async ({ page }) => {
      await page.setViewportSize({ width, height: 900 });
      await page.route('**/api/**', (r) => r.fulfill({ status: 200, contentType: 'application/json', body: '{}' }));
      await page.routeWebSocket('**/ws/**', (ws) => ws.close());
      await page.goto(path, { waitUntil: 'domcontentloaded' });
      await expect(page).toHaveTitle(exp.title);
      expect(await meta(page, 'name="description"')).toBe(exp.desc);
      expect(await meta(page, 'property="og:title"')).toBe(exp.title);
      expect(await meta(page, 'property="og:description"')).toBe(exp.desc);
      expect(await meta(page, 'property="og:url"')).toBe('https://ramboq.com' + path);
      expect(await meta(page, 'property="og:type"')).toBe('website');
      expect(await meta(page, 'property="og:image"')).toBe(IMG);
      expect(await meta(page, 'property="og:image:width"')).toBe('600');
      expect(await meta(page, 'property="og:site_name"')).toBe('RamboQuant Analytics');
      expect(await meta(page, 'name="twitter:card"')).toBe('summary');
      expect(await meta(page, 'name="twitter:title"')).toBe(exp.title);
      expect(await meta(page, 'name="twitter:description"')).toBe(exp.desc);
      expect(await meta(page, 'name="twitter:image"')).toBe(IMG);
    });
  }
}
