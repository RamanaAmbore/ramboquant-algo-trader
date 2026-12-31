/**
 * List mocked option contracts in the instruments cache. A contract the cache
 * does not list is read as delisted (expired), which leaves the Paired view.
 *
 * @param {import('@playwright/test').Page} page
 * @param {string[]} symbols e.g. 'NIFTY30JUN24000CE'
 */
export async function mockListedContracts(page, symbols) {
  const month = { JUN: '2030-06-27', DEC: '2030-12-26' };
  const items = symbols.map((s) => {
    const [, u, mmm, k, t] = /^([A-Z]+)30(JUN|DEC)(\d+)(CE|PE)$/.exec(s) || [];
    return { s, u, t, k: Number(k), e: 'NFO', x: month[mmm], ls: 50, ts: 0.05 };
  });
  await page.route('**/api/instruments**', (route) => route.fulfill({
    status: 200, contentType: 'application/json',
    body: JSON.stringify({ cycle_date: '2030-01-01', count: items.length, items }),
  }));
}
