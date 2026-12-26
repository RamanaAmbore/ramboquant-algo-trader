/**
 * Guard (issue 126): expiry netting and moneyness classification live in the
 * backend close plan. No browser source may re-introduce them.
 */
import { describe, it, expect } from 'vitest';
// @ts-ignore
import { readdirSync, readFileSync, statSync } from 'node:fs';
// @ts-ignore
import { fileURLToPath } from 'node:url';
// @ts-ignore
import { join } from 'node:path';

const SRC = fileURLToPath(new URL('../../../', import.meta.url));
function walk(d, out = []) {
  for (const f of readdirSync(d)) {
    const p = join(d, f);
    if (statSync(p).isDirectory()) { if (f !== '__tests__') walk(p, out); }
    else if (/\.(js|svelte)$/.test(f)) out.push(p);
  }
  return out;
}

describe('no browser expiry netting / moneyness classification', () => {
  const files = walk(SRC);
  for (const name of ['netMcxGroup', '_canPair', '_findBestPartner', '_consumeNettingPair',
    'annotateOptionCandidates', 'computeExpiryBands', 'assignPairTints']) {
    it(`${name} is absent from src/`, () => {
      const hits = files.filter(f => readFileSync(f, 'utf8').includes(name)).map(f => f.replace(SRC, ''));
      expect(hits).toEqual([]);
    });
  }
});
