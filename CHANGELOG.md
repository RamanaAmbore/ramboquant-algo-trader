# Changelog

All notable changes to RamboQuant are recorded here. Format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/); versions are git tags (`vMAJOR.MINOR.PATCH`).

**Milestone release. No breaking changes to the API, database schema or operator workflow.**

## [3.0.0] - 2026-12-22

Covers the 5,090 commits between `v2.0.0` (2026-06-07) and this release. Most of the recent weeks
went into splitting oversized modules and speeding up the push gate; the operator-visible additions
are listed first.

### Added

- **Claude-published Market summary.** The daily Market summary can now be written by Claude and
  published through the MCP server (`get_market_inputs` to read portfolio-free inputs,
  `publish_market_report` to publish). It is gated by the setting `market.claude_primary_enabled`,
  which is **OFF by default**. The scheduled agent (`scripts/claude_market_agent.sh`, launchd job
  `scripts/com.ramboq.claude-market.plist`) is committed but **not loaded**. Gemini stays the timed
  backup: if Claude publishes nothing by the deadline, the Gemini chain runs by itself. A Claude
  publish never overwrites a same-day Claude row without `replace`. The outlook stays Gemini-only.
  Guide: `docs/guides/CLAUDE_MARKET_AGENT.md`.
- **Dated history of the Market summary and outlook.** Append-only history table, a history route and
  the MCP tool `get_market_history`.
- **Per-fill trade table.** Append-only `trade_fills` table with origin attribution, a prod-only
  `trades()` poll, a reconcile job that backfills missed fills from the Console tradebook, Groww
  fills derived from the cached order book, a cached-only market-context snapshot, a history route
  and the MCP tool `get_trade_fills`.
- **Payoff chart decision overlays.** Max P/L, break-even distance and POP rows; 1 sigma / 2 sigma
  bands and Capture chips (default off); Day / Exp P&L pills open labelled popups; the Exp P&L pill
  shows Market / Model / Exp P&L; the Holdings toggle is visibly distinct ON versus OFF.
- **Derivatives Legs grid.** Trader-flow column order and new decision columns (Close cost, Theta
  yield, Dist sigma).
- **Stale-data badge.** One shared badge (`S@HH:MM`) shows when a market is open and a feed is
  failing; on phones it re-anchors so it never covers a header button.
- **Market Pulse.** The Pulse page is renamed Market Pulse in every visible label; the URL, component
  names and test ids are unchanged.
- **Derivatives Legs grid** shows LTP and Chg % right after the Symbol and Account columns.
- **Order header.** The "(i)" chip after the Order button while a chase is active is removed (the
  chase dot and long-press gesture stay); the payoff Draft toggle matches the Holdings toggle style.
- **Local PR intake tooling** (`scripts/pr_intake.py`, `docs/guides/PR_INTAKE.md`): read-only triage of
  open pull requests, inert unless `.claude/pr_intake/enabled` exists; never merges or writes to GitHub.
- **Shared UI components.** `PasswordInput` (replaces 7 copies), `SeoHead` (replaces 6 copies of the
  OG/Twitter meta block).

### Changed

- **Gemini model defaults.** Primary is now `gemini-3.5-flash`; the fallback is
  `gemini-3.5-flash-lite` (`genai.fallback_model`). `gemini-2.5-flash-lite` is retired because it
  returns 404 for the project key.
- **Model P&L** counts all positions (equity rows use their actual Day P&L); the payoff "Adj P&L"
  row is renamed Model P&L.
- **Console sync alert** is now a short completion notice naming P&L, tradebook and ledger.
- **Playwright push gate is faster** (details in `docs/guides/E2E_GATE.md`): a short main-pass
  timeout with solo retries and `--max-failures`, base-first classification so specs that already
  fail at base skip their retries, a per-base-commit cache, resource-aware worker and retry sizing,
  parallel solo retries, dependency-based spec selection from the import graph, a shared-chrome rule
  for files reaching the root layout, and strict specs measured at base
  (`strict_failing_at_base`, `--reclassify`). The gate still blocks only on new failures.
- **Module splits (refactor series, no behaviour change).** Every split keeps a facade that
  re-exports the moved names, so existing import paths and test patch targets keep working. Line
  counts are the file just before its split versus now:

  | Module | Before | After |
  |---|---|---|
  | `backend/api/algo/agent_engine.py` | 8,848 | 3,211 |
  | `backend/api/algo/event_agents.py` | 3,635 | 2,121 |
  | `backend/api/algo/chase.py` | 3,998 | 1,190 |
  | `backend/api/models.py` | 3,208 | 841 |
  | `backend/api/routes/positions.py` | 4,374 | 2,544 |
  | `backend/api/routes/options.py` | 3,743 | 2,451 |
  | `backend/brokers/broker_apis.py` | 4,320 | 2,974 |
  | `backend/api/algo/sim/driver.py` | 3,507 | 2,298 |
  | `backend/api/database.py` | 2,599 | 963 |
  | `backend/api/algo/nav.py` | 2,887 | 1,494 |
  | `backend/api/routes/admin.py` | 2,260 | 1,479 |
  | `backend/api/routes/lab.py` | 2,046 | 1,331 |
  | `backend/api/routes/quote.py` | 2,282 | 1,423 |
  | `backend/api/algo/pnl_history.py` | 2,055 | 1,153 |
  | `backend/api/algo/derivatives.py` | 2,018 | 1,037 |
  | `backend/api/algo/daily_snapshot.py` | 2,287 | 1,509 |
  | `backend/api/algo/actions_live.py` | 3,227 | 2,913 |
  | `backend/api/routes/orders.py` | 2,941 | 2,597 |
  | `backend/api/routes/orders_place.py` | 2,734 | 2,220 |
  | `backend/brokers/connections.py` | 2,707 | 2,605 |
  | `backend/brokers/kite_ticker.py` | 1,509 | 1,366 |
  | `backend/brokers/service/app.py` | 1,375 | 1,280 |
  | `frontend/.../admin/derivatives/+page.svelte` | 10,760 | 9,585 |
  | `frontend/src/lib/MarketPulse.svelte` | 6,503 | 4,696 |
  | `frontend/src/lib/SymbolPanel.svelte` | 5,023 | 3,924 |
  | `frontend/src/lib/OptionsPayoff.svelte` | 3,483 | 2,324 |
  | `frontend/src/lib/order/OrderTicket.svelte` | 4,641 | 3,915 |
  | `frontend/.../(algo)/+layout.svelte` | 3,495 | 2,242 |

  New modules: `agent_engine_{specs,seed_sync,given,pnl_history,rich_alert}`, `event_agent_specs`,
  `chase_{broker,cancel,errors,poll,state,terminal,tiers}`, `models_{algo,ops,sys}`,
  `positions_{aggregate,model_pnl,snapshot_close,snapshot_rows,prev_settlement,spots,pending_open,symbol_utils}`,
  `options_{schemas,quote_helpers,strategy_helpers,chain_helpers}`, `broker_{calendar,enrich,last_good}`,
  `sim/sim_{rows,moves,live_seed}`, and on the frontend `StrategySummaryCards.svelte`,
  `FillToastStack.svelte`, `derivativesPayoffCurve.js`, `derivativesStateCache.js`,
  `data/pulsePinning.js`. See the module-layout table in `docs/DESIGN_GUIDE.md`.

### Fixed

- **Closed-day NAV cash leg.** The last good funds response is persisted with a session stamp, so a
  restart on a closed day no longer zeroes the NAV cash leg; closed captures never replace an
  in-session one.
- **Restart safety.** Startup and SessionGuard snapshot writes gate on the trading-session date, not
  the calendar date; the MCX close summary fires on the winter 23:55 close; the close summary and NAV
  compute are restart-safe.
- **P&L-sync gate.** The daily Console sync waits for the 08:00 IST session roll
  (`background_tasks/pnl_sync_guard.py`), skips the spawn when today's cycle already finished, bounds
  resume to the IST day and kills the child on cancel.
- **Gemini content cycle** spawns on startup and on holiday-refresh catch-up only inside the
  05:30-08:00 IST window.
- **Trade fills.** Kite MCX lots converted to contracts, post-close tail sweeps, tick freshness check,
  tighter reconcile origin matching, observed-time Groww fills.
- **MCX scale ratio** on the spot-anchor contract is exactly 1.0 (ports the idea of PR #23, built on
  our refactored code with our own tests).
- **`display_order` migration** is valid on PostgreSQL (expanding `IN`, typed `CASE`); ports the idea
  of PR #21 with our own tests.
- **Weekend NAV carry-forward**, conn-service log account masking, and a perf-diagnostics and health
  window for the API.
- **Payoff chart** pill hit-target stacking and spot-line click pass-through.

### Internal

- Unified unattended hygiene pipeline (`scripts/hygiene/run.sh`), with push-time size and SSOT
  ratchets; file-size caps were shrunk after each split.
- Many e2e specs now mock their API data and run against a dead API proxy, so an unmocked call
  fails loudly.
- New behavioural tests for background loops and for the pnl-sync gate.

### Known gaps

- `basket_tag` supports a single ticket per basket; MCP expired-token handling has dead code; the
  clock cyan (`#22d3ee`) differs from the sky palette; the API unit-file sync on deploy needs a
  sudoers rule that an operator must add.
