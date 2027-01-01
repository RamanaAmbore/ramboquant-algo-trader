# Issue, PR and board workflow

One lifecycle for the admin (repo owner) and for contributors. Every issue is on the project board; assignee, board status, review state and resolution are kept current at each step.

## Fields
- **Assignee**: the person doing the work.
- **Board status**: Todo, In Progress, Done.
- **Layer label**: `layer:frontend`, `layer:backend`, `layer:broker` or `layer:scripts`.
- **Review label**: `review:pending` (PR open), `review:approved`, `review:changes-requested`.
- **Resolution label** (when closed): `resolution:fixed`, `resolution:wontfix`, `resolution:duplicate`, `resolution:not-reproducible`.

## Steps
1. **Filed**: on the board as Todo, no assignee, with a layer label.
2. **Taken**: the person starting work assigns themselves and moves the card to In Progress. Pick only unassigned issues; never take one assigned to someone else.
3. **PR opened** (contributor): body says `Fixes #N` with the cause, the change, the tests run and anything not run. Add a test for the change, and run `python3 scripts/hygiene/standing_check.py` (no new findings). The issue gets `review:pending` and a comment linking the PR; the card stays In Progress.
4. **Review** (admin): the admin validates the claim on the current code with a failing test, ports the fix, and ships it in a deploy. A fix that does not reproduce or is wrong gets a comment and `review:changes-requested` (or a resolution label) and ships nothing.
5. **Deployed**: the issue gets a comment with the commit and the dev or prod state. After the prod check the admin thanks the contributor on the PR and closes it without merging, sets `resolution:fixed`, moves the card to Done and closes the issue.

Only the admin closes issues, after review and deployment. A contributor does not close an issue or move a card to Done.

The nightly hygiene pipeline ([HYGIENE_PIPELINE.md](HYGIENE_PIPELINE.md)) runs only on the admin's machine; no contributor step depends on it. Full suite, coverage and full browser runs are the admin's job after merge.

## Traceability record (every issue keeps it)
An issue's history alone must answer what happened, why, who, and where it is live.

- **New issue** (template `.github/ISSUE_TEMPLATE/bug_or_change.md`): what happens, expected, steps, evidence, scope. Labels: type, layer, priority, `source:*`, `needs-triage`.
- **Taken**: a comment "Taken by <assignee>" is not needed; the assignee and the In Progress card are the record. A change of plan is a comment.
- **PR** (template `.github/pull_request_template.md`): `Fixes #N`, cause, change, tests with pass counts, traceability.
- **Review**: a comment with the verdict (approved, changes requested, not reproducible, duplicate), what was validated on current code, and any difference from the PR.
- **Resolution record** (one comment, posted at close, never edited away): commits (short hashes), files or modules changed, tests added with their names and pass counts, PR number if any, contributor credit, reviewer, deploy state per environment (dev and prod with the deployed commit and date), and the resolution label. Follow-ups are new issues linked here, not silent extra work.
- **Labels at close**: `reviewed`, `review:approved`, `resolution:*`, `deployed:prod` (or `deployed:dev` if only on dev).
- **Tracking issues** carry a checklist; each ticked line names the commit and the environment.

Other labels: priority `priority:p0` (money path or blocks the operator), `p1`, `p2`; intake `needs-triage`, `needs-info`, `blocked`, `needs-operator-decision`; release `deployed:dev`, `deployed:prod`; origin `source:contributor`, `source:audit`, `source:hygiene`; process-only `process`, `claude`.

## Calls taken on the admin's behalf
Standing rule: a question to the admin that stays unanswered is not a reason to wait. The call is taken, implemented and documented as below. It never overrides a blocked action (a prod push needs the admin's "deploy", server and secret edits stay manual).

When a decision is delegated and an issue is decided without the admin, the issue gets a comment titled "Assumptions behind the call taken on the admin's behalf" that lists each assumption, what was not verified, and what would change the call. It carries the labels `decision-by-claude` and `needs-admin-review`, even if the issue is closed. The admin reviews them later with `gh issue list --state all --label needs-admin-review` and removes `needs-admin-review` once reviewed (and amends the call if needed).

## Every change maps to an issue
Before a requested change is made, find the related issue (open or closed, `gh issue list --state all --search`). The fix, commit and tests go on that issue as a comment (reopen it if the behaviour changed or regressed); a new issue is created only when nothing relates. Sub-issues of a tracking issue (#25, #36, #41, #56) are updated the same way, and the parent closes when all its sub-issues are closed.

## Close when nothing is pending
After each deploy, list the open issues and close every one with no action left (resolution record, labels, board Done). An issue that waits on the admin, an outside condition (quota, market open) or a scheduled check (the nightly run) stays open and its last comment names what it waits for.

## Major features (standing, admin 2026-12-26)
A change is a **major feature** when it spans several modules or steps, touches live orders or another strict-mode area (order, chase, P&L, NAV, position, margin), changes an agent, or the admin names it one. Small fixes stay on `workshop`.

1. **Issue**: the tracking issue (existing one, else new) gets the label `feature`; sub-issues carry the gaps.
2. **Branch**: cut `feature/<slug>` from `workshop` before any code. Its FIRST commit is the feature brief `docs/features/<slug>.md`: goal, scope and out of scope, behaviour (timeline or flow tables), design (modules reused, new tokens, DSL, settings), risks and audit findings each with its resolution, test plan, rollout and rollback, and the calls taken on the admin's behalf.
3. **Resolve first**: every open design question and audit finding is settled in the brief (call taken and documented if unanswered) before implementation starts. The audit runs against the brief, not only the code.
4. **Implement on the branch**: one commit per step, each with its own test; scoped gates per the Scoped test policy.
5. **Ship**: merge the branch into `workshop` (`--no-ff`), then the normal workshop, dev, main flow with its verifies. After the prod verify: update the brief to the as-built state, post the resolution record on the issue, delete the branch (local and remote), keep the brief.
6. **Never** push a feature branch to dev or main directly; the three-branch sync invariant is unchanged.
First feature run through this process: expiry close cycles (#110).
