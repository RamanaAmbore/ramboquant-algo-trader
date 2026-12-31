// CLI used by scripts/nightly_e2e_runner.sh.
//   node nightly-summary.mjs --report <playwright.json> --date <IST date> --commit <sha> --dir <.claude/.nightly-e2e> --log <NIGHTLY_E2E_LOG.md>
//   node nightly-summary.mjs --verify --report <queue-only run json> --dir <dir>   (prints remaining queue size)
//   node nightly-summary.mjs --finalize --date <d> --dir <dir> --log <log> --queue-size <n> [--note <text>]
// A missing, unreadable or empty report (no test executed) is a FAILED run: exit 1, queue untouched (#202).
// Writes <dir>/<date>.json, <dir>/queue.json, appends the log entry; prints "INCREASED" when failures grew.
import { readFileSync, writeFileSync, appendFileSync, existsSync, readdirSync, mkdirSync } from 'node:fs';
import path from 'node:path';
import { parsePlaywrightJson, summarizeNightly, renderLogEntry, pruneQueue, executedCount } from './gate-compare.mjs';

const a = process.argv.slice(2);
const arg = (k) => { const i = a.indexOf(`--${k}`); return i >= 0 ? a[i + 1] : null; };
const dir = arg('dir'); const log = arg('log'); const date = arg('date');
mkdirSync(dir, { recursive: true });
const readJson = (p, d) => { try { return JSON.parse(readFileSync(p, 'utf8')); } catch { return d; } };

if (a.includes('--finalize')) {
  const n = arg('queue-size'); const note = arg('note') || '';
  appendFileSync(log, `- **final queue size at ${date} end of fix phase: ${n}**${note ? ` — ${note}` : ''}\n\n`);
  process.exit(0);
}

const parsed = parsePlaywrightJson(readJson(arg('report'), { suites: [] }));
const verify = a.includes('--verify');
// verify also refuses report-level errors: a spec that did not load is not a spec that passed
if (!executedCount(parsed) || (verify && parsed.setupError)) {
  const why = executedCount(parsed) ? 'the report has load errors' : 'report missing, unreadable or no test ran';
  console.error(`nightly-summary: FAILED, ${why}; queue kept`);
  if (!verify) appendFileSync(log, `## ${date} — nightly run FAILED: ${why}; queue kept\n\n`);
  process.exit(1);
}

if (verify) {
  // queue-only re-run after a fix round: prune specs that now pass, print the remaining queue size
  const q = pruneQueue(readJson(path.join(dir, 'queue.json'), []), parsed.failedSpecs);
  writeFileSync(path.join(dir, 'queue.json'), JSON.stringify(q, null, 2));
  console.log(q.length);
  process.exit(0);
}
const prevFile = readdirSync(dir).filter((f) => /^\d{4}-\d{2}-\d{2}\.json$/.test(f) && f < `${date}.json`).sort().pop();
const prev = prevFile ? readJson(path.join(dir, prevFile), null) : null;
const { summary, queue } = summarizeNightly({ date, commit: arg('commit'), parsed, prevSummary: prev, queue: readJson(path.join(dir, 'queue.json'), []) });
writeFileSync(path.join(dir, `${date}.json`), JSON.stringify(summary, null, 2));
writeFileSync(path.join(dir, 'queue.json'), JSON.stringify(queue, null, 2));
if (!existsSync(log)) writeFileSync(log, '# Nightly e2e full-suite log\n\nAppended by scripts/nightly_e2e_runner.sh (one entry per IST night).\n\n');
appendFileSync(log, renderLogEntry(summary, queue));
console.log(`nightly-summary: ${summary.counts.passed} passed, ${summary.counts.failed} failed, queue ${queue.length}`);
if (summary.increased) console.log('INCREASED');
