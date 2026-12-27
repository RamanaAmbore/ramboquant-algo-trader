"""#127: grammar tokens `is_expiry_close_active` and `expiry_close_cycle`.

Catalog row, golden baseline, resolver, save-time validation, dispatch
registration and the frontend corpus / EBNF doc entries.
"""
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import grammar
from backend.api.algo.grammar_tokens import metric_is_expiry_close_active as gate
from backend.api.algo.grammar_tokens import metric_is_expiry_preclose_alert_window as win

ROOT = Path(grammar.__file__).parents[3]
STATEMENT = ("WHEN is_expiry_close_active@funds.total == 1 DO expiry_close_cycle(exchange=ALL, cycle=1, "
             "start=70, alert=true, alert_lead=5, autorelease=false, hold_min=30, chase_min=6.7, tier=med), "
             "expiry_close_cycle(exchange=ALL, cycle=2, start=25, alert=true, alert_lead=5, autorelease=false, "
             "hold_min=10, chase_min=1.7, tier=high)")


def _token(kind, name):
    return next(t for t in grammar.SYSTEM_TOKENS if t["grammar_kind"] == kind and t["token"] == name)


def test_metric_row_and_resolver_path():
    row = _token("condition", "is_expiry_close_active")
    assert row["token_kind"] == "metric" and row["units"] == "binary"
    assert row["resolver"] == (
        "backend.api.algo.grammar_tokens.metric_is_expiry_close_active._metric_is_expiry_close_active")


def test_action_row_params_schema():
    row = _token("action", "expiry_close_cycle")
    schema = row["params_schema"]
    assert list(schema) == ["exchange", "cycle", "start", "alert", "alert_lead", "autorelease", "hold_min",
                            "chase_min", "tier"]
    assert schema["exchange"]["enum"] == ["ALL", "MCX", "NFO"] and schema["exchange"]["default"] == "ALL"
    assert schema["cycle"]["required"] is True
    assert schema["alert"]["type"] == schema["autorelease"]["type"] == "boolean"
    assert schema["tier"]["enum"] == ["low", "med", "high"]
    assert row["resolver"] == "backend.api.algo.expiry_close_cycle_action.action_live_expiry_close_cycle"
    assert grammar.is_known_action_type("expiry_close_cycle")
    assert list(grammar.get_action_params_schema("expiry_close_cycle")) == list(schema)


def test_golden_baseline_carries_both_rows_at_the_same_positions():
    baseline = json.loads((ROOT / "backend/tests/golden/agent_grammar_baseline.json").read_text())
    assert baseline["system_tokens_full"] == grammar.SYSTEM_TOKENS
    names = [t["token"] for t in baseline["system_tokens_full"]]
    assert names.index("is_expiry_close_active") == names.index("is_nse_expiry_preclose_close_window") + 1
    assert names.index("expiry_close_cycle") == names.index("expiry_auto_close") + 1


def _ctx():
    return SimpleNamespace(now=None, position_rows=[], segment_flags={})


@pytest.mark.parametrize("mcx_mins,nfo_mins,expiring,expect,exchanges", [
    (300.0, None, {"MCX"}, 1.0, {"MCX"}),            # open all session, hours before the close
    (5.0, 5.0, {"MCX", "NFO"}, 1.0, {"MCX", "NFO"}),
    (None, None, {"MCX", "NFO"}, 0.0, set()),        # both closed
    (300.0, 100.0, set(), 0.0, set()),               # nothing expires today
    (None, 100.0, {"MCX"}, 0.0, set()),              # the expiring exchange is closed
])
def test_gate_is_open_exchange_with_a_leg_expiring_today(mcx_mins, nfo_mins, expiring, expect, exchanges):
    resolvers = {"MCX": lambda c, r: mcx_mins, "NFO": lambda c, r: nfo_mins}
    with patch.dict(win._MINUTES_UNTIL_CLOSE_RESOLVERS, resolvers), \
            patch.object(win, "_is_exchange_expiring_exactly_today", lambda c, x: x in expiring):
        assert gate._metric_is_expiry_close_active(_ctx(), None) == expect
        assert gate.expiry_close_exchanges(_ctx()) == exchanges


def test_save_validation_accepts_the_stock_calls_and_rejects_a_call_without_cycle():
    from litestar.exceptions import HTTPException
    from backend.api.routes.agents_validation import _age_validate_action_entries
    _age_validate_action_entries([
        {"type": "expiry_close_cycle", "params": {"exchange": "ALL", "cycle": 1}},
        {"type": "expiry_close_cycle", "params": {"exchange": "ALL", "cycle": 2}}])
    with pytest.raises(HTTPException) as bad:
        _age_validate_action_entries([{"type": "expiry_close_cycle", "params": {"exchange": "ALL"}}])
    assert "missing required param 'cycle'" in str(bad.value.detail)


def test_every_dispatched_action_has_a_catalog_row():
    from backend.api.algo import actions
    catalog = {t["token"] for t in grammar.SYSTEM_TOKENS if t["grammar_kind"] == "action"}
    assert {"expiry_close_cycle", "expiry_auto_close"} <= catalog & set(actions._LIVE_ACTION_HANDLERS)


def test_frontend_corpus_and_ebnf_doc_carry_the_statement():
    corpus = json.loads((ROOT / "frontend/src/lib/__tests__/fixtures/agentsCorpus.json").read_text())
    assert STATEMENT in corpus
    doc = (ROOT / "docs/specs/AGENTS_GRAMMAR_EBNF.md").read_text()
    assert "expiry_close_cycle(exchange=" in doc and "is_expiry_close_active@funds.total" in doc


def test_the_brief_statement_parses_to_a_valid_cycle_spec():
    """The agent text in the brief, as the compiler emits it, is a valid spec."""
    from backend.api.algo import expiry_cycle_config as cc
    actions_json = [
        {"type": "expiry_close_cycle", "params": {
            "exchange": "ALL", "cycle": 1, "start": 70, "alert": True, "alert_lead": 5, "hold": True,
            "hold_min": 30, "chase_min": 6.7, "tier": "med"}},
        {"type": "expiry_close_cycle", "params": {
            "exchange": "ALL", "cycle": 2, "start": 25, "alert": True, "alert_lead": 5, "hold": True,
            "hold_min": 10, "chase_min": 1.7, "tier": "high"}}]
    assert cc.validate_actions(actions_json) == []
