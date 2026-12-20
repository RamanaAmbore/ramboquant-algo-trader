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
  RETRIES, strictSpecs, parsePlaywrightJson, resolveRetries, classifyFailures, mergeBaseCache, buildRecord,
} from './gate-compare.mjs';
import { planResources } from './gate-resources.mjs';

const FE = new URL('..', import.meta.url).pathname.replace(/\/$/, '');
const ROOT = path.dirname(FE);
const sh = (cmd, args, opts = {}) => spawnSync(cmd, args, { cwd: ROOT, encoding: 'utf8', ...opts });
const argBase = process.argv.indexOf('--base') > 0 ? process.argv[process.argv.indexOf('--base') + 1] : null;
const DEAD_API_PROXY = 'http://127.0.0.1:9';

let base = argBase;
if (!base) {
  const mb = sh('git', ['merge-base', 'HEAD', 'origin/dev']);
  base = mb.status === 0 ? mb.stdout.trim() : 'HEAD~1';
}
base = sh('git', ['rev-parse', base]).stdout.trim() || base;
const changed = new Set([
  ...sh('git', ['diff', '--name-only', base, 'HEAD']).stdout.split('\n'),
  ...sh('git', ['diff', '--name-only', 'HEAD']).stdout.split('\n'),
].filter(Boolean));
const srcChanged = [...changed].filter((f) => /^frontend\/src\/.*\.(svelte|js)$/.test(f) && !f.includes('__tests__'));
const specChanged = [...changed].filter((f) => /^frontend\/e2e\/.*\.spec\.js$/.test(f)).map((f) => f.replace('frontend/', ''));
const backendChanged = [...changed].filter((f) => f.startsWith('backend/'));

const allSpecs = readdirSync(path.join(FE, 'e2e')).filter((f) => f.endsWith('.spec.js'));
const affected = new Set(specChanged);
const srcToSpecs = {};
for (const f of srcChanged) {
  const needle = path.basename(f);
  srcToSpecs[f] = [];
  for (const s of allSpecs) {
    if (readFileSync(path.join(FE, 'e2e', s), 'utf8').includes(needle)) { affected.add(`e2e/${s}`); srcToSpecs[f].push(`e2e/${s}`); }
  }
}
const smoke = readFileSync(path.join(FE, 'e2e/smoke.list.txt'), 'utf8')
  .split('\n').map((l) => l.trim()).filter((l) => l && !l.startsWith('#'));
const specs = [...new Set([...affected, ...smoke])];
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

if (!srcChanged.length && !specChanged.length) {
  console.log('e2e-affected: no frontend source/spec change vs', base, '— nothing to run');
  record({ frontend_tree: treeHash, head, base, status: 'not-needed', new_failures: [], preexisting_failures: [], flaky_recovered: [], ts: new Date().toISOString() });
  process.exit(0);
}
console.log(`e2e-affected: ${affected.size} affected spec(s) + ${smoke.length} smoke (${strict.size} strict), base ${base.slice(0, 10)}`);
if (srcChanged.length && !affected.size) {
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

/** Run specs once; returns parsed report (counts + failedSpecs). */
function runPw(fe, port, list, { workers, tag }) {
  const out = path.join(os.tmpdir(), `pw_report_${tag}_${port}_${Date.now()}.json`);
  spawnSync('npx', ['playwright', 'test', ...list, '--project=chromium-desktop', '--project=mobile-portrait',
    `--workers=${workers}`, '--reporter=list,json', `--output=${path.join(os.tmpdir(), `pw_out_${tag}_${port}`)}`],
  { cwd: fe, stdio: ['ignore', 'inherit', 'inherit'], env: { ...process.env, PLAYWRIGHT_BASE_URL: `http://localhost:${port}`, PLAYWRIGHT_JSON_OUTPUT_NAME: out } });
  try { return parsePlaywrightJson(JSON.parse(readFileSync(out, 'utf8'))); }
  catch { return { counts: { passed: 0, failed: list.length, skipped: 0, flaky: 0 }, failedSpecs: [...list], results: [] }; }
}

/** Re-run each failing spec alone up to RETRIES more times. Returns { recovered, failed }. */
function retryAlone(fe, port, failed, tag) {
  const recovered = []; const stillFailed = [];
  for (const spec of failed) {
    const outcomes = [];
    for (let i = 0; i < RETRIES; i++) {
      console.log(`e2e-affected: re-running ${spec} alone (${i + 1}/${RETRIES})`);
      const r = runPw(fe, port, [spec], { workers: 1, tag: `${tag}_retry` });
      outcomes.push(r.failedSpecs.length ? 'fail' : 'pass');
      if (outcomes.at(-1) === 'pass') break;
    }
    (resolveRetries(outcomes) === 'recovered' ? recovered : stillFailed).push(spec);
  }
  return { recovered, failed: stillFailed };
}

// ---- phase 1: the change
const cur = await startVite(FE, 'cur');
const first = runPw(FE, cur.port, specs, { workers: WORKERS, tag: 'cur' });
let flakyRecovered = []; let failed = first.failedSpecs;

if (failed.length) {
  const r = retryAlone(FE, cur.port, failed, 'cur');
  flakyRecovered = r.recovered; failed = r.failed;
}
cur.stop();
// Self-test hook: E2E_GATE_SELFTEST=<spec> forces that spec into the failing set (after retries) so the
// base-comparison path can be exercised on a green tree; the base run itself is real.
if (process.env.E2E_GATE_SELFTEST) failed = [...new Set([...failed, ...process.env.E2E_GATE_SELFTEST.split(',')])];

// ---- phase 2: base comparison for what still fails
let newFailures = []; let preexisting = [];
if (failed.length) {
  const cachePath = path.join(ROOT, '.claude/last_e2e_base_cache.json');
  let cache = {}; try { cache = JSON.parse(readFileSync(cachePath, 'utf8')); } catch {}
  const existsAtBase = (s) => sh('git', ['cat-file', '-e', `${base}:frontend/${s}`]).status === 0;
  const newSpecs = new Set(failed.filter((s) => !existsAtBase(s)));
  let cls = classifyFailures({ failed, strict, baseResults: cache[base] || {}, newSpecs });
  if (cls.unresolved.length) {
    console.log(`e2e-affected: ${cls.unresolved.length} failing spec(s) need a base run at ${base.slice(0, 10)}: ${cls.unresolved.join(' ')}`);
    const tmp = mkdtempSync(path.join(os.tmpdir(), 'e2e_base_'));
    const wt = path.join(tmp, 'wt');
    try {
      const add = sh('git', ['worktree', 'add', '--detach', wt, base]);
      if (add.status !== 0) throw new Error(add.stderr);
      symlinkSync(path.join(FE, 'node_modules'), path.join(wt, 'frontend/node_modules'));
      if (existsSync(path.join(FE, 'e2e/.auth'))) cpSync(path.join(FE, 'e2e/.auth'), path.join(wt, 'frontend/e2e/.auth'), { recursive: true });
      const bfe = path.join(wt, 'frontend');
      const bv = await startVite(bfe, 'base');
      const run = runPw(bfe, bv.port, cls.unresolved, { workers: WORKERS, tag: 'base' });
      let baseFailed = run.failedSpecs;
      if (baseFailed.length) baseFailed = retryAlone(bfe, bv.port, baseFailed, 'base').failed;
      bv.stop();
      const fresh = {};
      for (const s of cls.unresolved) fresh[s] = baseFailed.includes(s) ? 'fail' : 'pass';
      cache = mergeBaseCache(cache, base, fresh);
      writeFileSync(cachePath, JSON.stringify(cache, null, 2));
      cls = classifyFailures({ failed, strict, baseResults: cache[base], newSpecs });
    } catch (e) {
      console.error('e2e-affected: base comparison unavailable, failing closed:', String(e).slice(0, 300));
    } finally {
      sh('git', ['worktree', 'remove', '--force', wt]);
      rmSync(tmp, { recursive: true, force: true });
    }
  }
  newFailures = cls.new_failures; preexisting = cls.preexisting_failures;
}

const counts = { ...first.counts, new: newFailures.length, preexisting: preexisting.length, flaky_recovered: flakyRecovered.length };
const rec = buildRecord({
  treeHash, head, base, changedSrc: srcChanged, affected: [...affected], smoke: smoke.length, specs: specs.length,
  counts, newFailures, preexisting, flakyRecovered, strict, ts: new Date().toISOString(),
});
record(rec);
console.log(`e2e-affected: ${rec.status.toUpperCase()} — new ${newFailures.length}, preexisting ${preexisting.length} (nightly queue), flaky-recovered ${flakyRecovered.length}`);
if (newFailures.length) console.error('e2e-affected: NEW failures:\n  ' + newFailures.join('\n  '));
if (preexisting.length) console.log('e2e-affected: preexisting (do not block):\n  ' + preexisting.join('\n  '));
process.exit(newFailures.length ? 1 : 0);
