"""Dispatch fan-out, topic-suppression and detail helpers, extracted from agent_engine.py."""



from backend.api.algo.actions import _is_row_ref_marker
# delegates to agent_engine.logger at call time (tests monkeypatch it)


def _ae_fanout_matches(latched_matches: list) -> list[dict]:
    """Collapse `latched_matches` (the escalation-gated subset that
    actually fired THIS tick — see `_cycle_maybe_buffer_fire`, which
    stamps this as `effective = _v2_apply_escalation_gate(...)`, i.e.
    "what really fired", as opposed to the raw `matches` list which can
    also be extended with a SIBLING agent's rows by
    `_cycle_dispatch_survivors`'s topic-tier merge — using the raw list
    here would leak another agent's row data into this agent's action
    execution) into the list of per-execution match entries
    `_ae_dispatch_survivor_entry` fires `agent.actions` against, once per
    entry (Sprint 16 fan-out).

    Aggregate/synthetic matches — classified by SCOPE SHAPE via
    `_ae_is_aggregate_match` (every `positions.total` / `holdings.total`
    / `funds.total`-scoped leaf's row, and the `not` composite's
    synthetic `{'not': inner}` entry; NOT by whether `account` happens
    to be `None` — fixed, see that function's docstring: a `quote.
    tracked` match has `account=None` but is a genuine per-row match,
    never aggregate) — collapse to EXACTLY ONE execution with
    `account='TOTAL'`, using the first such match's row. This is the
    backward-compatibility
    guarantee: an agent built entirely from aggregate-scoped leaves fires
    exactly once today (each such leaf's scope selector returns at most
    one TOTAL row), and must keep firing exactly once after fan-out —
    including the edge case of an `any[]`/`all[]` combining MULTIPLE
    aggregate leaves that all happen to breach the same tick (e.g.
    `loss-positions-total`'s 4-leaf `any[]`, every leaf scoped to
    `positions.total` — two or more could legitimately co-breach in one
    tick; today's code only ever executes `agent.actions` once
    regardless, so fan-out must not turn that into 2+ fires).

    Real per-row matches (`positions.any_acct`, `positions.expiring_today`,
    etc. — `account` is a genuine, non-TOTAL account id) each get their
    own execution, EVEN WHEN two matches share the same account with
    different rows (e.g. two different MCX contracts both expiring today
    in the same account) — fan-out is per matched ROW, not per account.

    Same-row duplicate guard: a condition tree can combine two DIFFERENT
    leaves over the SAME underlying row (e.g. `loss-funds-negative`'s
    `any[cash<0, avail_margin<0]` on `funds.any_acct` — one account
    breaching BOTH legs at once produces two match entries for the
    identical row). Deduped by row identity `(scope, account,
    tradingsymbol, exchange, product)` — the first entry for a given
    identity wins, later ones are dropped — so one real-world breach
    never becomes two executions.
    """
    if not latched_matches:
        return []
    aggregate_entry = None
    per_row: list[dict] = []
    seen_identities: set = set()
    for m in latched_matches:
        if _ae_is_aggregate_match(m):
            if aggregate_entry is None:
                aggregate_entry = m
            continue
        identity = _ae_row_identity(m)
        if identity in seen_identities:
            continue
        seen_identities.add(identity)
        per_row.append(m)
    out: list[dict] = []
    if aggregate_entry is not None:
        out.append(aggregate_entry)
    out.extend(per_row)
    return out


def _ae_is_aggregate_match(m: dict) -> bool:
    """Shared aggregate/synthetic classifier for a v2 condition match
    entry — used by both `_ae_fanout_matches` (dedup pass) and
    `_ae_dispatch_actions` (row-binding gate) so the two can never
    drift apart.

    Classifies by SCOPE SHAPE, never by whether `account` happens to be
    None (fixed — see CLAUDE.md "Alert evaluation and latching" /
    Sprint 21 notes). The pre-fix version checked `m.get('account') in
    (None, 'TOTAL')`, which silently misclassified every `quote.tracked`
    match as aggregate — `quote.tracked` rows carry NO account dimension
    at all (market data belongs to no account — see
    `grammar_tokens.scope_quote_tracked._scope_quote_tracked`'s own
    docstring), so `account` is
    always None on a real, specific, symbol-filtered match, not because
    the match is an aggregate/TOTAL row.

    True when:
      - the entry has no `scope` key at all — the `not` composite's
        synthetic `{'not': inner}` entry (see `evaluate()`'s `not`
        branch in agent_evaluator.py) is the only shape this covers;
        it carries no row to bind, by construction.
      - `scope` ends with `.total` — the three account-level TOTAL
        summary scopes (`positions.total` / `holdings.total` /
        `funds.total` — the only scope tokens ending in `.total` in
        `grammar.py`'s SCOPE_REGISTRY).
      - `account == 'TOTAL'` literal — belt-and-suspenders: every real
        `.total`-scope row already carries this sentinel (see
        `grammar_tokens.scope_positions_total._scope_positions_total`
        et al.), so this is
        redundant with the scope-suffix check above today, but guards
        against a future scope that sets the sentinel without itself
        ending in `.total`.

    Every other match (including `quote.tracked`, whose rows have
    `account=None` but a real `scope='quote.tracked'`) is a genuine
    per-row match and must bind its row for `$row`-referencing actions.

    DSL dataframe-access gaps, item 3 — a FOURTH, independent
    condition: `m.get('rowset_aggregate') is True`. A row-set aggregate
    leaf (`count`/`sum(column)`/`max(column)`/`avg(column)` —
    `agent_evaluator._eval_leaf_rowset_aggregate`) reduces across every
    row of its scope snapshot into ONE value; there is no single "the
    row that matched" to bind, regardless of the scope's own suffix
    (`sum(qty)@positions.any_acct` is not `.total`-scoped, but must
    still classify as aggregate). Aggregate classification is now a
    function of (scope suffix OR metric choice) — this check is
    additive; it never weakens the three existing scope-shape checks
    above, which stay untouched.
    """
    if 'scope' not in m:
        return True
    scope_tok = m.get('scope')
    if isinstance(scope_tok, str) and scope_tok.endswith('.total'):
        return True
    if m.get('account') == 'TOTAL':
        return True
    if m.get('rowset_aggregate') is True:
        return True
    return False


def _ae_row_identity(m: dict) -> tuple:
    """Row-identity key for `_ae_fanout_matches`' dedup pass — two match
    entries referring to the SAME underlying row (same scope, account,
    and — for per-symbol scopes — the same tradingsymbol/exchange/
    product) collapse to one execution regardless of which leaf(s)
    produced them. Account-level summary rows (funds/positions/holdings
    `*_acct` scopes) have no tradingsymbol, so those three fields are
    `None` for every row at that scope — which is exactly the desired
    behavior: scope+account alone is already a full identity for a
    one-row-per-account summary frame.

    Sprint 21 — also includes `order_id` (None on every pre-existing row
    shape, which never carries that key — purely additive, no behavior
    change for positions/holdings/funds/watchlist). Without it, two
    genuinely distinct open `orders.any_acct` rows for the same account/
    symbol/exchange (e.g. two separate limit orders resting on the same
    contract) would collapse to one identity and silently drop one of
    them from `$row`-ref fan-out."""
    row = m.get('row') or {}
    return (
        m.get('scope'), m.get('account'),
        row.get('tradingsymbol'), row.get('exchange'), row.get('product'),
        row.get('order_id'),
    )


def _ae_actions_use_row_ref(actions: list | None) -> bool:
    """True when at least one action in `actions` references a bare-NAME
    matched-row column (the `{"$row": "<name>"}` marker — see
    `actions.py:resolve_row_ref_params`).

    Fan-out (`_ae_dispatch_survivor_entry`) activates ONLY when this is
    True. No currently-existing agent (seeded or operator-authored) can
    contain `$row` — it is a brand-new marker the Sprint 16 CLI compiler
    introduces — so this makes the backward-compatibility guarantee true
    BY CONSTRUCTION for every agent that predates this feature, not just
    ones whose condition scope happens to be aggregate. It also protects
    whole-scope "sweep" actions (`chase_close_positions`, `cancel_all_
    orders`, `expiry_auto_close` — each already scans/closes everything
    in scope in ONE call) from being re-invoked once per matched row,
    which would be actively harmful (N redundant close sweeps racing each
    other, not N correct partial actions) for an agent whose action
    doesn't reference per-row data at all. Fan-out is reserved for
    actions that explicitly ask for row-bound values via bare-NAME
    syntax (`close_position(account=account_id, symbol=symbol)`)."""
    for action in actions or []:
        params = action.get('params') if isinstance(action, dict) else None
        if not isinstance(params, dict):
            continue
        if any(_is_row_ref_marker(v) for v in params.values()):
            return True
    return False


# Tier rank for topic-suppression. Lower = higher priority.
_TIER_RANK = {'critical': 0, 'high': 1, 'medium': 2, 'low': 3}


def _ae_has_actions(agent) -> bool:
    """True when the agent carries at least one action.

    Fix #7 — action-bearing agents (e.g. loss-pos-total-auto-close's
    `chase_close_positions` kill-switch) must NEVER be suppressed by
    topic-tier dedup, regardless of tier. Before this fix, a suppressed
    entry ran no action at all (`_ae_dispatch_suppressed_entry` is
    audit-log-only) — if a notify-only critical-tier sibling in the same
    topic happened to win, the auto-close kill-switch would silently
    never fire."""
    return bool(getattr(agent, 'actions', None))


def _ae_topic_winner(group: list[dict]) -> dict:
    """Return the winning entry for a topic group.

    Fix #7 — an action-bearing agent always wins over a notify-only one
    (a kill-switch must always execute), regardless of tier. Among
    entries with the same action-bearing status, the highest-priority
    tier wins (lower `_TIER_RANK`). Ties keep group order, which the
    caller sorts by agent id so `run_priority` never changes the survivor.
    Extracted from _compute_topic_suppression to reduce CC there."""
    def sort_key(e: dict) -> tuple:
        agent = e['agent']
        return (
            0 if _ae_has_actions(agent) else 1,
            _TIER_RANK.get(getattr(agent, 'tier', 'medium'), 99),
        )
    return min(group, key=sort_key)


def _ae_suppressed_in_group(group: list[dict], suppressed: dict,
                            merge_map: dict) -> None:
    """Populate `suppressed` with every non-winner entry in this topic
    group EXCEPT action-bearing ones (fix #7 — never suppress a
    kill-switch), and fold each suppressed entry's matches into
    `merge_map[winner_agent_id]` so the winner's alert body still
    surfaces every row (fix #7 — extending dedup to equal-tier siblings
    must not silently drop information the operator would otherwise see).
    Extracted from _compute_topic_suppression to reduce CC there."""
    winner = _ae_topic_winner(group)
    winner_agent = winner['agent']
    for entry in group:
        agent = entry['agent']
        if agent is winner_agent or _ae_has_actions(agent):
            continue
        suppressed[agent.id] = winner_agent.slug
        merge_map.setdefault(winner_agent.id, []).extend(entry.get('matches') or [])


def _compute_topic_suppression(pending: list[dict]) -> tuple[dict[int, str], dict[int, list]]:
    """
    Given the list of buffered fires from a single run_cycle, return
    (suppressed_agent_id → suppressing_agent_slug, winner_agent_id →
    extra matches merged in from suppressed same-topic siblings).

    Rule (fix #7): within each topic, one entry wins per tick — an
    action-bearing agent always wins over a notify-only one; among
    non-action entries, dedup is extended to cover EQUAL-tier siblings
    too, not just strictly-lower tiers (previously two same-tier agents
    in one topic both pushed separately — prod repro: `loss-rate-acct` +
    `loss-positions-total`, both critical, ~3s apart). Every OTHER
    non-action-bearing entry in the topic is suppressed (dispatch +
    actions skipped), with its matches merged into the winner's alert so
    the wider dedup never silently drops a row. Topic 'general' is
    opt-out — agents at the default tag don't participate, so legacy
    untagged agents behave exactly as before.

    Returns empty dicts when no suppression applies (single-fire ticks,
    all-untagged ticks).
    """
    by_topic: dict[str, list[dict]] = {}
    for entry in pending:
        agent = entry['agent']
        topic = getattr(agent, 'topic', 'general') or 'general'
        if topic == 'general':
            continue  # opt-out — no suppression on the default topic
        by_topic.setdefault(topic, []).append(entry)

    suppressed: dict[int, str] = {}
    merge_map: dict[int, list] = {}
    for topic, group in by_topic.items():
        if len(group) > 1:
            # Id order, not the run_priority load order: same survivor and
            # same merged-row order whatever the priorities.
            group.sort(key=lambda e: getattr(e['agent'], 'id', 0) or 0)
            _ae_suppressed_in_group(group, suppressed, merge_map)
    return suppressed, merge_map


def _ae_detail_json_nan_safe(detail: dict) -> str:
    """json.dumps a flat AgentEvent `detail` dict, replacing any NaN
    float with `None` first.

    2026-11-05 live operator report: "In agent log, I see many nan
    values in stringified json." A plain `json.dumps(detail)` does not
    raise on `float('nan')` — it emits a bare, unquoted `NaN` token,
    which is valid for Python's own lenient encoder/decoder but not
    valid JSON, and survives verbatim in this column (`AgentEvent.
    detail` is plain `Text`, not `JSONB`, so nothing downstream
    validates it as JSON either). A chase-terminal `slippage`/
    `final_price` computed from a broker price that was itself NaN
    (same missing-vs-zero trap as `_chase_build_tasks`'s already-fixed
    `str(p.get('product') or 'NRML')` bug — `nan or x` evaluates to
    `nan`, never `x`, because `bool(float('nan'))` is `True`) is the
    likely source. `x != x` is the standard NaN self-inequality check
    (same convention `chase.py` already uses elsewhere) — avoids a
    pandas/numpy import for a plain dict of Python scalars."""
    import json as _json
    safe = {
        k: (None if isinstance(v, float) and v != v else v)
        for k, v in detail.items()
    }
    return _json.dumps(safe)
