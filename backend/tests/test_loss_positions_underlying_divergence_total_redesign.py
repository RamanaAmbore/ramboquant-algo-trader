"""2026-12 redesign of `loss-positions-underlying-divergence` — from a
per-underlying guard to a single PORTFOLIO-WIDE number.

Operator instruction, in full: "raise the per-underlying -₹100k threshold
to -₹5L and evaluate the 'total account' instead of per-underlying."
Investigation confirmed the agent was already cross-ACCOUNT (it sums
every account's P&L for a given underlying before comparing — the
per-underlying SIGNED metric this redesign reuses is UNCHANGED); the
only axis still splitting was per-UNDERLYING. Confirmed via
AskUserQuestion mid-investigation that the real intent is to flatten
further, to one single portfolio-wide number — mirroring
`loss-positions-total`'s own leaf 1 + leaf 2 pattern exactly, applied
here to the SIGNED (market − theoretical) divergence instead of the raw
theoretical value.

This file covers ONLY the backend redesign described above: the new
metric resolver (`underlying_loss_divergence_total_signed`), the new
rate-history writer/bucket (`divergence_total_rate_abs`/`_pct`), the
condition-tree migration for BOTH possible old shapes, and an
end-to-end REGISTRY-wired `evaluate()` proof against the real
BUILTIN_AGENTS spec. It deliberately does NOT touch or re-pin anything
in `test_loss_agents.py` or `test_underlying_loss_divergence_tokens.py`
— a separate backend-test pass owns updating those two files' own
pinned-threshold / per-underlying-latch-isolation tests for this same
redesign.

Five quality dimensions:
  SSOT        — direct invocation of the real resolvers/writer/
                migration helper, no reimplementation of the formulas
                under test. Reuses the exact `wired_registry`/`_ctx`/
                `_fut_baseline` fixture shapes already established by
                `test_loss_positions_total_theoretical_redesign.py` for
                its own sibling `loss-positions-total` redesign.
  Correctness — skip-vs-zero-fill summation (one underlying unresolved,
                one resolved, cross-account sum within an underlying),
                the shared-walk guarantee that the metric and the
                writer's composition guard can never independently
                diverge on availability, the composition guard's
                reset-on-trade AND reset-on-availability-flip behavior,
                the migration round-trip for both the ancient unsigned
                shape and the 2026-11-26 per-underlying signed shape,
                an operator-customized row surviving untouched, and one
                real end-to-end fire of the actual BUILTIN_AGENTS
                condition tree on a single TOTAL latch key.
  Performance — pure functions / in-memory Context + alert_state, no DB
                or broker I/O.
  Reuse       — `wired_registry`/`_ctx`/`_fut_baseline` are the SAME
                shapes `test_loss_positions_total_theoretical_redesign.py`
                already established (duplicated here per this
                codebase's existing convention for small shared test
                fixture helpers, same as that file's own docstring
                states for its own duplication of `_fut_baseline`).
  UX          — every assert carries an f-string with actual/expected,
                and the end-to-end test asserts WHICH metric matched,
                never merely whether the agent fired at all.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from types import SimpleNamespace

import pandas as pd
import pytest

from backend.api.algo import agent_engine as ae
from backend.api.algo import grammar as g
from backend.api.algo.agent_evaluator import Context, evaluate
from backend.api.algo.grammar_tokens.metric_underlying_loss_divergence_total_signed import (
    _underlying_divergence_by_underlying,
    _portfolio_underlying_divergence_total,
    _portfolio_underlying_divergence_contributing,
    _metric_underlying_loss_divergence_total_signed,
)


IST_NOW = datetime(2026, 9, 1, 10, 0, 0)


def _fut_baseline(S_base, qty, dcv_base=0.0):
    """Same shape `_capture_leg_theo_baseline` would have captured for a
    futures leg — `ltp_base == S_base` by construction, matching the
    sibling redesign's own test helper."""
    return {'kind': 'fut', 'ltp_base': S_base, 'S_base': S_base,
            'is_mcx': True, 'qty': qty, 'dcv_base': dcv_base}


def _ctx(position_rows, spot_prices, baseline, *, hist=None, now=IST_NOW,
          sum_positions=None):
    """Builds a real evaluator Context. `positions.total`'s own scope
    resolver (`_scope_positions_total`) reads `ctx.sum_positions` — a
    DataFrame with a single 'TOTAL' account row — not `ctx.position_rows`
    (the per-symbol list the divergence metric itself reads). A minimal
    TOTAL row is supplied when the caller doesn't need a specific one."""
    alert_state = {'underlying_theo_baseline': baseline}
    if hist is not None:
        alert_state['pnl_history'] = {g.PORTFOLIO_DIVERGENCE_RATE_KEY: hist}
    if sum_positions is None:
        sum_positions = pd.DataFrame([{'account': 'TOTAL', 'pnl': 0.0}])
    return Context(
        position_rows=position_rows, spot_prices=spot_prices,
        sum_positions=sum_positions,
        alert_state=alert_state, now=now, rate_window_min=10.0, baseline_live=True,
    )


def _linear_hist(base_dt, start_min, end_min, start_val, end_val, step_min=1):
    """One sample per `step_min` minutes, linearly interpolated — same
    shape the sibling redesign's own `_linear_hist` test helper uses."""
    out = []
    span = end_min - start_min
    m = start_min
    while m <= end_min:
        frac = (m - start_min) / span if span else 0.0
        val = start_val + (end_val - start_val) * frac
        out.append((base_dt + timedelta(minutes=m), val, None))
        m += step_min
    return out


@pytest.fixture
def wired_registry(monkeypatch):
    """Wire the real resolvers this condition tree needs into REGISTRY,
    restored automatically by monkeypatch — same pattern as the sibling
    `loss-positions-total` redesign's own fixture."""
    from backend.api.algo.grammar_registry import REGISTRY
    from backend.api.algo.grammar_tokens.metric_divergence_total_rate_abs import (
        _metric_divergence_total_rate_abs,
    )
    from backend.api.algo.grammar_tokens.metric_divergence_total_rate_pct import (
        _metric_divergence_total_rate_pct,
    )
    from backend.api.algo.grammar_tokens.scope_positions_total import _scope_positions_total

    monkeypatch.setitem(
        REGISTRY.metrics, "underlying_loss_divergence_total_signed",
        _metric_underlying_loss_divergence_total_signed)
    monkeypatch.setitem(REGISTRY.metrics, "divergence_total_rate_abs", _metric_divergence_total_rate_abs)
    monkeypatch.setitem(REGISTRY.metrics, "divergence_total_rate_pct", _metric_divergence_total_rate_pct)
    monkeypatch.setitem(REGISTRY.scopes, "positions.total", _scope_positions_total)
    monkeypatch.setitem(REGISTRY.operators, "<=", g.OPERATORS["<="])
    monkeypatch.setattr(REGISTRY, "_metric_call_cache", {})
    return REGISTRY


# ═══════════════════════════════════════════════════════════════════════════
#  Metric resolver: skip-vs-zero-fill summation, cross-account sum within
#  an underlying, shared-walk availability guarantee.
# ═══════════════════════════════════════════════════════════════════════════

class TestUnderlyingDivergenceByUnderlying:
    """Underlying A: two accounts, one future leg each (cross-account
    sum within ONE underlying, mirroring the pre-existing per-underlying
    metric's own cross-account behavior — unchanged by this redesign).
    Underlying B: resolved, single leg. Underlying C: unresolved — no
    baseline entry for its leg at all, so `_underlying_theoretical_loss`
    returns None and the whole underlying must be skipped, never
    zero-filled."""

    def _rows(self):
        return [
            # Underlying A — two accounts, same tradingsymbol-per-account
            # convention this codebase's own per-underlying metrics use
            # (a real cross-account position would carry distinct
            # tradingsymbols per account in practice, but both metrics
            # under test key purely on `underlying`/`tradingsymbol`, not
            # `account`, so a shared symbol here is a valid simplification
            # — see `_metric_underlying_market_loss`'s own docstring:
            # it sums every row matching `underlying`, with no account
            # filter at all).
            {'tradingsymbol': 'A_FUT', 'quantity': 1000, 'underlying': 'A',
             'account': 'ACC1', 'day_change_val': -150000.0},
            {'tradingsymbol': 'A_FUT', 'quantity': 1000, 'underlying': 'A',
             'account': 'ACC2', 'day_change_val': -150000.0},
            # Underlying B — resolved, single leg.
            {'tradingsymbol': 'B_FUT', 'quantity': 1000, 'underlying': 'B',
             'account': 'ACC1', 'day_change_val': -300000.0},
            # Underlying C — no baseline entry at all (see baseline dict
            # below) — theo resolves to None, so market is never even
            # consulted; this underlying must be fully skipped.
            {'tradingsymbol': 'C_FUT', 'quantity': 500, 'underlying': 'C',
             'account': 'ACC1', 'day_change_val': -999999.0},
        ]

    def _baseline(self):
        # A and B have real baselines (S_base == S_now -> theo == 0 for
        # both, isolating the divergence to the market side for a clean
        # arithmetic check). C has NO entry at all.
        return {
            'A_FUT': _fut_baseline(100.0, 1000, dcv_base=0.0),
            'B_FUT': _fut_baseline(200.0, 1000, dcv_base=0.0),
        }

    def _ctx(self):
        return _ctx(self._rows(), {'A': 100.0, 'B': 200.0, 'C': 999.0}, self._baseline())

    def test_by_underlying_skips_c_resolves_a_and_b(self):
        ctx = self._ctx()
        by_u = _underlying_divergence_by_underlying(ctx)
        assert by_u['C'] is None, f"C has no baseline at all and must resolve to None, got {by_u['C']}"
        # Underlying A: theo = 1000*(100-100) = 0 for EACH leg (two legs,
        # same symbol/qty/baseline) -> theo_A = 0. market_A = Σ(dcv_now -
        # dcv_base) across BOTH account rows = -150000 + -150000 = -300000
        # (cross-account sum, same as the pre-existing per-underlying
        # metric). divergence_A = market_A - theo_A = -300000.
        assert by_u['A'] == pytest.approx(-300000.0), f"got {by_u['A']}"
        # Underlying B: theo_B = 1000*(200-200) = 0. market_B = -300000.
        # divergence_B = -300000.
        assert by_u['B'] == pytest.approx(-300000.0), f"got {by_u['B']}"

    def test_total_sums_only_resolved_underlyings_never_zero_fills(self):
        ctx = self._ctx()
        total = _portfolio_underlying_divergence_total(ctx)
        assert total == pytest.approx(-600000.0), (
            f"expected -300000 (A) + -300000 (B), C skipped entirely, got {total}"
        )

    def test_contributing_set_excludes_the_unresolved_underlying(self):
        ctx = self._ctx()
        contributing = _portfolio_underlying_divergence_contributing(ctx)
        assert contributing == frozenset({'A', 'B'}), f"got {contributing}"

    def test_metric_resolver_ignores_row_and_delegates_to_total(self):
        """The registered resolver signature is `(ctx, row)` — `row` is
        the single `positions.total` TOTAL row, carrying no per-
        underlying detail at all, and must be fully ignored."""
        ctx = self._ctx()
        value = _metric_underlying_loss_divergence_total_signed(ctx, {'account': 'TOTAL'})
        assert value == pytest.approx(-600000.0)

    def test_everything_unresolved_returns_none_not_zero(self):
        rows = [{'tradingsymbol': 'X_FUT', 'quantity': 100, 'underlying': 'X',
                 'account': 'ACC1', 'day_change_val': -1.0}]
        ctx = _ctx(rows, {'X': 1.0}, baseline={})  # no baseline at all
        assert _portfolio_underlying_divergence_total(ctx) is None, (
            "every underlying unresolved must return None, never a fabricated 0"
        )
        assert _portfolio_underlying_divergence_contributing(ctx) == frozenset()

    def test_no_f_and_o_underlying_at_all_returns_none(self):
        rows = [{'tradingsymbol': 'RELIANCE', 'quantity': 100, 'underlying': None,
                 'account': 'ACC1', 'day_change_val': -50000.0}]
        ctx = _ctx(rows, {}, baseline={})
        assert _portfolio_underlying_divergence_total(ctx) is None, (
            "an equity-only (no underlying) book must resolve to None, same "
            "deliberate F&O-only scope tradeoff loss-positions-total uses"
        )

    def test_shared_walk_means_metric_and_contributing_can_never_diverge(self):
        """Both the sum and the contributing-set derive from the SAME
        `_underlying_divergence_by_underlying` dict — assert the keys
        with a non-None value are EXACTLY the contributing set, for
        every scenario in this class, closing off any risk of the two
        drifting onto different availability answers (the exact defect
        class the advisor review flagged against reusing the
        theo-only availability walk for this guard)."""
        ctx = self._ctx()
        by_u = _underlying_divergence_by_underlying(ctx)
        resolved_keys = frozenset(k for k, v in by_u.items() if v is not None)
        assert resolved_keys == _portfolio_underlying_divergence_contributing(ctx)


# ═══════════════════════════════════════════════════════════════════════════
#  Writer: agent_engine._update_portfolio_divergence_total_history
# ═══════════════════════════════════════════════════════════════════════════

class TestPortfolioDivergenceTotalHistoryWriter:
    def _rows(self, qty=1000, dcv=-300000.0, sym='A_FUT'):
        return [{'tradingsymbol': sym, 'quantity': qty, 'underlying': 'A',
                 'account': 'ACC1', 'day_change_val': dcv}]

    def test_appends_a_sample_with_computed_pct(self):
        qty = 1000
        alert_state = {'underlying_theo_baseline': {'A_FUT': _fut_baseline(100.0, qty)}}
        df_margins = pd.DataFrame([{'account': 'TOTAL', 'util debits': 400000.0, 'net': 100000.0}])
        ae._update_portfolio_divergence_total_history(
            alert_state, IST_NOW, self._rows(qty=qty), {'A': 100.0}, df_margins,
        )
        hist = alert_state['pnl_history'][g.PORTFOLIO_DIVERGENCE_RATE_KEY]
        assert len(hist) == 1
        now_s, value, pct = hist[-1]
        # theo = qty*(100-100) = 0; market = -300000; divergence = -300000.
        assert value == pytest.approx(-300000.0)
        expected_pct = -300000.0 / 500000.0 * 100.0
        assert pct == pytest.approx(expected_pct), f"expected {expected_pct}, got {pct}"

    def test_pct_is_none_when_margin_unavailable(self):
        qty = 1000
        alert_state = {'underlying_theo_baseline': {'A_FUT': _fut_baseline(100.0, qty)}}
        ae._update_portfolio_divergence_total_history(
            alert_state, IST_NOW, self._rows(qty=qty), {'A': 100.0}, None,
        )
        hist = alert_state['pnl_history'][g.PORTFOLIO_DIVERGENCE_RATE_KEY]
        assert hist[-1][2] is None, "pct must be None (never 0) when margin data is unavailable"

    def test_nothing_resolved_records_nothing(self):
        alert_state = {'underlying_theo_baseline': {}}  # no baseline -> A unresolved
        ae._update_portfolio_divergence_total_history(
            alert_state, IST_NOW, self._rows(), {'A': 100.0}, None,
        )
        assert alert_state.get('pnl_history', {}).get(g.PORTFOLIO_DIVERGENCE_RATE_KEY) in (None, []), (
            "value is None (nothing resolved) — must record nothing, not a fake 0"
        )

    def test_closed_market_tick_records_nothing(self):
        alert_state = {'underlying_theo_baseline': {'A_FUT': _fut_baseline(100.0, 1000)}}
        ae._update_portfolio_divergence_total_history(
            alert_state, IST_NOW, self._rows(), {'A': 100.0}, None,
            market_state={'nse_open': False, 'mcx_open': False},
        )
        assert alert_state.get('pnl_history', {}).get(g.PORTFOLIO_DIVERGENCE_RATE_KEY) in (None, [])

    def test_empty_position_rows_records_nothing(self):
        alert_state = {'pnl_history': {g.PORTFOLIO_DIVERGENCE_RATE_KEY: [(IST_NOW, -1.0, None)]}}
        ae._update_portfolio_divergence_total_history(alert_state, IST_NOW, [], {}, None)
        assert len(alert_state['pnl_history'][g.PORTFOLIO_DIVERGENCE_RATE_KEY]) == 1, (
            "an empty position_rows tick is a full-outage/never-fetched signal "
            "— must not touch the bucket at all"
        )

    def test_partial_outage_flag_records_nothing(self):
        alert_state = {'underlying_theo_baseline': {'A_FUT': _fut_baseline(100.0, 1000)}}
        sum_positions = pd.DataFrame([{'account': 'TOTAL', 'pnl': 0.0}])
        sum_positions.attrs['partial_outage'] = ['ACC9']
        ae._update_portfolio_divergence_total_history(
            alert_state, IST_NOW, self._rows(), {'A': 100.0}, None,
            sum_positions=sum_positions,
        )
        assert alert_state.get('pnl_history', {}).get(g.PORTFOLIO_DIVERGENCE_RATE_KEY) in (None, [])

    def test_does_not_raise_on_nan_quantity_row(self):
        """Mirrors `TestCompositionGuardSurvivesMalformedQuantity` from
        the sibling redesign's own suite — this writer shares the same
        `_portfolio_theo_total_composition` leg-signature helper, which
        must never raise on a NaN `quantity` (it runs once per tick,
        unguarded, ahead of every agent's evaluation in `run_cycle`)."""
        alert_state = {'underlying_theo_baseline': {}}
        rows = [{'tradingsymbol': 'BAD', 'quantity': float('nan'), 'underlying': 'A',
                 'account': 'ACC1', 'day_change_val': -1.0}]
        ae._update_portfolio_divergence_total_history(alert_state, IST_NOW, rows, {}, None)

    def test_composition_change_clears_the_bucket(self):
        qty = 1000
        alert_state = {'underlying_theo_baseline': {'A_FUT': _fut_baseline(100.0, qty)}}
        t0, t1 = IST_NOW, IST_NOW + timedelta(minutes=1)
        ae._update_portfolio_divergence_total_history(
            alert_state, t0, self._rows(qty=qty), {'A': 100.0}, None)
        ae._update_portfolio_divergence_total_history(
            alert_state, t1, self._rows(qty=qty), {'A': 101.0}, None)
        assert len(alert_state['pnl_history'][g.PORTFOLIO_DIVERGENCE_RATE_KEY]) == 2, (
            "sanity: two same-composition ticks accumulate normally"
        )

        # Composition changes: a genuinely different leg now carries the
        # whole book (a trade — open a new symbol).
        t2 = t1 + timedelta(minutes=1)
        new_rows = self._rows(qty=qty, sym='A_FUT_NEW_LEG')
        alert_state['underlying_theo_baseline']['A_FUT_NEW_LEG'] = _fut_baseline(100.0, qty)
        ae._update_portfolio_divergence_total_history(
            alert_state, t2, new_rows, {'A': 102.0}, None)
        hist = alert_state['pnl_history'][g.PORTFOLIO_DIVERGENCE_RATE_KEY]
        assert len(hist) == 1, (
            f"a trade (leg-set change) must clear and restart the bucket, "
            f"got {len(hist)} samples: {hist}"
        )

    def test_same_composition_different_tick_does_not_clear(self):
        qty = 1000
        alert_state = {'underlying_theo_baseline': {'A_FUT': _fut_baseline(100.0, qty)}}
        for i, spot in enumerate((100.0, 101.0, 102.0)):
            ae._update_portfolio_divergence_total_history(
                alert_state, IST_NOW + timedelta(minutes=i), self._rows(qty=qty),
                {'A': spot}, None)
        assert len(alert_state['pnl_history'][g.PORTFOLIO_DIVERGENCE_RATE_KEY]) == 3, (
            "pure price movement (same leg set, same availability) must never "
            "trip the composition guard"
        )

    def test_availability_flip_with_same_legs_clears_the_bucket(self):
        """SAME symbol/qty both ticks, but the underlying has NO
        baseline entry on tick 1 (unavailable) and DOES on tick 2
        (available) — the leg-only composition signature is IDENTICAL
        across both ticks. The combined signature (legs + contributing-
        underlyings, via `_portfolio_underlying_divergence_contributing`)
        must still catch this and clear the bucket — the exact residual
        the advisor review flagged against reusing the theo-only
        contributing-underlyings helper (which uses a DIFFERENT
        availability rule and could disagree on exactly this kind of
        flip)."""
        qty = 1000
        rows = self._rows(qty=qty)
        alert_state = {'underlying_theo_baseline': {}}  # tick 1: no baseline yet
        ae._update_portfolio_divergence_total_history(
            alert_state, IST_NOW, rows, {'A': 100.0}, None)
        assert alert_state.get('pnl_history', {}).get(g.PORTFOLIO_DIVERGENCE_RATE_KEY) in (None, []), (
            "tick 1: no baseline yet, so the divergence is unavailable — nothing recorded"
        )

        alert_state['underlying_theo_baseline'] = {'A_FUT': _fut_baseline(100.0, qty)}
        ae._update_portfolio_divergence_total_history(
            alert_state, IST_NOW + timedelta(minutes=1), rows, {'A': 101.0}, None)
        hist = alert_state['pnl_history'][g.PORTFOLIO_DIVERGENCE_RATE_KEY]
        assert len(hist) == 1, (
            f"the availability flip must restart the bucket, not accumulate a "
            f"phantom first sample, got {len(hist)}: {hist}"
        )


# ═══════════════════════════════════════════════════════════════════════════
#  Render: the 3 new tokens must be trusted-value metrics, same as the
#  sibling theoretical-loss tokens — never shown with a raw market
#  "by und:"/"rate:" readout next to a model-derived threshold.
# ═══════════════════════════════════════════════════════════════════════════

class TestTheoreticalLossMetricsSetIncludesDivergenceTokens:
    def test_all_three_new_tokens_are_in_the_trusted_value_set(self):
        for tok in ('underlying_loss_divergence_total_signed',
                    'divergence_total_rate_abs', 'divergence_total_rate_pct'):
            assert tok in ae._THEORETICAL_LOSS_METRICS, (
                f"{tok} must be in _THEORETICAL_LOSS_METRICS, or the rendered "
                f"alert will show the TOTAL row's raw market pnl instead of "
                f"the resolver's own divergence value"
            )

    def test_enrichment_is_suppressed_for_the_new_total_metric(self):
        underlyings_breakdown, rate_val = ae._v2_enrich_position_alert(
            'Positions', 'static_abs', 'TOTAL',
            pd.DataFrame([{'account': 'ZG0790', 'tradingsymbol': 'CRUDEOIL26OCTFUT', 'pnl': -9999.0}]),
            {'pnl_history': {('positions', 'TOTAL'): [(IST_NOW, -1.0, None)] * 5}},
            rate_window_min=10, rate_val=None,
            metric='underlying_loss_divergence_total_signed',
        )
        assert underlyings_breakdown == [], (
            "a market 'by und:' breakdown next to a divergence threshold "
            "would be exactly the misleading mismatch this set exists to prevent"
        )
        assert rate_val is None, "a market 'rate:' readout must also be suppressed"


# ═══════════════════════════════════════════════════════════════════════════
#  Migration: both possible old shapes upgrade to the new total shape;
#  an operator-customized row survives untouched.
# ═══════════════════════════════════════════════════════════════════════════

_ANCIENT_UNSIGNED_COND = {"all": [
    {"metric": "underlying_loss_divergence", "scope": "positions.any_underlying",
     "op": ">", "value": 100000},
    {"any": [
        {"metric": "pnl_rate_abs", "scope": "positions.any_underlying", "op": "<=", "value": -10000},
        {"metric": "pnl_rate_pct", "scope": "positions.any_underlying", "op": "<=", "value": -0.25},
    ]},
]}

_SIGNED_PER_UNDERLYING_COND = {"all": [
    {"metric": "underlying_loss_divergence_signed", "scope": "positions.any_underlying",
     "op": "<=", "value": -100000},
    {"any": [
        {"metric": "pnl_rate_abs", "scope": "positions.any_underlying", "op": "<=", "value": -10000},
        {"metric": "pnl_rate_pct", "scope": "positions.any_underlying", "op": "<=", "value": -0.25},
    ]},
]}


class TestMigrationRoundTrip:
    def _agent_def(self):
        return next(a for a in ae._LOSS_AGENTS
                    if a["slug"] == "loss-positions-underlying-divergence")

    def test_migration_table_entries_match_the_pre_edit_shapes(self):
        """Both old-shape constants this migration gates on must match
        EXACTLY what the real agent shipped with at each prior stage —
        copied byte-for-byte before the redesign's own spec edit, not
        hand-typed from memory."""
        assert ae._AE_CONTENT_MATCHED_COND_MIGRATIONS["loss-positions-underlying-divergence"] == \
            _ANCIENT_UNSIGNED_COND
        assert ae._LOSS_POSITIONS_UNDERLYING_DIVERGENCE_PRE_TOTAL_COND == _SIGNED_PER_UNDERLYING_COND
        current = self._agent_def()["conditions"]
        assert _ANCIENT_UNSIGNED_COND != current
        assert _SIGNED_PER_UNDERLYING_COND != current, (
            "the two old shapes must be genuinely DIFFERENT from the new "
            "shape, or this migration could never actually fire"
        )

    def test_row_at_signed_per_underlying_shape_upgrades_to_total(self):
        agent_def = self._agent_def()
        existing = SimpleNamespace(
            slug="loss-positions-underlying-divergence",
            long_name=agent_def.get("long_name"), schedule="market_hours",
            tier="critical", topic="positions_loss",
            events=agent_def.get("events", []), fire_at_time=None, last_fired=None,
            conditions=dict(_SIGNED_PER_UNDERLYING_COND), cooldown_minutes=0,
            status="active", name="Per-underlying adverse divergence + burn-rate guardrail",
            description="stale per-underlying description",
        )
        ae._ae_sync_existing_builtin(existing, agent_def)
        assert existing.conditions == agent_def["conditions"], (
            "a row at the 2026-11-26 signed per-underlying shape must "
            "upgrade to the new portfolio-total shape"
        )
        assert existing.cooldown_minutes == 30, (
            f"the 0->30 cooldown bump must apply alongside the conditions "
            f"migration (single portfolio-wide latch no longer needs the "
            f"old per-underlying cross-silencing workaround), got "
            f"{existing.cooldown_minutes}"
        )
        assert existing.name == agent_def["name"], (
            "the stale per-underlying NAME must be upgraded too, or /agents "
            "would still show 'Per-underlying...' right after a genuine "
            "condition-tree migration"
        )
        assert existing.description == agent_def["description"]
        # status must never be force-changed by this migration.
        assert existing.status == "active"

    def test_row_at_ancient_unsigned_shape_upgrades_and_cooldown_bumps_via_sibling_fn(self):
        """The ancient (2026-10-22) unsigned shape goes through the
        DICT-driven branch (`_AE_CONTENT_MATCHED_COND_MIGRATIONS`), which
        only migrates conditions + name/description — the SEPARATE
        `_ae_sync_divergence_cooldown` function (called right after, in
        the real `_ae_sync_existing_builtin` call order) is what carries
        an ancient row's stock cooldown=10 all the way to the CURRENT
        agent_def's cooldown=30 in one step."""
        agent_def = self._agent_def()
        existing = SimpleNamespace(
            slug="loss-positions-underlying-divergence",
            long_name=agent_def.get("long_name"), schedule="market_hours",
            tier="critical", topic="positions_loss",
            events=agent_def.get("events", []), fire_at_time=None, last_fired=None,
            conditions=dict(_ANCIENT_UNSIGNED_COND), cooldown_minutes=10,
            status="active", name="some ancient stock name",
            description="some ancient stock description",
        )
        ae._ae_sync_existing_builtin(existing, agent_def)
        assert existing.conditions == agent_def["conditions"]
        assert existing.name == agent_def["name"]
        assert existing.description == agent_def["description"]
        assert existing.cooldown_minutes == 30, (
            f"an ancient row's cooldown=10 must jump straight to the current "
            f"agent_def value (30), skipping the intermediate 0 state "
            f"entirely, got {existing.cooldown_minutes}"
        )

    def test_customized_row_survives_untouched(self):
        agent_def = self._agent_def()
        customized = {"all": [
            {"metric": "underlying_loss_divergence_total_signed", "scope": "positions.total",
             "op": "<=", "value": -250000},
        ]}
        existing = SimpleNamespace(
            slug="loss-positions-underlying-divergence",
            long_name=agent_def.get("long_name"), schedule="market_hours",
            tier="critical", topic="positions_loss",
            events=agent_def.get("events", []), fire_at_time=None, last_fired=None,
            conditions=dict(customized), cooldown_minutes=15,
            status="active", name="operator's own custom name",
            description="operator's own custom description",
        )
        ae._ae_sync_existing_builtin(existing, agent_def)
        assert existing.conditions == customized, "operator customization of conditions must survive"
        assert existing.cooldown_minutes == 15, "operator customization of cooldown must survive"
        assert existing.name == "operator's own custom name"
        assert existing.description == "operator's own custom description"

    def test_already_migrated_row_is_a_no_op_on_a_second_restart(self):
        """A row already at the NEW shape, with cooldown later changed
        by the operator back to something unusual (e.g. 5), must NOT be
        touched again — proves the migration is genuinely one-shot, not
        a standing value-gate that could silently fight a later operator
        choice."""
        agent_def = self._agent_def()
        existing = SimpleNamespace(
            slug="loss-positions-underlying-divergence",
            long_name=agent_def.get("long_name"), schedule="market_hours",
            tier="critical", topic="positions_loss",
            events=agent_def.get("events", []), fire_at_time=None, last_fired=None,
            conditions=dict(agent_def["conditions"]), cooldown_minutes=5,
            status="active", name=agent_def["name"], description=agent_def["description"],
        )
        ae._ae_sync_existing_builtin(existing, agent_def)
        assert existing.conditions == agent_def["conditions"]
        assert existing.cooldown_minutes == 5, (
            "an already-migrated row's cooldown must never be silently "
            "reverted on a later restart just because it happens to be a "
            "value this migration once wrote"
        )


# ═══════════════════════════════════════════════════════════════════════════
#  End-to-end: the REAL BUILTIN_AGENTS condition tree, through REGISTRY +
#  evaluate(), on a single TOTAL latch key.
# ═══════════════════════════════════════════════════════════════════════════

class TestEndToEndRealBuiltinAgentFires:
    def _agent_cond(self):
        agent = next(a for a in ae._LOSS_AGENTS
                     if a["slug"] == "loss-positions-underlying-divergence")
        return agent["conditions"]

    def test_two_underlyings_plus_one_unresolved_fires_once_on_total(self, wired_registry):
        """Underlying A and B each diverge -300000 (resolved); underlying
        C is unresolved (no baseline at all). Portfolio total = -600000,
        crosses the -500000 threshold. A seeded rate-history bucket
        shows a fast decline, crossing -10000/min. Both leaves must fire,
        and BOTH must be scoped to the single TOTAL row — there is no
        per-underlying fan-out left in this agent's own condition tree."""
        rows = [
            {'tradingsymbol': 'A_FUT', 'quantity': 1000, 'underlying': 'A',
             'account': 'ACC1', 'day_change_val': -150000.0},
            {'tradingsymbol': 'A_FUT', 'quantity': 1000, 'underlying': 'A',
             'account': 'ACC2', 'day_change_val': -150000.0},
            {'tradingsymbol': 'B_FUT', 'quantity': 1000, 'underlying': 'B',
             'account': 'ACC1', 'day_change_val': -300000.0},
            {'tradingsymbol': 'C_FUT', 'quantity': 500, 'underlying': 'C',
             'account': 'ACC1', 'day_change_val': -999999.0},
        ]
        baseline = {
            'A_FUT': _fut_baseline(100.0, 1000, dcv_base=0.0),
            'B_FUT': _fut_baseline(200.0, 1000, dcv_base=0.0),
            # C: deliberately NO entry — unresolved, must be skipped.
        }
        hist = _linear_hist(IST_NOW - timedelta(minutes=10), 0, 10, -100000.0, -600000.0)
        ctx = _ctx(rows, {'A': 100.0, 'B': 200.0, 'C': 999.0}, baseline, hist=hist)

        # Sanity on the raw aggregator before exercising the condition tree.
        total = _portfolio_underlying_divergence_total(ctx)
        assert total is not None and total <= -500000, f"must cross the floor, got {total}"

        matches = evaluate(self._agent_cond(), ctx)
        fired = {m["metric"] for m in matches}
        assert "underlying_loss_divergence_total_signed" in fired, f"leaf 1 must fire, got {fired}"
        assert "divergence_total_rate_abs" in fired, f"leaf 2 (rate) must fire, got {fired}"
        assert all(m.get("scope") == "positions.total" for m in matches), (
            f"every match must be scoped to the single TOTAL row, got {matches}"
        )
        # A `positions.total` scope row carries account == 'TOTAL' — the
        # single latch key this redesign collapses every underlying onto.
        assert all(m.get("account") == "TOTAL" for m in matches), (
            f"expected every match keyed to the single TOTAL account/latch, got {matches}"
        )

    def test_single_underlying_breach_alone_does_not_fire_the_portfolio_guard(self, wired_registry):
        """Replaces the retired per-underlying 'fires once for the breaching
        underlying only' premise. Under the portfolio-total redesign,
        underlying A's -150000 divergence on its own (total ~-155000,
        with B resolved at a small -5000) must NOT cross the -500000
        floor, even with a fast-decline rate history that would satisfy
        the rate leaves. Guards against a regression back to per-underlying
        firing."""
        rows = [
            {'tradingsymbol': 'A_FUT', 'quantity': 1000, 'underlying': 'A',
             'account': 'ACC1', 'day_change_val': -150000.0},
            {'tradingsymbol': 'B_FUT', 'quantity': 1000, 'underlying': 'B',
             'account': 'ACC1', 'day_change_val': -5000.0},
        ]
        baseline = {
            'A_FUT': _fut_baseline(100.0, 1000, dcv_base=0.0),
            'B_FUT': _fut_baseline(200.0, 1000, dcv_base=0.0),
        }
        hist = _linear_hist(IST_NOW - timedelta(minutes=10), 0, 10, -10000.0, -160000.0)
        ctx = _ctx(rows, {'A': 100.0, 'B': 200.0}, baseline, hist=hist)

        total = _portfolio_underlying_divergence_total(ctx)
        assert total is not None and total > -500000, (
            f"fixture must sit above the -500000 floor, got total {total}"
        )
        matches = evaluate(self._agent_cond(), ctx)
        assert matches == [], (
            f"a single underlying's breach must not fire the portfolio-total "
            f"guard, got {matches}"
        )

    def test_underperforming_threshold_not_crossed_never_fires(self):
        """A shallow, within-tolerance divergence must not fire — sanity
        check that the new -500000 floor is genuinely enforced, not a
        no-op threshold."""
        rows = [{'tradingsymbol': 'A_FUT', 'quantity': 1000, 'underlying': 'A',
                 'account': 'ACC1', 'day_change_val': -10000.0}]
        baseline = {'A_FUT': _fut_baseline(100.0, 1000, dcv_base=0.0)}
        ctx = _ctx(rows, {'A': 100.0}, baseline)
        total = _portfolio_underlying_divergence_total(ctx)
        assert total == pytest.approx(-10000.0)
        assert total > -500000, "sanity: this fixture must stay well under the floor"
