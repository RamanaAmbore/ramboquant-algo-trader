// Read-only: element trees of Svelte components for the similar-elements check (hyglib/similar.py does the grouping).
// usage: node similar_tree.mjs <repo with frontend/node_modules>
// stdin: {"frontend/src/...svelte": source}   stdout: {trees: {path: [node]}, errors: [path]}
// node = [tag, [static classes], line, [element children]]; text, attributes and handlers are dropped and
// {#if}/{#each}/{#snippet} blocks are flattened into their parent.
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { join } from 'node:path';

const { parse } = createRequire(join(process.argv[2], 'frontend', 'package.json'))('svelte/compiler');
const ELEMENTS = ['RegularElement', 'Component', 'SvelteElement', 'SvelteComponent', 'SvelteSelf'];
const BRANCHES = ['fragment', 'consequent', 'alternate', 'body', 'fallback', 'pending', 'then', 'catch', 'nodes'];

const attrText = (node, name) => {
  const a = (node.attributes ?? []).find((x) => x.type === 'Attribute' && x.name === name);
  const parts = Array.isArray(a?.value) ? a.value : a?.value ? [a.value] : [];
  return parts.filter((p) => p.type === 'Text').map((p) => p.data).join(' ');
};

function walk(node, lineOf, out) {
  if (Array.isArray(node)) { for (const n of node) walk(n, lineOf, out); return out; }
  if (!node || typeof node !== 'object') return out;
  let into = out;
  if (ELEMENTS.includes(node.type)) {
    const type = node.name === 'input' ? attrText(node, 'type') : '';
    const entry = [type ? `input[${type}]` : node.name, attrText(node, 'class').split(/\s+/).filter(Boolean), lineOf(node.start), []];
    out.push(entry);
    into = entry[3];
    if (node.name === 'svg') return out; // repeated icons are reported by shared_drift
  }
  for (const key of BRANCHES) if (node[key]) walk(node[key], lineOf, into);
  return out;
}

const trees = {};
const errors = [];
for (const [file, source] of Object.entries(JSON.parse(readFileSync(0, 'utf8')))) {
  const breaks = [...source.matchAll(/\n/g)].map((m) => m.index);
  const lineOf = (pos) => {
    let lo = 0, hi = breaks.length;
    while (lo < hi) { const mid = (lo + hi) >> 1; if (breaks[mid] < pos) lo = mid + 1; else hi = mid; }
    return lo + 1;
  };
  try {
    trees[file] = walk(parse(source, { modern: true }).fragment, lineOf, []);
  } catch {
    errors.push(file);
  }
}
process.stdout.write(JSON.stringify({ trees, errors }));
