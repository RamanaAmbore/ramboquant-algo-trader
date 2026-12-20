# /e2efix — Nightly unattended resolver for the failing-Playwright queue

Invoked headless (bypassPermissions) by stage 5 of the hygiene pipeline (`scripts/hygiene/run.sh`) or by the legacy
`scripts/nightly_e2e_runner.sh`, when the e2e queue is non-empty. Goal: leave the queue EMPTY by fixing specs or
app regressions, with real fixes only. The script owns the loop (max 3 rounds, ~4h wall time per night)
and re-verifies the queue after each round; one invocation of this command is ONE round.

## Mode (read first)

- **Hygiene mode** — env `HYGIENE_WORKTREE` is set (invoked by `scripts/hygiene/run.sh`, stage 5 `fix`): work ONLY inside
  `$HYGIENE_WORKTREE` (your cwd) on branch `$HYGIENE_BRANCH` (`hygiene/<date>`); commit there, never on `workshop`; the
  queue lives in `$HYGIENE_E2E_DIR/queue.json` (+ `<date>.json` beside it), not `.claude/.nightly-e2e/`. Do not create
  your own worktree/branch, do not cherry-pick onto `workshop`. `git push`, ssh, scp and rsync are blocked by the sandbox
  (`HYGIENE_NO_PUSH=1`); do not try to work around that. Never read or print `backend/config/secrets.yaml`.
  The operator merges the branch later with `scripts/hygiene/merge.sh <date>`.
- **Standalone mode** (`HYGIENE_WORKTREE` unset; the legacy `nightly_e2e_runner.sh`): exactly the original behaviour below
  (temp worktree + branch, land on `workshop` by pathspec, queue in `.claude/.nightly-e2e/`).

## Assertion-count guard (both modes)

A spec fix must not reduce the number of `expect(` calls or delete tests. After every spec commit run
`python3 scripts/hygiene/assertion_guard.py --base <commit before the fix> --head HEAD --worktree "$PWD"` and make it exit 0.
It fails when a spec's `expect(` count or test count drops, or the spec is deleted. A spec may be deleted ONLY as a genuine
duplicate of another spec: record `{"frontend/e2e/<spec>": "<why it is a duplicate of <other spec>>"}` in
`$HYGIENE_E2E_DIR/../<date>/justified_deletes.json` (standalone: `.claude/.nightly-e2e/justified_deletes.json`) before
committing the deletion. The pipeline re-runs the guard after your session and reverts any violating commit.

## Real app regressions

When a failing spec exposes a real app regression, fix the app AND add/extend a test for it, commit it separately, and list it
PROMINENTLY at the top of your final report as `APP REGRESSION: <spec> — <one line> — <commit>`.

## Hard rules

- NEVER delete, skip, `test.skip`, `fixme`, xfail, or loosen a spec to make it green. A spec is fixed
  (it was stale after an intentional change) or the app is fixed (it was a regression).
- NEVER `git stash`, `git reset`, `git checkout` (branch switch / file restore) in the shared working
  tree. Do all work in a dedicated worktree on a temp branch:
  `git worktree add -b e2efix/$(date +%Y%m%d)-rN "$TMPDIR/e2efix_wt" workshop`, symlink
  `frontend/node_modules`, copy `frontend/e2e/.auth` if present. Land finished fixes onto `workshop`
  with `git cherry-pick` / fast-forward from that worktree, commit by pathspec (`git commit -o <paths>`)
  when touching the shared tree. Remove the worktree and temp branch afterwards.
- NEVER push. NEVER touch `dev`, `main` or prod. No deploys.
- Specs must be deterministic: no `networkidle`, no `waitForTimeout`, no silent `test.skip` on missing
  data, no hardcoded `https://dev.ramboq.com`; mock EVERY API the spec depends on, including
  `/api/market/status` (and pin the clock when a test depends on market hours).
- Do not edit `frontend/e2e/smoke.list.txt` entries away; do not touch `hygiene-allowlist.json` except to
  shrink it.
- Follow the project test rules in CLAUDE.md (Browser tests, Deterministic execution).

## Steps

1. Read `.claude/.nightly-e2e/queue.json` (spec, first_seen, consecutive_nights) and the latest
   `.claude/.nightly-e2e/<date>.json` (first error line per spec). Work oldest-first
   (highest `consecutive_nights`).
2. For each queued spec: reproduce it ALONE 3 times on `chromium-desktop` and `mobile-portrait`
   against a private vite server (own port, own `VITE_CACHE_DIR`; never port 5174 or dev.ramboq.com):
   `PLAYWRIGHT_BASE_URL=http://localhost:<port> npx playwright test <spec> --project=chromium-desktop --project=mobile-portrait --workers=1`.
   A spec that passes all 3 solo runs is a load/ordering flake: harden it (explicit element waits,
   pinned data), do not just leave it.
3. Decide: spec-stale vs real app regression. Read `git log -S`/`git blame` for the code under test and
   the spec; compare the asserted behaviour to the CLAUDE.md invariants.
   - Spec-stale: fix the spec to assert the current intended behaviour, deterministic as above.
   - Real regression: fix the app AND add/extend the test that covers it. Before committing run the unit
     gates for the touched area first: frontend -> `cd frontend && npx vitest run` and
     `npx svelte-check --output machine`; backend -> `venv/bin/pytest backend/tests/<area> -q --tb=line`
     (broker layer: `backend/tests/broker/`). Respect the Critical math guards in CLAUDE.md; if a fix
     would change a P&L/NAV/close_price invariant, do NOT change it — leave the spec queued with a diagnosis.
4. Re-run the fixed spec on desktop + mobile-portrait until it passes 3 times in a row. Then run the
   spec-hygiene unit test (`npx vitest run src/lib/__tests__/e2eHygiene.test.js`).
5. Commit each fix separately (one defect per commit, `test(e2e): ...` or `fix(...): ...`), trailer
   `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`, onto `workshop` by pathspec.
6. Append a diagnosis for anything you could NOT resolve to `docs/audits/NIGHTLY_E2E_LOG.md`
   (spec, nights failing, spec-stale vs regression verdict, what was tried, the exact blocker) and commit that
   file by pathspec. Unresolved specs stay in the queue; never remove them from `queue.json` by hand
   (the script prunes the queue from a real re-run).
7. Report in one short block: specs fixed (commit hashes), specs still failing + one-line diagnosis.

## Notes

- Quiet, unattended, no per-step confirmation. Budget is enforced by the calling script (it kills this
  session at the wall-time cap); finish each fix fully (commit) before starting the next so a kill never
  leaves a half-applied change on `workshop`.
