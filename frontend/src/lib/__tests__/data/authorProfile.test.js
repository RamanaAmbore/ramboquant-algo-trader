// authorProfile SSOT — pins the operator's exact name, credential ORDER and
// CCAP wording, and fails if a consuming route hand-types any of them.
import { describe, it, expect } from 'vitest';
// @ts-ignore -- node:fs types are not installed for svelte-check; vitest resolves it at runtime.
import { readFileSync } from 'node:fs';
// @ts-ignore -- node:url types are not installed for svelte-check; vitest resolves it at runtime.
import { fileURLToPath } from 'node:url';
import {
  AUTHOR_NAME, CREDENTIALS, STRIP_COUNT, credentialsFullText, stripChipsText,
  credentialsProse, credentialsJsonLd,
} from '$lib/data/authorProfile.js';

const root = fileURLToPath(new URL('../../../routes/', import.meta.url));
const FILES = [
  '(public)/about/+page.svelte',
  '(algo)/showcase/+page.svelte',
  '(public)/+layout.svelte',
  '../lib/AlgoShellFooter.svelte', // moved out of (algo)/+layout.svelte
  '(public)/+page.svelte',
];
const src = (f) => readFileSync(root + f, 'utf8');

describe('authorProfile contract', () => {
  it('pins the canonical name', () => {
    expect(AUTHOR_NAME).toBe('Ramana R. Ambore, FRM');
  });

  it('pins credential order and CCAP wording', () => {
    expect(CREDENTIALS.map((c) => c.key)).toEqual(
      ['frm', 'cfa', 'ccap', 'pgcbm', 'mcs', 'sixsigma', 'db2', 'java']);
    expect(CREDENTIALS[2].full).toBe('Claude Certified Architect Professional (CCAP)');
    expect(credentialsFullText()).toBe(
      'FRM · CFA Level 3 candidate · Claude Certified Architect Professional (CCAP) · PGCBM (XLRI) · '
      + "Master's Computer Science · Six Sigma Green Belt · IBM Certified DB2 DBA · Sun Certified Java Programmer");
    expect(credentialsFullText()).not.toMatch(/Anthropic|–|—/);
  });

  it('compact strip puts CCAP third and carries STRIP_COUNT chips', () => {
    const chips = stripChipsText().split(' · ');
    expect(chips).toHaveLength(STRIP_COUNT);
    expect(chips[2]).toBe('CCAP');
    expect(chips[0]).toBe('FRM');
  });

  it('prose and JSON-LD lists keep the same order', () => {
    expect(credentialsJsonLd()).toHaveLength(CREDENTIALS.length);
    expect(credentialsJsonLd()[0]).toBe('FRM (GARP, 2022)');
    expect(credentialsProse().indexOf('Claude Certified')).toBeLessThan(credentialsProse().indexOf('PGCBM'));
  });

  it('never calls the architect a founder', () => {
    const blob = JSON.stringify([AUTHOR_NAME, CREDENTIALS]);
    expect(blob).not.toMatch(/founder|designated partner|trad(es|ing)/i);
  });
});

describe('consumer routes do not hand-type the author name or credentials', () => {
  const NAME = /Ramana\s+R?\.?\s*Ambore/;
  const CRED = /Six Sigma|IBM Certified|Sun Certified|Claude Certified|PGCBM|XLRI|CFA L(evel|3)|FRM \(GARP|\(CCAP\)|Master's (CS|Computer|in Computer)/;
  for (const f of FILES) {
    it(`${f}: no spaced name / credential literals`, () => {
      const s = src(f);
      expect(s).not.toMatch(NAME);
      expect(s).not.toMatch(CRED);
    });
  }
  it('every consumer imports the shared module', () => {
    for (const f of FILES) expect(src(f)).toContain('$lib/data/authorProfile.js');
  });
});
