"""#218: the synthetic `{'not': ...}` match carries no metric and must render nothing.

Both expiry risk agents have a `not` leaf; its match used to add a
"FND TOTAL ₹0 / floor None" row and a "- ? (?)" leg to their alerts.
"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo import agent_engine
from backend.api.algo.agent_engine import BUILTIN_AGENTS

AGENTS = {
    "expiry-nfo-risk-alert": ("NFO", "NIFTY27JAN25000CE"),
    "expiry-mcx-risk-alert": ("MCX", "CRUDEOIL27JAN6000CE"),
}
JUNK = ("FND", "Funds", "None", "- ? (?)", "?=")


def _agent(slug):
    spec = next(a for a in BUILTIN_AGENTS if a["slug"] == slug)
    return SimpleNamespace(**{**spec, "id": 1, "tier": "high", "fire_at_time": None})


def _not_match(slug):
    """Exactly what the evaluator emits for the agent's own `not` leaf."""
    return {"not": _agent(slug).conditions["all"][1]["not"]}


def _leg(slug):
    exchange, symbol = AGENTS[slug]
    scope = _agent(slug).conditions["all"][0]["scope"]
    return {
        "metric": "pnl", "scope": scope, "op": ">=", "threshold": -999999999, "value": -100.0,
        "account": "AB1234",
        "row": {"account": "AB1234", "tradingsymbol": symbol, "exchange": exchange, "pnl": -100.0},
    }


async def _send(slug, matches):
    with patch.object(agent_engine, "_agent_execution_mode_tag", new=AsyncMock(return_value="")), \
            patch.object(agent_engine.logger, "log") as log:
        sent = await agent_engine._v2_send_rich_alert(
            _agent(slug), matches, datetime.now(timezone.utc),
        )
    return sent, (log.call_args.kwargs["extra"] if log.called else None)


@pytest.mark.asyncio
@pytest.mark.parametrize("slug", list(AGENTS))
@pytest.mark.parametrize("channel", ["tg_table", "email_table_html"])
async def test_not_match_adds_no_row_and_no_leg(slug, channel):
    sent, extra = await _send(slug, [_leg(slug), _not_match(slug)])
    assert sent is True
    body = extra[channel]
    assert AGENTS[slug][1] in body
    for junk in JUNK:
        assert junk not in body
    _, clean = await _send(slug, [_leg(slug)])
    assert body == clean[channel]


@pytest.mark.asyncio
@pytest.mark.parametrize("slug", list(AGENTS))
async def test_alert_with_only_a_not_match_is_still_sent(slug):
    sent, extra = await _send(slug, [_not_match(slug)])
    assert sent is True
    name = _agent(slug).name
    assert extra["tg_table"] == f"{name} — condition met"
    assert name.split(" — ")[0] in extra["email_table_html"]


@pytest.mark.parametrize("slug", list(AGENTS))
def test_condition_text_skips_the_not_match(slug):
    leg, synthetic = _leg(slug), _not_match(slug)
    result = agent_engine._v2_build_evalresult([leg, synthetic], "Risk")
    assert result.condition_text == agent_engine._v2_build_evalresult([leg], "Risk").condition_text
    assert result.detail["matches"] == [leg, synthetic]
    only = agent_engine._v2_build_evalresult([synthetic], "Risk")
    assert only.condition_text == "Risk"
    assert only.triggered is True


def test_reminder_line_ignores_the_not_match():
    agent = SimpleNamespace(name="NSE pre-close")
    matches = [{"metric": "minutes_until_nse_close", "value": 30}, {"not": {}}]
    assert agent_engine._v2_reminder_only_line(agent, matches) == \
        "NSE pre-close — NSE closes in 30 minutes"
