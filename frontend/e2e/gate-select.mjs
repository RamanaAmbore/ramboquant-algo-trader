// Dependency-based Playwright spec selection (pure; fs only in loadTree()).
//
// Replaces "grep the basename in every spec" as the primary selector:
//   changed file -> reverse import graph -> route entry files (+page/+layout/...) that transitively
//   import it -> SvelteKit route scopes -> specs that visit those routes (page.goto / URL literals).
// Specs that read or import the changed file directly (static source-check specs), new/changed specs
// and the smoke list are added by the runner. Safeguards: a changed file missing from the graph (or one
// that no route reaches) and a spec whose routes cannot be determined fall back to the text match for
// THAT file/spec only; GLOBAL files (app.css, app.html, root layout, tailwind/vite/svelte/postcss config)
// select every spec. Nothing is ever narrowed silently: every selection carries a reason line.
// @ts-ignore no @types/node in this project
import { readFileSync, readdirSync, statSync, existsSync } from 'node:fs';
// @ts-ignore no @types/node in this project
import path from 'node:path';

const EXTS = ['.js', '.ts', '.svelte', '.svelte.js', '.svelte.ts', '.css', '.json', '.mjs'];
const NODE_RE = /\.(svelte|js|ts|mjs|css)$/;
export const GLOBAL_RE = /^(src\/app\.(css|html)|src\/routes\/\+layout(@[^.]*)?\.(svelte|js|ts)|(tailwind|vite|svelte|postcss)\.config\.(js|cjs|mjs|ts))$/;
// Shared surfaces (Scoped test policy rule 2, #35): a change to one of these never fans out to every page.
// The gate runs the essential (smoke) list plus the specs of the pages touched elsewhere in the same change
// set, plus any spec that imports/reads the file directly; the nightly full run covers the rest.
// GLOBAL_RE files (app.css, root layout, configs) are shared by definition; this adds the named shared modules.
export const SHARED_RE = /(^|\/)(stores\.js|ws\.js|CardHeader\.svelte|CardControls\.svelte)$/;
export const STRICT_PATH_RE = /order|pnl|nav|position|chase|margin/i;
const ENTRY_RE = /^src\/routes\/(.*\/)?\+(page|layout|error)(@[^./]*)?(\.server)?\.(svelte|js|ts)$/;

// ---------------------------------------------------------------- import graph

/** Specifiers referenced by a source file: {spec, glob?}. Over-approximates (comments/strings) on purpose. */
export function extractSpecifiers(text) {
  const out = [];
  const reList = [
    /(?:import|export)\s+(?:[^'"`;]*?\s+from\s+)?['"]([^'"]+)['"]/g,
    /import\(\s*['"]([^'"]+)['"]\s*\)/g,
    /@import\s+(?:url\()?['"]([^'"]+)['"]/g,
  ];
  for (const re of reList) for (const m of text.matchAll(re)) out.push({ spec: m[1] });
  for (const m of text.matchAll(/import\.meta\.glob\(\s*(\[[^\]]*\]|['"][^'"]+['"])/g)) {
    for (const g of m[1].matchAll(/['"]([^'"]+)['"]/g)) out.push({ spec: g[1], glob: true });
  }
  return out;
}

const globToRe = (g) => new RegExp('^' + g.replace(/[.+^${}()|\\]/g, '\\$&').replace(/\*\*\/?/g, '\u0000').replace(/\*/g, '[^/]*').replace(/\u0000/g, '(?:.*/)?') + '$');

/** Resolve an import specifier from `from` (path relative to the frontend dir) to a known file, or null. */
export function resolveSpec(spec, from, fileSet) {
  let base;
  if (spec.startsWith('$lib/') || spec === '$lib') base = 'src/lib' + spec.slice(4);
  else if (spec.startsWith('./') || spec.startsWith('../')) base = path.posix.normalize(path.posix.join(path.posix.dirname(from), spec));
  else if (spec.startsWith('/src/')) base = spec.slice(1);
  else return { external: true };
  const cands = [base, ...EXTS.map((e) => base + e), ...EXTS.map((e) => `${base}/index${e}`)];
  const m = base.match(/^(.*)\.js$/); if (m) cands.push(m[1] + '.ts');
  for (const c of cands) if (fileSet.has(c)) return { file: c };
  return { file: null };
}

/** files: Map<relPath, text> for frontend/src (graph nodes). */
export function buildGraph(files) {
  const fileSet = new Set(files.keys());
  const imports = new Map(); const importers = new Map(); const unresolved = [];
  for (const f of fileSet) { imports.set(f, new Set()); importers.set(f, new Set()); }
  for (const [f, text] of files) {
    if (!NODE_RE.test(f)) continue;
    for (const { spec, glob } of extractSpecifiers(text)) {
      if (glob) {
        if (!(spec.startsWith('./') || spec.startsWith('../') || spec.startsWith('/src/') || spec.startsWith('$lib'))) continue;
        const pat = spec.startsWith('/src/') ? spec.slice(1) : spec.startsWith('$lib') ? 'src/lib' + spec.slice(4) : path.posix.normalize(path.posix.join(path.posix.dirname(f), spec));
        const re = globToRe(pat);
        for (const g of fileSet) if (re.test(g)) { imports.get(f).add(g); importers.get(g).add(f); }
        continue;
      }
      const r = resolveSpec(spec, f, fileSet);
      if (r.external) continue;
      if (!r.file) { unresolved.push({ from: f, spec }); continue; }
      imports.get(f).add(r.file); importers.get(r.file).add(f);
    }
  }
  return { fileSet, imports, importers, unresolved };
}

/** Route scope of a SvelteKit entry file, or null. kind 'page' = exact route; 'layout' = route + descendants. */
export function routeOf(file) {
  const m = file.match(ENTRY_RE);
  if (!m) return null;
  const kind = m[2] === 'page' ? 'page' : 'layout';
  const segs = (m[1] || '').split('/').filter(Boolean).filter((s) => !/^\(.*\)$/.test(s));
  const template = '/' + segs.join('/');
  const rx = segs.map((s) => {
    if (/^\[\[.*\]\]$/.test(s)) return '(?:/[^/]+)?';
    if (/^\[\.\.\..*\]$/.test(s)) return '/.+';
    if (/^\[.*\]$/.test(s)) return '/[^/]+';
    return '/' + s.replace(/[.+^${}()|\\]/g, '\\$&');
  }).join('');
  const pattern = kind === 'page' ? new RegExp(`^${rx || '/'}/?$`) : new RegExp(`^${rx}(?:/.*)?$`);
  return { file, kind, dir: (m[1] || '').replace(/\/$/, ''), template: template === '/' ? '/' : template, pattern };
}

/** Route entry files that transitively import `file` (or `file` itself if it is an entry). null if not in graph. */
export function routeEntriesReaching(file, graph) {
  if (!graph.fileSet.has(file)) return null;
  const seen = new Set([file]); const queue = [file]; const entries = [];
  while (queue.length) {
    const f = queue.shift();
    if (ENTRY_RE.test(f)) entries.push({ entry: f, via: f === file ? [] : [f] });
    for (const p of graph.importers.get(f) || []) if (!seen.has(p)) { seen.add(p); queue.push(p); }
  }
  return entries.map((e) => e.entry);
}

// ---------------------------------------------------------------- spec -> routes

const SKIP_PATH = /^\/(api|ws|@|src|node_modules|static|_app|assets)(\/|$)/;

/** URL paths a spec text visits. gotoOnly restricts to page.goto(...) calls (used for shared fixtures). */
export function extractPaths(text, { gotoOnly = false } = {}) {
  const out = [];
  const push = (p, partial, viaGoto) => {
    p = p.replace(/[?#].*$/, '');
    if (!p || SKIP_PATH.test(p) || /[.%:]/.test(p)) return;
    if (p === '/' && !viaGoto) return;
    out.push({ path: p, partial });
  };
  for (const m of text.matchAll(/goto\(\s*['"`](?:\$\{[^}]*\})?(\/[A-Za-z0-9_\-/\[\]]*)(\$\{)?/g)) push(m[1], !!m[2], true);
  if (!gotoOnly) {
    for (const m of text.matchAll(/['"`](?:\$\{[^}]*\})?(\/[A-Za-z0-9_\-/\[\]]*)(\$\{)?/g)) push(m[1], !!m[2], false);
  }
  return out;
}

const baseOf = (f) => path.posix.basename(f);
/** Text needle for a file: route entries (+page.svelte...) are only identifiable with their parent dir. */
const needleOf = (f) => (baseOf(f).startsWith('+') ? path.posix.join(path.posix.basename(path.posix.dirname(f)), baseOf(f)) : baseOf(f));

/**
 * Per-spec info. specTexts: Map<'e2e/x.spec.js', text>; fixtureTexts: Map<'e2e/fixtures/y.js', text>.
 * Returns Map<spec, { paths, directSrc:Set, readsSource }>.
 */
export function analyzeSpecs(specTexts, fixtureTexts, srcFileSet) {
  const info = new Map();
  const fixtureSeen = (spec, text) => {
    const stack = [[spec, text]]; const seen = new Set([spec]); const all = [];
    while (stack.length) {
      const [f, t] = stack.pop(); all.push([f, t]);
      for (const m of t.matchAll(/(?:from|import\()\s*['"](\.{1,2}\/[^'"]+)['"]/g)) {
        const target = path.posix.normalize(path.posix.join(path.posix.dirname(f), m[1]));
        if (seen.has(target)) continue; seen.add(target);
        if (fixtureTexts.has(target)) stack.push([target, fixtureTexts.get(target)]);
        else all.push([target, null]); // import outside fixtures (e.g. ../src/...)
      }
    }
    return all;
  };
  for (const [spec, text] of specTexts) {
    const paths = []; const directSrc = new Set();
    for (const [f, t] of fixtureSeen(spec, text)) {
      if (t === null) { // import outside e2e/ (e.g. ../src/lib/data/x.js) -> direct dependency on that src file
        for (const c of [f, ...EXTS.map((e) => f + e)]) if (srcFileSet.has(c)) directSrc.add(c);
        continue;
      }
      if (f === spec) paths.push(...extractPaths(t));
      else if (!/fixtures\/auth\.js$/.test(f)) paths.push(...extractPaths(t, { gotoOnly: true }));
    }
    info.set(spec, { paths, directSrc, readsSource: /readFileSync|readFile\(|node:fs|from ['"]fs['"]/.test(text) });
  }
  return info;
}

/** Does a visited path hit a route scope? */
export function pathHitsRoute(p, route) {
  const norm = p.path.length > 1 ? p.path.replace(/\/$/, '') : p.path;
  if (route.pattern.test(norm)) return true;
  if (p.partial || p.path.endsWith('/')) return route.template.startsWith(p.path);
  return false;
}

// ---------------------------------------------------------------- selection

/** Text selector (the previous behaviour): spec mentions the changed file's basename. */
export function selectByText({ changed, specTexts }) {
  const sel = new Map();
  for (const f of changed) for (const [s, t] of specTexts) if (t.includes(baseOf(f))) add(sel, s, `text: mentions ${baseOf(f)}`, f, 'text');
  return sel;
}

function add(sel, spec, reason, file, kind) {
  if (!sel.has(spec)) sel.set(spec, []);
  sel.get(spec).push({ reason, file, kind });
}

/** True when a spec reads/imports the changed file by path (static source-check spec). */
function mentionsDirectly(specText, readsSource, file) {
  const b = needleOf(file);
  if (new RegExp(`[/'"\`]${b.replace(/[.+^${}()|\\]/g, '\\$&')}`).test(specText) && readsSource) return true;
  return false;
}

/**
 * Graph selector. Returns Map<spec, [{reason, file, kind: 'route'|'direct'|'fallback'|'global'}]> plus notes.
 *  changed: frontend-relative paths (src/..., config files)
 */
export function selectByGraph({ changed, graph, specTexts, specInfo, allSpecs, sharedChrome = true }) {
  const sel = new Map(); const notes = [];
  // A layout covers the PAGE routes beneath its directory (route groups matter: (algo) layout != (public) pages).
  const routeObjs = (entries) => {
    const out = [];
    for (const r of entries.map(routeOf).filter(Boolean)) {
      if (r.kind === 'page') out.push(r);
      else for (const pg of knownRoutes(graph)) if (pg.kind === 'page' && (r.dir === '' || pg.dir === r.dir || pg.dir.startsWith(r.dir + '/'))) out.push({ ...pg, via: r.file });
    }
    return out;
  };
  const textFallback = (f, why) => {
    notes.push(`${f}: ${why} -> text fallback`);
    for (const [s, t] of specTexts) if (t.includes(needleOf(f))) add(sel, s, `fallback(${why}): mentions ${needleOf(f)}`, f, 'fallback');
  };
  const unknownSpecs = [...specInfo].filter(([, i]) => !specHasKnownRoute(i, graph)).map(([s]) => s);
  const shared = [];
  for (const f of changed) {
    if (GLOBAL_RE.test(f)) {
      if (sharedChrome && !STRICT_PATH_RE.test(f)) { // shared file: no fan-out (graph-full / E2E_SELECT=graph-full restores it)
        shared.push(f); notes.push(`${f}: shared global file: essential list + touched pages only, nightly covers rest`);
      } else for (const s of allSpecs) add(sel, s, `global file ${f}`, f, 'global');
      continue;
    }
    // static source-check specs: read / import the file directly
    for (const [s, i] of specInfo) {
      if (i.directSrc.has(f)) add(sel, s, `imports ${baseOf(f)}`, f, 'direct');
      else if (mentionsDirectly(specTexts.get(s), i.readsSource, f)) add(sel, s, `reads ${baseOf(f)}`, f, 'direct');
    }
    if (sharedChrome && SHARED_RE.test(f) && !STRICT_PATH_RE.test(f)) {
      shared.push(f); notes.push(`${f}: shared module: direct importers only, essential list + touched pages, nightly covers rest`);
      continue;
    }
    const entries = routeEntriesReaching(f, graph);
    if (entries === null) { textFallback(f, 'not in import graph'); continue; }
    if (!entries.length) { textFallback(f, 'no route imports it'); continue; }
    let routes = routeObjs(entries); let chrome = false;
    // shared-chrome: a non-global file that reaches the ROOT layout transitively would select nearly every spec.
    // Keep only routes that import it DIRECTLY; the nightly full run covers the rest. Strict paths keep the full set.
    const reachesRoot = entries.some((e) => /^src\/routes\/\+layout(@[^.]*)?\.(svelte|js|ts)$/.test(e));
    if (sharedChrome && reachesRoot && !STRICT_PATH_RE.test(f)) {
      const direct = [...(graph.importers.get(f) || [])].filter((i) => ENTRY_RE.test(i) && !/^src\/routes\/\+layout/.test(i));
      if (ENTRY_RE.test(f) && !/^src\/routes\/\+layout/.test(f)) direct.push(f);
      routes = routeObjs(direct);
      notes.push(`${f}: shared-chrome: reaches root layout, nightly covers rest`);
      chrome = true;
    }
    for (const [s, i] of specInfo) {
      for (const r of routes) {
        const hit = i.paths.find((p) => pathHitsRoute(p, r));
        if (hit) { add(sel, s, `route ${r.template} (${baseOf(r.via || r.file)}) imports ${baseOf(f)}${chrome ? ' [shared-chrome: reaches root layout, nightly covers rest]' : ''}`, f, 'route'); break; }
      }
    }
    // specs whose routes cannot be determined: text match for that spec only
    for (const s of unknownSpecs) if (specTexts.get(s).includes(needleOf(f))) add(sel, s, `fallback(spec routes unknown): mentions ${needleOf(f)}`, f, 'fallback');
  }
  return { sel, notes, shared };
}

let _routesCache = new WeakMap();
function knownRoutes(graph) {
  if (!_routesCache.has(graph)) _routesCache.set(graph, [...graph.fileSet].filter((f) => ENTRY_RE.test(f)).map(routeOf));
  return _routesCache.get(graph);
}
function specHasKnownRoute(info, graph) {
  const rs = knownRoutes(graph).filter((r) => r.kind === 'page');
  return info.paths.some((p) => rs.some((r) => pathHitsRoute(p, r)));
}

/** Merge selection Maps (union of reasons). */
export function unionSel(...maps) {
  const out = new Map();
  for (const m of maps) for (const [s, rs] of m) out.set(s, [...(out.get(s) || []), ...rs]);
  return out;
}

// ---------------------------------------------------------------- IO

/** Read frontend/src (minus tests/node_modules) -> Map<'src/...', text>. */
export function loadSrc(fe) {
  const files = new Map();
  const walk = (dir) => {
    for (const name of readdirSync(path.join(fe, dir))) {
      if (name === 'node_modules' || name === '__tests__' || name === '.svelte-kit') continue;
      const rel = path.posix.join(dir, name);
      const full = path.join(fe, rel);
      if (statSync(full).isDirectory()) walk(rel);
      else if (NODE_RE.test(name) && !/\.(test|spec)\.[jt]s$/.test(name)) files.set(rel, readFileSync(full, 'utf8'));
      else files.set(rel, ''); // present, not parsed (assets, html)
    }
  };
  walk('src');
  return files;
}

/** Read e2e specs and fixtures -> { specTexts, fixtureTexts }. */
// *.live.spec.js: real dev-backend specs, run only via `npm run test:e2e:live` — never selected for the gate.
export const LIVE_RE = /\.live\.spec\.js$/;

export function loadE2e(fe) {
  const specTexts = new Map(); const fixtureTexts = new Map();
  for (const n of readdirSync(path.join(fe, 'e2e'))) if (/\.spec\.js$/.test(n) && !LIVE_RE.test(n)) specTexts.set(`e2e/${n}`, readFileSync(path.join(fe, 'e2e', n), 'utf8'));
  const fx = path.join(fe, 'e2e/fixtures');
  if (existsSync(fx)) for (const n of readdirSync(fx)) if (/\.(js|mjs|ts)$/.test(n)) fixtureTexts.set(`e2e/fixtures/${n}`, readFileSync(path.join(fx, n), 'utf8'));
  return { specTexts, fixtureTexts };
}
