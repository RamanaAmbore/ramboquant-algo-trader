---
allowed-tools: Bash, Read, Grep, Glob
---

# /issue-take <n> — take an issue (any user)

Rules and fields: `docs/guides/ISSUE_WORKFLOW.md`. Run as the signed-in GitHub user (`gh api user -q .login`).

1. `gh issue view <n> --json state,assignees,labels,title,body`. Stop if closed or assigned to someone else.
2. Make sure it is on the board: `gh project item-add 3 --owner RamanaAmbore --url <issue url>` (a no-op when present).
3. `gh issue edit <n> --add-assignee <me> --remove-label needs-triage`, then set the card to In Progress (`gh project item-edit` with the Status field and the In Progress option from `gh project field-list 3 --owner RamanaAmbore`).
4. Implement on a branch with a test for the change. Open the PR from the template with `Fixes #<n>`, cause, change, tests and pass counts.
5. After the PR opens: `gh issue edit <n> --add-label review:pending` and comment the PR link. A contributor never closes the issue or moves it to Done.
