# /e2efix — Nightly unattended resolver for the failing-Playwright queue

Invoked by `scripts/nightly_e2e_runner.sh` (headless, bypassPermissions) after the 03:00 IST full-suite
run when `.claude/.nightly-e2e/queue.json` is non-empty. Goal: leave the queue EMPTY by fixing specs or
app regressions, with real fixes only. The script owns the loop (max 3 rounds, ~4h wall time per night)
and re-verifies the queue after each round; one invocation of this command is ONE round.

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
