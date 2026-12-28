/**
 * Pin the page clock to a weekday 11:00 IST (both NSE and MCX open) for specs
 * whose mocked /api/market/status says "open". Without it a night or weekend
 * run boots with the IST-clock fallback saying "closed", the mocked status then
 * reads as a market-open transition, and NavStrip shows the day's P&L as 0
 * until the next book poll. Call before the first goto; the clock keeps running.
 *
 * @param {import('@playwright/test').Page} page
 */
export async function pinMarketHours(page) {
  const d = new Date(Date.now() + 5.5 * 3600_000); // IST wall clock in UTC fields
  while (d.getUTCDay() === 0 || d.getUTCDay() === 6) d.setUTCDate(d.getUTCDate() - 1);
  d.setUTCHours(5, 30, 0, 0); // 11:00 IST
  await page.clock.install({ time: d });
}
