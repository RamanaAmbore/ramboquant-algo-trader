# Playwright push gate: sizing, retries, selection

Runner: `frontend/e2e/run-affected.mjs` (`npm run test:e2e:affected`). Pure logic: `gate-compare.mjs`
(classification, auth-state guard), `gate-resources.mjs` (sizing, pool), `gate-select.mjs` (selection).
Tests: `frontend/src/lib/__tests__/gate{Compare,Resources,Select}.test.js`.

## Resource sizing
`planResources({cores, totalMemBytes, loadAvg1, specCount, env})` -> `{workers, retrySlots, baseSlots}`.
Workers ~ (cores - ceil(load1)) / 2, bounded by memory (1 GB per worker, 2 GB reserved), cap 12, never more
than the spec count, minimum 1; unknown inputs fall back to 3 workers. Overrides (positive integers, invalid
values ignored with a warning): `E2E_WORKERS`, `E2E_MAX_PARALLEL` (cap), `E2E_RETRY_SLOTS`.

## Retries and base comparison
After the first pass, failing specs are re-run alone (up to 2 more times) on up to `retrySlots` parallel
slots, each with its own vite server on its own free port. The base-commit comparison (clean worktree, own
vite and port, `baseSlots` workers) starts for the first-pass failures immediately, in parallel with the
retries. Classification (`new_failures` / `preexisting_failures` / `flaky_recovered`, strict-mode rule, base
cache `.claude/last_e2e_base_cache.json`, record `.claude/last_e2e_run.json`) is unchanged. A base run that
dies before executing anything (global-setup failure, crash) yields `base_unavailable` specs: counted as NEW,
never cached, never treated as "base passed". The record gains an additive `base_unavailable` key.
Before a run, `e2e/.auth/state.json` is checked: older than 18h with a JWT that still lives 8h+ gets its
`cached_at` refreshed; otherwise the runner aborts (exit 4) with instructions, before the multi-hour run.

## Spec selection
`E2E_SELECT=graph` (default) | `text` (old basename grep) | `both` (union). `--list` prints the selection with a
reason per spec and exits without running.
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
(order|pnl|nav|position|chase|margin) keep the full transitive selection. Global files stay global-all.
`E2E_SELECT=graph-full` restores the full transitive selection.

## Strict specs and base verdicts; `--reclassify`
Strict specs (order|pnl|nav|position|chase|margin) are now also measured at the base commit. Policy is unchanged:
a strict red blocks. The record lists those that ALSO fail at base in `strict_failing_at_base`;
`E2E_STRICT_BASE_AWARE=1` (operator opt-in) lets such specs count as preexisting instead.
`node e2e/run-affected.mjs --reclassify` redoes only the classification from `.claude/last_e2e_run.json`
(failed set = new_failures + preexisting_failures). It refuses unless the record's frontend_tree equals
`git rev-parse HEAD:frontend`, ignores cached base verdicts for those specs, re-measures them at the record's base
and writes a fresh record (exit 5 on refusal).
