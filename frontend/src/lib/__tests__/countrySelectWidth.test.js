/**
 * countrySelectWidth.test.js — the country picker has ONE width on every page.
 * The component owns a fixed 3.6rem; any host wrapper that also sets a width must
 * use the same value (Derivatives' picker was wider than the order ticket's).
 */
import { describe, it, expect } from 'vitest';
import CS from '../CountrySelect.svelte?raw';
import SymbolPanel from '../SymbolPanel.svelte?raw';
import ChartWorkspace from '../ChartWorkspace.svelte?raw';
import AddToPulse from '../AddToPulseModal.svelte?raw';

describe('CountrySelect width SSOT', () => {
  it('is fixed at 3.6rem (flex-basis, width, min and max) so a stretching parent cannot widen it', () => {
    expect(CS).toMatch(/\.country-select\s*\{[^}]*flex:\s*0 0 auto/);
    // never a 3.6rem flex-basis: in a column-flex host it becomes the height
    expect(CS).not.toMatch(/\.country-select\s*\{[^}]*flex:\s*0 0 3\.6rem/);
    expect(CS).toMatch(/\.country-select\s*\{[^}]*width:\s*3\.6rem/);
    expect(CS).toMatch(/\.country-select\s*\{[^}]*min-width:\s*3\.6rem/);
    expect(CS).toMatch(/\.country-select\s*\{[^}]*max-width:\s*3\.6rem/);
  });
  it('host wrappers that set a width agree with it', () => {
    expect(SymbolPanel).toMatch(/\.oes-country-pick\s*\{[^}]*width:\s*3\.6rem/);
    expect(ChartWorkspace).toMatch(/\.cw-country-wrap\s*\{[^}]*width:\s*3\.6rem/);
    expect(AddToPulse).toContain('w-[3.6rem]"><CountrySelect');
    expect(AddToPulse).not.toMatch(/class="w-14"><CountrySelect/);
  });
});
