# Implementation backlog (collected 2026-12-18)

Items skipped, deferred or discovered during the P&L/margin fixes, the broker/backend/frontend audit (sprints 1-2), the gate rework and the hygiene pipeline. Verify each against the code before starting.

## A. Needs an operator decision or action
- NavStrip P-slots: count all positions or F&O only (open question from the P&L work).
- `/admin/health` cold-load XHR budget (currently allowed 23): decide the target.
- Kite tradebook backfills Jun-Aug 2026 and reset of `entry_baseline_reconcile_cursor_<ROOT>` markers (operator-run).
- R2: MCX snapshot rows with NULL `ltp` — decide the handling.
- Groww position mapping: log raw payload keys first, then confirm the mapping.
- Dhan NCO trade rows: lot scaling relies on the row's `exchange` field; never seen a real NCO payload.
- Funds `GET /api/funds/order-margin` now requires login: confirm no external client called it anonymously.
- Hygiene pipeline: swap launchd jobs (unload `com.ramboq.nightly-e2e`, load `com.ramboq.hygiene`), `pmset` wake schedule, re-check wake time at each US daylight-saving change.
- First production mornings after the broker changes: watch the 06:00-06:14 Kite token pre-warm, ticker failover, Groww boot-retry and the Kite heartbeat (stops stamping green ~1h before pre-warm on closed days because `CONN_RESET_HOURS` is 23).
- Prod verification not done: `/api/positions` shows `model_day_pnl_basis` for the new Model P&L lifecycle.

## B. Code work deferred from the audits
Broker
- #17 `order_status` still returns `{}` on failure (typed errors would make chase abandon an order whose fate is unknown) — needs a chase-side design.
- #21 market-status probing (`_extract_*_status_rows`, `_call_market_status_sdk`) not shared between Dhan and Groww.
- Groww 50-lot commodity ceiling needs a `lot_size` kwarg no caller passes.
- `mmap_ticker`: callers (`quote.py`, `background`, `options.py`, `watchlist.py`) not moved to `subscribe_with_sym_async`; the sync API can still block up to 2s.
- `_resolve_kite_creds(validate=True)` does a blocking `profile()`/TOTP login on the conn-service loop (once per morning restart/failover).
Backend
- `positions.py` latest-batch CTE not unified with `snapshot_sql.latest_batch_cte()` (different DISTINCT ON form).
- 4xx error messages built from exceptions left as-is (only 5xx leaks were fixed).
- Long async loop tasks in the split `background_tasks/*` have no behavioural tests (need DB/broker).
Frontend
- Migrations skipped as visually different: modals to ModalShell, pills to `Pill`, buttons to `.algo-btn`, tabs to `AlgoTabs`, `.pos/.neg` pair classes, Notice for cream/market notices.
- 547 `title=` tooltips to `InfoHint` (derivatives page pinned by many specs).
- Tailwind utility styling in admin pages (settings 98, admin 84, tokens 41, brokers 25) left.
- Money-format swaps in admin pages (accounting figures should not be FX-converted — decide).
- `SessionsList._fmtMoney` bypasses the currency selector; `format.js` `inrCompact`/`signCls` unused but tested.
- Tokens wanted but missing: `rgba(34,211,238,.18)`, amber .4/.5/.65 alphas, z-index 20/1000/1001, `--fs` steps 0.7/0.78/0.8/0.88/0.9/0.95rem, cream accents `#d4920c` `#8f6000` `#7a6650`.
- Touch targets: horizontal hit area ~26px for icon-button rows; `.demo-banner-close` only 2rem tall.
- `/dashboard` throws a `.length` TypeError under mocked data (pre-existing).
- Spacing scale `--sp-*` created but not adopted (1,447 literal spacing rules).
- Colour-swap parity proven on mocked pages and Chromium only (no Safari).

## C. Structure and size
- Merge branch `refactor/split-backend-background` (rebase onto current workshop, re-run backend gates, deploy alone); update `.claude/commands/impl.md`/`dprod.md` mapping tables that still name `background.py`.
- Split other giant files: `agent_engine.py` 8.8k, `positions.py` 4.4k, `broker_apis.py` 4.4k, `chase.py` 4.0k, `options.py` 3.7k, `event_agents.py` 3.6k, `models.py` 3.2k; frontend derivatives page 10.8k, `MarketPulse` 6.6k, `SymbolPanel` 5.0k, `OrderTicket` 4.6k, `OptionsPayoff` 3.5k, `(algo)/+layout` 3.5k, `OptionChainTab` 3.3k.
- File-size ratchet in the push gate (first recorded sizes after the background split merges).
- Group flat folders into subpackages: `api/routes` (54), `api/algo` (56+), `lib/data` (106), `lib` (93); group ~720 test files by area (many are date-named).
- Frontend root cleanup: `frontend/artifacts` tracked screenshots, `frontend/docs/contrast_audit_2026-06-30.md` to `docs/audits/`, ignore `build/` and `test-results/` in `frontend/.gitignore` (changes the frontend tree, needs a gate).
- `backend/scripts` vs top-level `scripts`; `DESIGN_GUIDE.pdf` at root; decide fate of `tools/tlm` (wired to the post-commit hook) and `TLM_GUIDE.md`.
- Haiku `Co-Authored-By` trailers on some earlier agent commits.

## D. Tests and gate
- Flaky `swr_stale_cache_hydration_tab_return` (mobile NavStrip stale-tint specs fail first attempt).
- Order-dependent pytest flakes: `test_connections_utils`, `test_kite_console_pnl_sync`, `test_nav_helpers`, `test_sparkline_closed_hours`, Groww token-expiry tests.
- Remaining `waitForTimeout`/numeric thresholds in a few specs; 220 skipped specs not audited (per-project `test.skip`).
- Gate's local vite server proxies `/api` to the live dev site (fixed inside the hygiene pipeline via an env override; the standalone gate still proxies).
- Kite `historical_data` "invalid from date" burst on 2026-12-18 18:49 UTC came from the test run; cause spec not identified.

## E. Docs
- `DESIGN_GUIDE.md`, `ADMIN_GUIDE.md`, `docs/reference/broker-conn.md` still mention the removed `_task_funds_offhours`.
- `docs/reference/frontend-ui.md` overstates the shared market-open poll (code now follows it).
- Spec-sync warnings for changed `nav.js`, broker adapters etc. (NAVSTRIP_SPEC, BROKER_SPEC) not updated this session.
- Operator-visible changes needing guide updates: margin warnings never block placement, partial-close qty display, closed-position values.

## F. Mechanical reusability convergence (added 2026-12-19, operator request)
Standing job, no decisions needed: wherever similar frontend code or CSS exists without a single source of truth, converge it onto one shared element/token.
- Detect (already in the nightly scan, `scripts/hygiene/hyglib/scan.py`): `jscpd` duplicate blocks (min 80 tokens), raw CSS literals in `<style>`, repeated literals that should be tokens, unused/duplicate tokens, local copies of shared helpers (`_fmtInr`, `todayIST`, `fmtMoney`), per-component re-implementations of Pill/Notice/ModalShell/InfoHint.
- Converge (the missing step, weekly job, one target per week, own branch + gate): take the largest duplicate cluster from the scan, extract one shared component/helper/token, migrate every copy, add a spec that opens the page and asserts the rendered result is unchanged, and shrink the ratchet allow-list.
- Order of attack: (1) repeated modal/pill/button/tab markup (ModalShell, Pill, `.algo-btn`, AlgoTabs); (2) grid column definitions repeated across Pulse, Performance and derivatives; (3) `.pos/.neg` pair classes and colour literals to tokens; (4) spacing scale `--sp-*` adoption (1,447 literal rules); (5) `title=` tooltips to InfoHint.
- Done when: the scan's `dup_code` and `css_literals` counts fall every week and never rise (ratchet).
