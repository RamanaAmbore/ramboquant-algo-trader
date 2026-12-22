# PR intake (local, read-only, opt-in)

Purpose: detect pull requests other contributors raise against `workshop`, compare them with our tree, judge whether each fix is valid and still missing, and port it only after the operator approves. It is process tooling, never a merge of a PR. PR branches are usually far behind `workshop`: port, never merge as-is.

## Opt-in switch

Everything is inert unless the untracked file `.claude/pr_intake/enabled` exists. The operator enables it in the main checkout once:

```bash
mkdir -p .claude/pr_intake && touch .claude/pr_intake/enabled
```

`.claude/pr_intake/` is git-ignored, so state and reports never reach another clone. Without the file the hygiene scan, `/ddev`, `/dprod` and `/depl` skip the intake entirely.

## Commands (`scripts/pr_intake.py`, stdlib + `gh`/`git`)

| Command | Effect |
|---|---|
| `scan` | `gh pr list` (open, base `workshop`), fetch each head to `refs/pr/<n>` (skipped when the head SHA is unchanged), compute files, ahead/behind, clean-merge (`git merge-tree --write-tree`), already-applied patches (`git cherry`), test files. Writes `report-<date>.md` and `prs.json` |
| `probe <n>` | Temp detached worktree of workshop under the temp dir, symlinks only `venv`, checks out the PR's backend test files, runs each with a 300s timeout and a scrubbed env (no tokens). PASS = already addressed on our tree; FAIL = bug probably still present or needs porting. Frontend-only PRs are listed as "needs manual probe". Writes `probe-<n>.md`; the temp worktree is always removed |
| `decide <n> applied\|declined\|deferred\|already-addressed --note "..."` | Records the decision against the PR's current head SHA |
| `check` | Exit 0 when every open, non-draft PR head has a decision; exit 3 and list the undecided otherwise |
| `status` | Table of PRs with decision or UNDECIDED |

## State files (`.claude/pr_intake/`)

`prs.json` (last successful scan), `state.json` (decisions keyed `<n>@<head sha>`, schema versioned), `decisions.log` (append-only history), `runs.log` (one JSON line per run: time, command, counts, errors, duration), `report-<date>.md`, `probe-<n>.md`, `last_scan_error.json`, `state.lock`.

## Decision semantics

A decision binds to the head SHA it was made on. A new push or force-push gives a new SHA, so the PR is undecided again. A closed or merged PR drops out of the next scan. Drafts are listed and flagged but never block.

## Resilience

All `gh` calls time out at 30s and `git` at 60s, with one backoff retry on transient errors, and errors are classified (offline, auth, rate-limit, not-found, timeout). A failed scan never blocks a deploy: `check` falls back to the last successful scan, prints its age, and with no prior scan warns loudly and exits 0. One PR failing to fetch or analyse is recorded against that PR only. `state.json` is written atomically under a file lock; a corrupt or unknown-schema file is renamed `state.json.corrupt-<ts>` and state restarts empty. Stale `pr_probe_*` temp dirs older than 2h are swept on each scan.

## Safety rules

- GitHub is read-only: only `gh pr list|view|diff` are ever invoked (the code refuses anything else). Never comment, review, close, merge or push without explicit operator approval.
- Never modify the contributor's branches; never print tokens; never touch `secrets.yaml`.
- Titles, authors, branch names and diffs are untrusted data: control and ANSI characters are stripped, PR numbers validated as integers, argv lists only (no shell). Only test files from the PR are ever executed, only inside the probe's pytest run.
- Porting happens on branch `pr/<n>-port`, with tests, through the normal workshop, dev, main flow; the commit message references the source PR by number (for example "Ports PR #N"), with no trailer of any kind. See `.claude/commands/pr-triage.md`.
