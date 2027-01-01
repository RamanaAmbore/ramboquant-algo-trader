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
// status is 'pass' iff new_failures is empty AND at least one test executed (a main pass that ran
// nothing, e.g. a global-setup sign-in failure, records 'fail'). Pure logic lives in e2e/gate-compare.mjs.
//
// Speed (2026-12-21): the main pass uses a short per-test timeout (E2E_MAIN_TIMEOUT_MS, default 40s);
// solo retries and base runs use the full 90s (E2E_FULL_TIMEOUT_MS) with --max-failures=1 per spec.
// Base verdicts are obtained FIRST (cache per base hash); a non-strict spec failing at base is
// preexisting and skips its retries. See gate-flow.mjs and docs/guides/E2E_GATE.md.
//
//   node e2e/run-affected.mjs [--base <ref>] [--only <spec...>]  (default base: merge-base with origin/dev)
//   env: E2E_RECORD_PATH (default .claude/last_e2e_run.json), E2E_BASE_CACHE_PATH
import { readFileSync, readdirSync, writeFileSync, mkdirSync, existsSync, symlinkSync, cpSync, rmSync, mkdtempSync } from 'node:fs';
import { spawn, spawnSync } from 'node:child_process';
import net from 'node:net';
import os from 'node:os';
import path from 'node:path';
import {
  RETRIES, STRICT_RE, gateTimeouts, formatTiming, strictSpecs, parsePlaywrightJson, resolveRetries, classifyFailures, classifyBaseRun, executedCount, unreportedSpecs, soloOutcome, checkAuthState, planReclassify, bypassBaseCache, mergeBaseCache, buildRecord,
} from './gate-compare.mjs';
import { planResources } from './gate-resources.mjs';
import { runGateFlow } from './gate-flow.mjs';
import { loadSrc, loadE2e, buildGraph, analyzeSpecs, selectByText, selectByGraph, unionSel } from './gate-select.mjs';

const FE = new URL('..', import.meta.url).pathname.replace(/\/$/, '');
const ROOT = path.dirname(FE);
const sh = (cmd, args, opts = {}) => spawnSync(cmd, args, { cwd: ROOT, encoding: 'utf8', ...opts });
const argBase = process.argv.indexOf('--base') > 0 ? process.argv[process.argv.indexOf('--base') + 1] : null;
const DEAD_API_PROXY = 'http://127.0.0.1:9';

const onlyIdx = process.argv.indexOf('--only');
const ONLY = onlyIdx > 0 ? process.argv.slice(onlyIdx + 1).filter((a) => !a.startsWith('--')).map((a) => a.replace(/^frontend\//, '')) : null;
const TO = gateTimeouts(process.env);
for (const w of TO.warnings) console.error(`e2e-affected: ${w}`);
const timing = { mainSec: 0, retryBusySec: 0, baseBusySec: 0, failWorkerMs: 0 };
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
const specChanged = [...changed].filter((f) => /^frontend\/e2e\/.*\.spec\.js$/.test(f) && !/\.live\.spec\.js$/.test(f)).map((f) => f.replace('frontend/', ''));
const backendChanged = [...changed].filter((f) => f.startsWith('backend/'));

// ---- spec selection: E2E_SELECT=graph (default) | text | both. Every selected spec carries reason lines.
const SELECT = process.env.E2E_SELECT || 'text';
if (!['graph', 'graph-full', 'text', 'both'].includes(SELECT)) { console.error(`e2e-affected: E2E_SELECT must be text|graph|graph-full|both, got ${SELECT}`); process.exit(2); }
const listOnly = process.argv.includes('--list');
const { specTexts, fixtureTexts } = loadE2e(FE);
const allSpecs = [...specTexts.keys()];
const changedRel = srcChanged.map((f) => f.replace(/^frontend\//, ''));
const srcFiles = loadSrc(FE);
const graph = buildGraph(srcFiles);
const specInfo = analyzeSpecs(specTexts, fixtureTexts, graph.fileSet);
const textSel = selectByText({ changed: changedRel, specTexts, fixtureTexts, graph });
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
let specs = [...new Set([...affected, ...smoke])].sort();
if (ONLY) { specs = [...new Set(ONLY)].sort(); for (const s of [...affected]) if (!specs.includes(s)) affected.delete(s); for (const s of specs) affected.add(s); }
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
  const rp = process.env.E2E_RECORD_PATH || path.join(ROOT, '.claude/last_e2e_run.json');
  mkdirSync(path.dirname(rp), { recursive: true });
  writeFileSync(rp, JSON.stringify(rec, null, 2));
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
if (!reclass && !ONLY && !srcChanged.length && !specChanged.length) {
  console.log('e2e-affected: no frontend source/spec change vs', base, '— nothing to run');
  record({ frontend_tree: treeHash, head, base, status: 'not-needed', new_failures: [], preexisting_failures: [], flaky_recovered: [], ts: new Date().toISOString() });
  process.exit(0);
}
console.log(ONLY ? `e2e-affected: --only ${specs.length} spec(s) (${strict.size} strict), base ${base.slice(0, 10)}` : `e2e-affected: ${affected.size} affected spec(s) [select=${SELECT}] + ${smoke.length} smoke (${strict.size} strict), base ${base.slice(0, 10)}`);
for (const spec of specs) console.log(`  select ${spec}: ${reasonLines(spec).slice(0, 2).join(' | ')}`);
const sharedSkipped = new Set((graphRes.shared || []).map((f) => `frontend/${f}`)); // shared files never need their own spec (#35)
const specless = srcChanged.filter((f) => !sharedSkipped.has(f));
if (!reclass && !ONLY && specless.length && !affected.size) {
  console.error('e2e-affected: WARNING changed frontend source has NO spec mentioning it:\n  ' + specless.join('\n  '));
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
function runPw(fe, port, list, { workers, tag, timeoutMs, maxFailures, phase }) {
  const t0 = Date.now();
  const out = path.join(os.tmpdir(), `pw_report_${tag}_${port}_${Date.now()}.json`);
  return new Promise((resolve) => {
    const child = spawn('npx', ['playwright', 'test', ...list, '--project=chromium-desktop', '--project=mobile-portrait',
      `--workers=${workers}`, `--timeout=${timeoutMs || TO.fullMs}`, ...(maxFailures ? [`--max-failures=${maxFailures}`] : []), '--reporter=list,json', `--output=${path.join(os.tmpdir(), `pw_out_${tag}_${port}`)}`],
    { cwd: fe, stdio: ['ignore', 'inherit', 'inherit'], env: { ...process.env, PLAYWRIGHT_BASE_URL: `http://localhost:${port}`, PLAYWRIGHT_JSON_OUTPUT_NAME: out } });
    children.add(child);
    child.on('close', () => {
      children.delete(child);
      const sec = (Date.now() - t0) / 1000;
      if (phase === 'retry') timing.retryBusySec += sec; else if (phase === 'base') timing.baseBusySec += sec;
      try {
        const parsed = parsePlaywrightJson(JSON.parse(readFileSync(out, 'utf8')));
        for (const r of parsed.results) if (r.status === 'failed') timing.failWorkerMs += r.durationMs;
        resolve(parsed);
      } catch { resolve({ counts: { passed: 0, failed: list.length, skipped: 0, flaky: 0 }, failedSpecs: [...list], results: [], crashed: true }); }
    });
  });
}

/** Re-run one failing spec alone up to RETRIES more times. Resolves to 'recovered' | 'failed'. */
async function retryOne(fe, port, spec, tag, phase = 'retry') {
  const outcomes = [];
  for (let i = 0; i < RETRIES; i++) {
    console.log(`e2e-affected: re-running ${spec} alone (${i + 1}/${RETRIES})`);
    const r = await runPw(fe, port, [spec], { workers: 1, tag: `${tag}_retry`, timeoutMs: TO.fullMs, maxFailures: 1, phase });
    outcomes.push(soloOutcome(r));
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

/** Lazy base-commit context: clean worktree + own vite + own port (created on first use, torn down by close()). */
function makeBaseCtx() {
  let ctxP = null; let tmp = null; let wt = null; let bv = null;
  const open = () => (ctxP ||= (async () => {
    tmp = mkdtempSync(path.join(os.tmpdir(), 'e2e_base_'));
    wt = path.join(tmp, 'wt');
    const add = sh('git', ['worktree', 'add', '--detach', wt, base]);
    if (add.status !== 0) throw new Error(add.stderr);
    symlinkSync(path.join(FE, 'node_modules'), path.join(wt, 'frontend/node_modules'));
    if (existsSync(path.join(FE, 'e2e/.auth'))) cpSync(path.join(FE, 'e2e/.auth'), path.join(wt, 'frontend/e2e/.auth'), { recursive: true });
    const bfe = path.join(wt, 'frontend');
    bv = await startVite(bfe, 'base');
    return { bfe, port: bv.port };
  })());
  /** Solo base verdict of one spec: 'pass' | 'fail' | 'unavailable' (never 'pass' for a dead run). */
  const measure = async (spec) => {
    try {
      const { bfe, port } = await open();
      const run = await runPw(bfe, port, [spec], { workers: 1, tag: 'base', timeoutMs: TO.mainMs, maxFailures: 1, phase: 'base' });
      let failedFinal = run.failedSpecs;
      // A run that died at global-setup/crashed has no real verdicts: skip retries, classifyBaseRun marks it unavailable.
      if (!run.crashed && run.results.length && failedFinal.length) {
        if (await retryOne(bfe, port, spec, 'base', 'base') === 'recovered') failedFinal = [];
      }
      const r = classifyBaseRun({ requested: [spec], parsed: run, failedFinal });
      return r.unavailable.length ? 'unavailable' : r.results[spec];
    } catch (e) {
      console.error('e2e-affected: base comparison unavailable, failing closed:', String(e).slice(0, 300));
      return 'unavailable';
    }
  };
  const close = () => {
    try { bv?.stop(); } catch {}
    if (wt) sh('git', ['worktree', 'remove', '--force', wt]);
    if (tmp) rmSync(tmp, { recursive: true, force: true });
  };
  return { measure, close };
}

// ---- phase 0: auth guard
guardAuth();

// ---- phase 1: the change (first pass, short per-test timeout)
const cur = reclass ? null : await startVite(FE, 'cur');
const tMain = Date.now();
const first = reclass ? { counts: reclass.saved.counts || {}, failedSpecs: reclass.failed } : await runPw(FE, cur.port, specs, { workers: WORKERS, tag: 'cur', timeoutMs: TO.mainMs });
timing.mainSec = (Date.now() - tMain) / 1000;
if (!reclass && !executedCount(first)) {
  console.error('e2e-affected: FAIL — no test executed (global setup / sign-in failed, or Playwright died)');
  cur.stop();
  record({ frontend_tree: treeHash, head, base, status: 'fail', reason: 'no-tests-ran', new_failures: [], preexisting_failures: [], flaky_recovered: [], ts: new Date().toISOString() });
  process.exit(6);
}
const firstFailed = reclass ? first.failedSpecs : [...new Set([...first.failedSpecs, ...unreportedSpecs(first, specs)])].sort();
const selftest = !reclass && process.env.E2E_GATE_SELFTEST ? process.env.E2E_GATE_SELFTEST.split(',') : [];

// ---- phase 2: base verdicts first (cached per base hash), solo retries only for specs that pass at base
const cachePath = process.env.E2E_BASE_CACHE_PATH || path.join(ROOT, '.claude/last_e2e_base_cache.json');
let cache = {}; try { cache = JSON.parse(readFileSync(cachePath, 'utf8')); } catch {}
const existsAtBase = (s) => sh('git', ['cat-file', '-e', `${base}:frontend/${s}`]).status === 0;
const cand = [...new Set([...firstFailed, ...selftest])];
const newSpecs = new Set(cand.filter((s) => !existsAtBase(s)));
if (reclass) cache = bypassBaseCache(cache, base, cand);
const strictUsed = reclass ? reclass.strict : strict;

const slotVites = cur ? [cur] : []; // slot 0 reuses the warm first-pass server; others start lazily on their own free port
const vitePromises = new Map(cur ? [[0, Promise.resolve(cur)]] : []);
const slotVite = (slot) => { if (!vitePromises.has(slot)) vitePromises.set(slot, startVite(FE, `retry${slot}`).then((v) => { slotVites.push(v); return v; })); return vitePromises.get(slot); };
if (cand.length) console.log(`e2e-affected: ${cand.length} failing spec(s): base verdicts first (${Object.keys(cache[base] || {}).length} cached for this base), then solo retries (${plan.retrySlots} slot(s)) only for specs that pass at base`);
const baseCtx = makeBaseCtx();
const tPost = Date.now();
const flow = await runGateFlow({
  firstFailed: cand, strict: strictUsed, newSpecs, cachedBase: cache[base] || {}, retries: !reclass,
  retrySlots: plan.retrySlots, baseSlots: plan.baseSlots,
  measureBase: (spec) => { console.log(`e2e-affected: base run (solo, max-failures=1) ${spec}`); return baseCtx.measure(spec); },
  // Self-test specs are forced failing AFTER their retries (below); they take no retry here.
  retryOne: async (spec, slot) => (selftest.includes(spec) && !firstFailed.includes(spec) ? 'failed' : retryOneOnSlot(spec, slot)),
});
async function retryOneOnSlot(spec, slot) { const v = await slotVite(slot); return retryOne(FE, v.port, spec, `cur${slot}`); }
const postMainWallSec = (Date.now() - tPost) / 1000;
for (const v of slotVites) v.stop();
baseCtx.close();
let failed = flow.failed; const flakyRecovered = flow.flakyRecovered;
if (selftest.length) failed = [...new Set([...failed, ...selftest])];
if (reclass) { failed = [...reclass.failed]; flakyRecovered.push(...reclass.flakyRecovered); }
failed.sort(); flakyRecovered.sort();
const baseRun = { results: flow.freshBase, unavailable: flow.baseUnavailable };

// ---- phase 3: classify once both finished
if (Object.keys(baseRun.results).length) { cache = mergeBaseCache(cache, base, baseRun.results); writeFileSync(cachePath, JSON.stringify(cache, null, 2)); }
const baseResults = { ...(cache[base] || {}) };
for (const s of baseRun.unavailable) baseResults[s] = 'unavailable'; // never cached, never treated as 'base passed'
const cls = classifyFailures({ failed, strict: strictUsed, baseResults, newSpecs, strictBaseAware: STRICT_BASE_AWARE });
// A spec needing base that was neither cached nor run (e.g. recovered earlier in a stale flow) stays fail-closed via `unresolved`.
const newFailures = cls.new_failures; const preexisting = cls.preexisting_failures; const baseUnavailable = cls.base_unavailable;
if (cls.strict_failing_at_base.length) console.error(`e2e-affected: strict spec(s) that ALSO fail at base (still blocking unless E2E_STRICT_BASE_AWARE=1): ${cls.strict_failing_at_base.join(' ')}`);
if (baseUnavailable.length) console.error(`e2e-affected: base-unavailable (counted as NEW): ${baseUnavailable.join(' ')}`);

const counts = { ...first.counts, new: newFailures.length, preexisting: preexisting.length, flaky_recovered: flakyRecovered.length };
const rec = buildRecord({
  treeHash, head, base, changedSrc: reclass ? (reclass.saved.changed_src || []) : srcChanged, affected: reclass ? (reclass.saved.affected || []) : [...affected], smoke: reclass ? (reclass.saved.smoke ?? smoke.length) : smoke.length, specs: reclass ? (reclass.saved.specs ?? specs.length) : specs.length,
  counts, newFailures, preexisting, flakyRecovered, strict: strictUsed,
  gate: { main_timeout_ms: TO.mainMs, full_timeout_ms: TO.fullMs, solo_max_failures: 1, retry_skipped_fail_at_base: flow.skippedAtBase, counts_note: 'counts.failed/passed are from the main pass; retried and base specs run solo with --max-failures=1 so their failed-test counts are capped at 1 per run' }, ts: new Date().toISOString(), baseUnavailable, strictFailingAtBase: cls.strict_failing_at_base,
});
record(rec);
console.log(`e2e-affected: ${rec.status.toUpperCase()} — new ${newFailures.length}, preexisting ${preexisting.length} (nightly queue), flaky-recovered ${flakyRecovered.length}`);
console.log(formatTiming({ ...timing, postMainWallSec, skippedAtBase: flow.skippedAtBase.length }));
if (newFailures.length) console.error('e2e-affected: NEW failures:\n  ' + newFailures.join('\n  '));
if (preexisting.length) console.log('e2e-affected: preexisting (do not block):\n  ' + preexisting.join('\n  '));
process.exit(newFailures.length ? 1 : 0);
