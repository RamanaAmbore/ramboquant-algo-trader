// Pure logic for the Playwright push gate (base comparison) and the nightly full-suite summary.
// No I/O here: run-affected.mjs, nightly-summary.mjs and the node:test/Vitest tests import these.
//
// Policy (operator, 2026-12-18): a push is blocked ONLY by NEW failures — a spec that passes at the
// base commit and fails on the change. Failures that also fail at base are 'preexisting' (nightly
// queue). Failing specs are re-run alone up to RETRIES more times before being called failures.
// Specs touching order/P&L/NAV/positions/chase/margin code are STRICT: any red affected spec blocks.

export const RETRIES = 2;
export const DEFAULT_MAIN_TIMEOUT_MS = 40_000; // main pass: a failing test costs 40s, not the 90s config default
export const DEFAULT_FULL_TIMEOUT_MS = 90_000; // solo retries + base measurement: the full config timeout

/** Per-test timeouts from env. Main > full is clamped to full; 0 disables the short main timeout. */
export function gateTimeouts(env = {}) {
  const warnings = [];
  const get = (name, dflt) => {
    const raw = env[name];
    if (raw === undefined || raw === '') return dflt;
    const n = Number(raw);
    if (Number.isInteger(n) && n >= 0) return n;
    warnings.push(`${name}=${raw} ignored (need a non-negative integer, ms)`); return dflt;
  };
  const fullMs = get('E2E_FULL_TIMEOUT_MS', DEFAULT_FULL_TIMEOUT_MS) || DEFAULT_FULL_TIMEOUT_MS;
  let mainMs = get('E2E_MAIN_TIMEOUT_MS', DEFAULT_MAIN_TIMEOUT_MS);
  if (!mainMs || mainMs > fullMs) mainMs = fullMs;
  return { mainMs, fullMs, warnings };
}

/** One-line timing summary (seconds / worker-minutes) printed at the end of the gate. */
export function formatTiming({ mainSec, retryBusySec, baseBusySec, postMainWallSec, failWorkerMs, skippedAtBase }) {
  const r = (n) => Math.round(n || 0);
  return `e2e-affected timing: main pass ${r(mainSec)}s, retries ${r(retryBusySec)}s (summed solo runs), base ${r(baseBusySec)}s (summed solo runs), retry+base wall ${r(postMainWallSec)}s, failing-test worker-minutes ${((failWorkerMs || 0) / 60000).toFixed(1)}, retries skipped (fail at base) ${skippedAtBase}`;
}
export const STRICT_RE = /order|pnl|nav|position|chase|margin/i;

/** True when a changed source path (frontend/src or backend) belongs to the strict domain. */
export function isStrictPath(p) {
  if (!/^(frontend\/src|backend)\//.test(p)) return false;
  return STRICT_RE.test(p);
}

/** Specs that keep the strict rule: those affected by a strict changed source file. */
export function strictSpecs(srcToSpecs, changedSrc) {
  const out = new Set();
  for (const f of changedSrc) if (isStrictPath(f)) for (const s of srcToSpecs[f] || []) out.add(s);
  return out;
}

const norm = (f) => (f.startsWith('e2e/') ? f : `e2e/${f}`);

/** Flatten a Playwright JSON report into per-test results + counts. */
export function parsePlaywrightJson(report) {
  const results = [];
  const walk = (suite) => {
    for (const s of suite.specs || []) {
      for (const t of s.tests || []) {
        const last = (t.results || []).slice(-1)[0];
        const st = t.status; // expected | unexpected | flaky | skipped
        const status = st === 'expected' ? 'passed' : st === 'unexpected' ? 'failed' : st === 'flaky' ? 'flaky' : 'skipped';
        const err = last?.error?.message || last?.errors?.[0]?.message || '';
        results.push({
          spec: norm(s.file || suite.file),
          project: t.projectName,
          title: s.title,
          status,
          durationMs: Number(last?.duration) || 0,
          error: status === 'failed' ? firstErrorLine(err) : '',
        });
      }
    }
    for (const c of suite.suites || []) walk(c);
  };
  for (const s of report.suites || []) walk(s);
  const counts = { passed: 0, failed: 0, skipped: 0, flaky: 0 };
  for (const r of results) counts[r.status]++;
  // Errors reported at report level (global-setup/teardown death) with nothing run.
  const setupError = Array.isArray(report.errors) && report.errors.length > 0;
  return { results, counts, failedSpecs: failingSpecs(results), setupError };
}

/** Tests that actually executed; skipped (also: never started) ones do not count. */
export function executedCount(parsed) {
  return (parsed?.results || []).filter((r) => r.status !== 'skipped').length;
}

/** Requested specs a run with report-level errors never reported at all (load error): not a pass. */
export function unreportedSpecs(parsed, requested) {
  if (!parsed?.setupError) return [];
  const seen = new Set((parsed.results || []).map((r) => r.spec));
  return requested.filter((s) => !seen.has(s));
}

/** A solo re-run passes only if at least one test executed and none failed. */
export function soloOutcome(run) {
  return !run.crashed && !run.failedSpecs.length && executedCount(run) > 0 ? 'pass' : 'fail';
}

/** First meaningful line of an error message, ANSI stripped. */
export function firstErrorLine(msg) {
  const clean = String(msg || '').replace(/\u001b\[[0-9;]*m/g, '');
  return (clean.split('\n').map((l) => l.trim()).find(Boolean) || '').slice(0, 240);
}

export function failingSpecs(results) {
  return [...new Set(results.filter((r) => r.status === 'failed').map((r) => r.spec))].sort();
}

/**
 * Decide a spec's fate from its solo re-run outcomes (array of 'pass'|'fail', in order).
 * Any pass => flaky-recovered (load flake); all fail => still failing.
 */
export function resolveRetries(outcomes) {
  return outcomes.some((o) => o === 'pass') ? 'recovered' : 'failed';
}

/**
 * Classify still-failing specs.
 *  baseResults: { spec: 'pass'|'fail' } for this base commit (may be partial)
 *  newSpecs:    specs absent at base (added by the change) — they must pass, so a failure is new
 * Returns { new_failures, preexisting_failures, unresolved } — `unresolved` need a base run and are
 * counted as new until resolved.
 */
export function classifyFailures({ failed, strict = new Set(), baseResults = {}, newSpecs = new Set(), strictBaseAware = false }) {
  const new_failures = [];
  const preexisting_failures = [];
  const unresolved = [];
  const base_unavailable = [];
  const strict_failing_at_base = [];
  for (const spec of failed) {
    if (newSpecs.has(spec)) { new_failures.push(spec); continue; }
    if (strict.has(spec)) {
      // Strict specs block on any red (policy). Their base verdict is still measured and reported so a
      // red that also fails at base is visible; only strictBaseAware (operator opt-in) lets that unblock.
      if (baseResults[spec] === 'fail') {
        strict_failing_at_base.push(spec);
        if (strictBaseAware) { preexisting_failures.push(spec); continue; }
      }
      new_failures.push(spec); continue;
    }
    const b = baseResults[spec];
    if (b === 'fail') preexisting_failures.push(spec);
    else if (b === 'pass') new_failures.push(spec);
    else if (b === 'unavailable') { base_unavailable.push(spec); new_failures.push(spec); }
    else { unresolved.push(spec); new_failures.push(spec); }
  }
  return { new_failures, preexisting_failures, unresolved, base_unavailable, strict_failing_at_base };
}

/**
 * Turn a base-commit Playwright run into per-spec verdicts. A run that died before executing anything
 * (global-setup failure, crash, empty report) makes EVERY requested spec 'unavailable' — never 'pass'
 * and never 'fail' (a 'fail' would pass the change's failure off as preexisting).
 *  parsed:      parsePlaywrightJson() output (+ optional `crashed: true` set by the runner)
 *  failedFinal: specs still failing after solo retries at base
 * Returns { results: { spec: 'pass'|'fail' }, unavailable: [spec] } — only results are cacheable.
 */
export function classifyBaseRun({ requested, parsed, failedFinal = [] }) {
  const ran = new Set((parsed?.results || []).filter((r) => r.status !== 'skipped').map((r) => r.spec));
  const dead = !parsed || parsed.crashed;
  const results = {}; const unavailable = [];
  for (const spec of requested) {
    if (dead || !ran.has(spec)) unavailable.push(spec);
    else results[spec] = failedFinal.includes(spec) ? 'fail' : 'pass';
  }
  return { results, unavailable };
}

export const AUTH_MAX_AGE_MS = 18 * 3600e3; // global-setup TTL is 20h; refuse to START a long run past 18h
export const AUTH_MIN_REMAINING_MS = 8 * 3600e3; // token must outlive the (multi-hour) run

/** exp (ms epoch) of a JWT, or null. */
export function jwtExpMs(token) {
  try {
    const B = /** @type {any} */ (globalThis).Buffer; // no @types/node in this project
    const payload = JSON.parse(B.from(String(token).split('.')[1], 'base64url').toString('utf8'));
    return Number.isFinite(payload.exp) ? payload.exp * 1000 : null;
  } catch { return null; }
}

/**
 * Decide what to do with the cached e2e auth state before a long run (the dead-API proxy cannot re-login).
 *  ok      cached_at fresh enough
 *  refresh cached_at is old but the JWT itself still has plenty of life: caller rewrites cached_at
 *  fail    no usable token — stop BEFORE a multi-hour run
 */
export function checkAuthState(state, nowMs, { maxAgeMs = AUTH_MAX_AGE_MS, minRemainingMs = AUTH_MIN_REMAINING_MS } = {}) {
  if (!state || !state.token) return { action: 'fail', reason: 'no cached token in e2e/.auth/state.json' };
  const at = new Date(state.cached_at).getTime();
  const age = Number.isFinite(at) ? nowMs - at : Infinity;
  if (age < maxAgeMs) return { action: 'ok', ageMs: age };
  const exp = jwtExpMs(state.token);
  if (exp !== null && exp - nowMs >= minRemainingMs) return { action: 'refresh', ageMs: age, remainingMs: exp - nowMs };
  return { action: 'fail', ageMs: age, reason: exp === null
    ? 'cached e2e token is older than 18h and its expiry is unknown; log in once against a reachable API (E2E_API_TARGET) to refresh e2e/.auth/state.json'
    : 'cached e2e token is older than 18h and expires too soon for a long run; log in once against a reachable API (E2E_API_TARGET) to refresh e2e/.auth/state.json' };
}

/** Merge fresh base results into the per-base-commit cache ({ [baseSha]: { [spec]: 'pass'|'fail' } }). */
export function mergeBaseCache(cache, base, fresh) {
  return { ...cache, [base]: { ...(cache[base] || {}), ...fresh } };
}

/**
 * Build the .claude/last_e2e_run.json payload; status is 'pass' iff new_failures is empty.
 * A main pass that executed nothing never gets here: the runner records 'fail' (no-tests-ran) itself.
 */
/** @param {Record<string, any>} a */
export function buildRecord({ treeHash, head, base, changedSrc, affected, smoke, specs, counts, newFailures, preexisting, flakyRecovered, strict, ts, mode, baseUnavailable = [], strictFailingAtBase = [], gate = null }) {
  return {
    frontend_tree: treeHash, head, base,
    changed_src: changedSrc, affected, smoke, specs,
    status: newFailures.length === 0 ? 'pass' : 'fail',
    new_failures: newFailures,
    preexisting_failures: preexisting,
    flaky_recovered: flakyRecovered,
    base_unavailable: baseUnavailable,
    strict_failing_at_base: strictFailingAtBase,
    strict_specs: [...strict],
    counts,
    mode: mode || 'base-comparison',
    ...(gate ? { gate } : {}),
    ts,
  };
}

// ---------------------------------------------------------------- nightly full suite

/** Update the failing-spec queue: spec, first_seen, last_seen, consecutive_nights. Passing specs leave. */
export function updateQueue(queue, failed, date) {
  const prev = new Map((queue || []).map((q) => [q.spec, q]));
  return failed.map((spec) => {
    const p = prev.get(spec);
    if (!p) return { spec, first_seen: date, last_seen: date, consecutive_nights: 1 };
    const same = p.last_seen === date;
    return { ...p, last_seen: date, consecutive_nights: same ? p.consecutive_nights : p.consecutive_nights + 1 };
  });
}

/** After a queue-only re-run: drop specs that now pass; keep nights/first_seen of those still failing. */
export function pruneQueue(queue, failedNow) {
  const still = new Set(failedNow);
  return (queue || []).filter((q) => still.has(q.spec));
}

/** Per-spec first error line (first failing result of that spec). */
export function firstErrors(results) {
  const m = {};
  for (const r of results) if (r.status === 'failed' && !m[r.spec]) m[r.spec] = r.error;
  return m;
}

export function summarizeNightly({ date, commit, parsed, prevSummary, queue }) {
  const failed = parsed.failedSpecs;
  const errors = firstErrors(parsed.results);
  const prevFailed = prevSummary ? prevSummary.counts.failed : null;
  const summary = {
    date, commit,
    counts: parsed.counts,
    failing_specs: failed.map((spec) => ({ spec, error: errors[spec] || '' })),
    delta_failed: prevFailed == null ? null : parsed.counts.failed - prevFailed,
    prev_date: prevSummary ? prevSummary.date : null,
    increased: prevFailed != null && parsed.counts.failed > prevFailed,
  };
  const newQueue = updateQueue(queue, failed, date);
  return { summary, queue: newQueue };
}

export function renderLogEntry(summary, queue, finalQueueSize = queue.length) {
  const c = summary.counts;
  const d = summary.delta_failed;
  const delta = d == null ? 'n/a (first run)' : `${d >= 0 ? '+' : ''}${d} vs ${summary.prev_date}`;
  const lines = [
    `## ${summary.date} — commit ${String(summary.commit).slice(0, 10)}`,
    '',
    `- passed ${c.passed} / failed ${c.failed} / skipped ${c.skipped} / flaky ${c.flaky}`,
    `- failed delta: ${delta}`,
    `- queue size after full run: ${queue.length}; final queue size after fix phase: ${finalQueueSize}`,
  ];
  if (summary.failing_specs.length) {
    lines.push('- failing specs:');
    for (const f of summary.failing_specs) {
      const q = queue.find((x) => x.spec === f.spec);
      lines.push(`  - \`${f.spec}\` (night ${q ? q.consecutive_nights : 1}) — ${f.error || 'no error text'}`);
    }
  }
  lines.push('');
  return lines.join('\n');
}

/**
 * --reclassify guards. The saved record supplies the first-pass+retry outcome (failed set = new ∪ preexisting);
 * it is only valid for the SAME frontend tree. Cached base results for those specs must be ignored by the caller.
 */
export function planReclassify({ record, currentTree }) {
  if (!record || !record.frontend_tree) return { ok: false, reason: 'no .claude/last_e2e_run.json record to reclassify' };
  if (record.frontend_tree !== currentTree) {
    return { ok: false, reason: `record is for frontend tree ${String(record.frontend_tree).slice(0, 10)}, current is ${String(currentTree).slice(0, 10)}; re-run the full gate instead` };
  }
  if (!record.base) return { ok: false, reason: 'record has no base commit' };
  if (record.reason) return { ok: false, reason: `record failed with '${record.reason}', it holds no spec verdicts; re-run the full gate` };
  const failed = [...new Set([...(record.new_failures || []), ...(record.preexisting_failures || [])])].sort();
  return { ok: true, failed, base: record.base, flakyRecovered: record.flaky_recovered || [], strict: new Set(record.strict_specs || []) };
}

/** Drop cached base verdicts for the specs being re-measured (never mutates the input). */
export function bypassBaseCache(cache, base, specs) {
  const next = { ...(cache[base] || {}) };
  for (const s of specs) delete next[s];
  return { ...cache, [base]: next };
}
