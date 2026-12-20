/**
 * payoffPills.js — read the Payoff chart's P&L figures through the two
 * bottom-of-spot-line pills (2026-12-20). The top-left stat overlay no
 * longer carries Day P&L / Day Mdl P&L / Mark P&L / Model P&L / Exp P&L
 * rows while the pills are visible; the figures live in the pill click
 * popups, and in the combined fallback rows once the spot is panned out
 * of view. Both paths are single-sourced from the same variables, so a
 * spec that used to read a stat row reads the same number here.
 */
import { expect } from '@playwright/test';

const EXP_HIT = '[data-testid="payoff-exp-pill-hit"]';
const DAY_HIT = '[data-testid="payoff-day-pill-hit"]';

/** @param {string} t */
export function num(t) {
  return parseFloat((t || '').replace(/[₹,\s+]/g, ''));
}

async function openPopup(page, hitSel) {
  const hit = page.locator(hitSel).first();
  await expect(hit).toBeVisible({ timeout: 20_000 });
  await hit.click();
}

/** Open the Exp pill popup (or, spot out of view, read the labelled rows) and return {market, model, exp} display strings. */
export async function expFigures(page) {
  const hit = page.locator(EXP_HIT).first();
  if (await hit.count() === 0) {
    // Spot out of view: the pill is hidden and the labelled stat rows are back.
    const val = async (label) => {
      const r = page.locator('.payoff-stats .ps-row').filter({ has: page.locator('.ps-k', { hasText: label }) }).first();
      if (!(await r.count())) return null;
      await expect(r).toBeVisible({ timeout: 15_000 });
      return ((await r.locator('.ps-v').textContent()) || '').trim();
    };
    return { market: await val('Mark P&L'), model: await val(/^Model P&L/), exp: await val('Exp P&L') };
  }
  await openPopup(page, EXP_HIT);
  const pop = (id) => page.locator(`[role="tooltip"] [data-testid="${id}"] .pp-v`).first();
  await expect(pop('pp-exp')).toBeVisible({ timeout: 10_000 });
  const out = {
    market: ((await pop('pp-market').textContent()) || '').trim(),
    model: ((await pop('pp-model').textContent()) || '').trim(),
    exp: ((await pop('pp-exp').textContent()) || '').trim(),
  };
  await page.keyboard.press('Escape');
  return out;
}

/** Open the Day pill popup and return {market, model|null} display strings. */
export async function dayFigures(page) {
  const hit = page.locator(DAY_HIT).first();
  if (await hit.count() === 0) {
    const rows = page.locator('.payoff-stats .ps-row');
    const val = async (label) => {
      const r = rows.filter({ has: page.locator('.ps-k', { hasText: label }) }).first();
      return (await r.count()) ? ((await r.locator('.ps-v').textContent()) || '').trim() : null;
    };
    return { market: await val('Day P&L'), model: await val('Day Mdl P&L') };
  }
  await openPopup(page, DAY_HIT);
  const pop = (id) => page.locator(`[role="tooltip"] [data-testid="${id}"] .pp-v`).first();
  await expect(pop('pp-day-market')).toBeVisible({ timeout: 10_000 });
  const modelLoc = page.locator('[role="tooltip"] [data-testid="pp-day-model"] .pp-v').first();
  const out = {
    market: ((await pop('pp-day-market').textContent()) || '').trim(),
    model: (await modelLoc.count()) ? ((await modelLoc.textContent()) || '').trim() : null,
  };
  await page.keyboard.press('Escape');
  return out;
}

/**
 * Label-keyed read for specs that used to look a stat row up by its `.ps-k`
 * text. Old labels map onto the pill popup rows: "Mark P&L"/"Market P&L"
 * (market), "Model P&L", "Exp P&L", "Day P&L", "Day Mdl P&L".
 * @param {import('@playwright/test').Page} page
 * @param {string} label
 * @returns {Promise<string>} the displayed text ('' when absent)
 */
export async function figureText(page, label) {
  if (label === 'Day P&L') return (await dayFigures(page)).market || '';
  if (label === 'Day Mdl P&L') return (await dayFigures(page)).model || '';
  const f = await expFigures(page);
  const map = { 'Mark P&L': f.market, 'Market P&L': f.market, 'Model P&L': f.model, 'Exp P&L': f.exp };
  return map[label] || '';
}
