"""#218: a matched "flag is false" leaf must not be rendered as the flag being true.

`market-preclose-nonmcx` is `minutes_until_nse_close <= 30` AND
`is_nse_expiry_today == 0`. On a day with no expiring position both leaves
match, and the reminder line used to claim "Expiry pre-close — a held NSE/NFO
position expires today".
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pandas as pd
import pytest

from backend.api.algo import agent_engine
from backend.api.algo.agent_engine import BUILTIN_AGENTS, _v2_reminder_only_line
from backend.api.algo.agent_evaluator import Context, evaluate
from backend.api.algo.grammar_registry import REGISTRY
from backend.api.algo.grammar import OPERATORS
from backend.api.algo.grammar_tokens.metric_is_nse_expiry_today import _metric_is_nse_expiry_today
from backend.api.algo.grammar_tokens.metric_minutes_until_nse_close import (
    _metric_minutes_until_nse_close,
)
from backend.api.algo.grammar_tokens.scope_funds_total import _scope_funds_total

PLAIN = "NSE pre-close — NSE closes in 30 minutes"


@pytest.fixture
def _registry(monkeypatch):
    monkeypatch.setattr(REGISTRY, "operators", dict(OPERATORS))
    monkeypatch.setattr(REGISTRY, "metrics", {
        **REGISTRY.metrics,
        "minutes_until_nse_close": _metric_minutes_until_nse_close,
        "is_nse_expiry_today": _metric_is_nse_expiry_today,
    })
    monkeypatch.setattr(REGISTRY, "scopes", {**REGISTRY.scopes, "funds.total": _scope_funds_total})


def _agent():
    spec = next(a for a in BUILTIN_AGENTS if a["slug"] == "market-preclose-nonmcx")
    return SimpleNamespace(**{**spec, "id": 1, "tier": "info", "fire_at_time": None})


def _real_matches():
    """The builtin condition, evaluated on a book with nothing expiring."""
    ctx = Context(
        sum_positions=pd.DataFrame(),
        df_margins=pd.DataFrame([{"account": "TOTAL"}]),
        position_rows=[],
        now=datetime.now(timezone.utc),
        segment_flags={"nse_open": True, "minutes_until_nse_close": 30},
    )
    return evaluate(_agent().conditions, ctx)


def test_no_expiry_day_line_has_no_expiry_claim(_registry):
    matches = _real_matches()
    assert {m["metric"] for m in matches} == {"minutes_until_nse_close", "is_nse_expiry_today"}
    assert _v2_reminder_only_line(_agent(), matches) == PLAIN


@pytest.mark.asyncio
async def test_sent_alert_carries_no_expiry_claim_on_any_channel(_registry):
    """tg_table feeds telegram and ntfy; email_table_html and subject_detail feed email."""
    with patch.object(agent_engine, "_agent_execution_mode_tag", new=AsyncMock(return_value="")), \
            patch.object(agent_engine.logger, "log") as log:
        sent = await agent_engine._v2_send_rich_alert(
            _agent(), _real_matches(), datetime.now(timezone.utc),
        )
    assert sent is True
    extra = log.call_args.kwargs["extra"]
    assert extra["tg_table"] == PLAIN
    assert extra["email_table_html"] == f"<p>{PLAIN}</p>"
    assert "expir" not in extra["subject_detail"].lower()


def _flag_false_metrics():
    return [k for k in agent_engine._V2_REMINDER_METRIC_LABELS if k.startswith("is_")]


@pytest.mark.parametrize("metric", _flag_false_metrics())
def test_every_false_flag_adds_no_note_and_no_prefix(metric):
    agent = SimpleNamespace(name="Custom")
    match = {"metric": metric, "op": "==", "threshold": 0.0, "value": 0.0}
    assert _v2_reminder_only_line(agent, [match]) == "Custom"


@pytest.mark.parametrize("metric", _flag_false_metrics())
def test_true_flag_keeps_its_note(metric):
    agent = SimpleNamespace(name="Custom")
    match = {"metric": metric, "op": "!=", "threshold": 0.0, "value": 1.0}
    assert agent_engine._V2_REMINDER_METRIC_LABELS[metric] in _v2_reminder_only_line(agent, [match])
