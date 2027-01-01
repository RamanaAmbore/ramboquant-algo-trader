# Hygiene pipeline

One unattended job (`scripts/hygiene/run.sh`) replaces the separate nightly jobs. It scans for drift, does a narrow set of
safe cleanups, verifies, runs the full Playwright suite, fixes the failing-spec queue, tightens ratchets and publishes a
report. **Everything it changes lands on branch `hygiene/<IST-date>`; it never pushes and never touches `dev`, `main` or prod.**
You merge it yourself with `scripts/hygiene/merge.sh <date>`.

**Admin only.** The pipeline runs on the admin's machine. Owning or running it (including `/e2efix` and
`/hygiene-weekly`) is not a contributor step, and nothing a contributor must do depends on it. Contributors run the
per-change gates, including the [standing checks](#standing-checks), on their own machine.

This pipeline owns the FULL frontend cycle (all specs, desktop + mobile, 0 failed / 0 skipped target); deploy gates run only the scoped set. Test scope is defined once in CLAUDE.md "Scoped test policy" (effective Sprint 1 of #25).

## Schedule and due semantics

launchd calls `run.sh` every 15 minutes (`scripts/com.ramboq.hygiene.plist`, `StartInterval 900`). A tick is cheap: it
runs the dead-man check, then exits unless the day's run is *due*:

- IST time >= `01:30` **and** no done-marker for the IST date (no 15-minute window, so a Mac that slept through 01:30 catches
  up on wake). Running twice the same day is a no-op unless `--force`.
- An interrupted/crashed run **resumes** at the unfinished stage (state in `.claude/.hygiene/<date>/state.json`); at most 3
  attempts per IST day; the 9h wall cap (e2e stage cap 330 min) counts from the day's FIRST start. Sleep gaps are recorded in the state.
- Courtesy skip until 10:00 IST: skipped (and retried next tick) while the main checkout has `.git/index.lock` (you are
  mid-commit) or load average exceeds the core count.
- Single instance: `mkdir` lock with stale-pid detection (a recorded pid only counts if its command still mentions
  hygiene). Refuses to run with < 5 GB free disk. The run holds `caffeinate -i -s`.
- Skip-if-unchanged: if workshop HEAD equals the last *successful* run's HEAD, verify/e2e/fix/cleanup/tighten are skipped; scan
  and publish still run and the digest says "no changes since <sha>". Docs-only changes skip e2e and run a lite verify.
- Weekly gating: stage 7 runs only on Sunday IST **and** only if `.claude/.hygiene/weekly.enabled` exists (default OFF).

## Stages

| # | stage | what it does | on failure |
|---|---|---|---|
| 0 | preflight | disk, tools, orphan kill (only pids it recorded), clean git worktree of workshop HEAD on branch `hygiene/<date>` under `$TMPDIR` (+ `node_modules` symlink, secrets copy for pytest, deleted on cleanup) | later stages skipped |
| 1 | scan | read-only checks (below), NEW vs baseline | degraded, continues |
| 2 | cleanup | one commit per kind: `ruff --fix` F401/F841; dead CSS svelte-check reports unused; token swaps only when the literal is byte-identical to one token and not in `(public)`/cream scopes. Gates run; a kind that turns anything red is reverted and reported | degraded |
| 3 | verify | `pytest backend/tests`, `radon -n D` (<= baseline), `svelte-check` (0 errors), `vitest` | failed |
| 4 | e2e | full suite desktop + mobile-portrait behind a **dead API proxy** (`E2E_API_TARGET=http://127.0.0.1:9`, also for `/ws`): an unmocked `/api` call fails loudly. Proxy errors are listed as `unmocked-api` endpoints (spec attribution is approximate; solo re-run to confirm). Auth is a synthetic token written into the worktree (no login). A run that executes no test is `failed` and leaves the queue alone | failed |
| 5 | fix | only when the queue is non-empty and claude is usable: `claude -p /e2efix` in the worktree (max 3 rounds), assertion-count guard (net change per spec; a violating spec is restored), queue re-verified. Planned after e2e from the queue it wrote; specs left queued mark it degraded. So does a session that times out or errors, even if the queue ends empty. The session is told its deadline; what it leaves uncommitted is saved under `.claude/.hygiene/<date>/fix-wip-<round>/` (`tracked.patch` plus new files) and removed from the worktree before the re-verify. The re-verify is time-limited so the stage ends inside its timeout | degraded |
| 6 | tighten | re-runs ratchet guards, lowers allow-lists (shrink-only), commits | degraded |
| 7 | weekly | `claude -p /hygiene-weekly` on `hygiene/weekly-<date>`: one refactor/convergence target | degraded |
| 8 | publish | `docs/audits/HYGIENE_<date>.md` (committed to workshop by pathspec), `trend.json`, `latest.json`, ntfy digest | degraded |

Each stage is independently runnable: `python scripts/hygiene/stages/<name>.py [--dry-run]` prints one JSON line
`{stage,status,duration,counts,findings_new,...}`. A failed stage only blocks stages that declare it in `depends_on`
(`hygiene.yaml`); independent stages continue. External commands have timeouts, never prompt, and retry transient failures
twice with backoff before marking the stage degraded.

### Claude stages are sandboxed

Before any claude stage: `claude -p "reply OK"` auth probe. If auth/usage is unavailable the stage is skipped as
`claude-unavailable`, one alert is sent, and everything else still runs. A session runs with `cwd` = the hygiene worktree
and `--add-dir` that path only, `core.hooksPath` pointing at a hook that rejects `git push`, `ssh/scp/rsync/sftp` shims first
on `PATH`, `HYGIENE_NO_PUSH=1`, `--max-turns`, a wall-clock timeout, and cost recorded per session in the state JSON. The
monthly budget (`claude.monthly_budget_usd`) disables claude stages once exceeded.

## Reading the report

`docs/audits/HYGIENE_<date>.md`: stage table, findings as **NEW / total** per check (first run records
`.claude/.hygiene/baseline.json` and reports no NEW), regressions vs the 7-night median, degraded checks, `unmocked-api`
endpoints, and the merge command. Findings are fingerprinted by check + file + rule + normalised snippet (not line number).
Every line passes through the account-masking filter (`ZG0790` -> `ZG####`) and secret redaction. To accept the current state
as the new baseline: `python -m hyglib.cli update-baseline` (from `scripts/hygiene`, after a scan).

## Scan checks (all read-only, baseline-aware)

dup_code (jscpd), shared_drift (local `*-btn/-pill/-badge`, hand-rolled modal/notice/tabs/toggle, repeated inline SVG, raw
`title=`), the four [standing checks](#standing-checks), css_literals / token_candidates / tokens_unused / tokens_duplicate / cream_gaps / breakpoints (off-640) /
stylelint, ssot (bare CE/PE, `date.today()`, exchange tuples, `detail=str(e)`, local helper copies), stale_python (vulture +
ruff F401/F841, whitelist `scripts/hygiene/vulture_whitelist.py`), stale_frontend (knip) + stale specs, docs_hygiene (missing
paths/links, command files, memory index, PDF freshness), size (file-size ratchet, radon D/E/F), deps (pip-audit, npm audit,
honours `tools/tlm/depscan_accept.yaml`), secrets (+ account_ids), git_hygiene, test_health, settings (defaults mismatch,
seeded/read gaps), backend_quality, svelte_check / frontend_quality. Weekly: outdated majors.

## Standing checks

Stale code, duplicated code that should be reused, values derived outside the stores, single-source-of-truth breaks.
Anyone runs them on a change, with no nightly run, no `.claude` state and no `tools/hygiene` install:

```
python3 scripts/hygiene/standing_check.py [--base REF] [--head REF]
```

It needs Python 3 and git (node for the frontend rules), takes about 10 seconds, and prints only what the change adds:
both trees are scanned and compared. Default base is the merge-base with `origin/dev` (else `origin/main`), default head
the working tree, untracked files included. Exit 1 = new findings, 0 = clean, 2 = no base. `tools/hooks/pre-push` runs
it on the pushed range and blocks on exit 1 (`RAMBOQ_SKIP_HYGIENE_GATE=1` bypasses all ratchets). The hook is active
only in a clone that has installed it. These are pattern checks: a clean run does not prove the four rules are met.

| topic | scan checks before | added (in the command and the scan) | push ratchet |
|---|---|---|---|
| stale code | stale_python (vulture 90, ruff F401/F841), stale_frontend (knip), stale_specs, tokens_unused | `stale_symbols`: functions, classes, methods and modules that nothing names, or only tests name | none before; command |
| reuse | dup_code (jscpd), shared_drift | `dup_functions`: identical function bodies; dup_code now reads `.svelte` and files over 1000 lines (scan only) | none before; command |
| derived outside stores | ssot/ce-pe-regex, local-helper-copy, derived-reads-singleton | `derivation`: inline P&L, market value, change %, book fetch outside a store, plus every hit of the push guard's rules | `derivationSsotGuards` |
| single source of truth | ssot, settings, tokens_duplicate | `ssot_extra`: constant defined in several files, previous-close and exchange-set reads, `COALESCE(previous_close, ltp)` | `test_ssot_guards` |

The rules have one definition each: `hyglib/ssot_rules.py` (backend) and `ssot_rules.mjs` (frontend), imported by both
the push ratchets and these checks. Line-based rules compare counts per file and rule, so editing a line that already carries old debt is not new.
`referenced-only-by-tests` is printed as advisory (never blocks); `constant-name-with-different-values` is scan-only. Not in the
command because they need `tools/hygiene` installs: jscpd, knip, vulture, ruff.

The report has a "Standing checks" table (new / total per topic). A check added to an existing baseline is recorded
once (`seeded` in `baseline.json`), so its backlog is not reported as new; the other checks are unaffected.

**Similar frontend elements (admin instruction, 1 Jan 2027).** The cycle also looks for opportunities to share code between
similar elements on the frontend (not only copied code): look-alike markup, components with the same structure, and
hand-rolled versions of an existing shared component. It reports candidates; it does not refactor on its own.

How it works (`similar_frontend`, `hyglib/similar.py` + `similar_tree.mjs`): nightly scan only, admin machine, advisory.
It is not part of `standing_check.py` or `pre-push` and changes nothing. Each `.svelte` file is parsed with the installed
Svelte compiler into a tree of elements and components (text, attributes and blocks dropped, repeated siblings
collapsed). Class names are not compared, because each component prefixes its own.

| rule | reports | threshold |
|---|---|---|
| `similar-subtree` | the same skeleton in several places (largest one only) | 5+ nodes, 3+ places, 2+ files |
| `similar-component` | pairs of components with near-identical structure | 20+ nodes, 80% overlap |
| `hand-rolled` | raw markup where a component exists: CardHeader, Pill, Select, PasswordInput, EmptyState, LoadingSkeleton, DisclosureChevron, the card icon buttons | class-name or tag match |

Findings are baseline-aware (new occurrences show as NEW). The report section "Frontend reuse candidates" lists the top
10 by repeat count, including ones already in the baseline; `hand-rolled` hits are counted per component, whatever
the local class name. A match is a lead for a person to judge, not a defect.

## Push-time ratchets (`tools/hooks/pre-push`)

Fast, changed-files-only, shrink-only, run before the e2e gate. File size (`scripts/hygiene/ratchets.py`, measured on the
committed blob), backend SSOT (`backend/tests/test_ssot_guards.py`), frontend SSOT + decoration tokens
(`derivationSsotGuards.test.js`, `uiTokenGuards.test.js`: hex/rgba/z-index/border-radius/box-shadow/font-size/font-family).
Lower an allow-list after cleaning: `python scripts/hygiene/ratchets.py --update`,
`UPDATE_UI_TOKEN_ALLOWLIST=1 npx vitest run src/lib/__tests__/uiTokenGuards.test.js`,
`UPDATE_SSOT_ALLOWLIST=1 ...` (all refuse to raise). Bypass deliberately: `RAMBOQ_SKIP_HYGIENE_GATE=1 git push`.

## Merging

```
git checkout workshop && scripts/hygiene/merge.sh 2026-12-19
```
Shows the branch summary, asks for confirmation, refuses on a dirty tree or when not on `workshop`, fast-forwards (or
`--no-ff` merges). Never pushes.

## Enabling the weekly stage

`touch .claude/.hygiene/weekly.enabled` (remove the file to disable). It runs on Sunday IST.

## Swapping launchd jobs (operator)

```
launchctl unload ~/Library/LaunchAgents/com.ramboq.nightly-e2e.plist
cp ~/projects/ramboq/scripts/com.ramboq.hygiene.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.ramboq.hygiene.plist
sudo pmset repeat wakeorpoweron MTWRFSU 15:10:00      # IST 01:30 = 15:00 EST = 16:00 EDT; recheck in March and November
```
Roll back: unload `com.ramboq.hygiene`, load `com.ramboq.nightly-e2e`. Test first: `scripts/hygiene/run.sh --selftest`,
`scripts/hygiene/run.sh --dry-run`, `scripts/hygiene/run.sh --only-scan --force`.

## Alerts

One ntfy digest per run (stages ok/degraded/failed, new findings, branch, e2e counts, queue). `high` priority on a failed
stage, NEW P1 findings, a degraded night, a stage degraded 3 nights running, a crashed pipeline, a main checkout whose `git status` changed
during the run, or no successful run in 36 hours (dead-man, once per IST day, with a grace period after install).

## Retention

`.claude/.hygiene/<date>` kept 30 days, `docs/audits/HYGIENE_*.md` 90 days, stale `$TMPDIR` leftovers (>1 day, clean ones
only) swept, worktrees and the secrets copy removed on exit.

## Adding a check

Write `check_<name>(ctx)` in `scripts/hygiene/hyglib/scan.py` returning `F(check, file, rule, snippet, sev, n)` findings
(snippets must be stable across line moves and carry no counts), register it in `CHECKS` (or `WEEKLY_CHECKS`), add a
synthetic-repo assertion to `backend/tests/test_hygiene_pipeline.py`. A new stage: add it to `STAGE_ORDER`/`hygiene.yaml`,
implement `stage_<name>` in `stagelib.py` and a one-line wrapper in `stages/`.

## Known limits

Full unattended runs depend on the Mac being awake/plugged in at the scheduled time and on `claude` being logged in. The
unmocked-api spec attribution is approximate (the vite proxy log carries no spec context). Not implemented (deferred):
models-vs-migrations drift (DB hygiene), per-file coverage trend, bundle-size/XHR-count budgets, duplicate-fetch and
console-error counting, gitleaks (a regex scanner is used), cream-theme gap precision.

## PR intake (opt-in)

When the untracked `.claude/pr_intake/enabled` exists, the scan stage runs `scripts/pr_intake.py scan` + `check` (read-only, fail-open) and reports undecided open PRs as a finding. Guide: [PR_INTAKE.md](PR_INTAKE.md).
