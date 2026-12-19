"""Cycle-agent GIVEN bindings, extracted from agent_engine.py."""
import re

from backend.api.algo.agent_evaluator import _resolve_metric_fn
from backend.api.algo.expr_eval import eval_expr, ExprError
from backend.api.algo.grammar_registry import REGISTRY
from backend.shared.helpers.ramboq_logger import get_logger

logger = get_logger("backend.api.algo.agent_engine")


_GIVEN_BARE_METRIC_SCOPE_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)@([A-Za-z_][A-Za-z0-9_.]*)$"
)


class _GivenUnresolvedSentinel:
    """Marks a GIVEN binding whose value could not be resolved this tick
    (per-row-scope Phase-1 limitation, unknown metric/scope, or a scope-
    selector/metric-resolver runtime failure) — the warning is already
    logged at the point this sentinel is returned; the caller simply
    leaves the binding's name OUT of the bindings dict rather than
    storing `None`, so a later binding referencing it by name fails with
    `expr_eval`'s own "undefined name" `ExprError` (handled the same way
    as any other GIVEN-evaluation failure), never silently treated as a
    real value."""


_GIVEN_UNRESOLVED = _GivenUnresolvedSentinel()


def _given_binding_bare_metric_scope(expr: str) -> "re.Match | None":
    """True iff `expr` (after stripping whitespace) is EXACTLY a bare
    `metric@scope` reference — no operator character anywhere (the
    fullmatch itself enforces this: a string containing `+ - * / % ( ) "
    '` etc. cannot match this identifier-only pattern). `scope` may
    itself contain dots (e.g. `positions.total`)."""
    return _GIVEN_BARE_METRIC_SCOPE_RE.fullmatch(expr.strip())


def _given_resolve_bare_metric_scope(match: "re.Match", v2_ctx, agent_slug: str):
    """Resolve a bare `metric@scope` GIVEN binding using the EXISTING
    scope-selector + metric-resolver machinery `agent_evaluator._eval_leaf`
    already uses (`REGISTRY.scope()` / `_resolve_metric_fn()`) —
    restricted to AGGREGATE scopes only (Phase 1): a scope that selects
    more than one row this tick has no single well-defined value, so
    that case logs a warning and returns `_GIVEN_UNRESOLVED` rather than
    guessing which row's value to use or crashing. A scope that selects
    zero rows (data not loaded yet this tick) resolves to `None` — same
    "missing, not a bug" treatment every other metric resolver in this
    codebase already uses.

    Known limitation, not a new risk introduced by this feature: several
    aggregate metrics are `.fillna(0)` upstream (the background summary
    builder that produces `sum_positions`/`df_margins`), so a degraded/
    partial fetch can render as a real `0.0` here rather than `None` —
    a GIVEN-computed ALERT message built from that value could then
    read e.g. "Loss: 0" instead of genuinely reflecting missing data.
    This is the exact same upstream behavior every other metric/scope
    leaf in this codebase already lives with; GIVEN just makes it
    visible in prose (a computed message) rather than only a number on
    a grid row.
    """
    metric_tok, scope_tok = match.group(1), match.group(2)
    scope_fn = REGISTRY.scope(scope_tok)
    metric_fn = _resolve_metric_fn(metric_tok, scope_tok)
    if scope_fn is None or metric_fn is None:
        logger.warning(
            f"Agent [{agent_slug}]: GIVEN binding references unknown "
            f"metric/scope '{metric_tok}@{scope_tok}'"
        )
        return _GIVEN_UNRESOLVED
    try:
        rows = scope_fn(v2_ctx) or []
    except Exception as e:
        logger.warning(
            f"Agent [{agent_slug}]: GIVEN binding '{metric_tok}@{scope_tok}' "
            f"scope selector failed: {e}"
        )
        return _GIVEN_UNRESOLVED
    # DSL dataframe-access gaps, item 3 — a row-set aggregate metric
    # (count/sum/max/avg) has the DIFFERENT `(ctx, rows, scope_tok)`
    # calling convention `agent_evaluator._eval_leaf_rowset_aggregate`
    # uses, not the ordinary `(ctx, row)` every other metric resolver
    # takes, and it is MEANT to reduce over several rows at once — the
    # `len(rows) > 1` "unsupported per-row scope" restriction below
    # exists for ordinary per-row metrics only and must not apply here.
    # Checked BEFORE that restriction so e.g. `x = count@positions.
    # expiring_today` actually computes a real aggregate instead of
    # always hitting "unsupported in this phase". An empty `rows` is
    # still `None` (unavailable this tick), same convention
    # `_eval_leaf_rowset_aggregate` itself uses.
    if getattr(metric_fn, 'rowset_aggregate', False):
        if not rows:
            return None
        try:
            return metric_fn(v2_ctx, rows, scope_tok)
        except Exception as e:
            logger.warning(
                f"Agent [{agent_slug}]: GIVEN binding metric '{metric_tok}' "
                f"failed on scope '{scope_tok}': {e}"
            )
            return _GIVEN_UNRESOLVED
    if len(rows) > 1:
        logger.warning(
            f"Agent [{agent_slug}]: GIVEN binding '{metric_tok}@{scope_tok}' "
            f"references a per-row scope ({len(rows)} rows selected this "
            f"tick) — unsupported in this phase, skipping this binding"
        )
        return _GIVEN_UNRESOLVED
    if not rows:
        return None
    try:
        return metric_fn(v2_ctx, rows[0])
    except Exception as e:
        logger.warning(
            f"Agent [{agent_slug}]: GIVEN binding metric '{metric_tok}' "
            f"failed on scope '{scope_tok}': {e}"
        )
        return _GIVEN_UNRESOLVED


class _GivenCaseInsensitiveNamespace(dict):
    """`eval_expr` namespace wrapper for GIVEN operator-expression
    bindings — lowercases key lookups so an `expr` string's verbatim
    `Name` reference (rendered exactly as the operator typed it, e.g.
    `P` in `D = P * 2` — the decompiler's "read expr back verbatim"
    rule means this text is never re-cased) resolves against
    `_cycle_evaluate_given_bindings`'s `bindings` dict, which is keyed
    by `name.lower()` (matching the frontend compiler's own lowercase-
    everywhere convention for every REFERENCE to a binding — `$given`
    markers in `parts`/DO-action-params/ALERT-messages are all
    `.toLowerCase()`'d at compile time, while a binding's own `name`
    field in the compiled JSON preserves the operator's original typed
    case). A pure, no-op wrapper for any namespace that's already
    all-lowercase (the common case). Does not modify `expr_eval.py`
    itself — `_eval_name` just does `namespace[node.id]`, which Python
    dispatches to this subclass's own `__getitem__` transparently."""
    def __getitem__(self, key):
        return super().__getitem__(key.lower() if isinstance(key, str) else key)

    def __contains__(self, key):
        return super().__contains__(key.lower() if isinstance(key, str) else key)


def _given_format_part_value(value) -> str:
    """Format an earlier-resolved GIVEN binding's value as a string
    segment for a `parts`-array binding. A `float` with no fractional
    part renders as a plain integer string (no trailing `.0` — e.g.
    `-60000.0` -> `"-60000"`, matching how an operator would expect a
    whole-number P&L to read in a message); everything else uses
    Python's normal `str()`."""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _given_resolve_parts(parts: list, bindings: dict, agent_slug: str):
    """Resolve a `parts`-array GIVEN binding WITHOUT ever calling
    `expr_eval.eval_expr`.

    The frontend compiler classifies an operator-expression GIVEN
    binding by a static property: if its arith-AST contains ANY string
    literal anywhere, it compiles to `{"name": ..., "parts": [...]}`
    instead of `{"name": ..., "expr": ...}` — because `eval_expr`'s
    string-concat path is deliberately strict (no implicit str/number
    coercion, since it sits directly upstream of real order placement),
    so a message like `"Loss: " + p` over a NUMERIC metric `p` can never
    evaluate via `eval_expr` at all (confirmed: raises `ExprError`).
    Pure-number-math bindings (no string literal anywhere) keep using
    `expr`/`eval_expr` exactly as before — zero change to that path.

    A "part" is either a plain string (a literal segment, used as-is)
    or `{"$given": "<name>"}` (a reference to an EARLIER-bound name in
    THIS agent's own `bindings` dict — declaration order is enforced by
    the frontend compiler and by this function's own caller, so a
    referenced name is always already resolved by the time it's looked
    up here). Parts are concatenated in order.

    Returns the final concatenated string — RAW, deliberately NOT masked
    here. Masking is applied at the MESSAGE boundary instead (where this
    string is actually about to be used as alert text —
    `events._resolve_given_message`, which both the rich-alert path
    (`_v2_rich_alert_custom_message`) and the ordinary `dispatch()` path
    share), not at storage time: this same `bindings` dict is also what
    `actions.py:resolve_given_ref_params` reads for a `{"$given": name}`
    DO-action param (e.g. a string-typed `tag`/`symbol`-adjacent field)
    — masking the stored value here would corrupt a legitimate, non-
    alert use of an account-shaped string (the compile-time guard
    explicitly allows a `parts`-built value into any string-typed
    param). Never raises: an unrecognized part shape, or a reference to
    a name missing from `bindings` OR resolved to `None` (never
    resolved, or its own resolution failed/returned missing data earlier
    this tick — same missing-vs-zero convention `resolve_given_ref_params`/
    `_resolve_given_message` already use), logs a warning and returns
    `_GIVEN_UNRESOLVED` — same graceful "skip only this binding" contract
    `_cycle_evaluate_given_bindings` already uses for a failed `expr`.
    """
    out: list[str] = []
    for part in parts:
        if isinstance(part, str):
            out.append(part)
            continue
        if isinstance(part, dict) and len(part) == 1 and "$given" in part:
            ref_name_raw = part["$given"]
            # The frontend compiler always lowercases a $given reference
            # (even though a binding's own `name` field preserves the
            # operator's original typed case) — `bindings` is keyed by
            # `name.lower()` for exactly this reason; lowercase here too
            # for defense-in-depth against any other producer of this
            # marker shape.
            ref_name = ref_name_raw.lower() if isinstance(ref_name_raw, str) else ref_name_raw
            if ref_name not in bindings or bindings[ref_name] is None:
                logger.warning(
                    f"Agent [{agent_slug}]: GIVEN parts binding references "
                    f"'{ref_name}', which did not resolve earlier this "
                    f"tick — skipping this binding"
                )
                return _GIVEN_UNRESOLVED
            out.append(_given_format_part_value(bindings[ref_name]))
            continue
        logger.warning(
            f"Agent [{agent_slug}]: GIVEN parts binding has an unrecognized "
            f"part {part!r} — skipping this binding"
        )
        return _GIVEN_UNRESOLVED
    return "".join(out)


def _cycle_evaluate_given_bindings(agent, v2_ctx, context: dict) -> None:
    """Evaluate this agent's `given` bindings (if any) and store the
    result under a PER-AGENT key on the shared `context` dict:
    `context["given"][agent.id]`.

    MUST use a per-agent key, never a bare name directly on `context` —
    `context` is the SAME dict object passed by reference to every
    agent evaluated in this cycle (`run_cycle`'s per-agent loop), so a
    bare name would leak agent A's bindings into agent B's.

    Never raises: `run_cycle`'s own per-agent loop has NO surrounding
    try/except (confirmed — a raised exception here would abort
    evaluation for every subsequent agent this tick), so every failure
    mode (a raised `ExprError`, an unresolved per-row-scope reference,
    any other exception) is caught here, logged, and this agent simply
    ends up with however many bindings it managed to resolve before the
    failure (possibly zero) — never a crash.
    """
    given_list = getattr(agent, "given", None) or []
    if not given_list:
        return
    bindings: dict = {}
    failing_name = "?"
    try:
        for binding in given_list:
            if not isinstance(binding, dict):
                continue
            name = binding.get("name")
            if not name or not isinstance(name, str):
                continue
            failing_name = name
            # Case-normalisation: the frontend compiler emits a binding's
            # OWN `name` field preserving the operator's original typed
            # case, but lowercases EVERY reference to it — `{"$given":
            # name}` markers (parts refs, DO-action params, ALERT message
            # markers) are all `.toLowerCase()`'d at compile time. Storing
            # under `name.lower()` here keeps lookups by any of those
            # lowercased references working regardless of how the
            # operator originally capitalised the binding name.
            name_key = name.lower()
            parts = binding.get("parts")
            expr = binding.get("expr")
            if isinstance(parts, list):
                # String-building binding (contains a string literal
                # anywhere in its source AST, per the frontend's static
                # classification) — resolved WITHOUT eval_expr; see
                # _given_resolve_parts' own docstring for why.
                value = _given_resolve_parts(parts, bindings, agent.slug)
                if value is _GIVEN_UNRESOLVED:
                    continue
            elif isinstance(expr, str):
                bare_match = _given_binding_bare_metric_scope(expr)
                if bare_match is not None:
                    value = _given_resolve_bare_metric_scope(bare_match, v2_ctx, agent.slug)
                    if value is _GIVEN_UNRESOLVED:
                        # Already logged inside the resolver. Leave `name`
                        # OUT of `bindings` — any later binding referencing
                        # it by name fails via eval_expr's own "undefined
                        # name" ExprError, caught below.
                        continue
                else:
                    # Pure-number-math operator expression — namespace is
                    # every earlier-resolved binding in THIS agent's own
                    # dict, real Python values (never text). Wrapped in
                    # `_GivenCaseInsensitiveNamespace` since `expr`'s own
                    # text is rendered verbatim (the decompiler's "read
                    # expr back verbatim" rule) and may reference an
                    # earlier name in ITS original typed case (e.g. `D =
                    # P * 2`), which must still resolve against this
                    # dict's lowercased keys. Never reached for a string-
                    # literal-containing expression — the frontend
                    # compiles those to `parts` instead (see above)
                    # specifically because eval_expr's string-concat path
                    # has no implicit str/number coercion.
                    value = eval_expr(expr, _GivenCaseInsensitiveNamespace(bindings))
            else:
                continue
            bindings[name_key] = value
    except ExprError as e:
        logger.warning(
            f"Agent [{agent.slug}]: GIVEN binding '{failing_name}' failed "
            f"to evaluate — {e}. GIVEN-dependent ALERT/DO fields for this "
            f"agent are treated as unresolved this tick."
        )
    except Exception as e:  # defense-in-depth — never let anything else
        # escape and abort run_cycle() for other agents.
        logger.warning(
            f"Agent [{agent.slug}]: unexpected error evaluating GIVEN "
            f"bindings (last attempted: '{failing_name}') — {e}"
        )
    context.setdefault("given", {})[agent.id] = bindings


# Grammar-unification plan, Design item 0 — saved cycle-agent `preamble`
# execution. See `Agent.preamble` (models.py) for the compiled shape and
# `_cycle_run_preamble`'s own docstring below for the full split.
