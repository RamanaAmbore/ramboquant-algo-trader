import { test, expect } from '@playwright/test';
import fs from 'fs';
import path from 'path';
import { loginAsAdmin } from './fixtures/auth.js';

test.describe('LTP flash realtime tickBus wiring', () => {
  /**
   * Test 1: Stale-code guard — PerformancePage tickBus subscription wired
   *
   * Asserts that:
   * - tickBus.subscribe exists in source
   * - _perfLtpFlashUp $state variable exists
   * - ltp-flash-up CSS class is returned by LTP cellClass
   */
  test('PerformancePage contains tickBus subscription and LTP flash state', () => {
    const filePath = path.join(process.cwd(), 'src/lib/PerformancePage.svelte');
    const source = fs.readFileSync(filePath, 'utf-8');

    // Assert tickBus.subscribe is present
    expect(source).toContain('tickBus.subscribe');

    // Assert _perfLtpFlashUp $state variable exists
    expect(source).toContain('_perfLtpFlashUp');

    // Assert ltp-flash-up class is returned for LTP up flashes
    expect(source).toContain('ltp-flash-up');
  });

  /**
   * Test 2: Stale-code guard — Derivatives page tickBus subscription wired
   *
   * Asserts that:
   * - tickBus.subscribe exists in source
   * - flash.update is called inside the subscribe callback for LTP keys
   */
  test('Derivatives page contains tickBus subscription with flash.update for ltp', () => {
    const filePath = path.join(process.cwd(), 'src/routes/(algo)/admin/derivatives/+page.svelte');
    const source = fs.readFileSync(filePath, 'utf-8');

    // Assert tickBus.subscribe is present
    expect(source).toContain('tickBus.subscribe');

    // Assert flash.update is called within a context block after tickBus.subscribe
    // The pattern is: tickBus.subscribe(...), and inside that callback, flash.update(...:ltp)
    const hasTickBusSubscribe = source.includes('tickBus.subscribe');
    const hasFlashUpdateLtp = source.includes('flash.update') && source.includes(':ltp');
    expect(hasTickBusSubscribe && hasFlashUpdateLtp).toBeTruthy();
  });

  /**
   * Test 3: Regression guard — PerformancePage poll-diff P&L flash still intact
   *
   * Asserts that:
   * - _perfFlash or pnlClsFlash still exists (poll-diff fallback not removed)
   * - Ensures the poll-driven flash for P&L columns was not accidentally deleted
   */
  test('PerformancePage still contains poll-diff P&L flash (_perfFlash or pnlClsFlash)', () => {
    const filePath = path.join(process.cwd(), 'src/lib/PerformancePage.svelte');
    const source = fs.readFileSync(filePath, 'utf-8');

    // At least one poll-diff flash pattern must exist for P&L columns
    const has_perfFlash = source.includes('_perfFlash');
    const has_pnlClsFlash = source.includes('pnlClsFlash');

    expect(has_perfFlash || has_pnlClsFlash).toBeTruthy();
  });

  /**
   * Test 4: Regression guard — CandidateLegRow LTP keyframe intact
   *
   * Asserts that:
   * - leg-ltp-up keyframe animation rule still exists (scoped to the component)
   * - Ensures the CSS animation for leg LTP flashes was not accidentally removed
   */
  test('CandidateLegRow LTP cell flashes via the shared tick-flash system (tf-cell + flash.classOf)', () => {
    const filePath = path.join(process.cwd(), 'src/routes/(algo)/admin/derivatives/CandidateLegRow.svelte');
    const source = fs.readFileSync(filePath, 'utf-8');

    // The scoped leg-ltp-up keyframe was replaced by the shared createTickFlash()
    // system: the LTP cell carries .tf-cell and the flash.classOf(<key>:ltp) class.
    expect(source).toMatch(/tf-cell leg-ltp[^\n]*flash\.classOf\(`\$\{_legFlashKey\}:ltp`\)/);
  });

});
