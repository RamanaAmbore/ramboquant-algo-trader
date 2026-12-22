// Holdings and Draft toggles in the payoff chart share one text style (operator 2026-12-22):
// same font size, weight, family and letter-spacing. Reads the real component CSS.
import { describe, it, expect } from 'vitest';
import css from '../OptionsPayoff.svelte?raw';

const rule = (sel) => {
  const m = css.match(new RegExp(`\\n\\s*${sel.replace(/[.]/g, '\\.')}\\s*\\{([^}]*)\\}`));
  return m ? m[1] : '';
};
const prop = (body, name) => (body.match(new RegExp(`${name}:\\s*([^;]+);`)) || [])[1]?.trim();

describe('payoff chart toggle typography', () => {
  const holdings = rule('.legend-toggle');
  const draft = rule('.payoff-draft-toggle');
  it('both rules exist', () => {
    expect(holdings).not.toBe('');
    expect(draft).not.toBe('');
  });
  for (const p of ['font-size', 'font-weight', 'font-family', 'letter-spacing', 'padding']) {
    it(`Draft matches Holdings: ${p}`, () => {
      expect(prop(draft, p)).toBeDefined();
      expect(prop(draft, p)).toBe(prop(holdings, p));
    });
  }
});
