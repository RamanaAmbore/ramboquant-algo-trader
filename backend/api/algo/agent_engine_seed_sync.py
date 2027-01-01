"""Built-in agent seed-sync helpers (migrations/fail-safes applied when re-seeding), extracted from agent_engine.py."""
class _EngineLogger:
    """Delegates to ``agent_engine.logger`` at call time so tests that
    monkeypatch ``agent_engine.logger`` still intercept these log calls."""

    def __getattr__(self, name):
        from backend.api.algo import agent_engine
        return getattr(agent_engine.logger, name)


logger = _EngineLogger()

_SEED_SHIPS_INACTIVE_PHRASE = "Ships INACTIVE"


def _ae_seed_ships_inactive(agent_def: dict) -> bool:
    """True when a seed dict's own description explicitly declares it
    'Ships INACTIVE' (the safety-critical category — see
    `_ae_guard_seed_status` / `_ae_sync_existing_builtin`). Single SSOT
    for the literal phrase check so the insert-time guard and the
    existing-row sync decision can never drift apart (2026-10 fix)."""
    description = agent_def.get("description", "") or ""
    return _SEED_SHIPS_INACTIVE_PHRASE in description


def _ae_guard_seed_status(agent_def: dict, default: str | None = "active") -> str | None:
    """Fail-safe guard: a seed dict whose own description states 'Ships
    INACTIVE' must never actually be seeded (or re-synced) with
    status='active'. Catches the class of bug where a seed's description
    text contradicts its status field (e.g. a destructive auto-close agent
    accidentally left status='active' despite its own docs promising
    otherwise). Forces the effective status to 'inactive' and logs ERROR
    naming the slug — loud, but fail-safe rather than fail-loud: a startup
    crash over a seed-description mismatch would be worse than silently
    (from the operator's perspective) correcting it.

    `default` mirrors whatever fallback the caller would otherwise apply
    to a missing `status` key (``"active"`` for the insert path in
    `_ae_build_agent_row`, ``None`` for the sync path in
    `_ae_sync_existing_builtin`, which no-ops on a falsy desired status).
    """
    status = agent_def.get("status", default)
    if status == "active" and _ae_seed_ships_inactive(agent_def):
        logger.error(
            "Agent engine: seed '%s' has status='active' but its own "
            "description says '%s' — forcing status='inactive'. Fix the "
            "seed dict in agent_engine.py.",
            agent_def.get("slug", "<unknown>"), _SEED_SHIPS_INACTIVE_PHRASE,
        )
        return "inactive"
    return status


def _ae_sync_builtin_status(existing, desired: str | None) -> None:
    """Bidirectionally sync status on a built-in Agent row.

    Only flips active↔inactive; ignores other states.
    Extracted from _ae_sync_existing_builtin to reduce CC there.

    Callers MUST gate this on `_ae_seed_ships_inactive(agent_def)` first
    (2026-10 fix) — this function itself still force-syncs unconditionally
    whenever called, which is exactly the safety-critical "Ships INACTIVE"
    behavior; it must never be called for an ordinary builtin on an
    existing row, or an operator's enable/disable choice gets silently
    reverted on every deploy."""
    if not desired or existing.status == desired:
        return
    if desired == "active" and existing.status == "inactive":
        existing.status = "active"
    elif desired == "inactive" and existing.status == "active":
        existing.status = "inactive"


def _ae_sync_require_release_fail_safe(existing, agent_def: dict) -> None:
    """`require_release` fail-safe sync (Sprint 4). Extracted from
    `_ae_sync_existing_builtin` to reduce CC there, mirroring
    `_ae_sync_builtin_status`'s own extraction above.

    ONE-DIRECTIONAL — False -> True only, never True -> False. A
    builtin spec that declares `require_release: True` is a safety-
    critical promise (real orders get staged for review, not placed
    live) — if an already-seeded row is ever found with it at False (a
    direct DB/admin edit, or a bug in an earlier process build),
    restart restores the safe value. The reverse direction is
    intentionally NEVER done here: the model column's own docstring
    documents that an admin may deliberately flip this OFF via a direct
    DB action, and this sync must not silently undo that deliberate
    choice on the next restart."""
    if agent_def.get("require_release") is not True:
        return
    if existing.require_release is True:
        return
    logger.warning(
        "Agent engine: seed '%s' declares require_release=True but "
        "the existing row has it False — restoring the safe value.",
        agent_def.get("slug", "<unknown>"),
    )
    existing.require_release = True


def _ae_sync_trade_mode_fail_safe(existing, agent_def: dict) -> None:
    """`trade_mode` restart fail-safe (audit finding #7, 2026-11-24;
    operator decision: apply uniformly to every builtin spec, not
    scoped to any specific agent). Mirrors `_ae_sync_require_release_
    fail_safe`'s own extraction/placement — same `_ae_sync_existing_
    builtin` caller.

    This is the exact bug class behind the 2026-10-31 incident where
    `expiry-day-itm-auto-close` silently ran in paper mode on its first
    live trading day because `_ae_build_agent_row` never read
    `trade_mode` from the spec at all — `require_release` already got
    a one-way restart fail-safe for the identical reason; `trade_mode`
    never did.

    Unlike `require_release`, there is no single universally-"safer"
    direction across every builtin — a spec that declares `trade_mode:
    "live"` is a deliberate per-agent design choice (e.g. a safety
    action that must reach its own real hold-gate path), not a
    generically-safer value than "paper". So this restores the row to
    whatever value its OWN spec declares, in whichever direction that
    requires, for ANY builtin that sets `trade_mode` explicitly — a
    builtin with no `trade_mode` key in its spec is completely
    unaffected, same guard pattern `_ae_build_agent_row` already uses
    for the same key."""
    if "trade_mode" not in agent_def:
        return
    spec_value = agent_def["trade_mode"]
    # getattr, not direct attribute access — a hand-built test double
    # (SimpleNamespace/MagicMock) may not set this field at all; a real
    # Agent row always has it (non-null column default "paper").
    current_value = getattr(existing, "trade_mode", None)
    if current_value == spec_value:
        return
    logger.warning(
        "Agent engine: seed '%s' declares trade_mode=%r but the "
        "existing row has %r — restoring the spec's own value.",
        agent_def.get("slug", "<unknown>"), spec_value, current_value,
    )
    existing.trade_mode = spec_value


def _ae_sync_events_additive(existing, agent_def: dict) -> None:
    """Additive-sync events: add any default channel missing from the
    stored events. Never removes channels the operator may have added
    manually. Extracted from `_ae_sync_existing_builtin` to keep it
    under the CC gate, mirroring `_ae_sync_require_release_fail_safe`'s
    own extraction above.

    2026-11-24 fix (audit finding #8): skipped entirely once
    `events_operator_edited` is True — before this, re-adding a missing
    default channel silently reverted an operator's deliberate removal
    of that channel (e.g. ntfy) on every restart. `getattr(..., False)`
    — a hand-built test double may not set this new field at all;
    absence means "never edited by an operator", the same as a fresh
    row's real column default."""
    if getattr(existing, "events_operator_edited", False):
        return
    code_events = agent_def.get("events", [])
    stored_channels = {e["channel"] for e in (existing.events or [])}
    missing = [e for e in code_events if e["channel"] not in stored_channels]
    if missing:
        existing.events = list(existing.events or []) + missing


def _ae_has_pnl_leaf(cond: dict | None) -> bool:
    """True when the condition tree contains any leaf with metric in ('pnl', 'pnl_pct')."""
    if not isinstance(cond, dict):
        return False
    for key in ('all', 'any'):
        if key in cond:
            if any(_ae_has_pnl_leaf(c) for c in (cond[key] or [])):
                return True
    if 'not' in cond:
        return _ae_has_pnl_leaf(cond['not'])
    return (cond.get('metric', '') or '') in ('pnl', 'pnl_pct')


def _ae_should_reset_conditions(existing_cond: dict | None, code_cond: dict | None) -> bool:
    """True when DB conditions have a stale 'pnl'/'pnl_pct' leaf AND code no longer does.

    The two-sided check is critical: agents that legitimately keep 'pnl' in their
    Python default (e.g. loss-pos-total-auto-close) are NOT reset — only agents
    where the code intentionally migrated away from unrealized-P&L metrics.
    """
    return _ae_has_pnl_leaf(existing_cond) and not _ae_has_pnl_leaf(code_cond)


# One-time migration constant (2026-11 noise-reduction redesign, components
# B+C+D) — the EXACT condition tree `loss-positions-total` shipped with
# before this redesign (flat day_val<=-50000, no window_drawdown/
# max_drawdown_pnl gate). Used ONLY to detect an un-migrated, still-stock
# row — compared byte-for-byte, the same narrow, content-matched precedent
# `_ae_should_reset_conditions` already uses for this exact class of
# problem (code changed the condition shape, the live row didn't follow).
# An operator who customized this agent's conditions in ANY way (even just
# re-ordering leaves) is left alone — see `_ae_is_stale_loss_positions_
# total_cond`'s own docstring.
_LOSS_POSITIONS_TOTAL_OLD_COND = {"any": [
    {"metric": "day_val",      "scope": "positions.total", "op": "<=", "value": -50000},
    {"metric": "day_pct",      "scope": "positions.total", "op": "<=", "value": -2.0},
    {"metric": "pnl_rate_abs", "scope": "positions.total", "op": "<=", "value": -6000},
    {"metric": "pnl_rate_pct", "scope": "positions.total", "op": "<=", "value": -0.25},
]}


def _ae_is_stale_loss_positions_total_cond(cond: dict | None) -> bool:
    """True when `cond` is byte-for-byte the pre-2026-11
    `loss-positions-total` condition tree (see
    `_LOSS_POSITIONS_TOTAL_OLD_COND`).

    Deliberately an exact-equality check, not a looser "does it lack a
    drawdown leaf" heuristic — a false positive here would silently
    overwrite an operator's own hand-edited condition tree on the next
    process restart. A false negative (an already-migrated or
    differently-customized row) just means this one-time sync no-ops,
    which is always safe."""
    return cond == _LOSS_POSITIONS_TOTAL_OLD_COND


# Table-driven content-matched one-time migrations (2026-11 same-window
# consolidation — see the `_EXPIRY_RISK_AGENTS`/`market-preclose-nonmcx`
# BUILTIN_AGENTS entries for the full rationale). Each entry is
# {slug: exact pre-consolidation condition tree}. Generalizes the
# single-slug `loss-positions-total` precedent above to 3 more agents
# without adding 3 more near-duplicate branches to
# `_ae_sync_existing_builtin` (already near the radon CC gate). Same
# safety contract: byte-for-byte exact match only — an operator who
# customized any of these 3 rows in ANY way is left alone; this sync
# then no-ops for that row, which is always safe (never a false
# positive, only a false negative that means "nothing to migrate").
_AE_CONTENT_MATCHED_COND_MIGRATIONS: dict[str, dict] = {
    "market-preclose-nonmcx": {
        "op": "<=", "scope": "funds.total", "metric": "minutes_until_nse_close", "value": 30,
    },
    # 2026-11-22 — updated AGAIN from the 2026-11-19 merged `any[]` shape
    # (30-min suppression on each branch) to the CURRENT merged `any[]`
    # shape with the suppression leaves retimed to 65 min, per the
    # `is_expiry_preclose_alert_window` retime (operator: "unnetted in
    # the money positions closed by the agents one hour before market
    # close"). The 30-min shape below is BYTE-FOR-BYTE what was live on
    # prod at the time of this edit (confirmed via a direct read of the
    # `agents` table) — this is the trigger shape an already-seeded row
    # must match to force-upgrade to the new 65-min shape (see
    # `_EXPIRY_RISK_AGENTS`'s own conditions dict above). The prior
    # 2026-11-19 pre-merge `all[]` entry this replaced is moot — that
    # migration already ran against any live row, so only one trigger
    # shape per slug is kept (a dict key can hold only one anyway).
    # `expiry-mcx-risk-alert`'s own entry is removed — its slug no
    # longer exists in `BUILTIN_AGENTS`, so it is pruned (deleted) by
    # `_ae_prune_retired_builtins()` instead of migrated.
    # 2026-11-24 — updated AGAIN (audit finding #14) from the 65-min,
    # generic-is_itm/is_future shape (BYTE-FOR-BYTE what the 2026-11-22
    # retime above shipped) to the then-current tautological-sentinel
    # shape (the merged `any[]` of both exchanges). The 30-min
    # pre-retime shape this replaced is moot — that migration already
    # ran against any live row by the time this one ships (only one
    # trigger shape per slug is kept, same convention as the
    # 2026-11-22 entry's own comment).
    # 2026-11-26 — SPLIT, not just retimed (see `_EXPIRY_RISK_AGENTS`'s
    # own comment above for the full rationale). The shape below is
    # the merged `any[nfo, mcx]` tree, confirmed BYTE-FOR-BYTE identical
    # on both prod and dev via a direct DB read before this edit — the
    # one trigger shape an already-seeded `expiry-nfo-risk-alert` row
    # must exactly match to force-upgrade to the NEW, NFO-only
    # `all[]` shape now in `_EXPIRY_RISK_AGENTS`. `expiry-mcx-risk-
    # alert` needs no migration entry here — it's a fresh insert
    # (confirmed 0 rows with that slug on either prod or dev), handled
    # by the ordinary `_ae_build_agent_row` path in `seed_agents()`.
    "expiry-nfo-risk-alert": {"any": [
        {"all": [
            {"op": ">=", "scope": "positions.expiring_today.nfo", "metric": "pnl", "value": -999999999},
            {"not": {"all": [
                {"op": "==", "scope": "funds.total", "metric": "is_nse_expiry_today",        "value": 1.0},
                {"op": "<=", "scope": "funds.total", "metric": "minutes_until_nse_close",     "value": 65},
            ]}},
        ]},
        {"all": [
            {"op": ">=", "scope": "positions.expiring_today.mcx_unhedged", "metric": "pnl", "value": -999999999},
            {"not": {"all": [
                {"op": "==", "scope": "funds.total", "metric": "is_mcx_expiry_today",        "value": 1.0},
                {"op": "<=", "scope": "funds.total", "metric": "minutes_until_mcx_close",     "value": 65},
            ]}},
        ]},
    ]},
    # 2026-11-26 — signed-divergence redesign (see the
    # `loss-positions-underlying-divergence` BUILTIN_AGENTS entry's own
    # comment block for the full rationale). The shape below is the
    # EXACT unsigned `abs()`-based tree this agent shipped with since
    # 2026-10-22 — the one trigger shape an already-seeded row must
    # byte-for-byte match to force-upgrade to the new signed
    # `underlying_loss_divergence_signed <= -100000` shape now in
    # `BUILTIN_AGENTS`. An operator who customized this agent's
    # conditions in any way is left on their own shape, same safety
    # contract as every other entry in this table.
    "loss-positions-underlying-divergence": {"all": [
        {"metric": "underlying_loss_divergence", "scope": "positions.any_underlying",
         "op": ">", "value": 100000},
        {"any": [
            {"metric": "pnl_rate_abs", "scope": "positions.any_underlying", "op": "<=", "value": -10000},
            {"metric": "pnl_rate_pct", "scope": "positions.any_underlying", "op": "<=", "value": -0.25},
        ]},
    ]},
    # 2026-11-28 — pure-theoretical-loss redesign (see this agent's own
    # BUILTIN_AGENTS entry above for the full rationale; operator: "look
    # for theoretical loss for alert" instead of market loss). The shape
    # below is the EXACT drawdown-gated market-P&L tree this agent
    # shipped with since the 2026-11 noise-reduction redesign — confirmed
    # BYTE-FOR-BYTE identical on both prod and dev via a direct DB read
    # before this edit (both report status='inactive', unaffected by
    # this migration — see `_ae_sync_existing_builtin`'s own docstring:
    # status is never force-synced here). An operator who customized
    # this agent's conditions in any way is left on their own shape, same
    # safety contract as every other entry in this table.
    "loss-positions-total": {"any": [
        {"metric": "day_val", "scope": "positions.total", "op": "<=", "value": -100000},
        {"metric": "day_pct", "scope": "positions.total", "op": "<=", "value": -2.0},
        {"all": [
            {"any": [
                {"metric": "day_val", "scope": "positions.total", "op": "<", "value": 0},
                {"metric": "max_drawdown_pnl(30)", "scope": "positions.total",
                 "op": "<=", "value": -20000},
            ]},
            {"any": [
                {"metric": "pnl_rate_abs", "scope": "positions.total", "op": "<=", "value": -6000},
                {"metric": "pnl_rate_pct", "scope": "positions.total", "op": "<=", "value": -0.25},
            ]},
        ]},
    ]},
}


# 2026-11-29 audit finding (gap in the migration above) — `9d4dadc6c`
# raised `loss-positions-total`'s leaf-1/leaf-2-gate floor -100000 ->
# -200000 but added NO migration path for a row that had already gone
# through the 2026-11-28 pure-theoretical redesign (so it's no longer
# byte-equal to `_AE_CONTENT_MATCHED_COND_MIGRATIONS["loss-positions-
# total"]` above, which is the OLDER drawdown-gated market-P&L shape)
# but predates the floor bump — i.e. a row still at the EXACT
# theoretical shape with -100000 everywhere -200000 now appears. That
# commit's own description says prod/dev were hand-patched via direct
# SQL for immediate effect, but any OTHER database (a fresh dev clone,
# a future environment, a reseeded test DB) would seed this row at
# -100000 once, then never force-sync it again — `_ae_sync_existing_
# builtin`'s own docstring is explicit that conditions are otherwise
# left untouched on restart. `_AE_CONTENT_MATCHED_COND_MIGRATIONS` is
# `dict[str, dict]` (one trigger shape per slug — see that dict's own
# comments: "only one trigger shape per slug is kept"), so this SECOND
# possible old shape for the same slug cannot be added as another key;
# it is checked as an additional, explicit branch in
# `_ae_apply_content_matched_cond_migration` below instead. Byte-for-
# byte identical to the pre-`9d4dadc6c` `_LOSS_AGENTS` entry (see
# `git show 9d4dadc6c^:backend/api/algo/agent_engine.py`), same
# exact-equality safety contract as every other entry in this file —
# an operator who customized this agent's conditions in any way
# (including one who manually set a DIFFERENT custom floor) is left
# alone.
_LOSS_POSITIONS_TOTAL_PRE_FLOOR_BUMP_COND = {"any": [
    {"metric": "theoretical_total_loss", "scope": "positions.total",
     "op": "<=", "value": -100000},
    {"all": [
        {"metric": "theoretical_total_loss", "scope": "positions.total",
         "op": "<=", "value": -100000},
        {"any": [
            {"metric": "theo_total_rate_abs", "scope": "positions.total",
             "op": "<=", "value": -6000},
            {"metric": "theo_total_rate_pct", "scope": "positions.total",
             "op": "<=", "value": -0.25},
        ]},
    ]},
    {"metric": "theoretical_daily_loss", "scope": "positions.total",
     "op": "<=", "value": -100000},
]}


# 2026-12 — total-portfolio redesign of `loss-positions-underlying-
# divergence` (see that agent's own BUILTIN_AGENTS comment block for the
# full rationale). The shape below is the EXACT per-underlying signed
# `-100000` tree this agent shipped with since the 2026-11-26 signed-
# divergence redesign — copied byte-for-byte from the pre-edit
# BUILTIN_AGENTS entry's own `conditions=` value — the one trigger shape
# an already-seeded row must exactly match to force-upgrade to the NEW
# portfolio-wide `underlying_loss_divergence_total_signed <= -500000`
# shape now in `BUILTIN_AGENTS`. Checked as an explicit branch, same
# reason `_LOSS_POSITIONS_TOTAL_PRE_FLOOR_BUMP_COND` is: `_AE_CONTENT_
# MATCHED_COND_MIGRATIONS` already holds the slot for this slug's OLDER
# (2026-10-22, unsigned `abs()`) shape, and that dict keeps only one
# trigger shape per slug — this is the SECOND possible old shape for the
# same slug. An operator who customized this agent's conditions in any
# way (including one who manually set a different custom threshold) is
# left on their own shape, same safety contract as every other entry in
# this file.
_LOSS_POSITIONS_UNDERLYING_DIVERGENCE_PRE_TOTAL_COND = {"all": [
    {"metric": "underlying_loss_divergence_signed", "scope": "positions.any_underlying",
     "op": "<=", "value": -100000},
    {"any": [
        {"metric": "pnl_rate_abs", "scope": "positions.any_underlying", "op": "<=", "value": -10000},
        {"metric": "pnl_rate_pct", "scope": "positions.any_underlying", "op": "<=", "value": -0.25},
    ]},
]}


def _ae_apply_content_matched_cond_migration(existing, agent_def: dict) -> None:
    """Apply a table-driven content-matched one-time migration (see
    `_AE_CONTENT_MATCHED_COND_MIGRATIONS` above) when `existing.
    conditions` is byte-for-byte the pre-migration shape recorded for
    this slug. No-ops for any slug not in the table, or any row whose
    stored conditions don't exactly match (including an operator-
    customized row) — same exact-equality safety contract as
    `_ae_is_stale_loss_positions_total_cond`.

    `_ae_sync_loss_positions_total_description` is called INSIDE the
    same `old_cond` match branch (not re-derived) — this is the ONE
    moment a genuine migration is firing. Checking afterwards against
    `existing.conditions == agent_def["conditions"]` instead would ALSO
    match every later restart once the row is already migrated, and
    would then stomp an operator's own custom description on an
    otherwise-stock row forever — scoping it to this branch avoids that.

    A second, explicit branch below catches `loss-positions-total`
    rows still at the pre-`9d4dadc6c` theoretical -100000 shape (see
    `_LOSS_POSITIONS_TOTAL_PRE_FLOOR_BUMP_COND`'s own comment for why
    this can't just be a second dict entry for the same slug). Same
    description-sync-inside-the-match-branch contract as above.

    A third, explicit branch catches `loss-positions-underlying-
    divergence` rows still at the 2026-11-26 per-underlying signed
    -100000 shape (see `_LOSS_POSITIONS_UNDERLYING_DIVERGENCE_PRE_
    TOTAL_COND`'s own comment). `cooldown_minutes` is force-synced
    INSIDE this one branch only — gating it on the exact conditions
    match (rather than a standalone `existing.cooldown_minutes == 0`
    value-gate) means it can only ever touch a row we've just confirmed
    is genuinely un-migrated stock, never a row an operator later
    deliberately set back to 0 under the NEW portfolio-wide shape."""
    old_cond = _AE_CONTENT_MATCHED_COND_MIGRATIONS.get(agent_def.get("slug", ""))
    if old_cond is not None and existing.conditions == old_cond:
        existing.conditions = agent_def["conditions"]
        _ae_sync_loss_positions_total_description(existing, agent_def)
        _ae_sync_loss_positions_underlying_divergence_identity(existing, agent_def)
        return
    if (agent_def.get("slug") == "loss-positions-total"
            and existing.conditions == _LOSS_POSITIONS_TOTAL_PRE_FLOOR_BUMP_COND):
        existing.conditions = agent_def["conditions"]
        _ae_sync_loss_positions_total_description(existing, agent_def)
        return
    if (agent_def.get("slug") == "loss-positions-underlying-divergence"
            and existing.conditions == _LOSS_POSITIONS_UNDERLYING_DIVERGENCE_PRE_TOTAL_COND):
        existing.conditions = agent_def["conditions"]
        existing.cooldown_minutes = agent_def.get(
            "cooldown_minutes", existing.cooldown_minutes)
        _ae_sync_loss_positions_underlying_divergence_identity(existing, agent_def)


def _ae_sync_loss_positions_total_description(existing, agent_def: dict) -> None:
    """Slug-scoped description sync for the 2026-11-28 pure-theoretical
    redesign — an inactive row migrated to the new condition shape but
    left with its OLD description would show stale prose (the retired
    "-2% of total margin" market-P&L wording) on /agents, right before
    the operator decides whether to re-enable it. Called ONLY from
    inside `_ae_apply_content_matched_cond_migration`'s own one-time
    old-shape-match branch, so this never fires on an already-migrated
    or operator-customized row. Scoped to `loss-positions-total` only
    (not generalized to every entry in `_AE_CONTENT_MATCHED_COND_
    MIGRATIONS`) — some OTHER callers in this table's own test suite
    exercise the generic function against a minimal test double with no
    `description` attribute at all; a bare attribute-set there would
    raise `AttributeError` for those. `getattr(existing, 'description',
    None)` degrades gracefully if `existing` itself has no such
    attribute (defensive; the real `Agent` model always does)."""
    if agent_def.get("slug") != "loss-positions-total":
        return
    new_desc = agent_def.get("description")
    if new_desc and getattr(existing, "description", None) != new_desc:
        try:
            existing.description = new_desc
        except AttributeError:
            pass


def _ae_sync_loss_positions_underlying_divergence_identity(existing, agent_def: dict) -> None:
    """Slug-scoped `name` + `description` sync for the 2026-12 portfolio-
    total redesign of `loss-positions-underlying-divergence` — a row
    migrated to the new condition shape but left with its OLD per-
    underlying `name`/`description` would still show "Per-underlying
    adverse divergence..." on /agents right after a genuine migration.

    Called ONLY from inside `_ae_apply_content_matched_cond_migration`'s
    own one-time old-shape-match branches for THIS slug (both the
    ancient unsigned `abs()` shape via the dict-driven branch, and the
    2026-11-26 signed per-underlying -100000 shape via the explicit
    branch), so this never fires on an already-migrated or operator-
    customized row — same contract as `_ae_sync_loss_positions_total_
    description`.

    Syncs BOTH `name` and `description` — unlike that sibling helper
    (description only) — because `name` is never force-synced anywhere
    else in this file (see `_ae_sync_expiry_risk_alert_split`'s own
    docstring: "name/description are never force-synced anywhere
    else"), so without this an already-migrated row's NAME would stay
    stuck on the retired per-underlying wording forever even though its
    conditions correctly moved to the portfolio-wide shape.
    `getattr(existing, <field>, None)` degrades gracefully if `existing`
    itself has no such attribute (defensive; the real `Agent` model
    always does — mirrors the sibling helper's own guard)."""
    if agent_def.get("slug") != "loss-positions-underlying-divergence":
        return
    new_name = agent_def.get("name")
    if new_name and getattr(existing, "name", None) != new_name:
        try:
            existing.name = new_name
        except AttributeError:
            pass
    new_desc = agent_def.get("description")
    if new_desc and getattr(existing, "description", None) != new_desc:
        try:
            existing.description = new_desc
        except AttributeError:
            pass


# #223: the 90% short option agent becomes the 75% one. The old values are what
# prod and dev hold; a row edited by the operator is only renamed.
_PROFIT_EXIT_OLD_SLUG = "exit-tp-short-option-90"
_PROFIT_EXIT_SLUG = "exit-tp-short-option"
_PROFIT_EXIT_OLD_COND = {"op": ">=", "scope": "positions.any_symbol",
                         "metric": "short_option_gain_from_entry_pct", "value": 90}
_PROFIT_EXIT_OLD_ACTIONS = [{"type": "close_position", "params": {
    "account": {"$row": "account_id"}, "symbol": {"$row": "symbol"},
    "exchange": {"$row": "exchange"}}}]


async def _ae_rename_profit_exit_agent(session, agent_defs: list) -> None:
    """One time, keyed on the old slug, before the per-slug seed lookup. The row
    is renamed in place so its orders and events stay linked by id."""
    from sqlalchemy import select
    from backend.api.models import Agent
    row = (await session.execute(
        select(Agent).where(Agent.slug == _PROFIT_EXIT_OLD_SLUG))).scalar_one_or_none()
    if row is None or (await session.execute(
            select(Agent).where(Agent.slug == _PROFIT_EXIT_SLUG))).scalar_one_or_none():
        return
    new = next(d for d in agent_defs if d["slug"] == _PROFIT_EXIT_SLUG)
    row.slug = _PROFIT_EXIT_SLUG
    if row.conditions == _PROFIT_EXIT_OLD_COND and row.actions == _PROFIT_EXIT_OLD_ACTIONS:
        row.conditions, row.actions = new["conditions"], new["actions"]
        row.name, row.description = new["name"], new["description"]
        if row.status == "inactive":
            row.status = "active"
        if row.release_timeout_minutes == 5:
            row.release_timeout_minutes = None
    await session.flush()
    logger.warning("Agent engine: %s renamed to %s", _PROFIT_EXIT_OLD_SLUG, _PROFIT_EXIT_SLUG)


def _ae_sync_existing_builtin(existing, agent_def: dict) -> None:
    """Force-sync mutable fields on an existing system Agent row.

    Operator-editable fields (conditions, cooldown, actions) are left
    untouched EXCEPT when stale ``pnl``/``pnl_pct`` leaves are detected
    (one-time day-P&L metric migration via ``_ae_should_reset_conditions``)
    or the row is `loss-positions-total` still at its exact pre-2026-11
    shape (one-time drawdown-gate migration via
    ``_ae_is_stale_loss_positions_total_cond`` — see that agent's own
    BUILTIN_AGENTS entry for the full redesign rationale). Extracted from
    seed_agents to reduce CC there.

    `status` sync (2026-10 fix): only force-synced for the safety-critical
    "Ships INACTIVE" category (`_ae_seed_ships_inactive`) — these must
    always revert to the seed's effective status (always 'inactive' once
    `_ae_guard_seed_status` runs) on every restart, no operator override
    possible, by design (destructive/broker-touching actions). Every OTHER
    builtin agent's `status` is left completely untouched here — the seed
    value is a one-time DEFAULT applied only at first insert
    (`_ae_build_agent_row`); re-enforcing it on every process restart was
    silently reverting an operator's enable/disable choice made from
    /agents (both directions — activating a default-off agent, or
    deactivating a default-on one)."""
    # #224: fill the class once; an admin's own value is kept, as is a changed order.
    if agent_def.get("order_class") and not getattr(existing, "order_class", None):
        existing.order_class = agent_def["order_class"]
        if getattr(existing, "run_priority", None) in (None, 5):
            existing.run_priority = agent_def["run_priority"]
    code_long = agent_def.get("long_name")
    if code_long and existing.long_name != code_long:
        existing.long_name = code_long
    if existing.schedule != agent_def.get("schedule", "market_hours"):
        existing.schedule = agent_def.get("schedule", "market_hours")
    # Sync tier + topic only when the row is still at schema defaults.
    _def_tier = agent_def.get("tier", "medium")
    if existing.tier == "medium" and _def_tier != "medium":
        existing.tier = _def_tier
    _def_topic = agent_def.get("topic", "general")
    if existing.topic == "general" and _def_topic != "general":
        existing.topic = _def_topic
    if _ae_seed_ships_inactive(agent_def):
        _ae_sync_builtin_status(existing, _ae_guard_seed_status(agent_def, default=None))
    _ae_sync_require_release_fail_safe(existing, agent_def)
    _ae_sync_trade_mode_fail_safe(existing, agent_def)
    _ae_sync_events_additive(existing, agent_def)
    new_fire_at_time = agent_def.get("fire_at_time")
    if existing.fire_at_time != new_fire_at_time:
        existing.fire_at_time = new_fire_at_time
        # Reset cooldown so the agent fires promptly at the new time
        # instead of being silenced by a stale last_fired timestamp
        # from the old schedule.
        existing.last_fired = None
    # Force-reset conditions when DB still has stale unrealized-P&L metric leaves.
    code_cond = agent_def.get('conditions')
    if code_cond and _ae_should_reset_conditions(existing.conditions, code_cond):
        existing.conditions = code_cond
    # One-time migration (2026-11 noise-reduction redesign, components
    # B+C+D) — loss-positions-total's own condition tree never force-syncs
    # on an ordinary restart (same as every other builtin), so shipping
    # the new tree in code alone would be inert against an already-seeded
    # row. Slug-gated and content-matched (byte-for-byte against the OLD
    # shape), so an operator who customized this agent's conditions in
    # any way is left alone — only an un-migrated, still-stock row is
    # overwritten, and only here (never via the generic pnl-leaf check
    # above, which this shape never matches — it has no 'pnl'/'pnl_pct'
    # leaf at all).
    if (agent_def.get("slug") == "loss-positions-total"
            and _ae_is_stale_loss_positions_total_cond(existing.conditions)):
        existing.conditions = agent_def["conditions"]
        existing.cooldown_minutes = agent_def.get(
            "cooldown_minutes", existing.cooldown_minutes)
    # 2026-11 same-window consolidation — see
    # `_AE_CONTENT_MATCHED_COND_MIGRATIONS`'s own docstring.
    _ae_apply_content_matched_cond_migration(existing, agent_def)
    _ae_sync_expiry_risk_alert_split(existing, agent_def)
    _ae_sync_expiry_risk_alert_preclose_ref(existing, agent_def)
    _ae_sync_expiry_risk_alert_cooldown(existing, agent_def)
    _ae_sync_divergence_cooldown(existing, agent_def)
    _ae_sync_expiry_auto_close_cooldown(existing, agent_def)
    _ae_sync_expiry_30_10_schedule(existing, agent_def)
    _ae_sync_expiry_morning_preview_topic(existing, agent_def)
    # NOTE: `_ae_sync_expiry_awareness_cooldown()` (the 2026-11-22
    # 180->30 cooldown migration for the OLD combined `expiry-day-
    # preclose-alert`/`expiry-day-itm-auto-close` slugs) was removed
    # 2026-11-26 alongside the exchange-pure split above — those two
    # slugs are retired from BUILTIN_AGENTS entirely, so this call
    # could never match again regardless (seed_agents iterates the
    # CURRENT BUILTIN_AGENTS list; the old slugs are gone from it, and
    # `_ae_prune_retired_builtins` deletes the stale DB rows separately).


def _ae_sync_expiry_risk_alert_cooldown(existing, agent_def: dict) -> None:
    """One-time cooldown migration for `expiry-nfo-risk-alert` /
    `expiry-mcx-risk-alert` — `cooldown_minutes` is never force-synced
    on an ordinary restart (see `_ae_sync_existing_builtin`'s own
    docstring), so the 2026-11-26 60->240 bump in
    `_EXPIRY_RISK_AGENT_DEFAULTS` (see that dict's own comment: "At the
    old 60-min cooldown that's up to ~8-14 re-fires across a full
    previous-day trading session for ONE leg... 240 min (4h) cuts that
    to ~2-4 re-fires/day") never reached either already-seeded row.

    Confirmed live (2026-11-28 investigation, prod `agent_events`):
    `expiry-mcx-risk-alert` was created 2026-11-26 08:39:45 UTC — the
    SAME DAY as the 240-min bump — at `cooldown_minutes=60`, meaning
    the row was inserted BEFORE that same day's later commit raised the
    code default (the comment on `_ae_sync_expiry_risk_alert_split`
    claiming this slug "needs no entry here: it's a fresh insert...
    `_ae_build_agent_row()` sets its fields correctly from BUILTIN_
    AGENTS on first insert" was true for `name`/`topic` but turned out
    not to cover `cooldown_minutes`, because the insert predated the
    bump). `expiry-nfo-risk-alert` has carried `cooldown_minutes=60`
    since 2026-07-23, long before either change. Neither row was a
    genuinely fresh insert AFTER the bump landed, so both are stuck at
    the stale value.

    14 real fires for `expiry-mcx-risk-alert` on 2026-11-27, spaced
    ~60-70 minutes apart across the WHOLE trading day (09:04 IST to
    22:24 IST) — not a 65-minute pre-close window, and not a per-leaf
    fan-out bug at the DISPATCH level (each individual fire already
    lists every currently-matching leg, grouped by account, via
    `_v2_expiry_risk_alert_enrichment()` — confirmed by reading the
    real `agent_events.detail` JSON for that day: e.g. the 2026-11-27
    03:34 UTC fire's own `matches`/`latched_matches` both already carry
    all 11 then-unhedged legs in one record) — are fully explained by
    the stale 60-min AGENT-level cooldown driving an hourly re-fire of
    an all-day-persistent condition. Raising this value to 240 is the
    fix; the per-leaf latch/escalation gate mechanism itself
    (`_v2_leaf_should_fire`/`_v2_apply_escalation_gate`) is unchanged.

    Value-gated to the exact stale value (60) — same safety contract as
    `_ae_sync_divergence_cooldown` below — so an operator who already
    customized either agent's cooldown is left alone.

    Accepted tradeoff, same shape `_ae_sync_divergence_cooldown`'s own
    docstring documents for its sibling agent (there, the tradeoff was
    REJECTED via `cooldown_minutes=0`; here it is explicitly ACCEPTED,
    per `_EXPIRY_RISK_AGENT_DEFAULTS`'s own comment): because `_cycle_
    in_cooldown` gates at the AGENT level, a 240-minute cooldown can
    silence a genuinely NEW leg's first breach for up to 4 hours if a
    DIFFERENT leg on the same agent fired more recently. This is
    accepted here (unlike the divergence agent) because (a) this is a
    non-urgent day-before-expiry reminder, not an isolated-underlying
    alert where silencing one underlying's breach behind another's
    cooldown is the specific bug being guarded against, and (b) the
    genuinely urgent final hour before close is covered by the separate
    `expiry-day-{mcx,nse}-itm-auto-close` / `expiry-day-{mcx,nse}-
    preclose-alert` agents, which carry their own independent 30-minute
    cooldown and are untouched by this value."""
    if (agent_def.get("slug") in ("expiry-nfo-risk-alert", "expiry-mcx-risk-alert")
            and existing.cooldown_minutes == 60):
        existing.cooldown_minutes = agent_def.get(
            "cooldown_minutes", existing.cooldown_minutes)


def _ae_sync_expiry_auto_close_cooldown(existing, agent_def: dict) -> None:
    """One-time cooldown migration for `expiry-day-{mcx,nse}-itm-auto-close`
    — `cooldown_minutes` is never force-synced on an ordinary restart (see
    `_ae_sync_existing_builtin`'s own docstring), so the R2 audit fix
    (2026-11-29) lowering the stock 30-minute re-fire cooldown to 15 never
    reaches an already-seeded row in code alone.

    R2 finding: `_EXPIRY_HOLD_RELEASE_POLICY["after_min"]` (actions_live.py,
    also lowered 30->15 by this same fix) plus this agent's own 30-minute
    cooldown meant a leg whose first ~100-second HIGH-tier chase attempt
    failed got essentially no further automatic retry until the agent's
    next scheduled fire, which could already be too late — chase refuses
    once the exchange is closed. Halving both to 15 gives roughly double
    the number of automatic retry windows inside the same 60-minute
    pre-close scan range, without changing the window's own start/end
    (`is_{mcx,nse}_expiry_preclose_close_window`, untouched by this fix).

    Value-gated to the exact stale value (30) — same safety contract as
    `_ae_sync_expiry_risk_alert_cooldown`/`_ae_sync_divergence_cooldown`
    above — so an operator who already customized either agent's cooldown
    is left alone."""
    if (agent_def.get("slug") in ("expiry-day-mcx-itm-auto-close",
                                   "expiry-day-nse-itm-auto-close")
            and existing.cooldown_minutes == 30):
        existing.cooldown_minutes = agent_def.get(
            "cooldown_minutes", existing.cooldown_minutes)


def _expiry_risk_literal_65_cond(scope: str, exch: str) -> dict:
    """The exact stock condition the expiry risk alerts carried before the
    30 / 10 minute hold schedule: suppression by a literal 65 minutes."""
    return {"all": [
        {"op": ">=", "scope": scope, "metric": "pnl", "value": -999999999},
        {"not": {"all": [
            {"op": "==", "scope": "funds.total", "metric": f"is_{exch}_expiry_today", "value": 1.0},
            {"op": "<=", "scope": "funds.total", "metric": f"minutes_until_{exch}_close", "value": 65},
        ]}},
    ]}


_EXPIRY_RISK_LITERAL_65_CONDS: dict[str, dict] = {
    "expiry-nfo-risk-alert": _expiry_risk_literal_65_cond("positions.expiring_today.nfo", "nse"),
    "expiry-mcx-risk-alert": _expiry_risk_literal_65_cond(
        "positions.expiring_today.mcx_unhedged", "mcx"),
}
_EXPIRY_PRECLOSE_ALERT_SLUGS = ("expiry-day-mcx-preclose-alert", "expiry-day-nse-preclose-alert")


def _ae_sync_expiry_30_10_schedule(existing, agent_def: dict) -> None:
    """One-time sync for the 30 / 10 minute hold schedule (admin 2026-12-26).

    Pre-close alert agents: the stock 30 minute cooldown gave alerts at
    T-65 and T-35; with the alert window at T-75 the cooldown is 45, so the
    two alerts land at T-75 (cycle 1) and T-30 (cycle 2). Risk alerts: the
    suppression leaf was the literal `minutes_until_close <= 65`; it is now
    the pre-close alert window token, which follows the setting, so the two
    never overlap between T-75 and T-65.

    Value-gated like every migration here: only the exact stock cooldown
    (30) and the exact stock condition tree move; an operator-edited row is
    left alone."""
    slug = agent_def.get("slug", "")
    if slug in _EXPIRY_PRECLOSE_ALERT_SLUGS and existing.cooldown_minutes == 30:
        existing.cooldown_minutes = agent_def.get("cooldown_minutes", existing.cooldown_minutes)
        return
    old_cond = _EXPIRY_RISK_LITERAL_65_CONDS.get(slug)
    if old_cond is not None and existing.conditions == old_cond:
        existing.conditions = agent_def["conditions"]
        existing.description = agent_def.get("description", existing.description)


def _ae_sync_expiry_morning_preview_topic(existing, agent_def: dict) -> None:
    """One-time topic migration for `expiry-day-{mcx,nse}-morning-preview`
    — `topic` is never force-synced on an ordinary restart EXCEPT the
    generic default-only path (`existing.topic == "general"`, see
    `_ae_sync_existing_builtin`'s own comment), which does not apply
    here since both rows carry the non-default stock value
    `"expiry_warning"`. The R7 audit fix (2026-11-29) moving both off
    that shared topic (see `_EXPIRY_DAY_AWARENESS_AGENTS`'s own comment,
    just above the morning-preview pair, for the collision-risk
    investigation this migration is paired with) was otherwise
    structurally inert against an already-seeded row.

    Value-gated to the exact stale value (`"expiry_warning"`), slug-
    scoped to the two morning-preview agents only — same safety contract
    as every other migration in this file — so an operator who already
    customized either agent's topic is left alone."""
    if (agent_def.get("slug") in ("expiry-day-mcx-morning-preview",
                                   "expiry-day-nse-morning-preview")
            and existing.topic == "expiry_warning"):
        existing.topic = agent_def.get("topic", existing.topic)


def _ae_sync_divergence_cooldown(existing, agent_def: dict) -> None:
    """One-time cooldown migration — `cooldown_minutes` is never
    force-synced on an ordinary restart (see `_ae_sync_existing_builtin`'s
    own docstring), so dropping `loss-positions-underlying-divergence`'s
    original stock 10-min cooldown in code alone would be inert against
    an already-seeded row. Originally (2026-11-26) this moved the value
    to 0 — not a noise tweak, it fixed a confirmed bug (see the retired
    per-underlying BUILTIN_AGENTS comment block, preserved above the
    current entry): any nonzero cooldown here tripped the generic
    agent-level cooldown gate, silencing a genuinely different
    underlying's breach for the whole window once any one underlying
    fired. Value-gated to the exact 10-min old stock value — same safety
    contract as every other migration in this file — so an operator who
    already customized this agent's cooldown is left alone.

    Amended 2026-12: this function's own value-gate (`== 10`) and its
    `agent_def.get("cooldown_minutes", ...)` read are UNCHANGED, but
    `agent_def["cooldown_minutes"]` itself is now `30` (the portfolio-
    wide redesign's value — see the current BUILTIN_AGENTS entry), so an
    ANCIENT row still stuck at the original stock `10` (one that never
    went through the 2026-11-26 migration at all, e.g. a never-restarted
    fresh dev clone) jumps straight from 10 to 30, skipping the
    intermediate `0` state entirely. That intermediate state was never
    meant to be durably observed — it only ever existed as a one-tick
    restart-time value on an already-running process — so skipping it
    is harmless. A row already sitting at 0 (one that DID go through the
    2026-11-26 migration) does not match this function's `== 10` gate
    and is instead handled by the explicit `_LOSS_POSITIONS_UNDERLYING_
    DIVERGENCE_PRE_TOTAL_COND` branch in `_ae_apply_content_matched_
    cond_migration`, which gates the 0->30 cooldown bump on the
    CONDITIONS match rather than a standalone value-gate — see that
    branch's own comment for why."""
    if (agent_def.get("slug") == "loss-positions-underlying-divergence"
            and existing.cooldown_minutes == 10):
        existing.cooldown_minutes = agent_def.get(
            "cooldown_minutes", existing.cooldown_minutes)


# Pre-split stock values. CORRECTED after a direct post-deploy DB read
# on dev caught a wrong assumption in the first version of this
# migration: `name` was assumed to be the 2026-11-19 MERGED text ("NFO
# or MCX expiry risk..." — the value `_EXPIRY_RISK_AGENTS` held for
# that row at merge time), on the theory that the merge's own rename
# simply never reached the DB. The real live row — confirmed
# byte-for-byte identical on both prod and dev — was already stuck at
# the ORIGINAL PRE-MERGE name ("NFO expiry risk — ITM options or open
# futures") the entire time: `name` was never force-synced even AT the
# 2026-11-19 merge either, so the merge's rename never took effect in
# the first place, not just the split's. This value happens to be
# byte-identical to the split's own new NFO-only `name` (both were
# always "NFO expiry risk..." — only the brief 2026-11-19-to-2026-11-26
# merge window ever used the "...or MCX..." text, and only in code, the
# live row genuinely never carried it), so the migration is a correct
# no-op for `name` specifically — `topic` is the field that genuinely
# needed to move, from the stock `expiry_warning` to `expiry_
# warning_nfo`. Only an already-seeded row still at EXACTLY these
# values is force-synced by `_ae_sync_expiry_risk_alert_split()` below
# — an operator who already renamed/re-topicked this agent is left
# alone, same safety contract as every other migration in this file.
_AE_EXPIRY_NFO_RISK_ALERT_PRE_SPLIT_NAME = (
    "NFO expiry risk — ITM options or open futures"
)
_AE_EXPIRY_NFO_RISK_ALERT_PRE_SPLIT_TOPIC = "expiry_warning"


def _ae_sync_expiry_risk_alert_split(existing, agent_def: dict) -> None:
    """One-time `name`/`description`/`topic` migration for the
    2026-11-26 `expiry-nfo-risk-alert` / `expiry-mcx-risk-alert` split
    (see `_EXPIRY_RISK_AGENTS`'s own comment for the full rationale —
    live operator report: an alert slugged/named "NFO" was firing
    purely on real MCX positions). `_ae_apply_content_matched_cond_
    migration()` already force-syncs `conditions` for the
    `expiry-nfo-risk-alert` slug, and `long_name` is already force-
    synced unconditionally a few lines above in `_ae_sync_existing_
    builtin` whenever it differs. Neither touches `name`/`description`/
    `topic` — `name`/`description` are never force-synced anywhere
    else, and the existing generic `topic` sync only applies while a
    row is still at the schema default `"general"` (this row's topic
    is `"expiry_warning"`, never `"general"`, so that generic sync is
    always a no-op here). Without this function, an already-seeded row
    would keep its stale merged-era `name` ("NFO or MCX expiry
    risk...") and its old shared `expiry_warning` topic forever,
    silently reproducing the exact confusion this split exists to fix.
    Value-gated to the EXACT pre-split stock `name`/`topic` (not just a
    slug match) — an operator who already customized either field is
    left alone.

    `expiry-mcx-risk-alert` needs no entry here: it's a fresh insert
    on both prod and dev (confirmed 0 existing rows with that slug),
    so `_ae_build_agent_row()` sets its fields correctly from
    `BUILTIN_AGENTS` on first insert — there is no stale row to sync."""
    if (agent_def.get("slug") == "expiry-nfo-risk-alert"
            and existing.name == _AE_EXPIRY_NFO_RISK_ALERT_PRE_SPLIT_NAME
            and existing.topic == _AE_EXPIRY_NFO_RISK_ALERT_PRE_SPLIT_TOPIC):
        existing.name = agent_def["name"]
        existing.description = agent_def.get("description", existing.description)
        existing.topic = agent_def.get("topic", existing.topic)


# Stale cross-reference, same session, a few hours later — `expiry-
# nfo-risk-alert`/`expiry-mcx-risk-alert`'s own description named the
# combined `expiry-day-preclose-alert` by slug ("where expiry-day-
# preclose-alert already reports the same thing"). That slug is
# retired by the exchange-pure split below `_EXPIRY_DAY_AWARENESS_
# AGENTS`, so the already-seeded row (migrated once already today by
# `_ae_sync_expiry_risk_alert_split` above, so its value-gate on the
# ORIGINAL pre-split name/topic no longer matches) needs its own,
# separate, narrower re-sync — value-gated on the stale SUBSTRING
# itself, not a slug/name/topic combination, so an operator who already
# edited this description is left alone.
_AE_EXPIRY_RISK_ALERT_STALE_PRECLOSE_REF = "where expiry-day-preclose-alert already reports the same thing."


def _ae_sync_expiry_risk_alert_preclose_ref(existing, agent_def: dict) -> None:
    """One-time description-only migration — see the module comment
    immediately above this function for the full rationale."""
    if (agent_def.get("slug") in ("expiry-nfo-risk-alert", "expiry-mcx-risk-alert")
            and existing.description
            and _AE_EXPIRY_RISK_ALERT_STALE_PRECLOSE_REF in existing.description):
        existing.description = agent_def.get("description", existing.description)


async def retire_old_expiry_agents(session) -> list[str]:
    """Boot step (#127): while a single expiry close agent is active the four
    old per-exchange agents are set inactive (rows, edits and history kept),
    and the cycle parameters are validated (an invalid spec raises a critical
    alert and runs on the defaults). Never raises: a failure here must not
    stop the agent seed."""
    try:
        from backend.api.algo.expiry_close_agents import retire_old_agents
        return await retire_old_agents(session)
    except Exception as e:
        logger.error(f"Agent engine: expiry agent retirement step failed: {e}")
        return []
