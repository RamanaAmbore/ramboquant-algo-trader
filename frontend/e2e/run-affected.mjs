// Deterministic Playwright gate with base comparison (policy 2026-12-18).
//
// Runs every spec that mentions a changed frontend source file, plus new/changed specs, plus the
// smoke subset, on desktop + mobile-portrait against its OWN vite server (never the shared 5174
// one, never dev.ramboq.com). A failing spec is re-run alone up to 2 more times (load-flake
// tolerance). A spec still failing is compared against a clean worktree of the base commit:
//   - passes at base, fails on the change  => NEW failure  => blocks the push
//   - also fails at base                   => preexisting  => recorded, does NOT block (nightly queue)
//   - strict specs (changed path matches order|pnl|nav|position|chase|margin) => any red blocks
//   - spec added by the change (absent at base) => must pass, a failure blocks
// Base results are cached per spec per base commit in .claude/last_e2e_base_cache.json.
// Result goes to .claude/last_e2e_run.json keyed by `git rev-parse HEAD:frontend`;
// status is 'pass' iff new_failures is empty. Pure logic lives in e2e/gate-compare.mjs.
//
//   node e2e/run-affected.mjs [--base <ref>]     (default base: merge-base with origin/dev)
import { readFileSync, readdirSync, writeFileSync, mkdirSync, existsSync, symlinkSync, cpSync, rmSync, mkdtempSync } from 'node:fs';
import { spawn, spawnSync } from 'node:child_process';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import {
  RETRIES, STRICT_RE, strictSpecs, parsePlaywrightJson, resolveRetries, classifyFailures, classifyBaseRun, checkAuthState, planReclassify, bypassBaseCache, mergeBaseCache, buildRecord,
} from './gate-compare.mjs';
import { planResources, runPool } from './gate-resources.mjs';
import { loadSrc, loadE2e, buildGraph, analyzeSpecs, selectByText, selectByGraph, unionSel } from './gate-select.mjs';

const FE = new URL('..', import.meta.url).pathname.replace(/\/$/, '');
const ROOT = path.dirname(FE);
const sh = (cmd, args, opts = {}) => spawnSync(cmd, args, { cwd: ROOT, encoding: 'utf8', ...opts });
const argBase = process.argv.indexOf('--base') > 0 ? process.argv[process.argv.indexOf('--base') + 1] : null;
const DEAD_API_PROXY = 'http://127.0.0.1:9';

const RECLASS = process.argv.includes('--reclassify');
const STRICT_BASE_AWARE = process.env.E2E_STRICT_BASE_AWARE === '1';
let reclass = null;
if (RECLASS) {
  let saved = null; try { saved = JSON.parse(readFileSync(path.join(ROOT, '.claude/last_e2e_run.json'), 'utf8')); } catch {}
  reclass = planReclassify({ record: saved, currentTree: sh('git', ['rev-parse', 'HEAD:frontend']).stdout.trim() });
  if (!reclass.ok) { console.error(`e2e-affected --reclassify: REFUSED — ${reclass.reason}`); process.exit(5); }
  reclass.saved = saved;
  console.log(`e2e-affected --reclassify: re-measuring ${reclass.failed.length} failing spec(s) at base ${reclass.base.slice(0, 10)} (cached base verdicts ignored)`);
}
let base = reclass ? reclass.base : argBase;
if (!base) {
  const mb = sh('git', ['merge-base', 'HEAD', 'origin/dev']);
  base = mb.status === 0 ? mb.stdout.trim() : 'HEAD~1';
}
base = sh('git', ['rev-parse', base]).stdout.trim() || base;
const changed = new Set([
  ...sh('git', ['diff', '--name-only', base, 'HEAD']).stdout.split('\n'),
  ...sh('git', ['diff', '--name-only', 'HEAD']).stdout.split('\n'),
].filter(Boolean));
const isSrc = (f) => /^frontend\/src\/.*\.(svelte|js|ts|css)$/.test(f) && !f.includes('__tests__') && !/\.(test|spec)\.[jt]s$/.test(f);
const isCfg = (f) => /^frontend\/(tailwind|vite|svelte|postcss)\.config\.[cm]?[jt]s$/.test(f) || f === 'frontend/src/app.html';
const srcChanged = [...changed].filter((f) => isSrc(f) || isCfg(f));
const specChanged = [...changed].filter((f) => /^frontend\/e2e\/.*\.spec\.js$/.test(f)).map((f) => f.replace('frontend/', ''));
const backendChanged = [...changed].filter((f) => f.startsWith('backend/'));

// ---- spec selection: E2E_SELECT=graph (default) | text | both. Every selected spec carries reason lines.
const SELECT = process.env.E2E_SELECT || 'graph';
if (!['graph', 'graph-full', 'text', 'both'].includes(SELECT)) { console.error(`e2e-affected: E2E_SELECT must be text|graph|graph-full|both, got ${SELECT}`); process.exit(2); }
const listOnly = process.argv.includes('--list');
const { specTexts, fixtureTexts } = loadE2e(FE);
const allSpecs = [...specTexts.keys()];
const changedRel = srcChanged.map((f) => f.replace(/^frontend\//, ''));
const srcFiles = loadSrc(FE);
const graph = buildGraph(srcFiles);
const specInfo = analyzeSpecs(specTexts, fixtureTexts, graph.fileSet);
const textSel = selectByText({ changed: changedRel, specTexts });
const graphRes = selectByGraph({ changed: changedRel, graph, specTexts, specInfo, allSpecs, sharedChrome: SELECT !== 'graph-full' });
const sel = SELECT === 'text' ? textSel : SELECT === 'graph' || SELECT === 'graph-full' ? graphRes.sel : unionSel(textSel, graphRes.sel);
const affected = new Set(specChanged);
const srcToSpecs = {};
for (const f of srcChanged) srcToSpecs[f] = [];
for (const [spec, reasons] of sel) {
  affected.add(spec);
  for (const r of reasons) {
    const full = `frontend/${r.file}`;
    // strict keeps its old reach: direct/text/fallback hits, plus route hits only for specs named after the domain
    if (r.kind !== 'route' || STRICT_RE.test(spec)) (srcToSpecs[full] ||= []).push(spec);
  }
}
const smoke = readFileSync(path.join(FE, 'e2e/smoke.list.txt'), 'utf8')
  .split('\n').map((l) => l.trim()).filter((l) => l && !l.startsWith('#'));
const specs = [...new Set([...affected, ...smoke])].sort();
// Strict domain: affected specs of strict changed frontend files; backend order/pnl/nav/... changes
// make every changed/affected spec whose own name matches the domain strict too.
const strict = strictSpecs(srcToSpecs, srcChanged.concat(backendChanged));
if (backendChanged.some((f) => /order|pnl|nav|position|chase|margin/i.test(f))) {
  for (const s of specs) if (/order|pnl|nav|position|chase|margin/i.test(s)) strict.add(s);
}

const plan = planResources({
  cores: os.cpus().length, totalMemBytes: os.totalmem(), loadAvg1: os.loadavg()[0], specCount: specs.length, env: process.env,
});
const WORKERS = plan.workers;
for (const w of plan.warnings) console.error(`e2e-affected: ${w}`);
console.log(`e2e-affected: resources ${os.cpus().length} cores, load ${os.loadavg()[0].toFixed(1)} -> workers ${plan.workers}, retry slots ${plan.retrySlots}, base workers ${plan.baseSlots}`);

const treeHash = sh('git', ['rev-parse', 'HEAD:frontend']).stdout.trim();
const head = sh('git', ['rev-parse', 'HEAD']).stdout.trim();
const record = (rec) => {
  mkdirSync(path.join(ROOT, '.claude'), { recursive: true });
  writeFileSync(path.join(ROOT, '.claude/last_e2e_run.json'), JSON.stringify(rec, null, 2));
};

const smokeSet = new Set(smoke);
const reasonLines = (spec) => {
  const rs = [];
  if (specChanged.includes(spec)) rs.push('new/changed spec');
  const seen = new Set();
  for (const r of sel.get(spec) || []) if (!seen.has(r.reason)) { seen.add(r.reason); rs.push(r.reason); }
  if (smokeSet.has(spec)) rs.push('smoke list');
  return rs;
};
if (listOnly) {
  console.log(`e2e-affected --list: select=${SELECT} base ${base.slice(0, 10)}, ${srcChanged.length} changed src file(s), ${affected.size} affected + ${smoke.length} smoke = ${new Set([...affected, ...smoke]).size} spec(s)`);
  for (const n of graphRes.notes) console.log(`  note: ${n}`);
  for (const spec of [...new Set([...affected, ...smoke])].sort()) {
    const rs = reasonLines(spec);
    console.log(`  ${spec}  <- ${rs.slice(0, 3).join(' | ')}${rs.length > 3 ? ` (+${rs.length - 3} more)` : ''}`);
  }
  process.exit(0);
}
if (!reclass && !srcChanged.length && !specChanged.length) {
  console.log('e2e-affected: no frontend source/spec change vs', base, '— nothing to run');
  record({ frontend_tree: treeHash, head, base, status: 'not-needed', new_failures: [], preexisting_failures: [], flaky_recovered: [], ts: new Date().toISOString() });
  process.exit(0);
}
console.log(`e2e-affected: ${affected.size} affected spec(s) [select=${SELECT}] + ${smoke.length} smoke (${strict.size} strict), base ${base.slice(0, 10)}`);
for (const spec of specs) console.log(`  select ${spec}: ${reasonLines(spec).slice(0, 2).join(' | ')}`);
if (!reclass && srcChanged.length && !affected.size) {
  console.error('e2e-affected: WARNING changed frontend source has NO spec mentioning it:\n  ' + srcChanged.join('\n  '));
  if (process.env.E2E_REQUIRE_SPEC_PER_FILE !== '0') {
    record({ frontend_tree: treeHash, head, base, status: 'fail', reason: 'no-spec-for-changed-source', new_failures: [], preexisting_failures: [], flaky_recovered: [], ts: new Date().toISOString() });
    process.exit(3);
  }
}

const freePort = () => new Promise((res) => { const s = net.createServer().listen(0, () => { const p = s.address().port; s.close(() => res(p)); }); });
const children = new Set();
const killAll = () => { for (const c of children) { try { c.kill('SIGTERM'); } catch {} } };
process.on('exit', killAll); process.on('SIGINT', () => { killAll(); process.exit(130); });

/** Start vite for the frontend dir `fe`; resolves to { port, stop }. */
async function startVite(fe, tag) {
  const port = await freePort();
  const vite = spawn('npx', ['vite', 'dev', '--port', String(port), '--strictPort'], {
    // Dead API proxy by default: an UNMOCKED /api call must fail loudly here, never reach live dev.
    cwd: fe, stdio: 'ignore', env: { ...process.env, E2E_API_TARGET: process.env.E2E_API_TARGET || DEAD_API_PROXY, VITE_CACHE_DIR: path.join(os.tmpdir(), `vite_cache_${tag}_${port}`) },
  });
  children.add(vite);
  for (let i = 0; i < 90; i++) {
    try { if ((await fetch(`http://localhost:${port}/`)).status < 500) break; } catch {}
    await new Promise((r) => setTimeout(r, 1000));
  }
  return { port, stop: () => { try { vite.kill('SIGTERM'); } catch {} children.delete(vite); } };
}

/** Run specs once; resolves to the parsed report (counts + failedSpecs); `crashed` when no report appeared. */
function runPw(fe, port, list, { workers, tag }) {
  const out = path.join(os.tmpdir(), `pw_report_${tag}_${port}_${Date.now()}.json`);
  return new Promise((resolve) => {
    const child = spawn('npx', ['playwright', 'test', ...list, '--project=chromium-desktop', '--project=mobile-portrait',
      `--workers=${workers}`, '--reporter=list,json', `--output=${path.join(os.tmpdir(), `pw_out_${tag}_${port}`)}`],
    { cwd: fe, stdio: ['ignore', 'inherit', 'inherit'], env: { ...process.env, PLAYWRIGHT_BASE_URL: `http://localhost:${port}`, PLAYWRIGHT_JSON_OUTPUT_NAME: out } });
    children.add(child);
    child.on('close', () => {
      children.delete(child);
      try { resolve(parsePlaywrightJson(JSON.parse(readFileSync(out, 'utf8')))); }
      catch { resolve({ counts: { passed: 0, failed: list.length, skipped: 0, flaky: 0 }, failedSpecs: [...list], results: [], crashed: true }); }
    });
  });
}

/** Re-run one failing spec alone up to RETRIES more times. Resolves to 'recovered' | 'failed'. */
async function retryOne(fe, port, spec, tag) {
  const outcomes = [];
  for (let i = 0; i < RETRIES; i++) {
    console.log(`e2e-affected: re-running ${spec} alone (${i + 1}/${RETRIES})`);
    const r = await runPw(fe, port, [spec], { workers: 1, tag: `${tag}_retry` });
    outcomes.push(r.failedSpecs.length ? 'fail' : 'pass');
    if (outcomes.at(-1) === 'pass') break;
  }
  return resolveRetries(outcomes);
}

/** Auth-token guard: the dead-API proxy cannot re-login, so fix/fail BEFORE a multi-hour run. */
function guardAuth() {
  const stateFile = path.join(FE, 'e2e/.auth/state.json');
  if (!existsSync(stateFile)) { console.error('e2e-affected: WARNING no e2e/.auth/state.json (global-setup must log in against a reachable API)'); return; }
  let st; try { st = JSON.parse(readFileSync(stateFile, 'utf8')); } catch { st = null; }
  const d = checkAuthState(st, Date.now());
  if (d.action === 'refresh') {
    st.cached_at = new Date().toISOString();
    writeFileSync(stateFile, JSON.stringify(st, null, 2));
    console.log(`e2e-affected: e2e auth state was ${Math.round(d.ageMs / 3600e3)}h old; token valid ${Math.round(d.remainingMs / 3600e3)}h more — cached_at refreshed`);
  } else if (d.action === 'fail') {
    console.error(`e2e-affected: ABORT — ${d.reason}`);
    record({ frontend_tree: treeHash, head, base, status: 'fail', reason: 'auth-state-expired', new_failures: [], preexisting_failures: [], flaky_recovered: [], ts: new Date().toISOString() });
    process.exit(4);
  }
}

/** Base-commit comparison for `cand` specs: clean worktree + own vite + own port. Resolves { results, unavailable }. */
async function runBase(cand) {
  const tmp = mkdtempSync(path.join(os.tmpdir(), 'e2e_base_'));
  const wt = path.join(tmp, 'wt');
  try {
    const add = sh('git', ['worktree', 'add', '--detach', wt, base]);
    if (add.status !== 0) throw new Error(add.stderr);
    symlinkSync(path.join(FE, 'node_modules'), path.join(wt, 'frontend/node_modules'));
    if (existsSync(path.join(FE, 'e2e/.auth'))) cpSync(path.join(FE, 'e2e/.auth'), path.join(wt, 'frontend/e2e/.auth'), { recursive: true });
    const bfe = path.join(wt, 'frontend');
    const bv = await startVite(bfe, 'base');
    const run = await runPw(bfe, bv.port, cand, { workers: plan.baseSlots, tag: 'base' });
    let baseFailed = run.failedSpecs;
    // A run that died at global-setup/crashed has no real verdicts: skip retries, classifyBaseRun marks it unavailable.
    if (!run.crashed && run.results.length) {
      const still = [];
      for (const s of baseFailed) if (await retryOne(bfe, bv.port, s, 'base') === 'failed') still.push(s);
      baseFailed = still;
    }
    bv.stop();
    return classifyBaseRun({ requested: cand, parsed: run, failedFinal: baseFailed });
  } catch (e) {
    console.error('e2e-affected: base comparison unavailable, failing closed:', String(e).slice(0, 300));
    return { results: {}, unavailable: [...cand] };
  } finally {
    sh('git', ['worktree', 'remove', '--force', wt]);
    rmSync(tmp, { recursive: true, force: true });
  }
}

// ---- phase 0: auth guard
guardAuth();

// ---- phase 1: the change (first pass)
const cur = reclass ? null : await startVite(FE, 'cur');
const first = reclass ? { counts: reclass.saved.counts || {}, failedSpecs: reclass.failed } : await runPw(FE, cur.port, specs, { workers: WORKERS, tag: 'cur' });
const firstFailed = first.failedSpecs;
const selftest = !reclass && process.env.E2E_GATE_SELFTEST ? process.env.E2E_GATE_SELFTEST.split(',') : [];

// ---- phase 2 (parallel): solo retries across slots + early base comparison of first-pass failures
const cachePath = path.join(ROOT, '.claude/last_e2e_base_cache.json');
let cache = {}; try { cache = JSON.parse(readFileSync(cachePath, 'utf8')); } catch {}
const existsAtBase = (s) => sh('git', ['cat-file', '-e', `${base}:frontend/${s}`]).status === 0;
const cand = [...new Set([...firstFailed, ...selftest])];
const newSpecs = new Set(cand.filter((s) => !existsAtBase(s)));
if (reclass) cache = bypassBaseCache(cache, base, cand);
const needBase = cand.filter((s) => !newSpecs.has(s) && !(cache[base] || {})[s]);
const basePromise = needBase.length
  ? (console.log(`e2e-affected: base run at ${base.slice(0, 10)} for ${needBase.length} spec(s) started in parallel with retries`), runBase(needBase))
  : Promise.resolve({ results: {}, unavailable: [] });

const slotVites = cur ? [cur] : []; // slot 0 reuses the warm first-pass server; others start lazily on their own free port
const vitePromises = new Map(cur ? [[0, Promise.resolve(cur)]] : []);
const slotVite = (slot) => { if (!vitePromises.has(slot)) vitePromises.set(slot, startVite(FE, `retry${slot}`).then((v) => { slotVites.push(v); return v; })); return vitePromises.get(slot); };
const flakyRecovered = []; let failed = [];
if (firstFailed.length) console.log(`e2e-affected: re-running ${firstFailed.length} failing spec(s) on up to ${plan.retrySlots} parallel slot(s)`);
await runPool(reclass ? [] : firstFailed, plan.retrySlots, async (spec, slot) => {
  const v = await slotVite(slot);
  (await retryOne(FE, v.port, spec, `cur${slot}`) === 'recovered' ? flakyRecovered : failed).push(spec);
});
for (const v of slotVites) v.stop();
// Self-test hook: E2E_GATE_SELFTEST=<spec> forces that spec into the failing set (after retries); the base run is real.
if (selftest.length) failed = [...new Set([...failed, ...selftest])];
if (reclass) { failed = [...reclass.failed]; flakyRecovered.push(...reclass.flakyRecovered); }
failed.sort(); flakyRecovered.sort();

// ---- phase 3: classify once both finished
const baseRun = await basePromise;
if (Object.keys(baseRun.results).length) { cache = mergeBaseCache(cache, base, baseRun.results); writeFileSync(cachePath, JSON.stringify(cache, null, 2)); }
const baseResults = { ...(cache[base] || {}) };
for (const s of baseRun.unavailable) baseResults[s] = 'unavailable'; // never cached, never treated as 'base passed'
const strictUsed = reclass ? reclass.strict : strict;
const cls = classifyFailures({ failed, strict: strictUsed, baseResults, newSpecs, strictBaseAware: STRICT_BASE_AWARE });
// A spec needing base that was neither cached nor run (e.g. recovered earlier in a stale flow) stays fail-closed via `unresolved`.
const newFailures = cls.new_failures; const preexisting = cls.preexisting_failures; const baseUnavailable = cls.base_unavailable;
if (cls.strict_failing_at_base.length) console.error(`e2e-affected: strict spec(s) that ALSO fail at base (still blocking unless E2E_STRICT_BASE_AWARE=1): ${cls.strict_failing_at_base.join(' ')}`);
if (baseUnavailable.length) console.error(`e2e-affected: base-unavailable (counted as NEW): ${baseUnavailable.join(' ')}`);

const counts = { ...first.counts, new: newFailures.length, preexisting: preexisting.length, flaky_recovered: flakyRecovered.length };
const rec = buildRecord({
  treeHash, head, base, changedSrc: reclass ? (reclass.saved.changed_src || []) : srcChanged, affected: reclass ? (reclass.saved.affected || []) : [...affected], smoke: reclass ? (reclass.saved.smoke ?? smoke.length) : smoke.length, specs: reclass ? (reclass.saved.specs ?? specs.length) : specs.length,
  counts, newFailures, preexisting, flakyRecovered, strict: strictUsed, ts: new Date().toISOString(), baseUnavailable, strictFailingAtBase: cls.strict_failing_at_base,
});
record(rec);
console.log(`e2e-affected: ${rec.status.toUpperCase()} — new ${newFailures.length}, preexisting ${preexisting.length} (nightly queue), flaky-recovered ${flakyRecovered.length}`);
if (newFailures.length) console.error('e2e-affected: NEW failures:\n  ' + newFailures.join('\n  '));
if (preexisting.length) console.log('e2e-affected: preexisting (do not block):\n  ' + preexisting.join('\n  '));
process.exit(newFailures.length ? 1 : 0);
