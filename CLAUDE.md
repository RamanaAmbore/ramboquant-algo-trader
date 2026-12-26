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

**Coverage thresholds (enforced in `/ddev` and `/dprod`):**
- `backend/brokers/` ≥ **80%** — blocks push/merge if below (connections.py + service/app.py need live conn service; structurally unreachable in CI)
- `backend/api/` ≥ **45%** — blocks push/merge if below (auth.py/orders.py/ws.py structurally undertested; 47% actual baseline)
- Frontend release gate (only when `frontend/` changed; scope in **Scoped test policy** below): svelte-check 0 errors, Vitest for the related files with 0 failures, and the scoped Playwright set (essential list in `frontend/e2e/smoke.list.txt`, desktop + mobile-portrait; every API they assert on is mocked) — blocks `/ddev` and `/dprod` on a NEW failure.
- A backend-only change set runs none of the frontend gates.

**Browser tests (2026-12-18 policy, supersedes the 2026-12-15 "every test must pass" gate):** the push gate blocks ONLY on NEW failures. `npm run test:e2e:affected` runs the specs that mention a changed frontend file, new/changed specs and the smoke list (`frontend/e2e/smoke.list.txt`, widened with NavStrip/Pulse/order-ticket/derivatives/public/ui-primitives specs). A failing spec is re-run alone up to 2 more times (load-flake tolerance), then compared against a clean worktree of the base commit (per-spec results cached per base commit in `.claude/last_e2e_base_cache.json`): it blocks only if it passes at base and fails on the change. Failures that also fail at base are recorded as `preexisting_failures` and go to the nightly queue; they never block a deploy. **Strict mode:** specs affected by changed paths matching `order|pnl|nav|position|chase|margin` (frontend/src or backend), and specs added by the change, keep the old rule: any red blocks. Failing specs are fixed separately from deploys, never skipped/xfailed/deleted. The FULL suite (desktop + mobile-portrait, all specs) runs as stage 4 of the unified **hygiene pipeline** (`scripts/hygiene/run.sh`, see the Hygiene pipeline paragraph below) in a clean worktree behind a dead API proxy (`E2E_API_TARGET=http://127.0.0.1:9`, so an unmocked `/api` call fails loudly), keeps `.claude/.hygiene/e2e/queue.json`, and stage 5 runs `/e2efix` unattended (max 3 rounds) on branch `hygiene/<date>` until the queue is empty. The legacy `scripts/nightly_e2e_runner.sh` still works standalone but is superseded. Spec rules are unchanged: which specs a change triggers is defined once in **Scoped test policy** below (`grep -lF <basename> frontend/e2e/*.spec.js` finds the direct ones); new UI behaviour needs a spec that OPENS the page and asserts the rendered result with mocked APIs (a spec that only reads `.svelte` source is not browser coverage). Banned in new specs (ratchet `frontend/src/lib/__tests__/e2eHygiene.test.js`, offenders allow-listed in `frontend/e2e/hygiene-allowlist.json`): `networkidle` waits, a hardcoded `baseURL: 'https://dev.ramboq.com'`, silent `test.skip` on missing data.

**Scoped test policy (operator, 2026-12-24; effective from Sprint 1 of #25 — the release in flight at that date finishes under the rules above and below as written).** This is the one authoritative statement; every other file points here.
1. **Backend-only change set** (no path under `frontend/`): run backend tests only — pytest with the coverage gates, radon, backend ratchets. Skip svelte-check, Vitest and Playwright entirely. Prefer `-k`/file-targeted pytest while developing; the full pytest + coverage run is the single release gate.
2. **Frontend change set:** svelte-check, Vitest for the related files, and ONLY the Playwright specs of the impacted components: specs that mention or import the changed component, new/changed specs, plus the small fixed essential list (`frontend/e2e/smoke.list.txt`, kept small). A change to a SHARED file (`app.css`, `stores.js`, `ws.js`, CardHeader/CardControls, other shared chrome or tokens) never fans out to every page: it runs the essential list plus the specs of the pages explicitly touched in the same change set. The FULL frontend cycle (all specs, desktop + mobile-portrait, 0-failed/0-skipped target) is the nightly hygiene pipeline's job (stage 4, queue to `/e2efix`); its failures go to the nightly queue and never block a deploy.
3. **Bunch frontend changes:** frontend commits accumulate on `workshop` and ship as ONE frontend release per sprint (or per agreed batch). Backend-only commits ship independently as soon as the backend gates pass. A mixed set is split: merge the backend commit hashes to `dev` first so an urgent backend fix never waits for the frontend gate. Hotfix exception: a frontend defect that blocks the operator may ship alone with its own scoped gate.
4. **Unchanged:** strict mode (specs affected by `order|pnl|nav|position|chase|margin` paths, and specs added by the change, block on any red); never skip, xfail or delete a spec; new or changed UI behaviour needs a spec that opens the page with mocked APIs; every code change keeps its paired test; the nightly target stays 0 failed / 0 skipped.
5. **Tooling follow-up:** `frontend/e2e/run-affected.mjs` (selection, shared-file fan-out, essential list), `tools/hooks/pre-push` and the `/ddev` and `/dprod` flow must be changed to match; that is a separate tracked item. Until it lands the tooling selects wider than rule 2: do not hand-run the wider set, run the rule-2 scope and note the gap.

**Deterministic execution (current tooling, 2026-12-16, amended 2026-12-18; selection narrows per the Scoped test policy):** `cd frontend && npm run test:e2e:affected` runs every spec mentioning a changed frontend file, new/changed specs and the smoke list on desktop + mobile-portrait against its own vite server, re-runs failures alone (up to 2x; main pass at `E2E_MAIN_TIMEOUT_MS`=40s, retries/base at 90s with `--max-failures=1`, base verdicts first so non-strict specs failing at base skip retries), compares survivors with a clean worktree of the base commit, and records `.claude/last_e2e_run.json` keyed by `git rev-parse HEAD:frontend` with `new_failures[]`, `preexisting_failures[]`, `flaky_recovered[]` and counts; `status` is `pass` when `new_failures` is empty (pure logic: `frontend/e2e/gate-compare.mjs`, tests `frontend/src/lib/__tests__/gateCompare.test.js`). `tools/hooks/pre-push` (copy to `.git/hooks/pre-push`) blocks a push carrying `frontend/src|e2e` changes without a passing record for that tree. Every agent brief must require new/updated specs AND their executed pass counts; `/ddev` and `/dprod` run `test:e2e:affected` for a frontend change set (backend-only: not at all), never just the smoke list.

**Enforcement:** `/impl` self-audit (Step 4) diffs every changed source file and requires a corresponding test change. If missing, a test agent is dispatched before commit. `/ddev` runs `coverage report --fail-under` gates. Neither step can be skipped.

## Bug Fix Workflow (Self-Audit Required)

After implementing any bug fix:
1. Run a self-audit pass — check for structurally unreachable code, overwritten state, SSOT consistency.
2. For any P&L / NavStrip / market-data fix: grep all consumers (derivatives, dashboard, NavStrip, MarketPulse) and verify the fix propagates to every one of them — not just the primary page.
3. Check `git diff --name-only HEAD` — every changed source file must have a corresponding test change in the same commit. If any are missing, dispatch a test agent before committing.
4. Only commit after the self-audit passes.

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
| `dev` | Testing / staging — workshop merges here after passing tests | dev.ramboq.com |
| `main` | Production — only merges from dev on explicit operator request | ramboq.com |

**Never commit directly to `dev` or `main`.** ALL commits — implementation and docs — go to `workshop` first.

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
| Prod | `main` | `/opt/ramboq` | 8502 | ramboq.com |
| Dev | other | `/opt/ramboq_dev` | 8503 | dev.ramboq.com |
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
| [docs/reference/common-tasks.md](docs/reference/common-tasks.md) | Task → file lookup table | looking for where to make a change |

## Invariants (one line each — full text in the topic file)

**Broker layer, conn-service, login cooloff, ticker, exchange registry** → [broker-conn.md](docs/reference/broker-conn.md)
- *Account-masking campaign*: a raw broker account identifier, alphanumeric or numeric, never reaches a log file, `log_events`, Telegram, ntfy or email unmasked. Tests: `test_log_store.py` (filter and `tags_for`), …
- *Kite REST login hammered `kite.zerodha.com/api/login` for 6+*: a connection layer must never retry a non-transient auth failure unconditionally on every call. A login failure needs the same cross-call cooldown memory `DhanConnection` already has, …
- *Per-account failures degrade one account, never the batch (2*: a per-account failure (login, fetch, enrichment or construction) degrades only that account. It must never vanish silently or crash the batch. The conn_service wire must carry the same …
- *A blocked Kite login must show red, say why, escalate once a*: a blocked login is never shown as healthy, and its real cause reaches the operator. It escalates once per episode through a dedicated, routed alert. Retries never hammer a known cooloff. A …
- *`secrets.yaml` edits to an existing broker account are a sil*: for an existing broker account, the `broker_accounts` row is authoritative for credentials. A `secrets.yaml` change to that account is not applied and must never be assumed to be. The seed …
- *Re-enabling a connection during closed hours also refreshes*: re-enabling a connection during closed hours produces one new `daily_book` row for that one account, dated the last real completed trading session — never a weekend/holiday date, never …
- *Staleness indicator freeze rule*: any response carrying `stale_accounts` or `source='snapshot-fallback'` is never written to Tier 2 (localStorage) to prevent next page load from poisoning the cache with a masked-failure …
- *Ticker idle badge on non-trading days*: a closed-day idle state comes from the calendar at any hour. A connected or failed account is never displayed as idle.
- *Ticker idle badge on non-trading days*: a stopped ticker is never reported as connected.
- *Conn-service tick forwarder*: a local forwarder stopped by a scheduled job must have a restart path that calls a method which actually exists, and any freshness indicator must key off delivered ticks, never poll …
- *Closed-window broker calls gated; nightly WebSocket cycle in*: a closed-window broker call is skipped by a cached clock-plus-calendar check that fails open. A scheduled nightly action never calls `reactor.stop()`. The quiet window is computed from the …
- *Postback authentication*: a missing postback secret fails open and logs one CRITICAL per broker per process start, so the gap is never silent.
- *Canonical exchange registry*: one exchange set, one place to add an exchange. No order-path, instrument-search or grammar set is hand-maintained. The F&O safety checks cover every F&O exchange in the registry, BCD …
- *mmap tick reader emitted only the virtual-root alias, so rea*: under conn-service mode, a token with a virtual-root alias emits both its real tradingsymbol tick and its alias tick, on both the poll loop and the SSE snapshot, matching `TickerManager`. …
- *Exchange registry rollout completed: `backend_config.yaml` d*: every exchange-to-segment and exchange-to-P&L-bucket classification reads the registry, or a helper built on it. An exchange missing from a generated config list is a test failure, not a …

**Alert pipeline, routing tree, identity/tags, ntfy** → [alerts.md](docs/reference/alerts.md)
- *Rich-alert ntfy priority must come from the REAL triggering*: a generic multiplexer agent (one that renders OTHER agents' alerts) must never use its own tier/hardcoded priority for a per-record notification — only the real triggering agent's tier.
- *Every alert leads with its origin; manual-sentinel classific*: origin is always line 1 of every outbound message. A manual order shows the same origin on every alert for that order, never `manual` on one and `[Agent]` on another.
- *Order display shows the same "Agent: manual / Agent: {name}"*: an order's displayed agent and that order's own alert "Agent: ..." line are resolved by the identical function and can never disagree.
- *Alert routing hygiene*: a routine, self-resolving chase event never pages the operator. A genuine cancel, error or failure always does, and an account number never reaches a channel unmasked.
- *generic_notice HTML leak*: a renderer that takes a body which may contain HTML must split plain and HTML slots. It must never hand a tagged body to an escape-fallback path.
- *Alert channels resolved by a routing tree, not hardcoded per*: a refine never removes a destructive action, downgrades lifespan, or flips trade mode unless the instruction names that field; the keyword checks only pick the message, the field and …
- *Alert channels resolved by a routing tree, not hardcoded per*: the display path never writes `events`, and a seeded event agent cannot be deleted.
- *Alert channels resolved by a routing tree, not hardcoded per*: channel selection lives in `alert_routing.py`, never in a detector agent's spec. Specific rules run before generic ones, and a record that resolves to nothing reaches the catch-all rather …
- *Alert channels resolved by a routing tree, not hardcoded per*: a channel agent never sends a channel absent from its matched event's own verbatim list, and `ALERT_EVENT_DISPATCH` is read, never hand-retyped, from the retired specs' own data.
- *Amended 2026-12-03 (operator: "market open and close alerts*: a cycle agent's real delivery channels are `agent-alert-rich`'s fixed set UNLESS that agent has an explicit row in the new opt-in sub-table, consulted only by `_render_rich_alert()` via …
- *Alert message format*: any log call meant to trigger event-agent dispatch must use a logger name outside `_SKIP_PREFIXES`; `_DISPATCH_LOGGER`/`_EVENTS_LOGGER` is that one, shared convention — never …
- *Alert message format*: an outbound Telegram or ntfy message is plain text with no markup. The identity line is line 1 of every event-renderer message. The only header-less fallback is a `dispatch_payload()` call …
- *Trailing action-agent + alert-agent tag on every alert*: an alert's displayed action-agent and alert-agent values are resolved by the identical functions this module's other alert text already uses — never a second, independent lookup. A …
- *Alert header layout*: on Telegram and ntfy, identity is line 1 and the timestamp is line 2. The only identity labels are `Agent:` and `Source:`. The email subject never carries the timestamp twice.
- *Email DSL table cells wrap instead of overflowing*: a table-cell `white-space` wrap fix must be applied to every style literal in the function, including a total or alternating row that does not inherit from the base. Otherwise the overflow …
- *Alert-agent consolidation*: a builtin-agent slug removed from its own spec table is PRUNED (deleted), not deactivated. Prefer an in-place edit over a fresh slug whenever one row's history is worth keeping. A collapsed …
- *Alert-agent audit, all 4 waves*: every alert in the system is now generated by logging a tagged record and letting `event_agents.py` render + route it — there is no remaining path that calls …
- *No fabricated "manual" identity; `APP_MESSAGE_AGENT` ends a*: an identity is never fabricated. A record with no identity key renders `unknown`, and only a key present with a `None` value renders `manual`. *Amended 2026-11-12:* a CRITICAL `alert_event` …
- *Action-layer channel naming removed; alert agents are the on*: an action or producer never names a delivery channel. Only `alert_routing.py` does, and only an alert agent sends.
- *Alert pipeline, third round*: every alert identity is resolved from the record's `extra` through `resolve_source()`, so a header, its trailing tag and its Alerts row cannot disagree. A CRITICAL `alert_event` record is …
- *Temporary delivery trace on `_send_channel()`*: a delivery trace is never alert-shaped, or it feeds back into the alert pipeline.
- *Superseded and known gaps*: every alert identity line and every trailing tag is resolved by `resolve_source()` and `resolve_origin()`. No renderer or producer may compose a second, independent identity. A background …
- *Alert evaluation and latching*: a missing broker field survives the API response and is preserved in `FundsRow`; frontend null-guard (`fmtMoney` line 579) renders `null → '—'`.
- *Alert evaluation and latching*: alert kind classification must never treat a schedule-only sentinel as a real threshold breach.
- *Every alert shows paper/sim/replay mode explicitly; live sta*: a caller that knows its own `sim_mode`/`replay_mode` gets a correct tag/banner for free by passing them to `dispatch_payload()` — it must never need to pre-compute the bracket text itself …
- *ntfy urgent-repeat count made a live admin setting (default*: the number of ntfy pushes per urgent alert is an operator setting, never a hardcoded constant. Every per-leaf latch clear is traceable from the logs.

**Agent DSL, preamble, `hedge_pct`** → [agents-dsl.md](docs/reference/agents-dsl.md)
- *Unified agent DSL*: there is one vocabulary. Position decides whether a call is gated by a condition (preamble vs `DO`). Call type decides how often a saved agent's preamble call runs.
- *Saved cycle-agent preamble*: a side-effecting preamble call never fires on a poll cycle. Only a real activation re-arms it. Notification-shaped preamble entries are rate-limited by the agent's own cooldown. `help` and …
- *`has_explicit_alert`*: a saved agent's breach-alert channel changes only through an explicit `alert(...)` in its `DO`. Re-saving a row through Console must never flip `has_explicit_alert` by accident.
- *`hedge_pct`*: a hedge is never staged for a close, never blocks its parent, and never merges into a manually staged leg.

**Market windows, holidays, MCX DST, pre-open pin** → [market-hours-calendar.md](docs/reference/market-hours-calendar.md)
- *Closed-hours route gate*: `broker_fn` NEVER called when closed. Returns source tags: `'live'` / `'snapshot'` / `'snapshot-fallback'`. Every new data route MUST use. Tests patch `_any_segment_open()`.
- *Firm NAV (`/api/auth/firm-nav`, PUBLIC unauthenticated) has*: no leg of the public firm-NAV call chain may call the live broker while every segment is closed and a real snapshot exists; a broker call there is reached only as a genuine last resort, …
- *Snapshot freshness checker*: a freshness check must never classify a config-parse or DSN-construction defect as the expected "DB unreachable" exit.
- *Market daily window*: a late 08:00 catch-up must never overwrite that day's EOD `ltp`; `_pcf_eod_already_fired_today(today)` enforces this, with a DB-existence fallback on `kind IN ('holdings','positions')`.
- *`close_settled` double-fire on midnight rollover*: settlement is re-armed only by the open and close transitions, never by a calendar-date rollover. Downstream: `positions.py:_positions_snapshot`'s closed-hours qty=0 keep-filter uses a …
- *Market open/close determination*: every async caller awaits the special-sessions prewarm before the sync open check, and the caches key on `timestamp_indian()`, never `date.today()`.
- *MCX evening-closed holidays*: a failed or malformed NSE fetch never deletes existing closed-evening rows. Open: a COM-listed date is treated as a full MCX holiday, so a morning trade on such a date is closed too; …
- *Expiry-day position freeze*: both DB-snapshot and live-fetch paths now check expiry status; no path can leak an expired contract with stale pricing into live account totals. Open: `expiry_if_closed_on_own_expiry_day()` …
- *MCX DST-aware non-agri close time*: within `options.py`'s `/analytics`, `/strategy-analytics` and `/chain-snapshot`, within the `exchange_schedule` DB row (now self-maintaining and confirmed live on both dev and prod), within …
- *MCX DST-aware non-agri close time*: every reader of `market_segments` that decides MCX's close time — including a transition/event-dispatch module, not only a pure "is it open" gate — must resolve through …
- *Pre-open LTP pinning*: ** last_price never diverges from prev_close until the row's own exchange segment has genuinely opened. The 08:00 system window is NOT the trigger.
- *Market-cycle event tokens*: ** a state-change trigger must treat a missing flag as unknown, never as closed or zero. An empty `segment_flags` (event-feed or hand-built `Context`) yields `None` for every token.

**Ticket, basket, chase, holds, lot/contract guards, preflight** → [orders-chase.md](docs/reference/orders-chase.md)
- *Account pre-selector freeze*: never call a function that reads `localStorage`/a non-store singleton from inside `$derived`/`$effect` — bridge through a real Svelte store (or `$state`) so the dependency is tracked.
- *Basket leg tagged to a stale account after switching account*: an effect inside a mounted-but-hidden component never writes shared account state, and a basket leg is matched and tagged by the account it was staged under.
- *ChaseCard header-drawer column floors on mobile*: a grid track may not squeeze its content past legibility. Overflow scrolls instead.
- *Chase, Draft and Hedge are disabled, never hidden, while the*: while Draft is on, Chase is displayed inert and never unmounted. Draft and Hedge are never both on, and neither control is hidden by the other, only disabled.
- *Order pill never showed or updated its limit price*: a zero or missing average price is never a fill price. An OPEN order displays its live limit.
- *Order price tick-rounding*: tick-snap results are always rounded to the tick's own precision before transmission to broker.
- *Order-lifecycle races*: admin reconcile (`orders.py:list_active_chases`) is exempt from the final-status guard, because it is the repair path that corrects stuck rows from broker truth.
- *Cancel paths must call chase's `mark_killed()`*: any operator-initiated cancel — UI, agent DO-action, or CLI — must call `mark_killed()` so chase never re-places a genuinely cancelled order.
- *Chase live attempts, broker cancel throttling, superseded-ro*: a chase's `attempts` reflects the in-flight cancel-and-replace, and a superseded broker order must never render as an independent open order while its own cancel is pending. Any operator …
- *Chase robustness round 2*: a chase never finalizes an order whose broker fate it cannot confirm. A bound value written by several component instances must be written only once its writer holds real data.
- *Chase Kill lifecycle*: a Kill response never reports success for an unconfirmed cancel. A Kill never writes a terminal status while a chase still owns the row. Deploy coupling: `fa70a893` requires `6ba6936e`; …
- *Order reconcile consolidated onto one accessor; periodic ord*: a reconcile never resolves an order to `UNFILLED` on a missing or empty broker response.
- *Chase correctness*: restart and abort paths never guess broker fate. The circuit breaker counts only real rejections.
- *Multi-leg basket submit must not close the SymbolPanel modal*: a `SymbolPanel` host's `onSubmit` must never assume "called once" — basket submits call it N times, and closing on the first call truncates the UI mid-placement even when every leg succeeds.
- *Qty +/- stepper on a staged basket pill removes the leg at z*: a route that reduces a staged leg to zero removes it. No staged leg sits at qty 0 with its minus disabled.
- *Order submission gated on market depth; chase classifies rec*: margin, RMS, risk and permission rejections are never recoverable, even when the message also mentions price; `_CH_NON_RECOVERABLE_REJECTION_HINTS` is checked first.
- *Fan-out actions (`cancel_all_orders`, `chase_close_positions*: omitting role/user entirely is a complete no-op — every already-saved agent using `scope='total'`/`'account'` behaves identically to before this change.
- *Verified-intent propagation*: a claimed `intent="close"` must be verified ONCE and propagated, never re-read raw downstream.
- *Dhan/Groww margin-shortfall gate was structurally inert; clo*: an absent margin field is `None`, never `0`. A margin gate that reads `0` for missing data is not a gate. Dhan/Groww stay log-only until the operator flips the setting after confirming real …
- *Lot/contract oversize guards*: a broker payload carries a clean lot multiple in the broker's wire unit, and any adapter that does not convert must still validate. Full history, including the removed `modify_gtt` ceiling: …
- *Fill bookkeeping completeness*: filled_quantity must be written whenever a row transitions to FILLED, copied from the row's own contracts quantity, and status-display predicates must recognize both broker (COMPLETE) and …
- *Post-fill position freshness*: post-fill position refresh must invalidate both raw broker-cache and route-level cache, and must thread an explicit force-refresh flag through the conn-service to bust its own TTL; …
- *Lot-size guards (2026-12-15)*: a close is never hard-blocked by an unresolved lot size (warning only); an open is never sized from a client-supplied `lot_size_hint`.

**symbolStore, Pulse, derivatives grids, payoff, currency, SSOT rules** → [frontend-ui.md](docs/reference/frontend-ui.md)
- *Cross-account aggregates must not freeze on single-account d*: a per-account stale flag never blocks the cross-account aggregate or causes a false 0.
- *Module-level fetch caches must never cache a failure as a tr*: a module-level "fetch once, cache forever" pattern must distinguish "fetch failed" from "fetch succeeded with nothing" — only the latter is a valid, cacheable answer.
- *Single arbitrated value per field, enforced in `symbolStore`*: a `symbolStore` consumer never reads a `day_change`/`day_change_pct` that was not derived from the `ltp`/`close` pair the store currently holds. A REST `ltp` is never permanently locked out …
- *Mobile page header never wraps; footer top-aligns; status pi*: header overflow is absorbed by a shrinking child (AlgoTimestamp's scroll), never by wrapping the row. Button groups are always pinned and visible.
- *Frontend SWR extension*: a store read from inside a `$derived` stays a pure read. Tier-2 hydration, or any other `$state` write, belongs in the effect or onMount that calls it, never inside the read function.
- *Position state badge system*: it does not consult `pair_group_key` for any execution decision. `AlgoOrder.parent_order_id` remains the only order-level pairing signal execution paths read.
- *Draft positions*: a draft row is never counted in an order-status chip. The payoff toggle narrows only `source === 'draft'` legs, and only through `_isLegEnabled`. It never hides the Legs or Positions grid …
- *Draft sweep at market open, and the unified draft gesture (2*: a draft row's gesture opens the one unified menu, like every other row. Selection for clear is reached only through that menu's item, never through a bare gesture.
- *Underlying-block-order preservation in grid sort composition*: never let an account/pair sort run before a block-anchor computation reads the result — composition order is critical to preserve cross-option grouping.
- *Hand-rolled-grid column sort SSOT*: an account/pair-group sort composition's "no explicit sort" path must stay byte-identical to its pre-column-sort behaviour; a new explicit sort mode only ever REPLACES the default …
- *Derivatives Legs view is a three-mode dropdown*: each mode's no-explicit-sort path is a pure grouping choice. An active column sort still overrides it at the same structural point.
- *Derivatives Legs grid*: a `.cand-grid` row-type template must emit exactly one DOM child per grid track. Adding or removing a column, such as St, requires updating every row type's markup and its matching …
- *Derivatives Legs dropdown narrowed; Greeks header decoration*: the Risk & EV header's visible cell count and the grid's actual track count are driven by the identical `@media (min-width: 1180px)` query, so they can never disagree.
- *6D-audit fix batch*: a masked account string is only safe as a filter key when it is provably unique — i.e., the account is registered via `register_accounts()`. An unregistered account's mask must never be …
- *Payoff-clip chart parity with the live Payoff chart*: the payoff-clip's position overlay shows exactly the leg(s) that caused a given frame's transition, never the full currently-held book; the payoff curve itself always reflects the full …
- *Payoff chart Holdings and Draft toggles relocated to the can*: the two toggles render only in the canvas corner. The bottom legend keeps its Today, Day, Exp P&L, Breakeven and Spot chips, and no toggle overlaps the zoom pill.
- *Exp P&L session-boundary fix*: Exp P&L session boundary is always derived from the trading-session-date convention, matching `_SESSION_ANCHOR_CUTOFF_TS_SQL` and the Day P&L / nav rules elsewhere in CLAUDE.md.
- *Derivatives frontend parity*: the derivatives views agree on one session boundary, one F&O classifier, and one anchor contract.
- *Navbar currency selector*: a currency switch never changes a non-money value (Volume, OI, percentage) or a backend-generated string. A missing rate shows ₹ with a `*` marker, never a fabricated converted number. A …
- *Payoff chart spot*: the Payoff chart never shows a blank for an unresolved spot without saying whether it is loading, in error, or unavailable. A price is never shown under a label that names a different …
- *Frontend money-value SSOT consolidation; currency-switch ref*: every money figure reads one shared store value per concept. A currency switch refreshes grid cells on the currency change only, never on a live tick.
- *NavStrip Exp P&L silent-partial-sum flicker: freeze to the l*: a partial Expiry P&L sum is never shown as a whole-book total. On a gap, the last complete total is frozen and marked stale. The anchor contract for a root never depends on row order.
- *Frontend showed months-old futures prices on a closed weeken*: a stored price is blanked by its own write stamp, never by a sibling field's activity, and an entry cached before the stamp existed is judged by its own `ltp_ts` against the session …
- *Payoff what-if DTE slider*: a what-if (`as_of_days`) response is never cached on either side (backend leg-curve cache bypass, frontend `_saveCache` guard) and never carries over to another underlying or a reload.
- *Exchange rank, header chips, ticket exchange, closed lots (2026-12-15)*: exchange precedence is one function (`exchangeRank`), a header chip never shows a front-month price under a different real underlying contract, a ticket never submits with an unresolved exchange, and a closed position displays the size that was actually closed.

**NAV and Day P&L formulas (Kite real-cash)** → [nav-pnl.md](docs/reference/nav-pnl.md)
- *Session-anchor bug*: session boundary is always derived from the batch's own `captured_at`, never the wall-clock `date` column.
- *NavStrip Expiry P&L (PE) pill is `—` before first load, not*: a pre-load placeholder that renders through a visible money pill is `null`, never `0`.
- *NavStrip "Day Model P&L" (P:2, formerly "Theoretical Day P&L*: a NavStrip/display value must never depend on a process-memory-only cache or a live-tick-only baseline for its CORRECTNESS during closed hours — every display value is computed fresh per …
- *NavStrip "Day Model P&L" (P:2, formerly "Theoretical Day P&L*: a row with no resolved model baseline contributes its own actual Day P&L to P:2 (if it is an F&O leg) rather than being silently excluded; an equity row never gets this fallback; and …
- *NavStrip P:1/P:2 relabelled "Market P&L" / "Model P&L"; Posi*: NavStrip, the NavBreakdown grid, caption and CSV, and the MarketPulse Positions header read the same labels in the same order, all from `pSlotLabels.js` (short on NavStrip/Pulse, "Day" prefix in NavBreakdown). The Positions Model P&L cell shows that row's own …
- *NavCard/PerformancePage accurate timestamp*: a timestamp shown next to frozen snapshot data must reflect when that data was actually captured, never a live-fetch moment that happens to be ticking forward against unchanging numbers.
- *NavCard/PerformancePage accurate timestamp*: an understated write can only fill a genuine gap, never regress an existing good/interim snapshot.
- *Option premium cash flow is NAV-neutral; only M2M gain/loss*: a premium cash flow (received or paid) at entry never changes NAV by itself. NAV changes only with a position's real M2M move or a holding's real price move — never with the mere act of a …
- *Kite real-cash NAV fix*: a Kite account's `nav` never substitutes a Console-synced historical figure for real cash, and a same-day-closed Kite row (option or future) is never silently dropped. A non-Kite account's …
- *NAV closed-hours funds read paired live margins with frozen*: a closed-hours funds read never calls the live broker when that call would pair a new trading session's margins with a previous session's frozen positions. An understated leg is marked as …
- *Performance page NAV grid and positions TOTAL (2026-12-15)*: the page's positions and summary TOTALs read the same store totals as NavStrip/Pulse for the same account scope, row identity includes `product`, and a TOTAL percent is `null` rather than 0 when it has no basis.
- *Payoff overlay "Day Mdl P&L" (2026-12-15)*: it is never derived from the actual Day P&L (`modelDayPnlStrict`); with no model value it is hidden, not shown equal to Day P&L.
- *Closed-hours funds gate (2026-12-15)*: while closed in a different trading session, neither the funds route (including `?fresh=1`) nor NAV makes a live margins call; the leg is served from cache or marked understated.

**MCX/expiry agents, auto-close, loss guards** → [mcx-expiry.md](docs/reference/mcx-expiry.md)
- *MCX spot resolution*: a transient quote failure changes the price's availability, never which contract anchors it.
- *MCX virtual-root alias no longer flips between calendar-spre*: any virtual root resolves to exactly one active contract token at any given time, for both options-anchored and pure-futures-only roots.
- *Expiry-devolvement daily_book backfill*: a backfilled row carries the account's own EOD stamp. A symbol counts as captured only when the readers would deliver it.
- *Expiry condition gates must resolve the REAL instrument expi*: a condition-gate resolver deciding "is this symbol expiring today" must resolve the SAME real per-contract expiry `ExpiryEngine.scan_positions()` itself filters on — never …
- *Auto-close a short option at 90% of premium captured*: a `close_position` fired by a `require_release=True` agent never reaches the broker without first being staged as a HELD row for operator review; the hold auto-releases on its own schedule, …
- *Part C*: an `EXPIRY_CLOSE` hold always gets a real, resolved `auto_release_at` or is refused at stage time — never silently persisted with no deadline. A release's position check accepts a …
- *MCX option-to-future resolution*: every surface displaying an MCX commodity's underlying spot for a HELD position reads the SAME real settlement-anchor contract the Payoff chart's own pricing already uses — never an …
- *MCX option-to-future resolution*: an MCX option's real underlying/devolvement future is resolved by ONE shared function, from real listed instrument data, never from an approximate symbol-derived date and never from a …
- *Positions loss guard*: a critical loss guard never treats a rate-of-change move as noise unless the book is up and has not given back a meaningful amount from its session peak. A grouped alert never shows one …
- *Portfolio-wide divergence guard*: a direction-aware ("toward/away from X") redesign of a rate-of-change alert must reuse a metric that already accounts for time-value/theta decay (the Greeks-model-predicted path), never a …
- *`loss-positions-total`*: this guard never reads market P&L (`day_change_val`/`pnl`/`day_change_percentage`) again. Every leaf's value is a frozen-vol theoretical reprice or a rate of one. A gapped underlying is …
- *MCX virtual-root / underlying-spot future stays current thro*: an MCX future is "current" for virtual-root/underlying-spot purposes through its own entire expiry day and the whole closed overnight window (23:31→08:00 IST); it rolls to the next listed …
- *MCX base-metal futures kept in live positions on their real*: a held MCX future is never dropped from the live fetch on its own expiry day. The real expiry date, not a calendar approximation, governs that decision.
- *MCX front-month parity in the frontend*: frontend and backend agree on which MCX contract is front-month at every instant, except during the holiday residual above.
- *Expiry pre-close alert + auto-close*: a per-exchange pre-close/auto-close agent's own window check must agree with `ExpiryEngine.scan_positions()`'s exact `expiry == today` filter — never a looser lookahead buffer borrowed from …
- *Expiry pre-close alert + auto-close*: alert and auto-close identification can never disagree — they call the identical `ExpiryEngine.scan_positions()`. A root's "unnetted"/"ITM" classification is never duplicated into a second, …
- *`expiry-day-itm-auto-close` must set `trade_mode: "live"` ex*: a builtin agent spec that explicitly needs `trade_mode: "live"` to reach its own real safety-gate path (hold-by-default, or any other live-only gate) must say so explicitly in its own spec …
- *Expiry risk alerts re-based onto the expiry classifier; thre*: inside its own 65-minute pre-close window, an expiry risk alert is quiet unconditionally. The suppression leaf never checks the pre-close alert, so coverage in that window depends on the …

**HALT, owned sessions, mode pill, simulator** → [execution-modes.md](docs/reference/execution-modes.md)
- *Execution mode resets to LIVE on admin/designated prod login*: a privileged prod login always lands in LIVE, and the login itself never fails on this reset.
- *Simulator market-hours guard (default `false` since 2026-10-*: the sim start gate never blocks by default; the sim engine's own clock, not real exchange hours, is authoritative.
- *Abandoned `mode='sim'` orders get a terminal status when a s*: stopping a sim run — explicitly, or via a mode-pill switch — never leaves a `mode='sim'` order dangling at `OPEN`.
- *Prod is LIVE or HALT; every non-live mode is dev-only (Sprin*: prod never writes an order for a non-live fire. Every surface shows one mode per fire, derived from `_resolve_mode()`. A branch disagreement refuses to boot, never runs in the wrong mode. …
- *Execution-mode audit-2*: HALT is read fresh at every path that can place or resume a broker order, including a sibling retry path that bypasses a higher-level gate (G1, G2) and each row of a fan-out (G4). A sim or …
- *Execution-mode iteration 3*: the designated-only gate is enforced server-side in `set_mode()`. `can_toggle_live_lock` only mirrors it, and the frontend gates on it with `=== true`. A non-designated caller never sees a …

**Kite Console / Dhan backfill, entry baselines, history API** → [pnl-sync-kite-dhan.md](docs/reference/pnl-sync-kite-dhan.md)
- *Kite Console P&L, tradebook and ledger backfill*: a Console scrape never changes the live trading account's login state. The masked account is the only account identity written to disk, to logs, or into an alert.
- *A stale CSV export from the immediately-preceding chunk bloc*: a tradebook chunk's stale-content detection must distinguish a genuine small-minority carried-forward prefix (filter, never fatal) from a majority/all-stale download (raise loud, never …
- *A pnl-only segment failure (Playwright navigation timeout on*: the MTD marker (`task_markers.kite_console_pnl_sync_last_mtd_end_date`) advances whenever every account's tradebook+ledger data for this run came in clean, independent of whether an …
- *Dhan historical trade and ledger backfill*: a Dhan backfill never opens a second session against the live Dhan token. Its rows carry `broker='dhan'` in the shared table.
- *Daily MTD (month-to-date) refresh*: on any given morning, a segment due for both the expiry trigger and the MTD trigger gets exactly one merged plan entry and one Console login. Each marker advances only when its own trigger …
- *History API and MCP tools*: the GET routes never write. Every row a route returns is already in an audited table.
- *`fo_entry_baselines`*: a captured row's order-shape fields (side/quantity/fill price) are available whenever `mode == "live"` and the fill is a real F&O trade, regardless of whether the underlying spot ever …
- *`entry_baseline_reconcile.py`*: this reconciliation job never writes more than one `fo_entry_baselines` row per real position-change transition, keyed by the transition's own `(account, symbol, session_date)` identity — …
- *Kite Console MTD marker stalled since 2026-12-03*: one report group's resource pressure never blocks the MTD marker for the whole run. Each group starts on a fresh page, and a genuine upstream failure is classified rather than retried into …
- *Kite Console sync gets a bounded same-day retry; a considere*: a Kite Console sync failure gets up to 5 same-day attempts, 30 minutes apart, never crossing an IST calendar-day boundary. Dhan's sync and `entry_baseline_reconcile`'s first pass are never …
- *`entry_baseline_reconcile.py` budget starvation fixed with t*: one budget never lets one root's unmatchable backlog starve every other root across runs. A root stuck on a permanent tradebook gap yields its turn on every pass. A missing-month hole in …
- *Kite Console `pnl` confirmed-empty marker collided on dedup*: a synthesized confirmed-empty marker's dedup key includes its segment, so an equity and a derivatives marker for the same account and range never share a row. The shared pnl dedup formula …

**News accumulation, Gemini Market Outlook** → [news-outlook.md](docs/reference/news-outlook.md)
- *News accumulates and never truncates; tighter dedup; 2-year*: `news_headlines` is never truncated by the daily cycle, only topped up. A row older than the retention window is purged at most once per IST year. A display feed is never blank while any …
- *Daily content give-up alert and quota-aware retries (2026-12-15)*: a content-cycle give-up emits exactly one actionable alert per IST day (marker-deduped across restarts); a Gemini 429 quota failure causes at most one Gemini call per IST day; `GET /api/market/outlook` reports `status`/`unavailable_days` instead of only placeholder text. Tests: `test_daily_content_giveup_alert.py`.
- *Gemini backup model (2026-12-15)*: market update and outlook retry once on `genai.fallback_model` (default `gemini-3.5-flash-lite`, blank = off) only on quota/overload; the quota block and give-up alert fire only if the fallback also fails. Tests: `test_genai_fallback_model.py`.
- *Claude-published Market summary (2026-12-21)*: a Claude publish never overwrites a same-day 'claude' row without `replace`; Gemini runs only after `market.claude_wait_until_ist` (flag `market.claude_primary_enabled`, default off); the outlook stays Gemini-only; payloads are portfolio-free. Tests: `test_claude_market_publish_2026_12_21.py`; guide `docs/guides/CLAUDE_MARKET_AGENT.md`.

**Symbol/exchange integrity, chain quotes** → [symbol-integrity.md](docs/reference/symbol-integrity.md)
- *Chain-quotes off-market gate scoped to the chain's own excha*: a closed-hours chain gate asks about the chain's own exchange(s), never "any segment". An exchange the schedule does not model falls back to the prior unscoped check, never to "always …
- *Symbol/exchange integrity campaign*: the symbol, exchange, lots and quote key that reach an order are the ones the operator selected and the depth shows, derived once; an NCO/BSE/other-exchange write never replaces an MCX/NSE …
- *Order-ticket backend (2026-12-16)*: `GET /api/quote/` never presents a failed/empty broker read as data (`error`+`stale` flags, never cached, 2s coalescing cache, ticker `subscribe_with_sym` once per contract with MCX preferred over NCO); only a typed `BrokerInputError` may confirm a MARGIN_SHORTFALL, any untyped exception is `margin_check_inconclusive`; CDS/BCD order-hours (`hours_group="currency"`, 09:00-17:00) come from `exchanges.py`, never `market_segments`, and never change the margin wallet.
- *Backend exchange predicates consolidated (2026-12-15)*: an exchange-class test (commodity, F&O, segment) is answered by the registry in `backend/shared/exchanges.py` (`is_commodity_exchange()`, `segment_for_exchange()`), never a local literal; `daily_book.segment` is derived from the same registry.

**Hygiene pipeline (2026-12-19)** — ONE unattended job (`scripts/hygiene/run.sh`, launchd `scripts/com.ramboq.hygiene.plist`, operator loads it and unloads `com.ramboq.nightly-e2e`) replaces the separate nightly jobs. DUE semantics: runs when IST >= 01:30 and no done-marker for the IST date (a sleeping Mac catches up), resumes an interrupted run, 9h wall cap, skip-if-unchanged (workshop HEAD) for verify/e2e/fix. Stages: preflight, scan (read-only, baseline-aware: NEW vs `.claude/.hygiene/baseline.json`), cleanup (ruff F401/F841, dead CSS, byte-identical token swaps), verify, e2e, fix, tighten (shrink-only ratchets), weekly (opt-in), publish (`docs/audits/HYGIENE_<date>.md`, ntfy digest, 36h dead-man). Every fix lands ONLY on branch `hygiene/<date>`; the operator merges with `scripts/hygiene/merge.sh <date>` — never automatic. Push-time ratchets (`tools/hooks/pre-push`): file-size (`scripts/hygiene/file_size_allowlist.json`), backend SSOT (`backend/tests/test_ssot_guards.py`), frontend SSOT + decoration tokens (`derivationSsotGuards`, `uiTokenGuards`) — allow-lists only shrink. Invariants: no pipeline step ever pushes or touches dev/main/prod; reports mask account ids and secrets; a spec fix never lowers the `expect(` count. Full guide: [docs/guides/HYGIENE_PIPELINE.md](docs/guides/HYGIENE_PIPELINE.md). Opt-in local PR intake (read-only triage of open PRs, inert without `.claude/pr_intake/enabled`): [docs/guides/PR_INTAKE.md](docs/guides/PR_INTAKE.md).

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
- **`/e2efix`** — Unattended resolver for the failing-Playwright queue; stage 5 of the hygiene pipeline (hygiene mode: worktree + branch `hygiene/<date>`, assertion-count guard) or the legacy `scripts/nightly_e2e_runner.sh`
- **`/hygiene-weekly`** — one refactor/convergence target per week on its own branch; Sunday IST, only when `.claude/.hygiene/weekly.enabled` exists (default OFF)

**Market Update resilience (2026-12-16)** — Gemini -> `genai.fallback_model` -> optional backup provider (`genai.backup_*`, key `genai_backup_api_key`) -> deterministic digest (`market_report.generated_by`), plus `status`/`age_days`/`generated_by` on `GET /api/market` and `POST /api/admin/market/refresh`. Details: [docs/reference/news-outlook.md](docs/reference/news-outlook.md).
- Invariant: the backup provider never receives portfolio/account text (fail-closed prompt builder) and never overwrites Gemini's recorded quota class; the digest is published only at the give-up point and never replaces a same-day AI report; market `status` is computed per request, never cached.

- *Backup outlook, startup catch-up, dev persistence (#48, 2026-12-24)*: the backup provider covers the outlook through a portfolio-free fail-closed builder (the stored market report is never forwarded); a prod restart at any hour makes one AI attempt when today has no non-digest market row or no outlook row (single flight, quota block honoured, never on dev, digest and give-up alert only at the give-up point); dev persists prod's proxied copy into its own rows by `cycle_date`, never over a newer row. See [news-outlook.md](docs/reference/news-outlook.md).
