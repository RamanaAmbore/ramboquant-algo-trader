import { describe, it, expect } from 'vitest';
import {
  extractSpecifiers, resolveSpec, buildGraph, routeOf, routeEntriesReaching, extractPaths,
  analyzeSpecs, selectByGraph, selectByText, unionSel, pathHitsRoute,
} from '../../../e2e/gate-select.mjs';

const tree = {
  'src/app.css': '',
  'src/routes/+layout.svelte': `<script>import '../app.css'; import Shell from '$lib/Shell.svelte';</script>`,
  'src/lib/Shell.svelte': `<script>import { store } from './stores.js';</script>`,
  'src/lib/stores.js': `export const store = 1;`,
  'src/routes/(algo)/+layout.svelte': `<script>import Nav from '$lib/Nav.svelte';</script>`,
  'src/routes/(algo)/pulse/+page.svelte': `<script>import Grid from '$lib/Grid.svelte'; import { fmt } from '$lib/util';</script>`,
  'src/routes/(algo)/orders/+page.svelte': `<script>import { fmt } from '$lib/util/index.js'; const Lazy = () => import('$lib/Lazy.svelte');</script>`,
  'src/routes/(algo)/strategies/[id]/+page.svelte': `<script>import Leaf from '$lib/Leaf.svelte';</script>`,
  'src/routes/(public)/about/+page.svelte': `<script>import Leaf2 from '../../../lib/Leaf2.svelte';</script>`,
  'src/lib/Nav.svelte': '', 'src/lib/Grid.svelte': `<script>import C from './GridCell.svelte';</script>`,
  'src/lib/GridCell.svelte': '', 'src/lib/util/index.js': `export { a } from './a.js';`, 'src/lib/util/a.js': '',
  'src/lib/Lazy.svelte': '', 'src/lib/Leaf.svelte': '', 'src/lib/Leaf2.svelte': '', 'src/lib/Orphan.svelte': '',
  'src/lib/Broken.svelte': `<script>import X from './Missing.svelte';</script>`,
};
const files = new Map(Object.entries(tree));
const graph = buildGraph(files);
const specTexts = new Map(Object.entries({
  'e2e/pulse.spec.js': `await page.goto('/pulse');`,
  'e2e/orders.spec.js': "await page.goto(`${BASE}/orders`);",
  'e2e/strat.spec.js': `await page.goto('/strategies/abc');`,
  'e2e/about.spec.js': `await page.goto('/about');`,
  'e2e/src_check.spec.js': `import { readFileSync } from 'fs'; readFileSync('src/lib/Orphan.svelte');`,
  'e2e/dyn.spec.js': 'await page.goto(`${BASE}${p}`); // mentions Orphan.svelte',
  'e2e/api_only.spec.js': `await page.route('**/api/orders', r => r.fulfill()); await page.goto('/pulse');`,
}));
const fixtureTexts = new Map();
const run = (changed, sharedChrome = true) => {
  const info = analyzeSpecs(specTexts, fixtureTexts, graph.fileSet);
  const { sel, notes } = selectByGraph({ changed, graph, specTexts, specInfo: info, allSpecs: [...specTexts.keys()], sharedChrome });
  return { specs: [...sel.keys()].sort(), sel, notes };
};

describe('import graph', () => {
  it('extracts static, re-export, dynamic and css imports', () => {
    const specs = extractSpecifiers(`import a from './a'; import {b,\n c} from "./b"; export * from './c'; export const x = 'no'; const d = import('./d'); import './e.css';`).map((x) => x.spec);
    expect(specs).toEqual(expect.arrayContaining(['./a', './b', './c', './d', './e.css']));
    expect(specs).not.toContain('no');
  });
  it('resolves $lib, relative, index files and extensions; ignores externals', () => {
    const fs = graph.fileSet;
    expect(resolveSpec('$lib/util', 'src/x.js', fs).file).toBe('src/lib/util/index.js');
    expect(resolveSpec('./a.js', 'src/lib/util/index.js', fs).file).toBe('src/lib/util/a.js');
    expect(resolveSpec('$app/stores', 'src/x.js', fs).external).toBe(true);
    expect(resolveSpec('svelte', 'src/x.js', fs).external).toBe(true);
  });
  it('records unresolved internal imports', () => {
    expect(graph.unresolved).toEqual([{ from: 'src/lib/Broken.svelte', spec: './Missing.svelte' }]);
  });
  it('expands import.meta.glob', () => {
    const g = buildGraph(new Map([['src/a.js', `const m = import.meta.glob('./mods/*.js');`], ['src/mods/x.js', ''], ['src/mods/y.js', '']]));
    expect([...g.imports.get('src/a.js')].sort()).toEqual(['src/mods/x.js', 'src/mods/y.js']);
  });
});

describe('route mapping', () => {
  it('drops groups, maps params, layouts cover descendants', () => {
    expect(routeOf('src/routes/(algo)/pulse/+page.svelte').pattern.test('/pulse')).toBe(true);
    expect(routeOf('src/routes/(public)/+page.svelte').pattern.test('/')).toBe(true);
    expect(routeOf('src/routes/(algo)/strategies/[id]/+page.svelte').pattern.test('/strategies/42')).toBe(true);
    expect(routeOf('src/routes/(algo)/+layout.svelte').pattern.test('/anything/deep')).toBe(true);
    expect(routeOf('src/routes/(algo)/pulse/+page.js').kind).toBe('page');
    expect(routeOf('src/lib/Nav.svelte')).toBe(null);
  });
  it('extracts goto paths incl. template + BASE and skips api routes', () => {
    const p = extractPaths("page.goto(`${BASE}/orders?x=1`); page.route('**/api/orders'); fetch('/api/x'); page.goto('/'); page.goto(`/strategies/${id}`)");
    expect(p.map((x) => x.path)).toEqual(expect.arrayContaining(['/orders', '/', '/strategies/']));
    expect(p.map((x) => x.path)).not.toContain('/api/x');
  });
});

describe('selection', () => {
  it('leaf component -> only its routes', () => {
    expect(run(['src/lib/Leaf.svelte']).specs).toEqual(['e2e/dyn.spec.js'].slice(0, 0).concat(['e2e/strat.spec.js']));
    expect(run(['src/lib/GridCell.svelte']).specs).toEqual(['e2e/api_only.spec.js', 'e2e/pulse.spec.js']);
  });
  it('shared helper -> many routes', () => {
    expect(run(['src/lib/util/a.js']).specs).toEqual(['e2e/api_only.spec.js', 'e2e/orders.spec.js', 'e2e/pulse.spec.js']);
  });
  it('dynamic import counts as a dependency', () => {
    expect(run(['src/lib/Lazy.svelte']).specs).toEqual(['e2e/orders.spec.js']);
  });
  it('layout-imported component hits every route under the layout', () => {
    const s = run(['src/lib/Nav.svelte']).specs;
    expect(s).toEqual(expect.arrayContaining(['e2e/pulse.spec.js', 'e2e/orders.spec.js', 'e2e/strat.spec.js']));
    expect(s).not.toContain('e2e/about.spec.js'); // (public) is outside (algo)
  });
  it('global css and config select every spec only under graph-full (default: shared, no fan-out, #35)', () => {
    const all = [...specTexts.keys()].sort();
    expect(run(['src/app.css'], false).specs).toEqual(all);
    expect(run(['tailwind.config.js'], false).specs).toEqual(all);
    expect(run(['src/routes/+layout.svelte'], false).specs).toEqual(all);
    expect(run(['src/app.css']).specs).toEqual([]);
  });
  it('graph-full restores the full transitive set for root-layout-reaching files', () => {
    expect(run(['src/lib/stores.js'], false).specs).toEqual(expect.arrayContaining(['e2e/about.spec.js', 'e2e/pulse.spec.js']));
  });
  it('relative import from a public route', () => {
    expect(run(['src/lib/Leaf2.svelte']).specs).toEqual(['e2e/about.spec.js']);
  });
  it('unresolved / orphan file falls back to text match (only specs mentioning it)', () => {
    const r = run(['src/lib/Orphan.svelte']);
    expect(r.specs).toEqual(['e2e/dyn.spec.js', 'e2e/src_check.spec.js']);
    expect(r.notes.join()).toMatch(/no route imports it/);
    const gone = run(['src/lib/Deleted.svelte']);
    expect(gone.notes.join()).toMatch(/not in import graph/);
    expect(gone.specs).toEqual([]);
  });
  it('spec with undeterminable routes only matches by text', () => {
    const r = run(['src/lib/GridCell.svelte']);
    expect(r.specs).not.toContain('e2e/dyn.spec.js');
    const r2 = run(['src/lib/Leaf.svelte']);
    expect(r2.sel.get('e2e/strat.spec.js')[0].kind).toBe('route');
  });
  it('static source-check specs are selected as direct', () => {
    const r = run(['src/lib/Orphan.svelte']);
    expect(r.sel.get('e2e/src_check.spec.js').some((x) => x.kind === 'direct')).toBe(true);
  });
  it('specs importing a src file are direct', () => {
    const st = new Map([['e2e/x.spec.js', `import { a } from '../src/lib/util/a.js'; await page.goto('/about');`]]);
    const info = analyzeSpecs(st, new Map(), graph.fileSet);
    expect([...info.get('e2e/x.spec.js').directSrc]).toEqual(['src/lib/util/a.js']);
  });
  it('fixture goto paths count, auth fixture is ignored', () => {
    const st = new Map([['e2e/x.spec.js', `import { m } from './fixtures/m.js'; import { loginAsAdmin } from './fixtures/auth.js';`]]);
    const fx = new Map([['e2e/fixtures/m.js', `await page.goto('/pulse')`], ['e2e/fixtures/auth.js', `await page.goto('/signin')`]]);
    expect(analyzeSpecs(st, fx, graph.fileSet).get('e2e/x.spec.js').paths.map((p) => p.path)).toEqual(['/pulse']);
  });
  it('text selector mirrors the old basename grep and union merges reasons', () => {
    const t = selectByText({ changed: ['src/lib/Orphan.svelte'], specTexts });
    expect([...t.keys()].sort()).toEqual(['e2e/dyn.spec.js', 'e2e/src_check.spec.js']);
    expect(unionSel(t, t).get('e2e/dyn.spec.js')).toHaveLength(2);
  });
});

describe('shared-chrome rule', () => {
  it('root-layout-reaching file selects only direct-import routes (none here) + notes it', () => {
    const r = run(['src/lib/stores.js']);
    expect(r.specs).toEqual([]);
    expect(r.notes.join()).toMatch(/shared module/);
  });
  it('a direct route importer is still selected, with the reason line', () => {
    const t = { ...tree, 'src/lib/Chrome.svelte': '', 'src/lib/Shell.svelte': `<script>import C from './Chrome.svelte';</script>`, 'src/routes/(algo)/pulse/+page.svelte': `<script>import C from '$lib/Chrome.svelte';</script>` };
    const g = buildGraph(new Map(Object.entries(t)));
    const info = analyzeSpecs(specTexts, fixtureTexts, g.fileSet);
    const { sel } = selectByGraph({ changed: ['src/lib/Chrome.svelte'], graph: g, specTexts, specInfo: info, allSpecs: [...specTexts.keys()] });
    expect([...sel.keys()].sort()).toEqual(['e2e/api_only.spec.js', 'e2e/pulse.spec.js']);
    expect(sel.get('e2e/pulse.spec.js')[0].reason).toMatch(/shared-chrome: reaches root layout, nightly covers rest/);
    const full = selectByGraph({ changed: ['src/lib/Chrome.svelte'], graph: g, specTexts, specInfo: info, allSpecs: [...specTexts.keys()], sharedChrome: false }).sel;
    expect(full.size).toBeGreaterThan(sel.size);
  });
  it('strict paths keep the full transitive selection', () => {
    const t = { ...tree, 'src/lib/NavStrip.svelte': '', 'src/lib/Shell.svelte': `<script>import C from './NavStrip.svelte';</script>` };
    const g = buildGraph(new Map(Object.entries(t)));
    const info = analyzeSpecs(specTexts, fixtureTexts, g.fileSet);
    const { sel } = selectByGraph({ changed: ['src/lib/NavStrip.svelte'], graph: g, specTexts, specInfo: info, allSpecs: [...specTexts.keys()] });
    expect(sel.size).toBeGreaterThan(4);
    expect(run(['src/app.css'], false).specs).toHaveLength(specTexts.size); // graph-full restores the fan-out
  });
});

describe('shared files never fan out (#35, Scoped test policy rule 2)', () => {
  it('app.css, root layout and configs select no spec by themselves and are reported as shared', () => {
    for (const f of ['src/app.css', 'src/routes/+layout.svelte', 'tailwind.config.js']) {
      const r = run([f]);
      expect(r.specs, f).toEqual([]);
      expect(r.notes.join(), f).toMatch(/shared global file/);
    }
  });
  it('named shared modules (stores.js, ws.js, CardHeader, CardControls) run direct importers only', () => {
    const t = { ...tree, 'src/lib/ws.js': '', 'src/lib/CardHeader.svelte': '', 'src/lib/Grid.svelte': `<script>import H from './CardHeader.svelte'; import './ws.js';</script>` };
    const g = buildGraph(new Map(Object.entries(t)));
    const spT = new Map([...specTexts, ['e2e/card_header_src.spec.js', `import { readFileSync } from 'fs'; readFileSync('src/lib/CardHeader.svelte');`]]);
    const info = analyzeSpecs(spT, fixtureTexts, g.fileSet);
    for (const f of ['src/lib/ws.js', 'src/lib/CardHeader.svelte', 'src/lib/stores.js']) {
      const out = selectByGraph({ changed: [f], graph: g, specTexts: spT, specInfo: info, allSpecs: [...spT.keys()] });
      expect(out.shared, f).toEqual([f]);
      expect(out.sel.has('e2e/pulse.spec.js'), f).toBe(false); // the page that imports Grid is NOT pulled in
    }
    const direct = selectByGraph({ changed: ['src/lib/CardHeader.svelte'], graph: g, specTexts: spT, specInfo: info, allSpecs: [...spT.keys()] });
    expect([...direct.sel.keys()]).toEqual(['e2e/card_header_src.spec.js']); // a spec reading the file is still selected
  });
  it('a touched page next to a shared file is still selected; strict-domain shared paths keep full reach', () => {
    const r = run(['src/app.css', 'src/lib/Leaf.svelte']);
    expect(r.specs).toEqual(['e2e/strat.spec.js']);
    const t = { ...tree, 'src/lib/order_stores.js': '', 'src/lib/Grid.svelte': `<script>import './order_stores.js';</script>` };
    const g = buildGraph(new Map(Object.entries(t)));
    const info = analyzeSpecs(specTexts, fixtureTexts, g.fileSet);
    const out = selectByGraph({ changed: ['src/lib/order_stores.js'], graph: g, specTexts, specInfo: info, allSpecs: [...specTexts.keys()] });
    expect(out.sel.has('e2e/pulse.spec.js')).toBe(true);
  });
});

describe('text selector: route files match by route, not by the shared basename (#163)', () => {
  const st = new Map(Object.entries({
    'e2e/pulse.spec.js': `await page.goto('/pulse');`,
    'e2e/orders_const.spec.js': "const URL = `${BASE}/orders?x=1`;\nawait page.goto(URL);",
    'e2e/helper.spec.js': `async function setup(page, url) {\n  await page.goto(url);\n}\nawait setup(page, '/pulse');`,
    'e2e/links_only.spec.js': `await page.goto('/about'); await expect(link).toHaveAttribute('href', '/pulse'); const NAV = ['/orders'];`,
    'e2e/sweep.spec.js': `await page.goto('/pulse'); await page.goto('/about'); await page.goto('/orders');`,
    'e2e/pulse_and_back.spec.js': `await page.goto('/pulse'); await page.goto('/about');`,
    'e2e/fx.spec.js': `import { openTicket } from './fixtures/t.js'; await openTicket(page);`,
    'e2e/fx_mock_only.spec.js': `import { mockIt } from './fixtures/t.js'; await mockIt(page);`,
    'e2e/home.spec.js': `await page.goto('/');`,
    'e2e/orders_src.spec.js': `readFileSync('src/routes/(algo)/orders/+page.svelte');`,
    'e2e/joined.spec.js': `readFileSync(path.join(root, 'src/routes/(algo)/pulse', '+page.svelte'));`,
    'e2e/segments.spec.js': `readFileSync(join(__dirname, 'routes', '(algo)', 'pulse', '+page.svelte'));`,
    'e2e/other_src.spec.js': `readFileSync(join('routes', 'pulse', 'other', '+page.svelte'));`,
  }));
  const fx = new Map([['e2e/fixtures/t.js', `export async function openTicket(page) {\n  await page.goto('/orders');\n}\nexport async function mockIt(page) {\n}\n`]]);
  const pick = (f) => [...selectByText({ changed: [f], specTexts: st, fixtureTexts: fx, graph }).keys()].sort();

  it('a page edit selects specs dedicated to or naming that route, not links or multi-page sweeps', () => {
    expect(pick('src/routes/(algo)/pulse/+page.svelte')).toEqual(
      ['e2e/helper.spec.js', 'e2e/joined.spec.js', 'e2e/pulse.spec.js', 'e2e/pulse_and_back.spec.js', 'e2e/segments.spec.js']);
  });
  it('a strict page keeps every visiting spec, including constants and fixture helpers', () => {
    expect(pick('src/routes/(algo)/orders/+page.svelte')).toEqual(
      ['e2e/fx.spec.js', 'e2e/orders_const.spec.js', 'e2e/orders_src.spec.js', 'e2e/sweep.spec.js']);
  });
  it('a literal / is the home page only', () => {
    expect(pick('src/routes/(public)/+page.svelte')).toEqual(['e2e/home.spec.js']);
    expect(pathHitsRoute({ path: '/', partial: false }, routeOf('src/routes/(algo)/pulse/+page.svelte'))).toBe(false);
    expect(pathHitsRoute({ path: '/', partial: true }, routeOf('src/routes/(algo)/pulse/+page.svelte'))).toBe(true);
  });
  it('a layout edit selects only specs naming it (no route expansion)', () => {
    expect(pick('src/routes/(algo)/+layout.svelte')).toEqual([]);
  });
  it('route hits keep kind text, so strict mode still sees them', () => {
    const sel = selectByText({ changed: ['src/routes/(algo)/orders/+page.svelte'], specTexts: st, fixtureTexts: fx, graph });
    expect(sel.get('e2e/orders_const.spec.js')[0].kind).toBe('text');
  });
});
