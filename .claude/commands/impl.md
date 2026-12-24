---
allowed-tools: Bash, Read, Write, Edit, Glob, Grep, Agent, ExitPlanMode, EnterPlanMode, ToolSearch, Monitor, TaskCreate, TaskUpdate, TaskGet, TaskList, TaskOutput, TaskStop
---

# /impl — Implement agreed plan, loop to green, ready for /ddev

## Permissions

**Step 1 — Exit plan mode (if active):** If plan mode is currently active, call `ExitPlanMode` (no `allowedPrompts`) as the very first step.

**Step 2 — Engage bypass mode:** Immediately after ExitPlanMode (or as first step if not in plan mode), run:
```bash
.claude/set-bypass.sh
```
This may be denied by the permission system (it mutates global CLI settings, which the
auto-mode classifier can flag as undermining oversight). That denial is not a pipeline
blocker — continue with the remaining steps via individually-approved tool calls. Do not
retry the script and do not treat the denial itself as a failure to report.

**Final step — Restore plan mode:** After Step 7 (foreground report), before calling `EnterPlanMode`, run:
```bash
.claude/set-plan.sh
```
Then call `EnterPlanMode`. This restore step is also best-effort — if denied for the
same reason, proceed to `EnterPlanMode` anyway.

Read `.claude/plans/active.md` (written during plan mode), dispatch implementation agents,
run tests until green, commit, and report ready for `/ddev`.

---

## Step 0 — Guard

Check `.claude/plans/active.md` exists. If missing, auto-discover from the Claude plans folder:
```bash
ls -t ~/.claude/plans/*.md 2>/dev/null | head -1
```
If a plan file is found there, copy it **and delete the source** so it cannot be re-selected on a future run:
```bash
_src=$(ls -t ~/.claude/plans/*.md | head -1) && cp "$_src" .claude/plans/active.md && rm "$_src"
```
Then proceed. If no plan file exists anywhere:
```
impl: BLOCKED — no plan found.
Enter plan mode, agree on an approach, then run /impl.
```
Stop.

---

## Step 1 — Read plan

Read `.claude/plans/active.md` in full. Extract:
- **Title** — from the `# Plan:` heading
- **Agent tasks** — each non-"skip" line under `## Agents`
- **Test strategy** — `pytest`, `svelte-check`, `playwright` flags under `## Tests` (a missing/absent flag never disables a surface: frontend source changes run the scoped Playwright set, backend changes run pytest). **Scoped flow (effective from Sprint 1 of #25; CLAUDE.md "Scoped test policy"):** a backend-only change set runs pytest only (skip svelte-check, Vitest, Playwright); a frontend change set runs svelte-check, related Vitest and only the impacted-component specs + essential list; never run the full backend/Playwright suites in the loop (nightly does). Commit frontend work to `workshop` and let it accumulate for the sprint release
- **Commit message** — line under `## Commit message`
- **Done criteria** — text under `## Done when`

---

## Step 2 — Dispatch agents (parallel where independent)

For each non-"skip" agent listed under `## Agents`, dispatch the matching subagent with its task text from the plan.

| Plan entry | Subagent type |
|---|---|
| `backend: <task>` | `backend` |
| `frontend: <task>` | `frontend` |
| `broker: <task>` | `broker` |
| `doc: <task>` | `doc` |
| `backend-test: <task>` | `backend-test` |
| `playwright: <task>` | `playwright` |

**Parallel rule**: dispatch all independent agents in one message (single tool call with multiple Agent blocks). If a backend agent must finish before a frontend agent can start (e.g. API shape changes), sequence them.

Pass each agent its task text verbatim from active.md, plus the project context it needs (working directory, relevant file paths from the plan).

**Test requirement (standing rule — non-negotiable)**: Every agent brief MUST include the following instruction verbatim:
> "For every file you change or create, you MUST write or update at least one test that covers the changed behaviour. This is mandatory — not optional.
> - `backend/brokers/` change → add/update a pytest test in `backend/tests/broker/` covering the changed lines
> - `backend/api/` change → add/update a pytest test in `backend/tests/` covering the changed lines
> - `frontend/src/lib/data/` change → add/update a Vitest test in `frontend/src/lib/__tests__/` covering the changed logic
> - `frontend/src/` UI change → add/update a browser-driven Playwright spec in `frontend/e2e/*.spec.js` covering the changed flow (open the page, mock the APIs, assert the rendered result; no `networkidle`, no hardcoded dev URL/password)
> No change ships without a corresponding test update. If you add a helper function, test it. If you fix a branch, test that branch. The test must exercise the exact lines you changed."

Wait for all agents to complete before proceeding.

---

## Step 3 — Test loop (max 3 iterations)

Run all flagged test surfaces **in background** simultaneously:

**Backend** (`pytest: yes`) — launch with `run_in_background: true`:
```
cd /Users/ramanambore/projects/ramboq && \
  venv/bin/pytest backend/tests/ -q --tb=short \
    --cov=backend/brokers --cov=backend/api \
    --cov-report=term-missing && \
  venv/bin/coverage report --include="backend/brokers/*" --fail-under=80 && \
  venv/bin/coverage report --include="backend/api/*" --fail-under=45
```
Use Monitor to collect output when it completes. Capture: passed/skipped/failed counts + FAILED lines + broker coverage % + api coverage %.

**Frontend type check** (frontend change set only) — launch with `run_in_background: true`:
```
cd /Users/ramanambore/projects/ramboq/frontend && npx svelte-check --output machine 2>&1
```
Use Monitor to collect output when it completes. Capture: error count + ERROR lines.

**Frontend Vite unit tests** (frontend change set only; related files) — launch with `run_in_background: true`:
```
cd /Users/ramanambore/projects/ramboq/frontend && npx vitest run 2>&1
```
Use Monitor to collect output when it completes. Capture: passed/failed counts.

**Playwright (browser) — whenever any `frontend/src/**/*.svelte` or `frontend/src/lib/**/*.js` changed, whatever the plan's `## Tests` flags say; NEVER for a backend-only change set** (a plan that omits the Tests section does NOT waive this):
1. Compute the affected specs: for each changed frontend source basename, `grep -lF <basename> frontend/e2e/*.spec.js`, plus every spec the plan names, plus the essential list (`npm run test:e2e:smoke`). A shared file (`app.css`, `stores.js`, `ws.js`, CardHeader/CardControls) adds only the essential list and the pages explicitly touched, not every page.
2. Run `cd frontend && npm run test:e2e:affected` (deterministic: computes steps 1 itself, own vite port, writes the run record the pre-push hook checks). Equivalent manual form: run them with the local server (never `PLAYWRIGHT_SKIP_WEBSERVER`): `cd frontend && npx playwright test <specs> --project=chromium-desktop --project=mobile-portrait --workers=2 --reporter=list` (the local vite server proxies `/api` to dev).
3. Every NEW failure (passes at the base commit, fails on your change; or any red in a strict spec: order|pnl|nav|position|chase|margin, or a spec you added) is fixed before the commit; a failure that also fails at base is pre-existing, reported, and left to the nightly queue: stale spec → update to the new behaviour so it still guards something real; real defect → fix the code; live-data dependency → mock with `page.route`. Never skip, xfail or delete without an equivalent replacement. Dispatch the `playwright` (or `frontend`) subagent for fixes.
4. New or changed UI behaviour needs a spec that OPENS the page and asserts the rendered result (mocked APIs, explicit element waits). A spec that only reads the `.svelte` source text does not count as browser coverage. Banned in new specs: `waitForLoadState('networkidle')` (SSE/polling never idles — use `domcontentloaded` + an element wait), hardcoded `https://dev.ramboq.com` baseURL or password literals (use the default config + cached-token `loginAsAdmin`), and silent `test.skip` on missing data.

Launch all surfaces simultaneously (parallel Bash `run_in_background` calls + Agent dispatch in one message). Wait for all to complete via Monitor notifications before evaluating results.

### On failure — fix iteration

If any surface fails and iteration < 3:
- Dispatch a targeted fix agent (same subagent type that owns the failing surface)
- Give it: the exact FAILED lines / ERROR lines + the plan task for context
- Re-run the failing surface only (background)
- Increment iteration counter

If still failing after **3 iterations**: report blockers and stop (do not commit).
```
impl: BLOCKED after 3 iterations
pytest: <N> failing — <test names>
svelte-check: <N> errors — <file:line messages>
Fix manually, then run /ddev.
```

---

## Step 4 — Self-audit (before commit)

Run all self-audit checks from CLAUDE.md:
1. Scan for structurally unreachable code in changed files (`git diff --name-only HEAD`)
2. For any P&L / NavStrip / market-data fix: grep all consumers and verify fix propagates
3. If a function was delegated/refactored: verify the called helper contains the original logic
4. **Per-file test coverage check (hard gate — no exceptions)**

   This duplicates `/tprep`'s own gap-finding + dispatch logic (Steps 2-3 of that
   command) almost exactly, so reuse it rather than re-implementing it here: invoke
   `/tprep`'s Step 2 ("Find the gaps") scoped to `git diff --name-only HEAD` (the
   files THIS implementation changed, not a full coverage sweep), then its Step 3
   ("Batch dispatch") for whatever gaps that finds. `/tprep`'s own per-file test
   location map and dispatch convention (haiku-model `backend-test`/`playwright`
   agents) applies unchanged — do not re-derive a second copy of that table here.

   - Only commit once every changed source file has a test covering it.
   - This gate is **non-negotiable and cannot be waived**.
   - Unlike a standalone `/tprep` run, do NOT let this sub-invocation commit on its
     own — fold its test-file changes into THIS step's commit (Step 5 below), since
     `/impl` owns one commit for the whole plan.

5. **Coverage thresholds** — verify thresholds hold after the change:
   - Broker layer (backend/brokers/) must remain ≥ 80%
   - API layer (backend/api/) must remain ≥ 45%
   - If a change risks dropping below threshold, dispatch a `broker` or `backend-test` agent to add tests before committing.

If audit finds a defect, dispatch one more targeted fix, re-run affected tests, then proceed.

---

## Step 5 — Archive plan + Commit

First, archive the plan (so the rename is included in the same commit):
```
mv .claude/plans/active.md ".claude/plans/done/$(date +%F)-<short-slug>.md"
```

**Commit message verification (before git commit):**
1. Run `git diff --name-only --cached` — list every staged file.
2. For each claim in the active.md `## Commit message` draft, grep the staged diff:
   `git diff --cached | grep -n "<key changed line or function name>"`
   If not found, the claim is wrong — rewrite that part of the message.
3. The active.md `## Commit message` is a DRAFT only. Derive the final message from the actual diff — what files changed, what the key code change was, not what was planned.
4. Every claim in the commit message must map to a verifiable line in `git diff --cached`.

Then stage implementation files AND all `.claude/` changes (archived plan, any new command/skill files):
```
git add -u
git add .claude/
```

Commit using the message derived from the staged diff, via a HEREDOC (never a `-m`
string with literal `\n` — those are not interpreted as newlines by the shell) and
ending with whatever attribution trailer the current session's own system-reminder
specifies (do not hardcode a model name/version here — it goes stale):
```bash
git commit -m "$(cat <<'EOF'
<message from diff>

<Co-Authored-By trailer from the current session's attribution reminder>
EOF
)"
```

---

## Step 5.5 — Spec/doc sync

After committing, identify which documentation surfaces are affected and update them.

1. Run `git diff --name-only HEAD~1..HEAD` to identify changed files.

2. Map changed files to spec/guide ownership:

| Changed path pattern | Spec/Guide to update |
|---|---|
| `frontend/src/lib/data/nav.js` | `docs/specs/NAVSTRIP_SPEC.md` |
| `frontend/src/lib/data/expiryPnl.js` | `docs/specs/PULSE_SPEC.md` |
| `frontend/src/routes/(algo)/admin/derivatives/` | `docs/specs/PULSE_SPEC.md` |
| `backend/api/routes/` or `backend/api/background.py` or `backend/api/background_tasks/` | `docs/specs/BROKER_SPEC.md` or `docs/specs/PULSE_SPEC.md` |
| `backend/brokers/` | `docs/specs/BROKER_SPEC.md` |
| Any operator-visible behaviour change | `docs/guides/USER_GUIDE.md` |

3. For each affected spec/guide, dispatch a `doc` subagent with:
   - Output of `git show HEAD -- <changed_file>` (the diff)
   - The spec/guide file content
   - Instruction: update ONLY the sections that describe the changed behaviour; do not remove or falsify existing content

4. **DESIGN_GUIDE check** — read `docs/DESIGN_GUIDE.md` and assess whether the commit affects any of its documented surfaces:
   - New or changed routes, API contracts, data models, or background tasks → update architecture section
   - New shared helpers / SSOT functions added → update component/data-flow diagrams or descriptions
   - Broker-layer changes, new config knobs, new capabilities → update relevant DESIGN_GUIDE section

   If DESIGN_GUIDE.md needs updating: dispatch a `doc` subagent to edit only the affected sections (do NOT rewrite unaffected sections or alter diagrams unless the diagram is wrong). Then regenerate the PDF with `run_in_background: true`:
   ```
   python3 docs/generate_pdf.py
   ```
   Use Monitor to collect output. Verify the command exits 0 and report the PDF file size. If it fails, fix DESIGN_GUIDE.md and retry before proceeding.

5. If any doc agent made changes, commit them together in one commit (same HEREDOC +
   attribution convention as Step 5):
   ```bash
   git add docs/
   git commit -m "$(cat <<'EOF'
   docs: sync specs/DESIGN_GUIDE after $(git log -1 --format='%s' HEAD~1)

   <Co-Authored-By trailer from the current session's attribution reminder>
   EOF
   )"
   ```
   Skip if no docs were changed.

---

## Step 6 — Foreground report

```
impl: <plan title>
agents: backend ✓ | frontend ✓  (or whichever ran)
tests: pytest 2712 passed, 0 failed | broker cov 91% ✓ | api cov 83% ✓ | svelte-check 0 errors | vite 192 passed
→ committed <short-hash> — ready for /ddev
```

---

## Step 7 — Enter plan mode

Call `EnterPlanMode` to return to plan mode after completion.

---

## Notes

- Never push — `/impl` only commits. `/ddev` pushes.
- Never modify `secrets.yaml` or any file listed in `.gitignore`.
- If active.md has `playwright: no` and `svelte-check: no` and `pytest: no`: run svelte-check as a baseline sanity check only when the change set touches `frontend/`; otherwise run nothing beyond the targeted tests.
- The plan's `## Done when` is informational — tests passing is the machine-checkable gate.
- **Standing rule (hard gate)**: Every code change must ship with a new or updated test. This is enforced in Step 2 (agent brief) and Step 4 (self-audit). No commit without tests.
