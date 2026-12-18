# Plan: Restructure CLAUDE.md (486 KB → lean core + topic reference files)

## Context
`CLAUDE.md` is 3,253 lines / 486 KB (~120k tokens) loaded into every session. ~95% is per-incident detail (dated entries, line-number pointers, test lists) that is only needed when touching that area. Goal: a core of ~250 lines that is always loaded, with detail moved **verbatim** into `docs/reference/<topic>.md`, read on demand. Memory (`MEMORY.md`) is NOT a destination for bulk: it is per-machine, outside git, and its index loads every session. Memory only gets a small pointer entry.

Chosen by operator: topic reference files; core keeps one-line invariants + pointer per topic.

## Stays in core CLAUDE.md (slash commands and agents read these sections live)
- Development Commands, Docs layout, Model Usage, Multi-agent table, Test Coverage Rules, Bug Fix Workflow, Default Workflow + branch strategy + PLAN.md format, Scope Discipline, Long-Running Agents, Project Overview, Deployment, UI Card Button Group, Things to Avoid, Future direction, Custom slash commands.
- Trim duplicates of global `~/.claude/CLAUDE.md` (Model Usage, Scope Discipline, Long-Running Agents) to a one-line "see global".
- Remove duplicated/truncated "F&O order qty convention" (appears twice; first is cut off mid-sentence), keep one.
- New **Reference index** table: topic → file → "read when touching ...". Plus the one-line `Invariant:` of every moved entry, grouped by topic.

## Moves (new dir `docs/reference/`, line ranges of current CLAUDE.md)
| File | Source ranges (approx.) | Content |
|---|---|---|
| `broker-conn.md` | 244-475 Key Patterns broker/login/cooloff/LKG/staleness, 960-1020 ticker/ws, 2761-2830 exchange registry | broker layer, conn-service, cooloff, per-account degrade, ticker, exchange registry |
| `alerts.md` | 545-780 | routing tree, identity SSOT, formats, agent consolidation, ntfy |
| `agents-dsl.md` | 495-545, 1596-1616 | DSL, preamble, `has_explicit_alert`, `hedge_pct` |
| `market-hours-calendar.md` | 802-1010, 2214-2245, 2325-2360 | daily window, holidays, MCX DST, pre-open pin, market-cycle tokens |
| `orders-chase.md` | 1020-1330, 2255-2310 | ticket, basket, chase, holds, lots/contracts guards, G1/preflight |
| `frontend-ui.md` | 467-470, 829-893, 1129-1330, 2308-2325, 2493-2570, 2921-3110 | symbolStore arbitration, Pulse, derivatives grids, payoff, currency, SSOT sweeps |
| `nav-pnl.md` | 2379-2620 | close_price invariant, Day P&L SSOT, NAV formula incl. Kite real-cash |
| `mcx-expiry.md` | 1910-2210, 2349-2378 | expiry agents, auto-close, MCX option-future rule, loss guards |
| `execution-modes.md` | 1676-1882 | HALT, owned sessions, audit-2, LOCK pill |
| `pnl-sync-kite-dhan.md` | 1373-1595, 2623-2760, 2822-2880 | Kite Console / Dhan backfill, entry baselines, MTD, retry |
| `news-outlook.md`, `symbol-integrity.md` | 1616-1675, 3093-3110 | news/outlook; 2026-12-15 symbol/exchange campaign |
| `CLAUDE_HISTORY.md` (existing) | superseded/`REMOVED —` entries | append, do not duplicate |

Ranges are first-pass; the implementer re-derives them from headings (`grep -n '^\*\*'`) because entries interleave across sections. Where an entry spans topics, it goes to its dominant topic only.

## Method (lossless, scripted — never retype)
1. Back up: `cp CLAUDE.md /tmp-scratchpad/CLAUDE.md.orig`.
2. Python script in scratchpad: parse CLAUDE.md into top-level blocks (each `**Title**` entry / `##` section), classify by an explicit title→topic map, write blocks verbatim to topic files (header + "moved from CLAUDE.md 2026-12-15"), extract each block's `Invariant:` lines for the core index.
3. Verify losslessness: concatenation of core + all topic files contains every original block (block-hash set equality; line count sums).
4. Repoint relative links: `[x](backend/...)` links inside moved files stay valid if topic files use `../../` prefix — script rewrites; spot-check with a link checker.
5. Update memory: add one pointer line in `MEMORY.md` to the reference index; fix stale memory refs that cite CLAUDE.md sections by name if any.
6. Update `docs/` layout table and `~/.claude/agents/doc.md` line 12 description of CLAUDE.md.
7. Commit to `workshop` (docs-only; `/push` rules apply, no test gates). No `/dprod`.

## Risks
- Slash commands/agents (`/tprep`, `/refact`, `/impl`, `audit.md`, `council-risk.md`) read named core sections — those sections stay put. `council-risk` reads "critical math guards": core keeps the guard one-liners and points to `nav-pnl.md`/`mcx-expiry.md`/`orders-chase.md`.
- DO-NOT-CHANGE rules (close_price/ltp, holdings P&L split) keep their full text in core (short) so they are always visible.
- Code comments cite "CLAUDE.md's X entry" (e.g. `scripts/kite_console_pnl_sync.py`); acceptable drift, optionally fixed in a later pass.

## Verification
- `wc -c CLAUDE.md` ≤ ~40 KB; every original block present exactly once across core + `docs/reference/` + history (hash check script output).
- Link check on all moved files; `git diff --stat` shows only docs.
- Open a fresh session: confirm context drops and a spot question (e.g. "what is the ntfy repeat setting?") is answerable via the index → `alerts.md`.

## Commit message
docs: split CLAUDE.md into lean core + docs/reference topic files (lossless)
