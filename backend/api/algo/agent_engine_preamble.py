"""Pure preamble helpers and activation claim, extracted from agent_engine.py."""



# delegates to agent_engine.logger at call time (tests monkeypatch it)


_PREAMBLE_EVERY_CYCLE_TYPES = frozenset({"log", "help"})


def _cycle_agent_is_preamble_only(agent) -> bool:
    """True when this saved agent is a preamble-only statement — one or
    more calls with NO `WHEN ... DO ...` pair at all (the plan's own
    canonical worked example: `order(...)` alone, nothing else).

    Why this matters: a preamble-only statement's `conditions` field is
    NOT a real breach condition — the frontend compiler emits the same
    always-true sentinel leaf (`avail_margin@funds.any_acct >=
    -999999999`) the existing `market-open-nse` scheduled agent uses
    purely to drive a `fire_at_time` gate (see
    `agentsGrammar.test.js`'s "preamble-only statement" fixture). Without
    this guard, that sentinel would match on EVERY tick, and
    `_v2_send_rich_alert()` sends its rich alert log record
    UNCONDITIONALLY on a match — it never checks `agent.events` at all
    (that check only happens afterward, in `dispatch()`, for the
    telegram/email/ntfy channels `_v2_send_rich_alert` itself does NOT
    own) — so a preamble-only agent with no real condition would fire a
    spurious "breach" alert every cooldown window forever, burn
    `lifespan_max_fires`, and flip `status` to `cooldown`/back. Confirmed
    by reading `_v2_send_rich_alert`'s body: it logs
    `extra={"alert_event": "rich_alert", ...}` on every call with no
    channel-membership gate.

    Discriminator (backend-only, no new compiled field needed):
    `preamble` is non-empty AND `actions`/`events` are BOTH empty.
    Every pre-existing agent (predating this plan) has `preamble` NULL/
    absent — the compiled field is only spliced in when non-empty (see
    `compileAgentStmt`) — so this is False for all of them, by
    construction. A statement with a real `WHEN ... DO ...` pair always
    produces a non-empty `actions` or `events` — the compiler itself
    rejects `DO nop` (`DO must have at least one real action or alert`)
    — so this can never misclassify a genuine conditional agent that
    also happens to carry preamble calls (preamble + WHEN/DO coexist;
    only the preamble-ONLY case, no WHEN/DO at all, trips this).

    Type-checked, not just truthy-checked: `agent.preamble` is required
    to be a genuinely non-empty `list` (the real JSONB column's only two
    possible decoded shapes are `None` or a `list` — never anything
    else). A bare truthy check (`bool(getattr(agent, "preamble", None))`)
    mis-fired on a plain `MagicMock()` test double that never explicitly
    sets `.preamble` — Python auto-vivifies an unset Mock attribute into
    a fresh child Mock, which is truthy by default — misclassifying an
    agent with real `actions=[]`/`events=[]` (both empty, as
    `test_agent_suppression.py`'s own low-tier test agent has) as
    preamble-only and silently discarding its real matches. Confirmed
    via a live regression in that file before this fix."""
    preamble = getattr(agent, "preamble", None)
    if not isinstance(preamble, list) or not preamble:
        return False
    return not (getattr(agent, "actions", None) or []) \
        and not (getattr(agent, "events", None) or [])


def _cycle_preamble_has_once_entries(preamble: list) -> bool:
    """True when `preamble` contains at least one entry that belongs to
    the once-per-activation bucket (anything that isn't `log`/`help`/
    `alert` — see `_cycle_run_preamble`). Used to skip the atomic DB
    claim entirely for a preamble made up only of every-cycle entries,
    the common case for a diagnostic-only preamble."""
    for entry in preamble or []:
        if isinstance(entry, dict) and entry.get("type") not in (
            "log", "help", "alert",
        ):
            return True
    return False


def _cycle_preamble_entry_is_cooldown_gated(entry: dict) -> bool:
    """True for a preamble entry that must respect the windowed alert/
    log cooldown (Design item 2): `alert`, and `log` entries whose level
    is NOT `debug`. `help` is never gated (a read-only catalog lookup
    with no notification channel involved — nothing to rate-limit).
    `debug(x)` sugar — which always compiles to `log(level="debug",
    ...)` — is ALSO never gated: Design item 0.B's own rationale for
    running it every cycle ("dynamic state, re-observed each time") and
    the structural DEBUG exemption (a DEBUG-level record can never reach
    a real notification channel regardless) both mean there is no
    notification-spam risk to rate-limit in the first place."""
    if not isinstance(entry, dict):
        return False
    etype = entry.get("type")
    if etype == "alert":
        return True
    if etype == "log":
        return (entry.get("params") or {}).get("level") != "debug"
    return False


def _cycle_preamble_has_cooldown_gated_entries(preamble: list) -> bool:
    """True when `preamble` contains at least one cooldown-gated entry
    (see `_cycle_preamble_entry_is_cooldown_gated`). Used to skip the
    cooldown claim entirely for a preamble with none — e.g. one made up
    only of `help`/`debug(x)` calls."""
    return any(_cycle_preamble_entry_is_cooldown_gated(e) for e in preamble or [])


class _PreambleAlertAgentView:
    """Lightweight read-only proxy so a preamble `alert(...)` entry's own
    `events` list can be dispatched through the EXACT SAME
    `events.dispatch()` function a matched cycle agent's own `events`
    field already uses — without mutating the real ORM `Agent` row's
    `events` column in place (which would mark it dirty for the next
    commit and risk persisting the preamble's transient events list as
    the agent's real stored `events`).

    `events` is the preamble entry's own list. `actions` is forced to
    `[]` so `dispatch()`'s `_describe_actions(agent.actions)` call never
    describes this agent's real DO-gated actions inside a preamble
    alert's body. Every other attribute (`id`, `slug`, `name`, `tier`,
    `topic`, …) delegates to the real agent unchanged — `dispatch()`
    reads `agent.id` to persist the `agent_events` row under this
    agent's own real id, which is correct: it genuinely is this agent's
    alert, just not one tied to a condition match."""

    def __init__(self, agent, events: list):
        self._agent = agent
        self.events = events
        self.actions = []

    def __getattr__(self, name):
        return getattr(self._agent, name)
