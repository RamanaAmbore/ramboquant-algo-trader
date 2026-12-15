// Regenerates e2e/hygiene-allowlist.json: the specs that ALREADY contain a banned pattern.
// The Vitest ratchet (src/lib/__tests__/e2eHygiene.test.js) fails for any spec NOT listed
// here that adds one. Run after cleaning offenders so the list only ever shrinks:
//   node e2e/hygiene-allowlist.mjs
import { readdirSync, readFileSync, writeFileSync } from 'node:fs';

export const RULES = {
  networkidle: /waitForLoadState\(\s*['"]networkidle['"]|waitUntil:\s*['"]networkidle['"]/,
  hardcodedDevBaseUrl: /baseURL:\s*['"]https:\/\/dev\.ramboq\.com/,
};

const dir = new URL('.', import.meta.url).pathname;
const out = {};
for (const f of readdirSync(dir).filter((n) => n.endsWith('.spec.js')).sort()) {
  const src = readFileSync(dir + f, 'utf8');
  for (const [name, re] of Object.entries(RULES)) {
    if (re.test(src)) (out[name] ??= []).push(f);
  }
}
writeFileSync(dir + 'hygiene-allowlist.json', JSON.stringify(out, null, 2) + '\n');
console.log(Object.fromEntries(Object.entries(out).map(([k, v]) => [k, v.length])));
