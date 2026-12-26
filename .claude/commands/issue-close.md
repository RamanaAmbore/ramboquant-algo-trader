---
allowed-tools: Bash, Read, Grep, Glob
---

# /issue-close <n> — admin review and close (repo owner only)

Rules: `docs/guides/ISSUE_WORKFLOW.md`. Only the admin login runs this. Skip if the signed-in user is not the repo owner.

1. Review: for an issue with a PR, validate the claim on CURRENT code with a failing test, port by hand (never merge or run PR code), ship it in the admin's deploy. Not reproducible or wrong: comment, add `review:changes-requested` (or `resolution:not-reproducible` / `wontfix`), stop.
2. After the prod verify (`scripts/deploy_check.py verify prod <sha>`), post ONE resolution record comment: cause, fix and files, commits, tests with names and pass counts, PR number and contributor credit, reviewer, deploy state (dev and prod commit and date).
3. Labels: `reviewed`, `review:approved`, `resolution:fixed` (or another resolution), `deployed:prod`; remove `review:pending`, `needs-triage`.
4. PR: thank-you comment (what we did, no username, no trailer), close without merging.
5. Card to Done, then `gh issue close <n>`. Tracking issues stay open until every checklist line is done.
