"""#61 (DRV-43): the agent P&L history rolls with the trading session, not at
calendar midnight (an MCX session runs past 00:00 IST)."""
from datetime import date, datetime
from zoneinfo import ZoneInfo

import pandas as pd

from backend.api.algo.agent_engine import _update_pnl_history

IST = ZoneInfo("Asia/Kolkata")
OPEN = {"nse_open": False, "nfo_open": False, "mcx_open": True}


def _tick(state, y_m_d_h_m, pnl):
    frame = pd.DataFrame([{"account": "TOTAL", "day_change_val": pnl, "day_change_percentage": 0.1}])
    _update_pnl_history(state, datetime(*y_m_d_h_m, tzinfo=IST), frame, None, market_state=OPEN)


def _pnls(state):
    return [sample[1] for sample in state["pnl_history"][("positions", "TOTAL")]]


def test_history_survives_midnight_inside_an_mcx_session():
    state: dict = {}
    _tick(state, (2026, 12, 29, 23, 50), -100)
    anchor = state["session_start"]
    _tick(state, (2026, 12, 30, 0, 10), -200)
    assert _pnls(state) == [-100.0, -200.0]
    assert state["session_start"] == anchor
    assert state["session_date"] == date(2026, 12, 29)


def test_history_resets_at_the_session_reset():
    state: dict = {}
    _tick(state, (2026, 12, 30, 7, 59), -100)
    _tick(state, (2026, 12, 30, 8, 1), -200)
    assert _pnls(state) == [-200.0]
    assert state["session_date"] == date(2026, 12, 30)
