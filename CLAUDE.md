# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

---

## Development Commands

**Backend tests** (requires `venv/`):
```bash
venv/bin/pytest backend/tests/ -q --tb=line          # all tests
venv/bin/pytest backend/tests/test_X.py -v           # single file
venv/bin/pytest backend/tests/broker/ -q --tb=line   # broker-layer only
```
Set `PYTEST_RUNNING=1` (conftest does this automatically). Do NOT run with `RAMBOQ_USE_CONN_SERVICE=1` unless the conn service is running.

**Frontend type check** (canonical gate before push):
```bash
cd frontend && npx svelte-check --output machine 2>&1
```

**Frontend dev server** (local only — prod/dev deploy via webhook):
```bash
cd frontend && npm run dev    # vite dev server
cd frontend && npm run build  # production build
```

**E2e tests** (targets dev.ramboq.com or localhost):
```bash
cd frontend && npx playwright test
cd frontend && npx playwright test --ui   # interactive
```

**Complexity gate** (blocks push if D/E/F grade):
```bash
venv/bin/python -m radon cc backend/ -s -n D
```

---

# RamboQuant Project Reference

Sprint diaries + completed-slice history live in [CLAUDE_HISTORY.md](CLAUDE_HISTORY.md).

**Docs layout** — all markdown except CLAUDE.md / CLAUDE_HISTORY.md / README.md lives under `docs/`:

| Path | Contents |
|---|---|
| `docs/specs/` | Feature behavioral contracts — PULSE_SPEC, BROKER_SPEC, NAVSTRIP_SPEC |
| `docs/guides/` | Operator guides — USER_GUIDE, ADMIN_GUIDE, AGENTS_GUIDE, LAB_MCP_GUIDE, SIMULATOR_GUIDE |
| `docs/audits/` | Point-in-time audit snapshots — AUDIT_DEAD_CODE, AUDIT_PERF, AUDIT_UI |
| `docs/DESIGN_GUIDE.md` | Complete architecture + design reference (source for PDF) |
| `docs/MIGRATION.md` | DB migration history |
| `docs/deployment.md` | Server / infra ops runbook |
| `docs/reference/` | Per-topic engineering detail split out of CLAUDE.md (see Reference index below) |

Spec files are **not** auto-loaded — read them explicitly when working on or testing the relevant surface.

---

Agent definitions: `~/.claude/agents/{broker,backend,frontend}.md` (Layers 1-3).

## Multi-agent coordination (read first)

Specialized subagents in `~/.claude/agents/` dispatched in parallel by default:

| Agent | Layer | Use | Model |
|---|---|---|---|
| `broker` | Layer 1 | `backend/brokers/` — connections, ticker, service, adapters, resilience | claude-sonnet |
| `backend` | Layer 2 | `backend/api/` — routes, models, background, persistence, algo engine | claude-sonnet |
| `frontend` | Layer 3 | `frontend/` — SvelteKit, Svelte 5, ag-Grid | claude-sonnet |
| `backend-test` | Layer 1+2 | pytest + pytest-asyncio — broker + API tests | haiku |
| `playwright` | Layer 3 | Playwright e2e — browser flows, mobile viewport | haiku |
| `audit` | All | Read-only defect review — no writes | opus |
| `doc` | All | CLAUDE.md / docs/guides/ / docs/specs/ | haiku |

**Parallel by default** — independent sub-tasks fire together. Sequence only when 
one output feeds another or when audit finds defects.

## Test Coverage Rules (Hard Gates — No Exceptions)

Every code change must be paired with a test that covers the changed lines. This applies to every file in every commit — no waiver for "small" changes, refactors, or one-liners.

**Per-file test location map:**
| Changed file | Required test |
|---|---|
| `backend/brokers/*.py` | `backend/tests/broker/test_*.py` |
| `backend/api/**/*.py` | `backend/tests/test_*.py` |
| `frontend/src/lib/data/*.js` | `frontend/src/lib/__tests__/data/*.test.js` (Vitest) |
| `frontend/src/lib/*.js` or `*.svelte` | `frontend/e2e/*.spec.js` (Playwright) |

**Coverage thresholds (the admin's check after merge, not a contributor step or per release):** `backend/brokers/` >= 80%, `backend/api/` >= 45% (full suite + `--cov`); a miss is queued for `/tprep`, it does not block a release.

**Browser tests and deterministic execution:** the push gate blocks only on NEW failures (pass at base, fail on the change) plus strict mode (`order|pnl|nav|position|chase|margin` paths and newly added specs: any red blocks). Failing specs are fixed, never skipped, xfailed or deleted. Mechanics (`npm run test:e2e:affected`, retries, base comparison, `.claude/last_e2e_run.json`, hygiene stage 4, banned patterns): [docs/reference/testing-gates.md](docs/reference/testing-gates.md).

**Scoped test policy (operator, 2026-12-24; effective from Sprint 1 of #25 — the release in flight at that date finishes under the rules above and below as written).** This is the one authoritative statement; every other file points here.
1. **Backend change set (highly selective, 2026-12-26):** run ONLY what the change owns: `venv/bin/python scripts/affected_pytest.py --base origin/dev --run` (changed/new tests plus every test that imports a changed module), radon on the changed files, and the ratchets. No full pytest and no coverage run per release; both are the admin's job after merge, and contributors run only the per-change gates. A changed source file that no test imports needs its paired test written first. Broker changes select from `backend/tests/broker/` the same way.
2. **Frontend change set (highly selective):** svelte-check, Vitest for the related files, and ONLY the Playwright specs that mention or import the changed component (`E2E_SELECT=text` is the default), new/changed specs, plus the small fixed essential list (`frontend/e2e/smoke.list.txt`, kept small). The route import graph is NOT used per release (`E2E_SELECT=graph` is for the admin's nightly or on request). A change to a SHARED file (`app.css`, `stores.js`, `ws.js`, CardHeader/CardControls, other shared chrome or tokens) never fans out: essential list plus the specs of the pages touched in the same change set. The FULL cycle (all specs, desktop + mobile-portrait, 0-failed/0-skipped) is the admin's job after merge (nightly hygiene) and never blocks a deploy; contributors run only the per-change gates.
3. **Bunch frontend changes:** frontend commits accumulate on `workshop` and ship as ONE frontend release per sprint (or per agreed batch). Backend-only commits ship independently as soon as the backend gates pass. A mixed set is split: merge the backend commit hashes to `dev` first so an urgent backend fix never waits for the frontend gate. Hotfix exception: a frontend defect that blocks the operator may ship alone with its own scoped gate.
4. **Unchanged:** strict mode (specs affected by `order|pnl|nav|position|chase|margin` paths, and specs added by the change, block on any red); never skip, xfail or delete a spec; new or changed UI behaviour needs a spec that opens the page with mocked APIs; every code change keeps its paired test; the admin's nightly target stays 0 failed / 0 skipped.
5. **Tooling (done 2026-12-26):** `run-affected.mjs` defaults to text selection and `scripts/affected_pytest.py` selects backend tests; `/ddev`, `/dprod` and `/depl` run those. If a release still takes long, the selection is too wide: narrow it, do not hand-run more.

**Enforcement:** `/impl` self-audit (Step 4) diffs every changed source file and requires a corresponding test change. If missing, a test agent is dispatched before commit. `/ddev` runs `coverage report --fail-under` gates. Neither step can be skipped.

## Bug Fix Workflow (Self-Audit Required)

After implementing any bug fix:
1. Run a self-audit pass — check for structurally unreachable code, overwritten state, SSOT consistency.
2. For any P&L / NavStrip / market-data fix: grep all consumers (derivatives, dashboard, NavStrip, MarketPulse) and verify the fix propagates to every one of them — not just the primary page.
3. Check `git diff --name-only HEAD` — every changed source file must have a corresponding test change in the same commit. If any are missing, dispatch a test agent before committing.
4. Only commit after the self-audit passes.

## Every change, by everyone

- No stale code: remove what your change leaves unused.
- Reuse an existing helper before writing a new one.
- Components read derived values from the stores; they do not recompute them.
- One source of truth per value and per name.

Before a PR or push run `python3 scripts/hygiene/standing_check.py` (no new findings). It needs Python 3 and git (node for frontend rules).

## Default Workflow

Four-step pipeline for any non-trivial change:

```
plan mode  →  /impl        →  /ddev              →  /dprod (on request)
(agree)       (build on       (sync + merge          (merge dev→main,
               workshop)       workshop→dev,           push prod)
                               test, push dev)
```
Or use **`/depl`** to run all three phases in one command.

**Branch strategy** (as of 2026-08-26):

| Branch | Purpose | Deploy target |
|---|---|---|
| `workshop` | All active implementation work — commits land here first | none (local only) |
| `feature/<slug>` | One major feature (see ISSUE_WORKFLOW "Major features"): brief first, then implementation; merges into `workshop` | none (local only) |
| `dev` | Testing / staging — workshop merges here after passing tests | dev.ramboq.com |
| `main` | Production — only merges from dev on explicit operator request | ramboq.com |

**Never commit directly to `dev` or `main`.** ALL commits — implementation and docs — go to `workshop` first. A major feature is built on `feature/<slug>` cut from `workshop`, starting with its brief `docs/features/<slug>.md`, and merged back to `workshop` before `/ddev`; details in [docs/guides/ISSUE_WORKFLOW.md](docs/guides/ISSUE_WORKFLOW.md).

**Branch sync invariant**: when any phase completes, all three branches must be at the same commit.  
After `/dprod` finishes: `git checkout workshop && git merge main --ff-only && git push origin workshop` — always.

**Plan before implement** — always enter plan mode for non-trivial tasks. During plan mode, write `.claude/plans/active.md` using the format below, then call ExitPlanMode for operator approval. After ExitPlanMode, output exactly: *"Plan ready — run `/impl` to build only, or `/depl` to build + deploy to prod."* Then **STOP**. Do not start implementing. Do not ask for permissions. Do not take any further action. Wait silently for the operator to run `/impl`, `/ddev`, `/dprod`, or `/depl`.

**Operator's role**: requirements, design, defect identification — plan mode only.  
**Claude's role**: research, implementation, test loops, doc updates, deployment — background.

**Implement** (`/impl`): reads `.claude/plans/active.md` → dispatches agents → loops tests to green → commits to `workshop`. Never pushes.  
**Dev deploy** (`/ddev`): sync remote+local dev first (`git fetch origin && git checkout dev && git pull origin dev`), then merge workshop→dev, run the gates scoped to the change set (backend-only: pytest + coverage only; frontend: see **Scoped test policy**), push dev only if all pass.  
**Prod deploy** (`/dprod`): operator explicitly requests → all doc/spec commits go to `workshop` first → merge workshop→dev → merge dev→main → push all three. Final step: `git checkout workshop && git merge main --ff-only && git push origin workshop` so all branches are in sync.  
**Full pipeline** (`/depl`): impl → ddev → dprod in one command, bypass-permissions throughout.

**Sync rule before every workshop→dev merge**: always pull `origin/dev` into local `dev` before merging workshop, to avoid divergence conflicts.

**Sync rule after every dprod**: fast-forward workshop to main (`git checkout workshop && git merge main --ff-only && git push origin workshop`) so all three branches end at the same commit.

### Plan file format (`.claude/plans/active.md`)

Write this file during plan mode before calling ExitPlanMode:

```markdown
# Plan: <short title>

## Task
<what needs to be done — 2-5 sentences>

## Agents
- backend: <task for backend agent, or "skip">
- frontend: <task for frontend agent, or "skip">
- broker: <task for broker agent, or "skip">
- doc: <task for doc agent, or "skip">
- backend-test: <task for test agent, or "skip">
- playwright: <task for playwright agent, or "skip">

## Tests
- pytest: yes/no
- svelte-check: yes/no
- playwright: yes/no

## Commit message
<draft commit message>

## Done when
<human-readable done criteria>
```

Keep agent tasks self-contained — each agent gets its section text as its full brief.

## Issue handling (standing, operator 2026-12-24)

- **File every finding automatically** as a GitHub issue and add it to project board 3 (Todo); never put account ids, patent wording or contributor usernames in issue text. An existing issue that covers the symptom is updated, not duplicated.
- **Layer labels**: every issue carries `layer:frontend`, `layer:backend`, `layer:broker` and/or `layer:scripts`; checklist lines in tracking issues carry [FE]/[BE]/[BR]/[SC]. Implement same-layer issues together: backend, broker and scripts bundles skip the browser gate; frontend issues are batched into one frontend release.
- **Assign on pickup (operator, 2026-12-25):** when work starts on an issue that has no assignee, assign it to the operator's GitHub login (`gh issue edit <n> --add-assignee RamanaAmbore`) at the same time the card moves to In Progress. An issue assigned to somebody else is left alone.
- **Skip issues assigned to somebody else.** Only unassigned issues and issues assigned to the operator's own GitHub login are candidates; an issue assigned to anyone else is never worked on and never listed at deploy time (filter on assignees).
- **At a manual deploy** (`/ddev`, `/dprod`, `/depl`), list the eligible open issues and open PRs and ask which to include; ship only the ones named. Not in batch cycles (hygiene, nightly, `/e2efix`, scheduled jobs).
- **Deploy checks**: `venv/bin/python scripts/deploy_check.py preflight <dev|prod>` before a push and `... verify <dev|prod> <short-sha>` after it (server HEAD, services, `/health`, `/api/auth/firm-nav`, journal); see `docs/deployment.md`. A `core.hooksPath` pointing at `scripts/hygiene/hooks` in the shared git config is a defect (#46), never a workaround to keep.

## Issue, PR and board lifecycle (standing, operator 2026-12-26; applies to every user)

Full text, fields and labels: [docs/guides/ISSUE_WORKFLOW.md](docs/guides/ISSUE_WORKFLOW.md). Commands: `/issue-take <n>` (any user), `/issue-close <n>` (admin only). The admin is the repo owner (`gh api user -q .login` tells who is acting); everyone else is a contributor.

- **Keep it current automatically**: every step below updates the issue (assignee, labels, comment) and its card on board 3 in the same step, without asking. An issue is always on the board.
- **Contributor**: take an unassigned Todo issue (assign self, card In Progress), implement with a test, open a PR from the template (`Fixes #N`, cause, change, tests, traceability), add `review:pending`. Never close an issue or move a card to Done; never touch an issue assigned to someone else.
- **Admin**: at each deploy list open issues and PRs first; fix assignee, status and labels a contributor missed; validate the claim on current code with a failing test; port by hand (never merge or run PR code); ship; after the prod verify post ONE resolution record comment (cause, fix and files, commits, tests with pass counts, PR and contributor credit, reviewer, dev and prod commit and date), set `reviewed`, `review:*`, `resolution:*`, `deployed:*`, thank and close the PR unmerged, move the card to Done, close the issue. Only the admin closes issues, after review and deployment.
- **Unanswered questions (standing, admin 2026-12-26)**: when a question to the admin gets no answer, do not wait: take the call, implement it, and document the assumptions as below. This replaces the earlier hold-until-answered rule. Never applied to actions the harness blocks (prod pushes without "deploy", server or secret edits).
- **Calls taken for the admin**: any issue decided on the admin's behalf, open or closed, gets an "Assumptions behind the call taken on the admin's behalf" comment (assumptions, what was not verified, what would change it) plus labels `decision-by-claude` and `needs-admin-review`; only the admin removes `needs-admin-review`.
- **Every change request maps to an issue (standing, admin 2026-12-26)**: before changing anything, search open and closed issues for the related one (`gh issue list --state all --search ...`); update that issue with the change (comment with the fix, commit and tests; reopen a closed one when the behaviour regressed or changed), and create a new issue only when none relates. Never ship a change with no issue trail.
- **Close when nothing is pending (standing, admin 2026-12-26)**: an issue with no action left (fix deployed and verified, or decided with nothing to do) is closed at once with its resolution record; an issue still waiting on the admin, an outside condition or a scheduled check stays open and says what it waits for.
- **New issues** use the issue template and carry type, layer, priority (`priority:p0/p1/p2`), `source:*` and `needs-triage`; waiting states use `needs-info`, `blocked`, `needs-operator-decision`.

## Project Overview

**RamboQuant** — production web app at ramboq.com. Portfolio tracking, Gemini AI 
market updates, multi-broker trading.

Current release: v3.0.0 (2026-12-21); see CHANGELOG.md.

Module layout (v3.0.0 refactor series; also `database_display_order`, frontend `StaleBadge.svelte`): `chase.py`, `agent_engine.py`, `event_agents.py`, `models.py`, `positions.py`, `options.py`, `broker_apis.py` and `sim/driver.py` are now facades that re-export from sibling modules (`chase_*`, `agent_engine_*`, `event_agent_specs`, `models_{algo,ops,sys}`, `positions_*`, `options_*`, `broker_{calendar,enrich,last_good}`, `sim/sim_*`). Where a section below names one of these files, the named function may live in a sibling; `grep -rn "def <name>" backend/` finds it. Table: `docs/DESIGN_GUIDE.md` section 4.5.2a.

- **Stack**: Litestar API + SvelteKit frontend
- **Deployment**: Single codebase, prod (`main`) + dev (branches)
- **Database**: PostgreSQL 17 (async SQLAlchemy 2.x); `ramboq` (prod) / `ramboq_dev` (dev)
- **Broker**: Zerodha Kite (primary); Dhan + Groww adapters
- **Auth**: JWT HS256 (24h), PBKDF2-SHA256 passwords

**Current capabilities (2026-06)**:
- Multi-execution ladder (sim → paper → shadow → live, replay)
- Declarative agent grammar (9 built-in)
- Derivatives analytics (multi-leg payoff, σ, EV, R:R)
- Proxy hedges (β regression)
- Multi-broker (Kite / Dhan / Groww), IPv6 binding, basket orders
- MCP server + MCP page (`/admin/mcp`, chat-driven research — renamed from "Lab")

---

## Deployment

| Env | Branch | Path | Port | Domain |
|---|---|---|---|---|
| Prod | `main` | `/opt/ramboq` | 8000 | ramboq.com |
| Dev | other | `/opt/ramboq_dev` | 8001 | dev.ramboq.com |
| Conn service | both | `/opt/ramboq` (shared) | UDS | `/tmp/ramboq_conn.sock` |

Push → webhook → `dispatch.sh` → `deploy.sh` → restart ramboq_api + ramboq_dev_api. 
Conn service restarts only if broker-layer files changed (via `CONN_TOUCHED` flag).

---

## Model, scope and long-running agents

Defaults live in global `~/.claude/CLAUDE.md` (Model Selection, Scope Discipline, Agent Orchestration): `sonnet` for all agents, Opus only on explicit request, cap background agents ~30 min, confirm scope before propagating to sibling entities.

## Reference index — read the topic file before touching that area

Detail lives in `docs/reference/` (moved verbatim from this file 2026-12-15; older history in `CLAUDE_HISTORY.md`). Hard rules are kept below as one-liners; the topic file has the mechanism, pointers and tests.

| File | Covers | Read when |
|---|---|---|
| [docs/reference/broker-conn.md](docs/reference/broker-conn.md) | Broker layer, conn-service, login cooloff, ticker, exchange registry | touching `backend/brokers/`, accounts, ticker, staleness |
| [docs/reference/alerts.md](docs/reference/alerts.md) | Alert pipeline, routing tree, identity/tags, ntfy | touching alerts, event agents, `alert_utils.py` |
| [docs/reference/agents-dsl.md](docs/reference/agents-dsl.md) | Agent DSL, preamble, `hedge_pct` | touching agent grammar or `agent_engine.py` DSL |
| [docs/reference/market-hours-calendar.md](docs/reference/market-hours-calendar.md) | Market windows, holidays, MCX DST, pre-open pin | touching market open/close, calendar, snapshots |
| [docs/reference/orders-chase.md](docs/reference/orders-chase.md) | Ticket, basket, chase, holds, lot/contract guards, preflight | touching orders, chase, margin gates |
| [docs/reference/frontend-ui.md](docs/reference/frontend-ui.md) | symbolStore, Pulse, derivatives grids, payoff, currency, SSOT rules | touching `frontend/` stores or grids |
| [docs/reference/nav-pnl.md](docs/reference/nav-pnl.md) | NAV and Day P&L formulas (Kite real-cash) | touching NAV, Day P&L, NavStrip |
| [docs/reference/mcx-expiry.md](docs/reference/mcx-expiry.md) | MCX/expiry agents, auto-close, loss guards | touching expiry, MCX resolution, loss agents |
| [docs/reference/execution-modes.md](docs/reference/execution-modes.md) | HALT, owned sessions, mode pill, simulator | touching execution mode, sim/replay |
| [docs/reference/pnl-sync-kite-dhan.md](docs/reference/pnl-sync-kite-dhan.md) | Kite Console / Dhan backfill, entry baselines, history API | touching `scripts/*_pnl_sync.py`, entry baselines |
| [docs/reference/news-outlook.md](docs/reference/news-outlook.md) | News accumulation, Gemini Market Outlook | touching news/outlook |
| [docs/reference/symbol-integrity.md](docs/reference/symbol-integrity.md) | Symbol/exchange integrity, chain quotes | touching symbol/exchange resolution |
| [docs/reference/testing-gates.md](docs/reference/testing-gates.md) | Browser-test gate mechanics, deterministic e2e runner | touching e2e gate, `run-affected.mjs`, pre-push |
| [docs/reference/common-tasks.md](docs/reference/common-tasks.md) | Task → file lookup table | looking for where to make a change |

## Invariants

Each topic file in `docs/reference/` opens with its "Hard rules" summary: read it before touching that area (index above). The rules that apply everywhere are in "Critical math guards" and "Things to Avoid" below.

**Hygiene pipeline (2026-12-19)** — runs only on the admin's machine (not a contributor step); it repeats the checks in "Every change, by everyone". ONE unattended job (`scripts/hygiene/run.sh`, launchd `scripts/com.ramboq.hygiene.plist`, operator loads it and unloads `com.ramboq.nightly-e2e`) replaces the separate nightly jobs. DUE semantics: runs when IST >= 01:30 and no done-marker for the IST date (a sleeping Mac catches up), resumes an interrupted run, 9h wall cap, skip-if-unchanged (workshop HEAD) for verify/e2e/fix. Stages: preflight, scan (read-only, baseline-aware: NEW vs `.claude/.hygiene/baseline.json`), cleanup (ruff F401/F841, dead CSS, byte-identical token swaps), verify, e2e, fix, tighten (shrink-only ratchets), weekly (opt-in), publish (`docs/audits/HYGIENE_<date>.md`, ntfy digest, 36h dead-man). Every fix lands ONLY on branch `hygiene/<date>`; the operator merges with `scripts/hygiene/merge.sh <date>` — never automatic. Push-time ratchets (`tools/hooks/pre-push`): file-size (`scripts/hygiene/file_size_allowlist.json`), backend SSOT (`backend/tests/test_ssot_guards.py`), frontend SSOT + decoration tokens (`derivationSsotGuards`, `uiTokenGuards`) — allow-lists only shrink. Invariants: no pipeline step ever pushes or touches dev/main/prod; reports mask account ids and secrets; a spec fix never lowers the `expect(` count. Full guide: [docs/guides/HYGIENE_PIPELINE.md](docs/guides/HYGIENE_PIPELINE.md). Opt-in local PR intake (read-only triage of open PRs, inert without `.claude/pr_intake/enabled`): [docs/guides/PR_INTAKE.md](docs/guides/PR_INTAKE.md).

## UI Card Button Group

Every card that exposes operator actions uses a **button group** for these five actions (show only the subset that applies to that card — omit the rest):

- **Search** — filter/search within card content
- **Expand / Contract** — toggle card height
- **Full screen** — maximise card to viewport
- **Default size** — reset card to default dimensions
- **Download** — export card data (CSV / JSON)

Rule: these buttons must always live inside the shared card button-group slot. Never place them outside the group or inline them ad-hoc. When building a new card, decide at design time which of the five apply.

---

## Future direction

**Future multi-market extensibility (operator note, 2026-11-25, no timeline, applies to new work
only)** — This codebase may eventually extend to US markets (equity, options, commodities). When
writing NEW code, prefer parameterized timezone/market-hours/holiday-calendar handling over
hardcoded IST/NSE/MCX literals where it costs little to do so (e.g. pass a timezone/exchange-
calendar identifier through rather than assuming IST, reuse this codebase's existing calendar-gate
abstractions — `exchange_schedule`, `market_special_sessions`, `_segment_is_open()` — rather than a
new IST-only check). This does NOT mean retrofitting existing IST-specific code, and does NOT mean
building US-market support now — it's a preference to apply when touching new code, nothing more.

## Things to Avoid

- Don't mock broker API calls — `@for_all_accounts` and singleton behave differently
- Don't commit `secrets.yaml` — gitignored; SSH-edit `/opt/ramboq*` on server
- Don't add branch filters to `hooks.json` — routing in `dispatch.sh`
- Don't use `2>>&1` in systemd — use `2>&1` (>> causes bash syntax errors)
- Always `chown www-data -R` after server ops: `/opt/ramboq*/.git /opt/ramboq*/.log`
- Weekends hardcoded closed — use `market_special_sessions` table for exceptions
- Don't try to run main API without conn-service when `RAMBOQ_USE_CONN_SERVICE=1` — 
  service startup will fail with socket errors
- Don't use `httpx` for outbound ntfy.sh calls from the prod server — server resolves
  ntfy.sh to IPv6 first (happy-eyeballs) and FCM push delivery silently fails despite
  HTTP 200. Use `urllib.request` which picks IPv4 (first in `getaddrinfo`). See
  `send_ntfy_alert()` in `backend/shared/helpers/alert_utils.py`.
- Adapter-side diagnostics in `backend/brokers/` (`[MARGIN-RAW-DHAN]` in `dhan.py`,
  `[MARGIN-RAW-GROWW]` in `groww.py`) run inside `ramboq_conn`, not `ramboq_api`. Dev pushes never
  restart `ramboq_conn` ([`webhook/deploy.sh`](webhook/deploy.sh#L226-L233): `CONN_TOUCHED` is
  prod-only and dev shares the prod UDS), so those lines do NOT appear on dev until a prod deploy
  that touches `backend/brokers/`. This applies to any `backend/brokers/` change, logging included.
  For a dev-visible raw margin response, use `[MARGIN-RAW-API]`: it is logged from `run_preflight`
  ([`actions_preflight.py:1151`](backend/api/algo/actions_preflight.py#L1151)) in the API process
  and fires on dev immediately.

---

## Critical math guards

**close_price / ltp invariant — DO NOT CHANGE without explicit operator instruction** —
`prev_close` = previous session's **settlement LTP** (frozen from settlement until next session opens at 08:00 IST). `ltp` ticks live during session, freezes at settlement price at close. Day P&L = `(ltp − prev_close) × qty`.

**Canonical source**: `daily_book.ltp` from the most recent settlement snapshot (`captured_at < 08:00 IST`, DESC per account+symbol). **NOT** Kite's `positions.close_price` (BHAV copy, lags ~8AM next day). **NOT** `COALESCE(daily_book.previous_close, ltp)` — `previous_close` is populated from the same stale Kite API.

Code paths: `_override_stale_close_from_snapshot` (positions.py) and `_override_stale_close_for_holdings` (holdings.py) — both must query `daily_book.ltp` directly (COALESCE→ltp fix completed 2026-09, commit 93689676). Do NOT revert to COALESCE. Full rationale: memory `project_prev_close_architecture`.

**Holdings sold → P&L splits between holdings and positions — DO NOT CHANGE without explicit operator instruction** —
When a holding is sold (fully or partially), the sold quantity moves to positions as a
CNC row. P&L and day P&L for the sold qty are accounted in **positions only**. Holdings
shows only the **remaining quantity** (`quantity`, not `opening_quantity`).

- Holdings day P&L = `(ltp − prev_close) × quantity` (remaining shares only)
- Holdings `inv_val` = `avg × quantity`, `cur_val` = `ltp × quantity` (remaining only)
- Sold portion day P&L = `(sell_price − prev_close) × sold_qty` — lives in the CNC positions row (Case 2 backstop)
- `opening_quantity` is a reference field only — must NOT be used as the basis for any P&L or value computation
- No sharing or double-counting between holdings and positions surfaces

---

## Custom slash commands

Workflow shortcuts in `/.claude/commands/`:

- **`/impl`** — Read `.claude/plans/active.md`, dispatch agents, loop tests to green, commit — ready for `/ddev`
- **`/ddev`** — Run the scoped gates (see Scoped test policy; backend-only runs backend tests only); push to dev only if they pass
- **`/dprod`** — Update docs/spec/DESIGN_GUIDE/PDF + CC gate; merge dev→main; push prod
- **`/depl`** — Full pipeline: impl → ddev → dprod in one command (bypass-permissions)
- **`/tprep`** — Batch-find test/coverage gaps against current CLAUDE.md gates, write+fix to green, commit to `workshop`
- **`/refact`** — Batch-find CC-gate hotspots (D/E/F), refactor to clean with no behavior change, commit to `workshop`
- **`/prep`** — `/tprep` then `/refact` in one pass, merged report (still `workshop`-only, never pushes)
- **`/e2efix`** (admin only) — Unattended resolver for the failing-Playwright queue; stage 5 of the hygiene pipeline (hygiene mode: worktree + branch `hygiene/<date>`, assertion-count guard) or the legacy `scripts/nightly_e2e_runner.sh`
- **`/hygiene-weekly`** (admin only) — one refactor/convergence target per week on its own branch; Sunday IST, only when `.claude/.hygiene/weekly.enabled` exists (default OFF)

**Market Update resilience (2026-12-16)** — Gemini -> `genai.fallback_model` -> optional backup provider (`genai.backup_*`, key `genai_backup_api_key`) -> deterministic digest (`market_report.generated_by`), plus `status`/`age_days`/`generated_by` on `GET /api/market` and `POST /api/admin/market/refresh`. Details: [docs/reference/news-outlook.md](docs/reference/news-outlook.md).
- Invariant: the in-process backup provider (Claude) gets the same prompt template as Gemini, including the holdings/positions block (symbols, qty, avg, ltp, P&L; never account ids; operator decision 2026-12-26), the external-agent publish route stays portfolio-free, and the backup never overwrites Gemini's recorded quota class; the digest is published only at the give-up point and never replaces a same-day AI report; market `status` is computed per request, never cached.

- *Backup outlook, startup catch-up, dev persistence (#48, 2026-12-24)*: the backup provider covers the outlook through a portfolio-free fail-closed builder (the stored market report is never forwarded); a prod restart at any hour makes one AI attempt when today has no non-digest market row or no outlook row (single flight, quota block honoured, never on dev, digest and give-up alert only at the give-up point); dev persists prod's proxied copy into its own rows by `cycle_date`, never over a newer row. See [news-outlook.md](docs/reference/news-outlook.md).

## Keeping this file lean (standing, 2026-12-26)

CLAUDE.md is loaded into every session, so it holds only rules that apply to most work: commands, workflow, gates, hard guards. Do NOT add sprint diaries, incident write-ups, per-fix history or per-feature detail here. Put them in the matching `docs/reference/<topic>.md` (rules go in its "Hard rules" section), in `CLAUDE_HISTORY.md` (history), or in the issue itself. One authoritative statement per rule; other files link to it.

**Adding a standing instruction:** place it by scope (global `~/.claude/CLAUDE.md`, this file, a topic "Hard rules" section, `docs/guides/`, agent or command files, or memory), state it once, update the entry it supersedes, and keep all files consistent.
