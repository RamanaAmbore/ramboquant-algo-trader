/**
 * Simulator EquityCurve, ticks path (LIVE, excluded from the gate).
 *
 * Moved from execution_sessions_equity_curve.spec.js: the SimulatorPanel curve
 * renders only from a real simulator run's tick stream. The mocked sim has no
 * ticks, so the shell never appears; a skip would hide that. Run against a live
 * dev backend that can start a sim run.
 */
import { test, expect } from '@playwright/test';
import { loginAsAdmin } from './fixtures/auth.js';

test.describe('Sandbox simulator — live EquityCurve (ticks path) regression check (live)', () => {
  test('SimulatorPanel still renders its live, ticks-based equity curve unaffected by the new points prop', async ({ page }) => {
    await loginAsAdmin(page);
    await mockSimApi(page, { branch: 'dev', allowedModes: ['paper'] });
    await page.goto('/admin/execution?tab=sim', { waitUntil: 'domcontentloaded' });

    // SimulatorPanel only mounts <EquityCurve> inside `{#if positions.
    // length}` (a real scenario with at least one leg needs to be
    // running) — same precondition chart_crosshair_consistency.spec.js
    // already documents for this exact component
    // ("EquityCurve not rendered — needs a simulator run with P&L
    // ticks"). This is a dev-environment limitation, not something
    // this spec can fix, so it follows that file's own skip
    // convention rather than asserting hard visibility.
    // The simulator's own equity curve renders once a run has ticks; the mocked run
    // (simApi) starts one, so the shell must appear.
    const eqShell = page.locator('.eq-shell').first();
    await expect(eqShell, 'SimulatorPanel equity curve renders').toBeVisible({ timeout: 15_000 });

    // It must be the live ticks-based copy, never
    // the new points-mode empty-state text — that would indicate the
    // two rendering paths got crossed.
    await expect(eqShell).not.toContainText('No tick data recorded for this session.');
  });
});
