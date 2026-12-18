// Pure logic for the Playwright push gate (base comparison) and the nightly full-suite summary.
// No I/O here: run-affected.mjs, nightly-summary.mjs and the node:test/Vitest tests import these.
//
// Policy (operator, 2026-12-18): a push is blocked ONLY by NEW failures — a spec that passes at the
// base commit and fails on the change. Failures that also fail at base are 'preexisting' (nightly
// queue). Failing specs are re-run alone up to RETRIES more times before being called failures.
// Specs touching order/P&L/NAV/positions/chase/margin code are STRICT: any red affected spec blocks.

export const RETRIES = 2;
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
          error: status === 'failed' ? firstErrorLine(err) : '',
        });
      }
    }
    for (const c of suite.suites || []) walk(c);
  };
  for (const s of report.suites || []) walk(s);
  const counts = { passed: 0, failed: 0, skipped: 0, flaky: 0 };
  for (const r of results) counts[r.status]++;
  return { results, counts, failedSpecs: failingSpecs(results) };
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
export function classifyFailures({ failed, strict = new Set(), baseResults = {}, newSpecs = new Set() }) {
  const new_failures = [];
  const preexisting_failures = [];
  const unresolved = [];
  for (const spec of failed) {
    if (strict.has(spec) || newSpecs.has(spec)) { new_failures.push(spec); continue; }
    const b = baseResults[spec];
    if (b === 'fail') preexisting_failures.push(spec);
    else if (b === 'pass') new_failures.push(spec);
    else { unresolved.push(spec); new_failures.push(spec); }
  }
  return { new_failures, preexisting_failures, unresolved };
}

/** Merge fresh base results into the per-base-commit cache ({ [baseSha]: { [spec]: 'pass'|'fail' } }). */
export function mergeBaseCache(cache, base, fresh) {
  return { ...cache, [base]: { ...(cache[base] || {}), ...fresh } };
}

/** Build the .claude/last_e2e_run.json payload; status is 'pass' iff new_failures is empty. */
export function buildRecord({ treeHash, head, base, changedSrc, affected, smoke, specs, counts, newFailures, preexisting, flakyRecovered, strict, ts, mode }) {
  return {
    frontend_tree: treeHash, head, base,
    changed_src: changedSrc, affected, smoke, specs,
    status: newFailures.length === 0 ? 'pass' : 'fail',
    new_failures: newFailures,
    preexisting_failures: preexisting,
    flaky_recovered: flakyRecovered,
    strict_specs: [...strict],
    counts,
    mode: mode || 'base-comparison',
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
