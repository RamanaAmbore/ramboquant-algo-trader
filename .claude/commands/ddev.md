---
allowed-tools: Bash, Read, Write, Edit, Glob, Grep, Agent, ExitPlanMode, EnterPlanMode, ToolSearch, Monitor, TaskCreate, TaskUpdate, TaskGet, TaskList, TaskOutput, TaskStop
---

# /ddev — Test and push to dev

## Permissions

**Step 1 — Exit plan mode (if active):** If plan mode is currently active, call `ExitPlanMode` (no `allowedPrompts`) as the very first step.

**Step 2 — Engage bypass mode:** Immediately after ExitPlanMode (or as first step if not in plan mode), run:
```bash
.claude/set-bypass.sh
```
This may be denied by the permission system (it mutates global CLI settings). That
denial is not a pipeline blocker — continue with individually-approved tool calls.

**Final step — Restore plan mode:** After the foreground report, before calling `EnterPlanMode`, run:
```bash
.claude/set-plan.sh
```
Then call `EnterPlanMode`. Also best-effort — if denied, call `EnterPlanMode` anyway.

Run the gates scoped to the change set in parallel background processes. Push to dev only if all pass. Report results in foreground.

**Scoped flow (effective from Sprint 1 of #25; full rules in CLAUDE.md "Scoped test policy", not repeated here).** First run `git diff --name-only <base>..HEAD` and classify: backend-only (no `frontend/` path) runs step 1 ONLY and skips steps 2-4; a frontend change set runs steps 1 (when backend files changed) and 2-4 with the Playwright scope narrowed to impacted-component specs plus the essential list. Frontend commits are bunched into one release per sprint; ship backend-only commits first by merging their commit hashes. The runner tooling (`run-affected.mjs`, `tools/hooks/pre-push`) is aligned in a separate tracked item; until then run the narrower scope and report any gap.

## Step 0 — PR intake (opt-in)

Inert unless `.claude/pr_intake/enabled` exists:
```bash
[ -f .claude/pr_intake/enabled ] && venv/bin/python scripts/pr_intake.py scan && venv/bin/python scripts/pr_intake.py check
```
On exit 3 STOP and report the undecided PRs to the operator for a decision (see `/pr-triage`); implement nothing without approval. Offline or scan failure fails open with a warning.

## Steps

Launch the applicable checks simultaneously with `run_in_background: true` in a single message:

1. **Backend (tests + coverage)** — launch in background:
   ```
   cd /Users/ramanambore/projects/ramboq && \
     venv/bin/pytest backend/tests/ -q --tb=line \
       --cov=backend/brokers --cov=backend/api \
       --cov-report=term-missing && \
     venv/bin/coverage report --include="backend/brokers/*" --fail-under=80 && \
     venv/bin/coverage report --include="backend/api/*" --fail-under=45
   ```
   Use Monitor to collect output when it completes. Capture:
   - passed/skipped/failed counts and any FAILED lines
   - broker coverage % (must be ≥ 80 — gate fails if below)
   - api coverage % (must be ≥ 45 — gate fails if below)

2. **Frontend type check** (frontend change set only) — launch in background:
   ```
   cd /Users/ramanambore/projects/ramboq/frontend && npx svelte-check --output machine 2>&1
   ```
   Use Monitor to collect output when it completes. Capture error count.

3. **Frontend Vite unit tests** (frontend change set only; related files, `npx vitest related <changed files>` or the touched test files) — launch in background:
   ```
   cd /Users/ramanambore/projects/ramboq/frontend && npx vitest run 2>&1
   ```
   Use Monitor to collect output when it completes. Capture passed/failed counts.

4. **Playwright impacted-component specs + essential list (browser, mocked; frontend change set only)** — launch in background:
   ```
   cd /Users/ramanambore/projects/ramboq/frontend && npm run test:e2e:affected 2>&1
   ```
   (`test:e2e:affected` = specs that visit a route transitively importing a changed frontend file (import-graph selection, `E2E_SELECT=graph|text|both`; preview with `node e2e/run-affected.mjs --list --base <ref>`) + specs reading/importing it +  new/changed specs + the smoke subset, own vite port; workers/retry slots are sized from the machine (cores, memory, load; `E2E_WORKERS`/`E2E_MAX_PARALLEL`/`E2E_RETRY_SLOTS` override); failures are re-run alone up to 2x in parallel slots while the base-commit comparison starts as soon as the first pass ends, then compared with a clean worktree of the base commit; records `.claude/last_e2e_run.json` with `new_failures`/`preexisting_failures`/`flaky_recovered`; `tools/hooks/pre-push` blocks a frontend push without a passing record.)
   **Keep the gate small (2026-12-20, operator: nightly full runs cover the rest).** Before launching, run `git diff --name-only <base>..HEAD -- frontend`. If NO frontend file changed (backend-only release such as a NAV/funds fix) skip this step: the gate only applies to frontend changes. If the diff is large because of a cosmetic/token sweep (`frontend/src/app.css`, shared tokens) or unrelated refactors, split it: ship the urgent/backend commits first by merging that commit hash (not the whole branch tip) into dev, and ship cosmetic/token/refactor commits as a later release. Never let a cosmetic `app.css` change ride with a hotfix: it makes nearly every spec 'affected' (hours). A shared file (`app.css`, `stores.js`, `ws.js`, CardHeader/CardControls) runs the essential list plus the pages explicitly touched, never every page. Do not run the full suite or chase pre-existing failures here; the hygiene pipeline's nightly run does that. The runner itself refreshes `cached_at` of `frontend/e2e/.auth/state.json` when it is older than 18h but the JWT is still valid (or aborts with a clear message before the long run), and a base run that dies at global-setup is recorded as `base_unavailable` (counted as NEW, never cached as 'base passed').
   Runs the specs listed in `frontend/e2e/smoke.list.txt` on `chromium-desktop` and
   `mobile-portrait` against the LOCAL vite server (it proxies `/api` to dev; the listed
   specs mock every API they assert on, so they are deterministic). Capture passed/failed
   counts. Only a NEW failure blocks the push (passes at base, fails on the change; or any red in strict specs matching order|pnl|nav|position|chase|margin, or in specs added by the change) — fix the spec (stale) or the app (regression); never
   skip or delete. `preexisting_failures` (also red at base) do not block: report them and leave them to the nightly queue (`/e2efix`). If `.claude/plans/active.md` named extra Playwright specs for this change, run
   those too (`npx playwright test <spec> --project=chromium-desktop --project=mobile-portrait`).

The applicable steps run in parallel (all four for a frontend + backend set, step 1 alone for backend-only). Wait for all Monitor notifications before evaluating results.

---

## Step 1.5 — Spec-sync gate

After tests complete (pass or fail), check spec coverage. This step runs regardless of test outcome but does NOT block the push.

1. `git diff origin/dev...HEAD --name-only` — collect changed files in commits ahead of origin/dev.

2. Map changed files against spec ownership:

| Changed path pattern | Spec to check |
|---|---|
| `frontend/src/lib/data/nav.js` | `docs/specs/NAVSTRIP_SPEC.md` |
| `frontend/src/lib/data/expiryPnl.js` | `docs/specs/PULSE_SPEC.md` |
| `frontend/src/routes/(algo)/admin/derivatives/` | `docs/specs/PULSE_SPEC.md` |
| `backend/api/routes/orders_place.py` or `orders_basket.py` | `docs/specs/BROKER_SPEC.md` |
| `backend/brokers/` | `docs/specs/BROKER_SPEC.md` |

3. For each matched pair: check whether the corresponding spec file was also modified in this push (`git diff origin/dev...HEAD --name-only | grep SPEC`). If the code file changed but the spec did NOT appear in the diff, emit a warning:
   ```
   ddev: ⚠ spec-sync warning — nav.js:baseDayPnlForPosition changed but NAVSTRIP_SPEC.md not updated in this push
   ```

4. Proceed to the Decision step regardless. Warnings are informational.

## Decision

Block on **any** of the following — do NOT push if any gate fails:
- Any pytest test failure
- broker coverage < 80% (`coverage report --include="backend/brokers/*" --fail-under=80` exits non-zero)
- api coverage < 45% (`coverage report --include="backend/api/*" --fail-under=45` exits non-zero)
- Any svelte-check errors (frontend change set only)
- Any Vite unit test failure (frontend change set only)
- Any NEW Playwright failure (frontend change set only) (`new_failures` non-empty in `.claude/last_e2e_run.json`; desktop or mobile). Pre-existing failures never block.

All green → `git push origin dev`. Report commit hash, test counts, coverage %, zero errors.

## Foreground output format

```
ddev: backend 2712 passed, 0 failed | broker cov 91% ✓ | api cov 82% ✓ | svelte-check 0 errors | vite 192 passed | e2e smoke 40 passed (desktop+mobile)
→ pushed dev <short-hash>
```

On failure:
```
ddev: BLOCKED — <reason>
  broker coverage 76% < 80% threshold  ← example, matches the --fail-under=80 gate above
  pytest: 3 failing — test_foo, test_bar
Fix before pushing dev.
```

## Step — Enter plan mode

After the foreground report (success or block), call `EnterPlanMode` to return to plan mode.

## Notes

- Do not push to main. Dev only.
- Do not commit anything — only push what is already committed.
- If no commits ahead of origin/dev, report "nothing to push" and stop.

**Deploy checks (#46):** before any merge or push run `venv/bin/python scripts/deploy_check.py preflight <dev|prod>` and stop on any FAIL line (never fix `core.hooksPath` silently; print the repair command). After the push, run `venv/bin/python scripts/deploy_check.py verify <dev|prod> <short-sha>` and report its PASS/FAIL line.
