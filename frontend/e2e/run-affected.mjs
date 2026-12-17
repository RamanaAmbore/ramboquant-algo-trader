// Deterministic Playwright gate: runs every spec that mentions a changed frontend source file,
// plus the smoke subset, on desktop + mobile-portrait against its OWN vite server (never the shared
// 5174 one, never dev.ramboq.com). Writes .claude/last_e2e_run.json keyed by the git tree hash of
// frontend/ at HEAD so hooks and /ddev can prove the exact committed frontend was tested.
//
//   node e2e/run-affected.mjs [--base <ref>]     (default base: merge-base with origin/dev)
// Exit 0 = green (or no frontend source change); non-zero = failure. Never skips on a failure.
import { readFileSync, readdirSync, writeFileSync, mkdirSync } from 'node:fs';
import { spawn, spawnSync } from 'node:child_process';
import net from 'node:net';
import path from 'node:path';

const FE = new URL('..', import.meta.url).pathname.replace(/\/$/, '');
const ROOT = path.dirname(FE);
const sh = (cmd, args, opts = {}) => spawnSync(cmd, args, { cwd: ROOT, encoding: 'utf8', ...opts });
const argBase = process.argv.indexOf('--base') > 0 ? process.argv[process.argv.indexOf('--base') + 1] : null;

let base = argBase;
if (!base) {
  const mb = sh('git', ['merge-base', 'HEAD', 'origin/dev']);
  base = mb.status === 0 ? mb.stdout.trim() : 'HEAD~1';
}
const changed = new Set([
  ...sh('git', ['diff', '--name-only', base, 'HEAD']).stdout.split('\n'),
  ...sh('git', ['diff', '--name-only', 'HEAD']).stdout.split('\n'),
].filter(Boolean));
const srcChanged = [...changed].filter((f) => /^frontend\/src\/.*\.(svelte|js)$/.test(f) && !f.includes('__tests__'));
const specChanged = [...changed].filter((f) => /^frontend\/e2e\/.*\.spec\.js$/.test(f)).map((f) => f.replace('frontend/', ''));

const allSpecs = readdirSync(path.join(FE, 'e2e')).filter((f) => f.endsWith('.spec.js'));
const affected = new Set(specChanged);
for (const f of srcChanged) {
  const needle = path.basename(f);
  for (const s of allSpecs) {
    if (readFileSync(path.join(FE, 'e2e', s), 'utf8').includes(needle)) affected.add(`e2e/${s}`);
  }
}
const smoke = readFileSync(path.join(FE, 'e2e/smoke.list.txt'), 'utf8')
  .split('\n').map((l) => l.trim()).filter((l) => l && !l.startsWith('#'));
const specs = [...new Set([...affected, ...smoke])];

const treeHash = sh('git', ['rev-parse', 'HEAD:frontend']).stdout.trim();
const record = (extra) => {
  mkdirSync(path.join(ROOT, '.claude'), { recursive: true });
  writeFileSync(path.join(ROOT, '.claude/last_e2e_run.json'), JSON.stringify({
    frontend_tree: treeHash, head: sh('git', ['rev-parse', 'HEAD']).stdout.trim(), base,
    changed_src: srcChanged, affected: [...affected], smoke: smoke.length, ts: new Date().toISOString(), ...extra,
  }, null, 2));
};

if (!srcChanged.length && !specChanged.length) {
  console.log('e2e-affected: no frontend source/spec change vs', base, '— nothing to run');
  record({ status: 'not-needed' });
  process.exit(0);
}
console.log(`e2e-affected: ${affected.size} affected spec(s) + ${smoke.length} smoke, base ${base}`);
if (srcChanged.length && !affected.size) {
  console.error('e2e-affected: WARNING changed frontend source has NO spec mentioning it:\n  ' + srcChanged.join('\n  '));
  if (process.env.E2E_REQUIRE_SPEC_PER_FILE !== '0') { record({ status: 'fail', reason: 'no-spec-for-changed-source' }); process.exit(3); }
}

const freePort = () => new Promise((res) => { const s = net.createServer().listen(0, () => { const p = s.address().port; s.close(() => res(p)); }); });
const port = await freePort();
const vite = spawn('npx', ['vite', 'dev', '--port', String(port), '--strictPort'], { cwd: FE, stdio: 'ignore' });
const stop = () => { try { vite.kill('SIGTERM'); } catch {} };
process.on('exit', stop); process.on('SIGINT', () => { stop(); process.exit(130); });
for (let i = 0; i < 90; i++) {
  try { if ((await fetch(`http://localhost:${port}/`)).status < 500) break; } catch {}
  await new Promise((r) => setTimeout(r, 1000));
}
const r = spawnSync('npx', ['playwright', 'test', ...specs,
  '--project=chromium-desktop', '--project=mobile-portrait', `--workers=${process.env.E2E_WORKERS || 3}`, '--reporter=list',
  `--output=/tmp/pw_out_affected_${port}`],
  { cwd: FE, stdio: 'inherit', env: { ...process.env, PLAYWRIGHT_BASE_URL: `http://localhost:${port}` } });
stop();
record({ status: r.status === 0 ? 'pass' : 'fail', specs: specs.length });
process.exit(r.status ?? 1);
