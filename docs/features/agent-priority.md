# Agent run priority (#197, agent part)

Status: in implementation on `feature/agent-priority`. Not deployed.

## Requirement
- One generic priority for every agent (alert, action, event and any future kind).
- Set in the agent language. Optional.
- Backward compatible: an agent without it takes the default and behaves as today.

## Grammar

Recommended: a trailing meta item, beside `#name`, `#desc`, `#tag` and `#group`.

```ebnf
meta_item  := "#" NAME "=" meta_value ("," meta_value)*     (* unchanged *)
(* NAME is one of name / desc / tag / group / priority *)
(* for "priority": exactly one value, an integer 1..9; anything else is a compile-time error *)
```

```
when pnl@positions.total < -50000 do close_position(...) #name=stop-loss #priority=1
```

- The parser needs no change: `parseMetaClause` already reads any `#key=value`. The compiler accepts
  the new key, and the decompiler writes it back only when it is not 5.
- No new reserved word, condition or action token.
- Allowed on `agent_stmt` only. On other statement kinds it is a compile-time error.

The earlier form on #197, a closing `PRIORITY <1-9>` clause, would add a reserved word and a new
production to do the same thing. `AGENTS_GRAMMAR_EBNF.md` is updated in the same commit as the parser.

## Meaning
- 1 runs first, 9 runs last, omitted means 5.
- It orders agents against each other within one evaluation pass: evaluation and then actions, both of
  which run one agent at a time today (`run_cycle`, `_cycle_dispatch_survivors`, `event_agents.dispatch`).
- A slow awaited action of an earlier agent delays later ones. Order actions that run as background
  tasks only start in priority order; they may finish in any order.
- Preamble calls run during evaluation, before any agent's `DO` actions, so a priority 9 preamble
  call can go out before a priority 1 `DO` action.
- Topic suppression picks the same survivor whatever the priorities.
- It never puts an agent ahead of cancel, kill or halt.
- It does not change which broker request goes first. That is the order-request priority already shipped
  under #196.
- Cycle agents and event agents are separate passes. A priority does not reorder across them.

## Not the existing `priority` field
`agents.priority` already exists: a severity word (critical ... low) used to pick alert channels, next to
`tier` (topic suppression) and `ntfy(priority=...)` (push urgency). This feature changes none of them.
It is stored in a new column, `run_priority`.

## Changes
| Area | Change |
|---|---|
| Grammar | `#priority` meta key, compile and decompile; EBNF and `AGENTS_SPEC.md` |
| Model | `agents.run_priority` smallint, not null, default 5, check 1..9; additive migration |
| API | create, update and read carry it; an API update without the field keeps the stored value |
| Console | a save always sends a number, 5 when the tag is absent, so removing the tag resets it |
| Engine | agent loads ordered by `(run_priority, id)` for cycle and event agents |
| Screens | agent list shows it when not 5; a number field in the expanded agent row (editing is otherwise Console text) |
| Seeded agents | stay at 5 until the admin sets them |
| Guide | `AGENTS_GUIDE.md` |

## One honest difference from "exactly as today"
The agent query has no `ORDER BY`, so today's order is whatever the database returns and can change
after a row is updated. Ordering by `(run_priority, id)` makes agents at the default run in creation order.

## Tests
- A statement without `#priority` compiles to the same output as before (golden comparison).
- `#priority=1` compiles, is stored and is written back; `#priority=5` is stored and omitted on write-back.
- 0, 10, `high`, two values and a duplicate key are compile errors.
- The migration gives existing rows 5.
- The engine evaluates and dispatches a priority 1 agent before a default one created earlier.
- An API update without the field keeps the value; a Console save without the tag sets 5.
- Restart seeding never overwrites a changed value.

## Decisions
1. Syntax `#priority=N` (admin, 31 Dec).
2. Priority only orders agents; it never blocks one from acting (admin, 31 Dec).
3. Seeded loss and expiry agents stay at 5 for now and move to 1 in a later change (admin, 31 Dec).

## Not in this brief
The four-level priority for queues, executors, the database pool and notifications (#197 stages 2 to 4).
