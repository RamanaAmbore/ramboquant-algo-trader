# /hygiene-weekly — one refactor / convergence target per week (unattended)

Invoked by stage 7 of the hygiene pipeline (`scripts/hygiene/run.sh`) ONLY on Sunday IST and only when
`.claude/.hygiene/weekly.enabled` exists. cwd is a dedicated git worktree on branch `hygiene/weekly-<date>`
(`HYGIENE_WORKTREE`, `HYGIENE_BRANCH`). `git push`, ssh, scp, rsync are blocked; never read `backend/config/secrets.yaml`.

## Pick exactly ONE target (smallest safe win first)

1. Read the newest `docs/audits/HYGIENE_*.md` and `.claude/.hygiene/<date>/findings.json` (masked; never print raw broker accounts).
2. Choose ONE of: (a) a radon D/E/F hotspot (`radon cc backend/ -s -n D`); (b) one shared-component convergence family
   (local `*-btn/-pill/-badge` classes -> `.algo-btn`/`Pill`; hand-rolled modal -> `ModalShell`; notice -> `Notice`;
   tabs -> `AlgoTabs`; toggle -> `Switch`; raw `title=` -> `InfoHint`); (c) one SSOT offender family from the allow-lists
   (`backend/tests/ssot_guards.allowlist.json`, `frontend/src/lib/__tests__/data/ssotPatterns.allowlist.json`).
3. Do NOT touch the Critical math guards in CLAUDE.md (close_price/ltp, holdings P&L split), the public/cream routes
   (`(public)`, `.pub-viewport`), or anything under `backend/brokers/` conn-service wire formats.

## Rules

- No behaviour change. One commit per logical step; trailer `Co-Authored-By: Claude Sonnet 5.5 <noreply@anthropic.com>`.
- Pair every changed source file with a test change per the CLAUDE.md Test Coverage Rules (new specs OPEN the page with mocked APIs).
- Before finishing: `venv/bin/pytest backend/tests/ -q --tb=line`, `venv/bin/python -m radon cc backend/ -s -n D`,
  `cd frontend && npx svelte-check --output machine && npx vitest run`, and `npm run test:e2e:affected` (E2E_API_TARGET is
  already a dead port in the pipeline: mock every API). Lower the touched allow-list counts (shrink-only) in the same commit.
- If anything is red and you cannot fix it, revert your commits and write the reason to `docs/audits/HYGIENE_WEEKLY_NOTE.md`.
- Final report: target chosen, why, files changed, before/after numbers, test results.
