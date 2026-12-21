// Source-scan helper: OptionsPayoff.svelte with the payoff/PayoffChart*.svelte components
// split out of it (stat overlay, pills, DTE slider, legend) spliced back in at their call
// sites, so a spec that greps the chart's markup/CSS finds the same text in the same
// document order as before the split. Each child's <script>/<style> is appended at the end.
import fs from 'node:fs';
import path from 'node:path';

/** @param {string} parentPath absolute path of src/lib/OptionsPayoff.svelte */
export function readOptionsPayoffSource(parentPath) {
  const dir = path.join(path.dirname(parentPath), 'payoff');
  let src = fs.readFileSync(parentPath, 'utf8');
  const tails = [];
  for (const f of fs.readdirSync(dir).filter((n) => /^PayoffChart.*\.svelte$/.test(n)).sort()) {
    const name = f.replace(/\.svelte$/, '');
    const child = fs.readFileSync(path.join(dir, f), 'utf8').replace(/<svelte:options[^>]*\/>\n?/, '');
    const m = child.match(/^([\s\S]*?<\/script>)\n*([\s\S]*?)\n*(<style>[\s\S]*<\/style>)?\s*$/);
    const markup = m ? m[2] : child;
    tails.push((m ? m[1] : '') + '\n' + (m && m[3] ? m[3] : ''));
    src = src.replace(new RegExp(`<${name}\\b[\\s\\S]*?/>`), () => markup);
  }
  return src + '\n' + tails.join('\n');
}
