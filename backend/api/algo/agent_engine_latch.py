"""Pure latch / evalresult / dedup helpers, extracted from agent_engine.py."""

from datetime import timedelta


from backend.api.algo.events import EvalResult
# delegates to agent_engine.logger at call time (tests monkeypatch it)


# Ops for which "worse" has a well-defined direction. -1 ⇒ smaller is
# worse (loss thresholds); +1 ⇒ larger is worse. Ops absent from this map
# (==, !=, in, not_in, between) have no ordered "worse" direction — they
# get a plain cooldown-gated re-latch with no hysteresis/escalation math,
# same as a boolean condition (e.g. is_itm/is_future).
_ORDERED_OPS_WORSE_DIR = {'<': -1, '<=': -1, '>': 1, '>=': 1}


# Re-arm band — how far PAST the threshold a value must recover before
# the latch clears (fix #9 hysteresis). 0.2 = must recover to within 80%
# of the threshold's magnitude, not merely tick back over the line.
_V2_REARM_BAND = 0.2


def _latch_key(agent_slug: str, m: dict) -> tuple:
    """Per-leaf, per-account-or-underlying (AND per-symbol when the
    matched row carries one) latch key. `m` is a match/observation dict
    from `agent_evaluator` — has 'metric', 'scope', 'account',
    'underlying', and (per-row) a 'row' dict carrying the full matched
    row, including 'tradingsymbol' for any positions.* per-symbol scope.

    Fix A (underlying-divergence feature) — `positions.any_underlying`
    matches carry no 'account' at all (they roll up across every account
    holding that underlying), so without the `m.get('underlying')`
    fallback, every underlying's breach would collapse onto the SAME
    'TOTAL' latch key — one underlying's re-alert timing would silently
    gate every other underlying's, and a genuine recovery/escalation on
    one underlying would corrupt another's state. Account still wins
    when both are present (shouldn't happen in practice — the two scope
    families are mutually exclusive on any one match — but preserves the
    pre-existing account-keyed behaviour unconditionally).

    Fix B (Sprint 1 foundation, `positions.any_symbol`) — a fan-out
    per-symbol scope returns MULTIPLE rows for the SAME account in one
    tick (e.g. two different option legs in account ZG0790). The bug
    this closes: "two different legs in the same account can collapse
    onto one latch" — a plain lower-priority OR-fallback (checked only
    when account is ABSENT, mirroring Fix A's style literally) would be
    a no-op here, since a real position row always carries a truthy
    `account`. `tradingsymbol` is therefore folded in as an ADDITIONAL
    dimension ALONGSIDE account/underlying, not a lower-priority
    alternative to them — appended to the base identity string only
    when the matched row actually carries one.

    `tradingsymbol` is read from the matched row (`m.get('row', {}).
    get('tradingsymbol')`) — per-row leaves never promote a top-level
    'tradingsymbol' key onto the match entry itself (only 'account'/
    'underlying' are promoted, see `agent_evaluator._eval_leaf_per_row`),
    so this reads the SAME full row every per-row metric resolver
    already reads via `m['row']`.

    Byte-identical for every match that carries no 'tradingsymbol' — an
    account/underlying/TOTAL-scoped aggregate match's `row` is `{}` (or
    has no symbol column), so the appended suffix is skipped entirely
    and the returned 4-tuple's last element is EXACTLY the old
    `account_or_underlying` string. This preserves every existing
    hand-built/persisted key for `positions.total`/`positions.any_acct`/
    `positions.any_underlying`/`funds.*`/`holdings.*` etc. unchanged —
    including hydration from already-written `agent_events.detail` rows
    predating this fix, which never carried a row with a symbol anyway
    for those scopes."""
    base = m.get('account') or m.get('underlying') or 'TOTAL'
    symbol = (m.get('row') or {}).get('tradingsymbol')
    if symbol:
        base = f"{base}|{symbol}"
    return (agent_slug, m.get('metric'), m.get('scope'), base)


def _v2_recovered_past_band(obs: dict) -> bool:
    """True when an OBSERVED non-breaching row has recovered past the
    hysteresis re-arm band (fix #9), not merely back over the raw
    threshold line. Only called for rows the evaluator actually saw this
    tick (`fired=False` in `Context.observations`) — a row that's simply
    absent from observations (fetch failure/timeout/empty frame) is
    handled by the caller and never reaches this function (fix #5)."""
    op = obs.get('op')
    worse_dir = _ORDERED_OPS_WORSE_DIR.get(op)
    if worse_dir is None:
        return True  # non-ordered op — plain re-arm, no hysteresis math
    try:
        thr = float(obs.get('threshold'))
        val = float(obs.get('value'))
    except (TypeError, ValueError):
        return True
    if thr == 0:
        return True  # no magnitude to band against
    rearm_at = thr - worse_dir * _V2_REARM_BAND * abs(thr)
    return (val - rearm_at) * worse_dir < 0


def _v2_leaf_should_fire(agent_slug: str, m: dict, now, cooldown_min: float,
                         store: dict) -> bool:
    """Per-(metric, scope, account) re-alert gate (fixes #8 + #9).

    - First breach for this key (no latch) → always fires.
    - Otherwise: never re-fires inside `cooldown_min` of the last fire
      for THIS key — the caller passes the AGENT's own
      `cooldown_minutes` (fix #8; the old code read the global
      `cfg['cooldown_min']` default for rate agents regardless of the
      agent's configured value).
    - Past cooldown, an ordered-op leaf only re-fires once the value has
      moved at least one more |threshold| unit further in the "worse"
      direction since the last alert (escalation — fix #9: a
      monotonically-worsening breach must eventually re-alert, not stay
      silent forever). Zero-threshold leaves (e.g. `cash < 0`) have no
      escalation step — cooldown elapsed alone re-arms them, since
      "worse by another $0" is meaningless.
    - Non-ordered ops (==, in, between, …) simply re-fire once cooldown
      has elapsed.

    `store` is the latch dict to read (see `_v2_reconcile_latch` for why
    this is parametrised rather than reading the module-level `_V2_LATCH`
    directly — sim runs use an isolated per-run store).
    """
    key = _latch_key(agent_slug, m)
    prev = store.get(key)
    if prev is None:
        return True
    if (now - prev['ts']) < timedelta(minutes=cooldown_min):
        return False
    worse_dir = _ORDERED_OPS_WORSE_DIR.get(m.get('op'))
    if worse_dir is None:
        return True
    try:
        thr = float(m.get('threshold'))
        val = float(m.get('value'))
        prev_val = float(prev.get('val'))
    except (TypeError, ValueError):
        return True
    step = abs(thr)
    if step == 0:
        return True
    moved = (val - prev_val) * worse_dir
    return moved >= step


def is_grammar_tree(cond) -> bool:
    """True when `cond` is a structurally plausible grammar tree."""
    if not isinstance(cond, dict):
        return False
    if '$ref' in cond:
        # Fragment reference — validator will resolve + recurse.
        return True
    if 'all' in cond or 'any' in cond or 'not' in cond:
        return True
    return 'metric' in cond and 'scope' in cond


def _v2_real_matches(matches: list) -> list[dict]:
    """The matches that can be rendered. A `not` node emits a synthetic
    `{'not': inner}` entry with no metric, value or row (#218)."""
    return [m for m in matches if m.get('metric')]


def _v2_build_evalresult(matches, agent_name: str, *, replay_mode: bool = False,
                         latched_matches: list | None = None) -> EvalResult:
    """
    Wrap v2 matches into an EvalResult so the existing dispatch() function
    (which renders the Telegram/email body) can consume them unchanged.

    `replay_mode` is stamped into `detail` (not just threaded through
    `sim_mode`) so `_hydrate_latch_from_rows` can positively identify and
    skip replay-authored agent_events rows on process restart — replay
    ticks pass `sim_mode=False` (deliberately distinct from real sim
    runs, see `_cycle_process_agent`), so the SQL-level
    `AgentEvent.sim_mode.is_(False)` hydration filter alone does NOT
    exclude them. Piggybacking on `detail` (JSON, no migration needed)
    rather than changing what `sim_mode` means for dispatch()/actions —
    that would also flip replay's alert-banner/action-execution
    behavior, a materially larger and separate change than this fix.

    `latched_matches` — fix for the "hydration latches raw matches,
    not just the escalation-gated ones" bug (2026-10). `matches` is the
    FULL raw breaching list (used for `condition_text` / the alert body
    — operators must still see every currently-breaching leaf, gated or
    not). But a single tick can contain a MIX of leaves: some that just
    passed `_v2_apply_escalation_gate` (and thus updated `_V2_LATCH`
    this tick) and others on the SAME agent that are still gated
    (cooldown not elapsed / not escalated enough) — only possible
    because a non-empty `effective` subset lets the whole tick dispatch
    even though other leaves in `matches` didn't individually pass the
    gate. Storing the full raw `matches` list as the hydration source
    (old behavior) meant a gated leaf's WORSE, NOT-YET-ACTIONED value
    got latched on restart instead of its true last-fired value,
    delaying/missing real re-alerts post-deploy. `latched_matches`
    carries ONLY the subset that actually updated `_V2_LATCH` this tick
    (the caller's `effective` list) — `_hydrate_latch_from_rows` reads
    this field (falling back to `matches` for rows written before this
    fix). Defaults to `matches` when the caller has no escalation-gated
    subset to report (e.g. `bypass_suppression` sim runs, where
    effective == matches by construction).
    """
    # Compact one-liner per match: "scope metric=value (threshold)"
    lines = []
    shown = _v2_real_matches(matches)
    for m in shown[:10]:  # cap — long lists get truncated
        val = m.get('value')
        try:
            val_str = f"{val:,.2f}" if isinstance(val, (int, float)) else str(val)
        except Exception:
            val_str = str(val)
        lines.append(
            f"{m.get('scope','?')} {m.get('metric','?')}={val_str} "
            f"({m.get('op','?')} {m.get('threshold','?')})"
        )
    if len(shown) > 10:
        lines.append(f"... +{len(shown) - 10} more")
    condition_text = " | ".join(lines) or agent_name
    detail: dict = {
        'matches': matches,
        'latched_matches': matches if latched_matches is None else latched_matches,
        'grammar': 'v2',
    }
    if replay_mode:
        detail['replay_mode'] = True
    return EvalResult(
        triggered=bool(matches),
        condition_text=condition_text,
        detail=detail,
    )


def _v2_dedup_exact_matches(matches: list) -> list:
    """Collapse byte-for-byte duplicate matches — the same leaf can
    appear more than once in one agent's `evaluate()` output when it is
    referenced both as a bare top-level `any[]` item AND as the gate
    leaf inside a nested `all[]` branch (e.g. `loss-positions-total`'s
    leaf 1, which both fires on its own at top level AND gates leaf 2's
    rate pair). `_eval_all`'s own AND-join logic (Fix #2/Fix B,
    agent_evaluator.py) legitimately re-includes a gate leaf's match in
    its own output when the AND is satisfied — correct for the join
    logic itself, but it means the SAME breach would otherwise render
    twice, double-count in `_ae_group_alert_rows`'s grouping, and
    duplicate the per-leaf latch-key list `_v2_apply_escalation_gate`
    sees. Keeps the first occurrence, preserves order.

    This runs for EVERY agent at the shared `_cycle_evaluate_agent` call
    site, not only `loss-positions-total` — so the dedup key must be
    safe for a genuine multi-row fan-out, e.g. two different ITM legs of
    the SAME account/underlying on `positions.expiring_today`, each
    producing `is_itm == 1.0`. Without a per-row identity component,
    those two REAL, DISTINCT matches would collapse into one and a
    `$row`-targeted close action would silently skip the second leg.
    `row.get('tradingsymbol')` is included in the key for exactly this
    reason — the TOTAL-scoped matches this fix was built for (no
    per-symbol row at all) key on `None` there for every member, so they
    still collapse correctly; a genuine per-symbol fan-out does not.

    A match with no `'metric'` key at all (a `not` synthetic match, or a
    bare `log`-leaf match — neither carries one) is NEVER deduped — it
    is passed through unconditionally, since there is no leaf identity
    to safely key on, and every such match would otherwise share the
    single key `(None, None, ..., None)` and collapse into one."""
    seen = set()
    out = []
    for m in matches:
        metric = m.get('metric')
        if metric is None:
            out.append(m)
            continue
        row = m.get('row') or {}
        key = (
            metric, m.get('scope'), m.get('op'),
            m.get('threshold'), m.get('value'),
            m.get('account'), m.get('underlying'),
            row.get('tradingsymbol'),
        )
        if key in seen:
            continue
        seen.add(key)
        out.append(m)
    return out
