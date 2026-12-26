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
3. **PR opened** (contributor): body says `Fixes #N` with the cause, the change, the tests run and anything not run. Add a test for the change. The issue gets `review:pending` and a comment linking the PR; the card stays In Progress.
4. **Review** (admin): the admin validates the claim on the current code with a failing test, ports the fix, and ships it in a deploy. A fix that does not reproduce or is wrong gets a comment and `review:changes-requested` (or a resolution label) and ships nothing.
5. **Deployed**: the issue gets a comment with the commit and the dev or prod state. After the prod check the admin thanks the contributor on the PR and closes it without merging, sets `resolution:fixed`, moves the card to Done and closes the issue.

Only the admin closes issues, after review and deployment. A contributor does not close an issue or move a card to Done.
