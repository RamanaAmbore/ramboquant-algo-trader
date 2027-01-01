// Read-only: every hit of the frontend SSOT rules (allow-listed debt included), one JSON row per match.
// stdin: {"frontend/src/...": source}   stdout: [{file, rule, snippet}]
import { readFileSync } from 'node:fs';
import { ALL_RULES, QUOTE_RULES, QUOTE_OWNERS, HELPER_OWNERS, stripComments } from './ssot_rules.mjs';

const out = [];
for (const [file, source] of Object.entries(JSON.parse(readFileSync(0, 'utf8')))) {
  // same owner keys as the ratchet: its paths have no leading lib/ for files under src/lib
  const key = file.replace(/^frontend\/src\/(lib\/)?/, '');
  const code = stripComments(source);
  for (const [rule, re] of Object.entries(ALL_RULES)) {
    if (rule === 'localHelperCopy' && HELPER_OWNERS.includes(key)) continue;
    if (rule in QUOTE_RULES && QUOTE_OWNERS.includes(key)) continue;
    for (const m of code.matchAll(re)) {
      const from = code.lastIndexOf('\n', m.index) + 1;
      const to = code.indexOf('\n', m.index);
      out.push({ file, rule, snippet: code.slice(from, to < 0 ? code.length : to).trim() });
    }
  }
}
console.log(JSON.stringify(out));
