"""#187: every positions Day P&L path applies the route's patch sequence.

Carried 100 @ 100, settled 120 yesterday with 5,000 realised (base 7,000),
now 110. Day P&L is -1,000; the baseline without the rebase gives -6,000."""
from __future__ import annotations

from contextlib import ExitStack
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from backend.api.routes import positions as pos

POS = "backend.api.routes.positions."


def _raw():
    raw = pd.DataFrame([{
        "account": "A", "tradingsymbol": "X26DECFUT", "exchange": "NFO", "product": "NRML",
        "quantity": 100, "average_price": 100.0, "last_price": 110.0, "prev_close": 0.0,
        "pnl": 1000.0, "realised": 0.0, "unrealised": 1000.0, "day_change": 0.0,
        "day_change_val": 0.0, "day_change_percentage": 0.0, "overnight_quantity": 100,
        "day_buy_quantity": 0, "day_sell_quantity": 0, "day_buy_value": 0.0,
        "day_sell_value": 0.0,
    }])
    raw.attrs["partial_outage"] = ["B"]
    return raw


async def _fake_override(raw):
    raw["prev_close"] = 120.0
    raw["prev_settlement_pnl"] = 7000.0


@pytest.fixture(autouse=True)
def _patches():
    with ExitStack() as st:
        st.enter_context(patch(POS + "_override_stale_close_from_snapshot", _fake_override))
        st.enter_context(patch(POS + "_resolve_pending_open_exchanges", lambda raw: set()))
        st.enter_context(patch(
            "backend.api.helpers.snapshot_gate.prewarm_pending_open_segments", AsyncMock()))
        yield


def _total(summary, col="day_change_val"):
    return float(summary.loc[summary["account"] == "TOTAL", col].iloc[0])


@pytest.mark.asyncio
async def test_route_patch_gives_minus_1000():
    raw = await pos._patch_raw_positions(_raw())
    assert raw.at[0, "pnl"] - raw.at[0, "prev_settlement_pnl"] == -1000.0


@pytest.mark.asyncio
async def test_background_refresh_matches_the_route():
    """Feeds loss agents, the intraday equity curve and the NavCard."""
    from backend.api.background_tasks import perf_refresh as pr

    async def _run(fn, *a):
        return fn(*a)

    empty = pd.DataFrame()
    with patch.object(pr, "_run", _run), \
         patch.object(pr, "_fetch_holdings_direct", lambda: (empty, empty)), \
         patch.object(pr, "_fetch_positions_direct", lambda: (_raw(), empty)), \
         patch.object(pr, "_fetch_margins_direct", lambda: empty), \
         patch("backend.api.routes.holdings._override_stale_close_for_holdings", AsyncMock()):
        _, _, df_p, sum_p, _ = await pr._perf_fetch_all_broker_data()
    assert _total(sum_p) == -1000.0
    assert sum_p.attrs["partial_outage"] == ["B"]
    assert df_p.at[0, "prev_settlement_pnl"] == 2000.0


@pytest.mark.asyncio
async def test_nav_card_fallback_matches_the_route():
    from backend.api.routes import auth
    seen = {}

    def _fallback(total_h, total_p, pos_pnl):
        seen["day"] = float(total_p["day_change_val"].iloc[0])
        return 0.0, 0.0, ""

    with patch.object(auth, "_auth_nav_pnl_fallback", _fallback), \
         patch("backend.api.routes.holdings._override_stale_close_for_holdings", AsyncMock()):
        await auth._auth_nav_live_session_fallback(
            pd.DataFrame(), _raw(), pd.DataFrame(), pd.DataFrame(), 0.0)
    assert seen["day"] == -1000.0


def test_close_summary_rows_carry_the_route_baseline():
    """The close summary receives the patched rows (its positions table is P&L only)."""
    from backend.tests import test_post_market_restart_markers_2026_12_20 as h
    send = MagicMock()
    h._run_close(h.FRI, h.MCX_WINTER, positions=_raw(), send=send, override=_fake_override)
    rows = send.call_args.kwargs["df_positions"]
    assert rows.at[0, "pnl"] - rows.at[0, "prev_settlement_pnl"] == -1000.0
