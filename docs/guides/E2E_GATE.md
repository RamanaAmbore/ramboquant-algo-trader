# Playwright push gate: sizing, retries, selection

> Scope of what a deploy runs: Test scope is defined once in CLAUDE.md "Scoped test policy" (effective Sprint 1 of #25). This page documents the CURRENT runner; its selection (shared-file fan-out, essential list) is to be narrowed to match by a separate tracked item, and this page updated then.

Runner: `frontend/e2e/run-affected.mjs` (`npm run test:e2e:affected`). Pure logic: `gate-compare.mjs`
(classification, auth-state guard), `gate-resources.mjs` (sizing, pool), `gate-select.mjs` (selection).
Tests: `frontend/src/lib/__tests__/gate{Compare,Resources,Select,Flow}.test.js`.

## Resource sizing
`planResources({cores, totalMemBytes, loadAvg1, specCount, env})` -> `{workers, retrySlots, baseSlots}`.
Workers ~ (cores - ceil(load1)) / 2, bounded by memory (1 GB per worker, 2 GB reserved), cap 12, never more
than the spec count, minimum 1; unknown inputs fall back to 3 workers. Overrides (positive integers, invalid
values ignored with a warning): `E2E_WORKERS`, `E2E_MAX_PARALLEL` (cap), `E2E_RETRY_SLOTS`.

## Retries and base comparison
Speed policy (2026-12-21, `gate-flow.mjs` + `gateFlow.test.js`; classification outcomes unchanged for identical results):
- **Main pass** runs with `--timeout=$E2E_MAIN_TIMEOUT_MS` (default 40000, `0` = off) so a failing test costs 40s, not the
  config's 90s. Anything failing there is retried with the full timeout (`E2E_FULL_TIMEOUT_MS`, default 90000), so a
  slow pass (41-66s) recovers as `flaky_recovered`, never as a failure. A spec's own `test.setTimeout` still wins.
- **Solo retries and base runs** of one spec use `--max-failures=1` (classification is per spec, remaining failing tests add
  nothing). Failed-test counts of retried/base specs are therefore capped at 1 per run; `counts` in the record are the
  main-pass counts (plus `new`, `preexisting`, `flaky_recovered`) and the record's `gate` key states the timeouts and the
  retry-skip list.
- **Base first, retry only what passes at base.** After the main pass each failing spec gets a base verdict (cache
  `.claude/last_e2e_base_cache.json`, keyed by full base hash, so a repeat gate on the same base runs nothing; else a solo
  base run: main timeout, then up to 2 full-timeout solo retries). A non-strict spec that FAILS AT BASE is preexisting and
  skips its retries (reported as "retries skipped"; before it could be reported flaky_recovered instead, both non-blocking).
  Specs passing at base, absent at base, with an unavailable base, and STRICT specs (even failing at base) are still retried
  up to 2 times on up to `retrySlots` parallel slots (own vite each) and keep the old rules. Base runs proceed on `baseSlots`
  lanes in parallel with those retries; each retry waits only for its own spec's base verdict.
- A one-line timing summary ends the run: main pass seconds, retry and base busy seconds, retry+base wall seconds,
  failing-test worker-minutes, retries skipped.
- `--only <spec...>` runs just those specs (no selection, no source-change requirement); `E2E_RECORD_PATH` and
  `E2E_BASE_CACHE_PATH` redirect the record / base cache (defaults `.claude/last_e2e_run.json`,
  `.claude/last_e2e_base_cache.json`). Use them to validate the gate tool on a small set.
Classification (`new_failures` / `preexisting_failures` / `flaky_recovered`, strict-mode rule) is otherwise unchanged. A base run that
dies before executing anything (global-setup failure, crash) yields `base_unavailable` specs: counted as NEW,
never cached, never treated as "base passed". The record has additive `base_unavailable` and `gate` keys.
Before a run, `e2e/.auth/state.json` is checked: older than 18h with a JWT that still lives 8h+ gets its
`cached_at` refreshed; otherwise the runner aborts (exit 4) with instructions, before the multi-hour run.

## Spec selection
`E2E_SELECT=text` (default) | `graph` | `both` (union). `--list` prints the selection with a
reason per spec and exits without running.
Text: specs that mention the changed file's basename. Route files (`+page`, `+layout`) share their basename, so
they match by route instead: specs naming that route's file; for a page also specs that visit its route and
visit no other page (or carry the page name in the spec file name). Strict pages keep every visiting spec, and
multi-page sweeps are used only when nothing else reaches the page.
Graph: import graph of `frontend/src` ($lib, relative, index files, dynamic `import()`, `import.meta.glob`),
inverted; each changed file -> route entry files (`+page`, `+layout`, `+error`) that transitively import it ->
specs whose `page.goto` / URL literals (and shared fixtures' `goto` calls, except the login fixture) hit those
routes. A layout covers the pages beneath its directory (route groups are respected). Also selected: specs that
read (fs) or import the changed file, new/changed specs, the smoke list.
Safeguards: a changed file missing from the graph, or imported by no route, and a spec whose routes cannot be
determined, fall back to the text match for that file/spec only. GLOBAL files (`src/app.css`, `src/app.html`,
root `+layout`, tailwind/vite/svelte/postcss config) select every spec. Strict mode keeps its old reach:
direct/text/fallback hits count, route hits count only for specs named after the strict domain.

### Shared chrome (graph mode default)
A non-global file that reaches the ROOT layout transitively (InfoHint, authorProfile, anything the shell imports) would
select nearly every spec. In that case only these are selected: the smoke list, specs visiting routes that import the
file DIRECTLY (not via the root layout), specs that read/import it, new/changed specs. Reason lines carry
`shared-chrome: reaches root layout, nightly covers rest`; the nightly full run covers the remainder. Strict-domain paths
(order|pnl|nav|position|chase|margin) keep the full transitive selection.
`E2E_SELECT=graph-full` restores the full transitive selection.

### Shared files never fan out (#35, Scoped test policy rule 2)
Global files (`app.css`, `app.html`, root `+layout`, tailwind/vite/svelte/postcss config) and the named shared modules
(`stores.js`, `ws.js`, `CardHeader.svelte`, `CardControls.svelte`; `SHARED_RE` in `gate-select.mjs`) no longer select
every spec / every importing page. They select only specs that import or read the file directly; the gate then runs the
smoke (essential) list plus the specs of the pages touched elsewhere in the same change set, and the nightly run covers
the rest. They need no spec of their own (the no-spec-for-changed-source guard ignores them). Strict-domain paths keep
full reach. `--list` prints a `shared ...` note per such file; `E2E_SELECT=graph-full` restores the old fan-out. A
backend-only change set records `not-needed` and `tools/hooks/pre-push` skips the browser gate unless `frontend/src|e2e`
changed. Tests: `frontend/src/lib/__tests__/gateSelect.test.js`.

## Strict specs and base verdicts; `--reclassify`
Strict specs (order|pnl|nav|position|chase|margin) are now also measured at the base commit. Policy is unchanged:
a strict red blocks. The record lists those that ALSO fail at base in `strict_failing_at_base`;
`E2E_STRICT_BASE_AWARE=1` (operator opt-in) lets such specs count as preexisting instead.
`node e2e/run-affected.mjs --reclassify` redoes only the classification from `.claude/last_e2e_run.json`
(failed set = new_failures + preexisting_failures). It refuses unless the record's frontend_tree equals
`git rev-parse HEAD:frontend`, ignores cached base verdicts for those specs, re-measures them at the record's base
and writes a fresh record (exit 5 on refusal).

**Live dev-only specs (`*.live.spec.js`):** specs that mutate real dev-backend state (e.g. `shadow_order_placement.live.spec.js`) are excluded from the default config (`testIgnore`), from `run-affected.mjs` selection and from smoke; run them with `npm run test:e2e:live` (`frontend/playwright.live.config.js`) against a real dev API. They skip with an explicit reason when `/api/health` is unreachable.
