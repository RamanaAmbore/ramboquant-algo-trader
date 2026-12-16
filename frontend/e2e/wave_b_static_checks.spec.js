import { test, expect } from '@playwright/test';
import { readFileSync } from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

// Static file content checks for Wave B frontend changes.
// These tests verify code-level changes without needing a running server.

const __filename = fileURLToPath(import.meta.url);
const __dirname = path.dirname(__filename);

const readFile = (relPath) => {
  const abs = path.resolve(__dirname, '..', relPath);
  return readFileSync(abs, 'utf-8');
};

test.describe('Wave B static file checks', () => {
  // The legacy /agents page was retired (content lives on /automation tabs);
  // the banner palette guard now covers the automation page + Console tab.
  test('algo error banner palette - automation surfaces never use the light-theme red', () => {
    for (const f of ['src/routes/(algo)/automation/+page.svelte', 'src/lib/automation/ConsoleTab.svelte']) {
      expect(readFile(f)).not.toContain('bg-red-50 text-red-700 border-red-200');
    }
  });

  test('algo error banner palette - settings page uses new reduced-opacity red', () => {
    const content = readFile('src/routes/(algo)/admin/settings/+page.svelte');
    expect(content).toContain('bg-red-500/15 text-[var(--algo-red-text-bright)]');
    expect(content).not.toContain('bg-red-50 text-red-700 border-red-200');
  });

  // The simulator moved from a route page into lib/execution/SimulatorPanel.
  test('simulator panel does not use the light-theme red banner', () => {
    const content = readFile('src/lib/execution/SimulatorPanel.svelte');
    expect(content).not.toContain('bg-red-50 text-red-700 border-red-200');
  });

  test('simulator panel imports and uses branchLabel helper', () => {
    const content = readFile('src/lib/execution/SimulatorPanel.svelte');
    expect(content).toMatch(/import \{[^}]*branchLabel[^}]*\} from '\$lib\/stores'/);
    expect(content).toContain('branchLabel(');
  });

  test('api.js exports new helper fetchAdminLogs', () => {
    const content = readFile('src/lib/api.js');
    expect(content).toContain('export const fetchAdminLogs');
  });

  test('api.js exports new helper submitContact', () => {
    const content = readFile('src/lib/api.js');
    expect(content).toContain('export const submitContact');
  });

  test('console tab does NOT use raw fetch for /api/agents/interpret', () => {
    // /console retired 2026-10 (Phase 2 Sprint B) — content moved to
    // ConsoleTab.svelte, mounted on /automation's Console tab.
    const content = readFile('src/lib/automation/ConsoleTab.svelte');
    expect(content).not.toContain("fetch('/api/agents/interpret");
  });

  test('orders page does NOT use raw fetch for /api/agents/events/recent', () => {
    const content = readFile('src/routes/(algo)/orders/+page.svelte');
    expect(content).not.toContain("fetch('/api/agents/events/recent");
  });

  test('automation page and simulator panel do NOT use raw fetch for /api/admin/logs', () => {
    for (const f of ['src/routes/(algo)/automation/+page.svelte', 'src/lib/execution/SimulatorPanel.svelte']) {
      expect(readFile(f)).not.toContain("fetch('/api/admin/logs");
    }
  });

  test('contact page does NOT use raw fetch for /api/contact/', () => {
    const content = readFile('src/routes/(public)/contact/+page.svelte');
    expect(content).not.toContain("fetch('/api/contact/");
  });

  // σ-axis redesign: milestone σ (1/2/2.5) get a colour-coded stacked label
  // using the palette tokens; whole-σ non-milestone labels are white.
  test('OptionsPayoff σ-axis colours milestone labels with palette tokens', () => {
    const content = readFile('src/lib/OptionsPayoff.svelte');
    expect(content).toContain("absSigma === 1   ? 'var(--c-long)'");
    expect(content).toContain("absSigma === 2   ? 'var(--c-action)'");
    expect(content).toContain("absSigma === 2.5 ? 'var(--c-short)'");
    expect(content).toContain('fill={mColor}');
  });

  test('OptionsPayoff σ-axis uses correct font-size and font-weight', () => {
    const content = readFile('src/lib/OptionsPayoff.svelte');
    expect(content).toContain('font-size="10" font-weight="700"');
    expect(content).toContain('font-size="11" font-weight="600"');
  });

  test('automation page does NOT contain long "Run-in-Simulator failed:" string', () => {
    const content = readFile('src/routes/(algo)/automation/+page.svelte');
    expect(content).not.toContain('Run-in-Simulator failed: ');
  });

  test('settings page does NOT contain template string "Save failed: ${" pattern', () => {
    const content = readFile('src/routes/(algo)/admin/settings/+page.svelte');
    expect(content).not.toContain('Save failed: ${');
    expect(content).not.toContain('Reset failed: ${');
  });

  test('api.js _friendlyError exists and is used', () => {
    const content = readFile('src/lib/api.js');
    expect(content).toContain('_friendlyError(');
    expect(content).toContain('friendly UI message');
  });

  test('api.js _logApiError exists for masked console logging', () => {
    const content = readFile('src/lib/api.js');
    expect(content).toContain('function _logApiError');
    expect(content).toContain('_maskForDemoLog');
  });
});
