"""#187: the close summary's holdings Day P&L uses the settlement override."""
from __future__ import annotations

from unittest.mock import MagicMock, patch

import pandas as pd


def test_close_summary_holdings_use_the_settlement_override():
    from backend.tests import test_post_market_restart_markers_2026_12_20 as h
    df = pd.DataFrame([{"account": "A", "tradingsymbol": "INFY", "exchange": "NSE",
                        "quantity": 10, "inv_val": 1000.0, "cur_val": 1100.0, "pnl": 100.0,
                        "day_change_val": 500.0}])

    async def _override(raw):
        raw["day_change_val"] = -100.0

    send = MagicMock()
    with patch("backend.api.routes.holdings._override_stale_close_for_holdings", _override):
        h._run_close(h.FRI, h.MCX_WINTER, holdings=df, send=send)
    sent = send.call_args.args[0]
    assert float(sent.loc[sent["account"] == "TOTAL", "day_change_val"].iloc[0]) == -100.0
