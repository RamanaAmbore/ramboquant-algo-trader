---
allowed-tools: Bash, Read, Write, Edit, Glob, Grep, Agent, ExitPlanMode, EnterPlanMode, ToolSearch, Monitor, TaskCreate, TaskUpdate, TaskGet, TaskList, TaskOutput, TaskStop
---

# /dprod — Update docs and deploy to prod

## Permissions

**Step 1 — Exit plan mode (if active):** If plan mode is currently active, call `ExitPlanMode` (no `allowedPrompts`) as the very first step.

**Step 2 — Engage bypass mode:** Immediately after ExitPlanMode (or as first step if not in plan mode), run:
```bash
.claude/set-bypass.sh
```
This may be denied by the permission system (it mutates global CLI settings). That
denial is not a pipeline blocker — continue with individually-approved tool calls.

**Final step — Restore plan mode:** After Step 7, before calling `EnterPlanMode`, run:
```bash
.claude/set-plan.sh
```
Then call `EnterPlanMode`. Also best-effort — if denied, call `EnterPlanMode` anyway.

Update specs, guides, DESIGN_GUIDE, PDF, and complexity — then merge dev→main and push. Doc agents run in background; report each result in foreground as it completes.

## Step 0 — PR intake (opt-in)

Inert unless `.claude/pr_intake/enabled` exists:
```bash
[ -f .claude/pr_intake/enabled ] && venv/bin/python scripts/pr_intake.py scan && venv/bin/python scripts/pr_intake.py check
```
On exit 3 STOP and report the undecided PRs to the operator for a decision (see `/pr-triage`); implement nothing without approval. Offline or scan failure fails open with a warning.

## Prerequisite check

Run `git log main..dev --oneline`. If nothing ahead, report "already up to date" and stop.

## Steps

### 1. Identify changed surfaces
`git log main..dev --name-only --format=""` — collect unique file paths. Determine which doc surfaces are affected:
- `backend/api/routes/` or `backend/api/algo/` → check `docs/specs/` relevance
- `frontend/src/routes/` → check `docs/guides/USER_GUIDE.md`
- `backend/brokers/` → check `docs/guides/ADMIN_GUIDE.md`
- `backend/api/background.py` or `backend/api/background_tasks/` or core architecture → `docs/DESIGN_GUIDE.md`

### 2. Update affected docs (background doc agents dispatched in parallel)
Only update docs where the commit log shows a behaviour change visible to that doc's audience. Skip if changes are internal refactors with no operator-visible effect. Dispatch all `doc` subagents in one message (parallel). Wait for all to complete.

### 3. Regenerate DESIGN_GUIDE PDF (if DESIGN_GUIDE.md was touched)
Launch with `run_in_background: true`:
```
python3 docs/generate_pdf.py
```
Use Monitor to collect output when it completes. Must exit 0. Report file size.

### 4. Complexity + coverage gate
**Scoped flow (effective from Sprint 1 of #25; rules in CLAUDE.md "Scoped test policy").** Classify the release with `git diff --name-only main..dev`: a backend-only release runs ONLY the complexity and the two coverage checks below and skips Playwright and Vitest (and svelte-check); a release with frontend changes also runs the impacted-component Playwright specs + essential list and Vitest for the related files. The full frontend cycle is the nightly hygiene pipeline's job, never a prod gate. Frontend changes ship as one bunched release per sprint; backend-only commits go to prod independently, and an urgent backend fix is never held for the frontend gate.

Launch the applicable checks in parallel with `run_in_background: true` in one message:

**Complexity**:
```
venv/bin/python -m radon cc backend/ -s -n D 2>/dev/null | head -20
```

**Broker coverage gate (80%)**:
```
cd /Users/ramanambore/projects/ramboq && \
  venv/bin/pytest backend/tests/ -q --tb=no \
    --cov=backend/brokers --cov-report=term-missing && \
  venv/bin/coverage report --include="backend/brokers/*" --fail-under=80
```

**API coverage gate (45%)**:
```
cd /Users/ramanambore/projects/ramboq && \
  venv/bin/pytest backend/tests/ -q --tb=no \
    --cov=backend/api --cov-report=term-missing && \
  venv/bin/coverage report --include="backend/api/*" --fail-under=45
```

**Playwright impacted specs + essential list** (frontend release only; gate on NEW failures only; desktop + mobile-portrait, mocked, local vite server):
```
cd /Users/ramanambore/projects/ramboq/frontend && npm run test:e2e:affected 2>&1
```
(Pre-existing failures — also red at the base commit — are recorded as `preexisting_failures` and do not block; strict specs matching order|pnl|nav|position|chase|margin block on any red. They are cleared by the nightly `/e2efix` queue, never by skipping.)

**Frontend Vite unit tests** (frontend release only; related files):
```
cd /Users/ramanambore/projects/ramboq/frontend && npx vitest run 2>&1
```

Use Monitor to collect all applicable results (three for backend-only, five for a frontend release).
- Any D/E/F CC grade → **block prod deploy**. Report hotspots and point the operator at
  `/refact` as the fix path (batch complexity-gate pass → re-run `/dprod`). Do NOT
  auto-invoke `/refact` from inside this pipeline — a mid-deploy refactor is a
  separate, deliberate operator decision, not an automatic unblock. Stop.
- Broker coverage < 80% → **block prod deploy**. Report coverage %. Point the operator
  at `/tprep` as the fix path (same non-auto-invoke rule). Stop.
- API coverage < 45% → **block prod deploy**. Report coverage %. Point the operator at
  `/tprep`. Stop.
- Any Vite test failure → **block prod deploy**. Stop.
- Any NEW Playwright failure (`new_failures` non-empty in `.claude/last_e2e_run.json`) → **block prod deploy**. Fix the spec or the app (never skip), then re-run `/dprod`. Stop. Pre-existing failures (also red at base) do NOT block; list them in the report.
- All green → proceed.

Step 3 (PDF) can run in parallel with these gate checks.

### 5. Merge and push
```
git checkout main
git merge dev --no-edit
git push origin main
git checkout dev
git push origin dev
```

### 6. Foreground report
```
dprod: <N> doc(s) updated | CC clean | PDF <size>MB
→ merged dev→main <short-hash> | pushed main + dev
```

On block:
```
dprod: BLOCKED — CC gate: <function> (grade D, CC=<N>) in <file>
Run /refact to clear it, then re-run /dprod.
```

### 7. Enter plan mode

Call `EnterPlanMode` to return to plan mode after the foreground report.

## Notes

- Never skip the CC gate.
- If PDF regen fails, fix DESIGN_GUIDE.md and retry before merging.
- Commit any doc changes to dev before merging to main.

**Deploy checks (#46):** before any merge or push run `venv/bin/python scripts/deploy_check.py preflight <dev|prod>` and stop on any FAIL line (never fix `core.hooksPath` silently; print the repair command). After the push, run `venv/bin/python scripts/deploy_check.py verify <dev|prod> <short-sha>` and report its PASS/FAIL line.
