"""Metric resolver — `underlying_loss_divergence_total_signed`:
PORTFOLIO-WIDE signed (market − theoretical) day-loss divergence, summed
across every F&O underlying currently held.

2026-12 redesign of the `loss-positions-underlying-divergence` BUILTIN
agent from a per-underlying guard to a single portfolio-wide number.
Operator instruction: raise the per-underlying -₹100k threshold to -₹5L
and evaluate the "total account" instead of per-underlying. Investigation
confirmed the agent was already cross-ACCOUNT (it sums every account's
P&L for a given underlying before comparing) — the only axis still
splitting was per-UNDERLYING. Confirmed via AskUserQuestion mid-
investigation that the intent is to flatten further, to one single
portfolio-wide number, mirroring `loss-positions-total`'s own
`grammar._portfolio_theoretical_loss_since_entry`/`_daily` pattern.

Reuses the per-underlying SIGNED sibling metric's own two building
blocks UNCHANGED — `grammar._underlying_theoretical_loss` and
`grammar_tokens.metric_underlying_market_loss._metric_underlying_market_loss`
— never reimplemented. The per-underlying sibling metric itself
(`underlying_loss_divergence_signed`, `metric_underlying_loss_
divergence_signed.py`) and its own scope (`positions.any_underlying`,
`scope_positions_any_underlying.py`) are left EXACTLY as they were —
both remain catalog-registered DSL tokens (`agent_grammar.yaml`) any
custom/operator agent can still author against — this redesign only
changes what the BUILTIN `loss-positions-underlying-divergence` agent's
own condition tree reads.

Missing-vs-zero convention preserved throughout: an underlying where
EITHER side is unavailable this tick is SKIPPED from the portfolio sum,
never zero-filled — the same "skip the gapped underlying, never
understate" policy `grammar._portfolio_theoretical_loss_since_entry`/
`_daily` already use for the sibling `loss-positions-total` guard,
applied here to the signed divergence instead of the raw theoretical
value. The portfolio total is None only when NOTHING resolved at all.
"""

from __future__ import annotations

from backend.api.algo.grammar import _underlying_theoretical_loss
from backend.api.algo.grammar_tokens.metric_underlying_market_loss import (
    _metric_underlying_market_loss,
)


def _underlying_divergence_by_underlying(ctx) -> dict:
    """Per-underlying (market − theoretical) signed divergence for every
    F&O underlying currently held, keyed by underlying name. A value is
    `None` when either `grammar._underlying_theoretical_loss` or
    `_metric_underlying_market_loss` itself resolves to None for that
    underlying this tick — same all-or-nothing-per-underlying
    unavailability each of those two helpers already documents on their
    own.

    ONE shared walk — both `_portfolio_underlying_divergence_total` (the
    metric's own sum) and `_portfolio_underlying_divergence_contributing`
    (the rate-history writer's composition-guard availability signal, in
    `agent_engine._update_portfolio_divergence_total_history`) call THIS
    function, so the two can never independently drift onto a different
    answer for "which underlyings are available this tick."

    This matters specifically because `_underlying_theoretical_loss` has
    its own CONFIRMED qty=0-leg gap (see grammar.py's module comment
    above `_underlying_theo_legs_since_baseline_and_entry`, and
    `test_underlying_theoretical_loss_qty_zero_leg_gap_confirmed`): an
    underlying holding one open leg and one Kite-retained qty=0 leg goes
    fully unavailable here too — inherited UNCHANGED from the existing
    per-underlying `underlying_loss_divergence_signed` metric this
    redesign reuses. NOT fixed here — same "out of scope for this
    change" boundary that gap's own note draws; flagged, not fixed.

    A row with no `underlying` at all (cash-equity / unparseable) is
    excluded from the underlying set entirely, same skip rule every
    other underlying-scoped resolver in this family uses.
    """
    rows = getattr(ctx, 'position_rows', None) or []
    underlyings = {r.get('underlying') for r in rows if r.get('underlying')}
    out: dict = {}
    for u in underlyings:
        theo = _underlying_theoretical_loss(ctx, u)
        if theo is None:
            out[u] = None
            continue
        market = _metric_underlying_market_loss(ctx, {'underlying': u})
        if market is None:
            out[u] = None
            continue
        out[u] = market - theo
    return out


def _portfolio_underlying_divergence_total(ctx) -> "float | None":
    """Σ (market − theoretical) signed divergence across every F&O
    underlying currently held, skipping (never zero-filling) any
    underlying whose own value is None. Returns None only when NOTHING
    resolved at all — no F&O underlying held, or every underlying's own
    divergence failed to resolve this tick.

    Shared by the metric resolver below and by `agent_engine._update_
    portfolio_divergence_total_history`'s writer (the rate-of-change
    leaf's own history bucket) — the writer needs the SAME value leaf 1
    itself reads, same "one function, one answer" contract `grammar.
    _portfolio_theoretical_loss_since_entry` already follows for its own
    writer/reader pair.
    """
    by_underlying = _underlying_divergence_by_underlying(ctx)
    if not by_underlying:
        return None
    resolved = [v for v in by_underlying.values() if v is not None]
    if not resolved:
        return None
    return sum(resolved)


def _portfolio_underlying_divergence_contributing(ctx) -> frozenset:
    """The set of F&O underlyings that successfully contributed to the
    portfolio-wide total THIS tick (i.e. `_underlying_divergence_by_
    underlying` resolved a real value, not None, for that underlying).
    Read by the writer's composition guard (`agent_engine._update_
    portfolio_divergence_total_history`) ALONGSIDE the leg-level
    `(symbol, qty)` signature, so an underlying flipping between
    available/unavailable with the SAME leg composition (a baseline-
    capture race, a transient spot-feed gap recovering, an expiry-day
    calibration failure) ALSO resets the rate window — not only a
    genuine trade. Mirrors `grammar._portfolio_theoretical_contributing_
    underlyings` exactly, scoped to THIS metric's own availability rule
    (via the shared `_underlying_divergence_by_underlying` walk) instead
    of the qty-filtered theo-only walk that sibling function uses — the
    two rules are NOT interchangeable (see this module's own qty=0 gap
    note above), so this function is never substituted by that one.
    """
    by_underlying = _underlying_divergence_by_underlying(ctx)
    return frozenset(u for u, v in by_underlying.items() if v is not None)


def _metric_underlying_loss_divergence_total_signed(ctx, row):
    """Portfolio-wide signed divergence. Ignores `row` — this metric is
    scoped to `positions.total` (a single TOTAL row with no per-
    underlying detail) and reads `ctx.position_rows` directly instead,
    same as `grammar._portfolio_theoretical_loss_since_entry` does for
    the sibling `theoretical_total_loss` metric."""
    return _portfolio_underlying_divergence_total(ctx)
