"""
Coverage tests for backend/api/algo/actions_sim.py

Covers:
  - _sim_prices_for: simulated LTP/bid/ask/qty lookup
  - _sim_ltp_for: back-compat shim
  - _sim_positions_in_scope: position filtering (total/account scope)
  - _write_sim_order: AlgoOrder persistence + driver registration
  - _sim_chase_close: scope expansion across sim positions
  - _sim_expiry_close: exchange-filtered expiry closure
  - _sim_place_or_close: place/close with LTP resolution
  - _sim_paper_trade: mode-1 dispatcher
  - _replay_paper_trade: mode-4 informational writer
  - _shadow_trade: mode-5 shadow writer

  Sprint 26 additions:
  - _replay_volume_check: liquidity sanity check vs. candle volume
  - _replay_resolve_fill_price: bid/ask slippage + limit-threshold model
  - _replay_resolve_status_and_price: fallback/skip resolution
  - _replay_paper_trade: now wired to the above (slippage + volume gate)
"""

import pytest
from unittest.mock import MagicMock, AsyncMock, patch
from datetime import datetime


# ─────────────────────────────────────────────────────────────────────────────
# _sim_prices_for tests
# ─────────────────────────────────────────────────────────────────────────────

def test_sim_prices_for_found():
    """Symbol in sim state → returns (ltp, bid, ask, qty)."""
    from backend.api.algo.actions_sim import _sim_prices_for

    mock_driver = MagicMock()
    mock_driver._positions_rows = [
        {
            "account": "ZG0790",
            "tradingsymbol": "NIFTY25JULFUT",
            "last_price": 24500.0,
            "bid": 24498.0,
            "ask": 24502.0,
            "quantity": 1,
        }
    ]

    with patch("backend.api.algo.sim.driver.get_driver", return_value=mock_driver):
        ltp, bid, ask, qty = _sim_prices_for("ZG0790", "NIFTY25JULFUT")

    assert ltp == 24500.0
    assert bid == 24498.0
    assert ask == 24502.0
    assert qty == 1


def test_sim_prices_for_not_found():
    """Symbol not in sim state → returns (None, None, None, None)."""
    from backend.api.algo.actions_sim import _sim_prices_for

    mock_driver = MagicMock()
    mock_driver._positions_rows = []

    with patch("backend.api.algo.sim.driver.get_driver", return_value=mock_driver):
        ltp, bid, ask, qty = _sim_prices_for("ZG0790", "UNKNOWN")

    assert ltp is None
    assert bid is None
    assert ask is None
    assert qty is None


def test_sim_prices_for_account_mismatch():
    """Different account → returns None tuple."""
    from backend.api.algo.actions_sim import _sim_prices_for

    mock_driver = MagicMock()
    mock_driver._positions_rows = [
        {
            "account": "OTHER",
            "tradingsymbol": "NIFTY25JULFUT",
            "last_price": 24500.0,
            "bid": 24498.0,
            "ask": 24502.0,
            "quantity": 1,
        }
    ]

    with patch("backend.api.algo.sim.driver.get_driver", return_value=mock_driver):
        ltp, bid, ask, qty = _sim_prices_for("ZG0790", "NIFTY25JULFUT")

    assert ltp is None


def test_sim_prices_for_exception_handling():
    """Driver error → returns None tuple."""
    from backend.api.algo.actions_sim import _sim_prices_for

    # Patch at the import location inside the function
    with patch("backend.api.algo.sim.driver.get_driver", side_effect=RuntimeError("driver error")):
        ltp, bid, ask, qty = _sim_prices_for("ZG0790", "NIFTY25JULFUT")

    assert ltp is None
    assert bid is None
    assert ask is None
    assert qty is None


# ─────────────────────────────────────────────────────────────────────────────
# _sim_ltp_for tests (back-compat shim)
# ─────────────────────────────────────────────────────────────────────────────

def test_sim_ltp_for_returns_ltp_qty():
    """_sim_ltp_for delegates to _sim_prices_for, returns (ltp, qty)."""
    from backend.api.algo.actions_sim import _sim_ltp_for

    with patch("backend.api.algo.actions_sim._sim_prices_for",
               return_value=(24500.0, 24498.0, 24502.0, 1)):
        ltp, qty = _sim_ltp_for("ZG0790", "NIFTY25JULFUT")

    assert ltp == 24500.0
    assert qty == 1


def test_sim_ltp_for_none_when_not_found():
    """Symbol not found → returns (None, None)."""
    from backend.api.algo.actions_sim import _sim_ltp_for

    with patch("backend.api.algo.actions_sim._sim_prices_for",
               return_value=(None, None, None, None)):
        ltp, qty = _sim_ltp_for("ZG0790", "UNKNOWN")

    assert ltp is None
    assert qty is None


# ─────────────────────────────────────────────────────────────────────────────
# _sim_positions_in_scope tests
# ─────────────────────────────────────────────────────────────────────────────

def test_sim_positions_in_scope_total():
    """scope='total' → all positions."""
    from backend.api.algo.actions_sim import _sim_positions_in_scope

    positions = [
        {"account": "ZG0790", "tradingsymbol": "NIFTY25JULFUT"},
        {"account": "OTHER", "tradingsymbol": "NIFTY25AUGFUT"},
    ]

    mock_driver = MagicMock()
    mock_driver._positions_rows = positions

    with patch("backend.api.algo.sim.driver.get_driver", return_value=mock_driver):
        result = _sim_positions_in_scope({"scope": "total"})

    assert len(result) == 2


def test_sim_positions_in_scope_account():
    """scope='account' → filtered by account."""
    from backend.api.algo.actions_sim import _sim_positions_in_scope

    positions = [
        {"account": "ZG0790", "tradingsymbol": "NIFTY25JULFUT"},
        {"account": "OTHER", "tradingsymbol": "NIFTY25AUGFUT"},
    ]

    mock_driver = MagicMock()
    mock_driver._positions_rows = positions

    with patch("backend.api.algo.sim.driver.get_driver", return_value=mock_driver):
        result = _sim_positions_in_scope({"scope": "account", "account": "ZG0790"})

    assert len(result) == 1
    assert result[0]["account"] == "ZG0790"


def test_sim_positions_in_scope_default_total():
    """No scope specified → defaults to total."""
    from backend.api.algo.actions_sim import _sim_positions_in_scope

    positions = [{"account": "ZG0790", "tradingsymbol": "NIFTY25JULFUT"}]

    mock_driver = MagicMock()
    mock_driver._positions_rows = positions

    with patch("backend.api.algo.sim.driver.get_driver", return_value=mock_driver):
        result = _sim_positions_in_scope({})

    assert len(result) == 1


def test_sim_positions_in_scope_empty_rows():
    """No positions in driver → returns []."""
    from backend.api.algo.actions_sim import _sim_positions_in_scope

    mock_driver = MagicMock()
    mock_driver._positions_rows = []

    with patch("backend.api.algo.sim.driver.get_driver", return_value=mock_driver):
        result = _sim_positions_in_scope({"scope": "total"})

    assert result == []


def test_sim_positions_in_scope_exception_handling():
    """Driver error → returns []."""
    from backend.api.algo.actions_sim import _sim_positions_in_scope

    with patch("backend.api.algo.sim.driver.get_driver", side_effect=RuntimeError("driver error")):
        result = _sim_positions_in_scope({"scope": "total"})

    assert result == []


# ─────────────────────────────────────────────────────────────────────────────
# _write_sim_order tests
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_write_sim_order_success():
    """Order written to DB, event created, driver registration called."""
    from backend.api.algo.actions_sim import _write_sim_order

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 1

    resolved = {
        "account": "SIM",
        "symbol": "NIFTY25JULFUT",
        "side": "BUY",
        "qty": 1,
        "price": 24500.0,
        "exchange": "NFO",
    }

    mock_row = MagicMock()
    mock_row.id = 999

    mock_session = AsyncMock()
    mock_session.__aenter__.return_value = MagicMock()
    mock_session.__aenter__.return_value.add = MagicMock()
    mock_session.__aenter__.return_value.commit = AsyncMock()

    mock_driver = MagicMock()
    mock_driver.tick_index = 1
    mock_driver.scenario_slug = "test-scenario"
    mock_driver._tick_log = []

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.api.models.AlgoOrder") as mock_order_class, \
         patch("backend.api.algo.actions_sim._sim_write_placed_event", new=AsyncMock()), \
         patch("backend.api.algo.sim.driver.get_driver", return_value=mock_driver), \
         patch("backend.api.algo.actions_sim._sim_register_with_driver"):
        mock_order_class.return_value = mock_row
        result = await _write_sim_order(agent, "place_order", resolved)

    assert result == 999


@pytest.mark.asyncio
async def test_write_sim_order_db_error():
    """DB error → returns None."""
    from backend.api.algo.actions_sim import _write_sim_order

    agent = MagicMock()
    agent.slug = "test-agent"

    resolved = {
        "account": "SIM",
        "symbol": "NIFTY25JULFUT",
        "side": "BUY",
        "qty": 1,
        "price": 24500.0,
        "exchange": "NFO",
    }

    mock_session = AsyncMock()
    mock_session.__aenter__.side_effect = RuntimeError("DB error")

    with patch("backend.api.database.async_session", return_value=mock_session):
        result = await _write_sim_order(agent, "place_order", resolved)

    assert result is None


@pytest.mark.asyncio
async def test_write_sim_order_market_order():
    """Market order (price=None) still writes."""
    from backend.api.algo.actions_sim import _write_sim_order

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 1

    resolved = {
        "account": "SIM",
        "symbol": "NIFTY25JULFUT",
        "side": "SELL",
        "qty": 1,
        # no price
        "exchange": "NFO",
    }

    mock_row = MagicMock()
    mock_row.id = 888

    mock_session = AsyncMock()
    mock_session.__aenter__.return_value = MagicMock()
    mock_session.__aenter__.return_value.add = MagicMock()
    mock_session.__aenter__.return_value.commit = AsyncMock()

    mock_driver = MagicMock()
    mock_driver.tick_index = 1
    mock_driver.scenario_slug = "test-scenario"
    mock_driver._tick_log = []

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.api.models.AlgoOrder") as mock_order_class, \
         patch("backend.api.algo.actions_sim._sim_write_placed_event", new=AsyncMock()), \
         patch("backend.api.algo.sim.driver.get_driver", return_value=mock_driver), \
         patch("backend.api.algo.actions_sim._sim_register_with_driver"):
        mock_order_class.return_value = mock_row
        result = await _write_sim_order(agent, "close_position", resolved)

    assert result == 888


# ─────────────────────────────────────────────────────────────────────────────
# _sim_resolve_* helper tests
# ─────────────────────────────────────────────────────────────────────────────

def test_sim_resolve_side_explicit_buy():
    """Explicit side=BUY → used."""
    from backend.api.algo.actions_sim import _sim_resolve_side

    side = _sim_resolve_side({"side": "BUY"}, None)
    assert side == "BUY"


def test_sim_resolve_side_explicit_sell():
    """Explicit side=SELL → used."""
    from backend.api.algo.actions_sim import _sim_resolve_side

    side = _sim_resolve_side({"side": "SELL"}, None)
    assert side == "SELL"


def test_sim_resolve_side_transaction_type_fallback():
    """No side, falls back to transaction_type."""
    from backend.api.algo.actions_sim import _sim_resolve_side

    side = _sim_resolve_side({"transaction_type": "BUY"}, None)
    assert side == "BUY"


def test_sim_resolve_side_qty_held_positive():
    """qty_held > 0 → SELL."""
    from backend.api.algo.actions_sim import _sim_resolve_side

    side = _sim_resolve_side({}, qty_held=5)
    assert side == "SELL"


def test_sim_resolve_side_qty_held_negative():
    """qty_held < 0 → BUY."""
    from backend.api.algo.actions_sim import _sim_resolve_side

    side = _sim_resolve_side({}, qty_held=-5)
    assert side == "BUY"


def test_sim_resolve_side_default():
    """No params, no qty_held → defaults to SELL."""
    from backend.api.algo.actions_sim import _sim_resolve_side

    side = _sim_resolve_side({}, None)
    assert side == "SELL"


def test_sim_resolve_qty_explicit():
    """Explicit quantity → used."""
    from backend.api.algo.actions_sim import _sim_resolve_qty

    qty = _sim_resolve_qty({"quantity": 10}, None)
    assert qty == 10


def test_sim_resolve_qty_held():
    """No quantity, uses abs(qty_held)."""
    from backend.api.algo.actions_sim import _sim_resolve_qty

    qty = _sim_resolve_qty({}, qty_held=-5)
    assert qty == 5


def test_sim_resolve_qty_default():
    """No quantity, no qty_held → 0."""
    from backend.api.algo.actions_sim import _sim_resolve_qty

    qty = _sim_resolve_qty({}, None)
    assert qty == 0


def test_sim_resolve_qty_key_fallback_when_quantity_absent():
    """params={"qty": 50} with no 'quantity' key resolves to quantity=50,
    not 0 and not the qty_held fallback value — mirrors the live
    executor's qty/quantity dual-key fallback
    (test_action_place_order_qty_key_fallback_when_quantity_absent in
    test_actions.py) so the sim leg of the validation ladder behaves
    consistently for the Automation quick-add skeleton's params."""
    from backend.api.algo.actions_sim import _sim_resolve_qty

    qty = _sim_resolve_qty({"qty": 50}, qty_held=999)
    assert qty == 50


def test_sim_resolve_qty_quantity_key_wins_over_qty():
    """When both keys are present, 'quantity' takes priority over 'qty'."""
    from backend.api.algo.actions_sim import _sim_resolve_qty

    qty = _sim_resolve_qty({"quantity": 75, "qty": 50}, qty_held=None)
    assert qty == 75


def test_sim_resolve_qty_held_fallback_only_when_both_keys_absent():
    """Neither 'quantity' nor 'qty' present → falls back to position
    size (qty_held). Confirms the dual-key fix doesn't break the
    separate genuinely-unspecified-qty fallback behavior."""
    from backend.api.algo.actions_sim import _sim_resolve_qty

    qty = _sim_resolve_qty({}, qty_held=-5)
    assert qty == 5


def test_sim_resolve_price_sell_uses_bid():
    """SELL side → bid price."""
    from backend.api.algo.actions_sim import _sim_resolve_price

    price = _sim_resolve_price("SELL", bid=24498.0, ask=24502.0, ltp=24500.0, params={})
    assert price == 24498.0


def test_sim_resolve_price_buy_uses_ask():
    """BUY side → ask price."""
    from backend.api.algo.actions_sim import _sim_resolve_price

    price = _sim_resolve_price("BUY", bid=24498.0, ask=24502.0, ltp=24500.0, params={})
    assert price == 24502.0


def test_sim_resolve_price_fallback_to_ltp():
    """No side price → LTP."""
    from backend.api.algo.actions_sim import _sim_resolve_price

    price = _sim_resolve_price("BUY", bid=None, ask=None, ltp=24500.0, params={})
    assert price == 24500.0


def test_sim_resolve_price_fallback_to_params():
    """No market prices → param price."""
    from backend.api.algo.actions_sim import _sim_resolve_price

    price = _sim_resolve_price("SELL", bid=None, ask=None, ltp=None, params={"price": 24505.0})
    assert price == 24505.0


# ─────────────────────────────────────────────────────────────────────────────
# _sim_chase_close tests
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sim_chase_close_expands_positions():
    """Expands to one order per position."""
    from backend.api.algo.actions_sim import _sim_chase_close

    agent = MagicMock()
    agent.slug = "test-agent"

    positions = [
        {"account": "SIM", "tradingsymbol": "NIFTY25JULFUT", "quantity": 1,
         "last_price": 24500.0, "bid": 24498.0, "ask": 24502.0, "exchange": "NFO"},
        {"account": "SIM", "tradingsymbol": "NIFTY25AUGFUT", "quantity": 2,
         "last_price": 24600.0, "bid": 24598.0, "ask": 24602.0, "exchange": "NFO"},
    ]
    params = {"scope": "total"}

    with patch("backend.api.algo.actions_sim._sim_positions_in_scope", return_value=positions), \
         patch("backend.api.algo.actions_sim._write_sim_order", new=AsyncMock()) as mock_write:
        await _sim_chase_close(agent, "chase_close_positions", params)

    assert mock_write.call_count == 2


@pytest.mark.asyncio
async def test_sim_chase_close_no_positions():
    """No positions matched → writes one "no positions" row."""
    from backend.api.algo.actions_sim import _sim_chase_close

    agent = MagicMock()
    agent.slug = "test-agent"

    params = {"scope": "total"}

    with patch("backend.api.algo.actions_sim._sim_positions_in_scope", return_value=[]), \
         patch("backend.api.algo.actions_sim._write_sim_order", new=AsyncMock()) as mock_write:
        await _sim_chase_close(agent, "chase_close", params)

    mock_write.assert_called_once()
    call_args = mock_write.call_args[0]
    assert "(no positions in scope)" in call_args[2]["symbol"]


# ─────────────────────────────────────────────────────────────────────────────
# _sim_expiry_close tests
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sim_expiry_close_nfo_positions():
    """NFO exchange filters positions correctly."""
    from backend.api.algo.actions_sim import _sim_expiry_close

    agent = MagicMock()
    agent.slug = "test-agent"

    params = {"exchange": "NFO"}

    positions = [
        {"exchange": "NFO", "tradingsymbol": "NIFTY25AUGFUT", "quantity": 1},
        {"exchange": "MCX", "tradingsymbol": "CRUDEOILAUG25FUT", "quantity": 1},
    ]

    with patch("backend.api.algo.actions_sim._sim_positions_in_scope", return_value=positions), \
         patch("backend.api.algo.actions_sim._sim_expiry_close_position",
               new=AsyncMock()) as mock_close:
        await _sim_expiry_close(agent, "expiry_auto_close", params)

    # Only NFO position processed
    mock_close.assert_called_once()


@pytest.mark.asyncio
async def test_sim_expiry_close_no_targets():
    """No matching positions → writes one "no positions" row."""
    from backend.api.algo.actions_sim import _sim_expiry_close

    agent = MagicMock()
    agent.slug = "test-agent"

    params = {"exchange": "MCX"}

    positions = [
        {"exchange": "NFO", "tradingsymbol": "NIFTY25AUGFUT", "quantity": 1},
    ]

    with patch("backend.api.algo.actions_sim._sim_positions_in_scope", return_value=positions), \
         patch("backend.api.algo.actions_sim._write_sim_order", new=AsyncMock()) as mock_write:
        await _sim_expiry_close(agent, "expiry_auto_close", params)

    mock_write.assert_called_once()
    call_args = mock_write.call_args[0]
    assert "(no MCX positions in sim book)" in call_args[2]["symbol"]


# ─────────────────────────────────────────────────────────────────────────────
# _sim_place_or_close tests
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sim_place_or_close_writes_order():
    """Order written. Template-attach dispatch (Bracket/Template-GTT
    removal, T3.1, 2026-11) was removed from this function — nothing
    to patch/assert on there anymore."""
    from backend.api.algo.actions_sim import _sim_place_or_close

    agent = MagicMock()
    agent.slug = "test-agent"

    params = {
        "account": "SIM",
        "symbol": "NIFTY25JULFUT",
        "quantity": 1,
        "price": 24500.0,
        "exchange": "NFO",
    }

    with patch("backend.api.algo.actions_sim._sim_prices_for",
               return_value=(24500.0, 24498.0, 24502.0, 0)), \
         patch("backend.api.algo.actions_sim._write_sim_order",
               new=AsyncMock(return_value=999)) as mock_write:
        await _sim_place_or_close(agent, "place_order", params)

    mock_write.assert_called_once()


# ─────────────────────────────────────────────────────────────────────────────
# _sim_paper_trade dispatcher tests
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_sim_paper_trade_chase_close_dispatch():
    """chase_close_positions → _sim_chase_close."""
    from backend.api.algo.actions_sim import _sim_paper_trade

    agent = MagicMock()
    agent.slug = "test-agent"
    params = {"scope": "total"}
    context = {}

    with patch("backend.api.algo.actions_sim._sim_chase_close", new=AsyncMock()) as mock_chase:
        await _sim_paper_trade(agent, "chase_close_positions", params, context)

    mock_chase.assert_called_once()


@pytest.mark.asyncio
async def test_sim_paper_trade_expiry_auto_close_dispatch():
    """expiry_auto_close → _sim_expiry_close."""
    from backend.api.algo.actions_sim import _sim_paper_trade

    agent = MagicMock()
    agent.slug = "test-agent"
    params = {"exchange": "NFO"}
    context = {}

    with patch("backend.api.algo.actions_sim._sim_expiry_close", new=AsyncMock()) as mock_expiry:
        await _sim_paper_trade(agent, "expiry_auto_close", params, context)

    mock_expiry.assert_called_once()


@pytest.mark.asyncio
async def test_sim_paper_trade_place_order_dispatch():
    """place_order → _sim_place_or_close."""
    from backend.api.algo.actions_sim import _sim_paper_trade

    agent = MagicMock()
    agent.slug = "test-agent"
    params = {"symbol": "NIFTY25JULFUT"}
    context = {}

    with patch("backend.api.algo.actions_sim._sim_place_or_close", new=AsyncMock()) as mock_place:
        await _sim_paper_trade(agent, "place_order", params, context)

    mock_place.assert_called_once()


@pytest.mark.asyncio
async def test_sim_paper_trade_close_position_dispatch():
    """close_position → _sim_place_or_close."""
    from backend.api.algo.actions_sim import _sim_paper_trade

    agent = MagicMock()
    agent.slug = "test-agent"
    params = {"symbol": "NIFTY25JULFUT"}
    context = {}

    with patch("backend.api.algo.actions_sim._sim_place_or_close", new=AsyncMock()) as mock_place:
        await _sim_paper_trade(agent, "close_position", params, context)

    mock_place.assert_called_once()


# ─────────────────────────────────────────────────────────────────────────────
# _replay_paper_trade tests
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_replay_paper_trade_writes_filled():
    """Replay order written with status=FILLED (no fill lifecycle)."""
    from backend.api.algo.actions_sim import _replay_paper_trade

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 1

    params = {
        "symbol": "NIFTY25JULFUT",
        "account": "REPLAY",
        "quantity": 1,
        "price": 24500.0,
        "exchange": "NFO",
    }
    context = {}

    mock_row = MagicMock()
    mock_row.id = 777

    mock_session = AsyncMock()
    mock_session.__aenter__.return_value = MagicMock()
    mock_session.__aenter__.return_value.add = MagicMock()
    mock_session.__aenter__.return_value.commit = AsyncMock()

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.api.models.AlgoOrder") as mock_order_class:
        mock_order_class.return_value = mock_row
        await _replay_paper_trade(agent, "place_order", params, context)

    # Verify AlgoOrder was instantiated
    mock_order_class.assert_called_once()


@pytest.mark.asyncio
async def test_replay_paper_trade_qty_key_fallback_when_quantity_absent():
    """params={"qty": 50} with no 'quantity' key resolves to quantity=50,
    not 0 — mirrors the live executor's qty/quantity dual-key fallback."""
    from backend.api.algo.actions_sim import _replay_paper_trade

    agent = MagicMock()
    agent.slug = "test-agent"
    agent.id = 1

    params = {
        "symbol": "NIFTY25JULFUT",
        "account": "REPLAY",
        "qty": 50,
        # no 'quantity' key — matches the Automation quick-add skeleton
        "price": 24500.0,
        "exchange": "NFO",
    }
    context = {}

    mock_row = MagicMock()
    mock_row.id = 777

    mock_session = AsyncMock()
    mock_session.__aenter__.return_value = MagicMock()
    mock_session.__aenter__.return_value.add = MagicMock()
    mock_session.__aenter__.return_value.commit = AsyncMock()

    captured = {}

    def _capture_order_kwargs(*args, **kwargs):
        captured.update(kwargs)
        return mock_row

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.api.models.AlgoOrder", side_effect=_capture_order_kwargs):
        await _replay_paper_trade(agent, "place_order", params, context)

    assert captured["quantity"] == 50


@pytest.mark.asyncio
async def test_replay_paper_trade_db_error():
    """DB error → caught, logged."""
    from backend.api.algo.actions_sim import _replay_paper_trade

    agent = MagicMock()
    agent.slug = "test-agent"

    params = {
        "symbol": "NIFTY25JULFUT",
        "quantity": 1,
        "price": 24500.0,
    }
    context = {}

    mock_session = AsyncMock()
    mock_session.__aenter__.side_effect = RuntimeError("DB error")

    with patch("backend.api.database.async_session", return_value=mock_session), \
         patch("backend.api.algo.actions_sim.logger") as mock_logger:
        await _replay_paper_trade(agent, "place_order", params, context)

    mock_logger.error.assert_called_once()


# ─────────────────────────────────────────────────────────────────────────────
# Sprint 26 — replay slippage model + volume sanity check
# ─────────────────────────────────────────────────────────────────────────────

def _make_replay_driver_with_candle(symbol: str, close: float, volume=0,
                                     spread_pct: float = 0.10, omit_volume: bool = False):
    """Build a bare driver stand-in exposing `_quote_source` wired to a
    real `HistoricalQuoteSource` with one candle loaded for `symbol` —
    the same construction `test_sim_replay_prod_refusal.py` already
    uses for `ReplayDriver._quote_source`."""
    from backend.api.algo.quote.historical import HistoricalQuoteSource

    quote_source = HistoricalQuoteSource(spread_pct=spread_pct)
    candle = {"close": close}
    if not omit_volume:
        candle["volume"] = volume
    quote_source.set_candles({symbol: candle})
    driver = MagicMock()
    driver._quote_source = quote_source
    return driver


def _replay_mock_session_capturing():
    """Returns (mock_session, captured_dict, capture_fn) — `capture_fn`
    is passed as `AlgoOrder`'s `side_effect` so every kwarg the writer
    passes lands in `captured_dict`."""
    captured: dict = {}
    mock_row = MagicMock()
    mock_session = AsyncMock()
    entered = MagicMock()
    entered.add = MagicMock()
    entered.commit = AsyncMock()
    mock_session.__aenter__.return_value = entered

    def _capture_order(*args, **kwargs):
        captured.update(kwargs)
        return mock_row

    return mock_session, captured, _capture_order


def _replay_agent():
    agent = MagicMock()
    agent.slug = "replay-test-agent"
    agent.id = 1
    return agent


class TestReplaySlippageModel:
    """`_replay_paper_trade()` fills against the active replay's own
    `HistoricalQuoteSource` (BUY -> ask, SELL -> bid) — the identical
    convention `PaperTradeEngine._paper_step_single_order()` /
    `_paper_is_fillable()` already use for sim/paper/live fills — instead
    of echoing the agent's raw requested price verbatim, or recording no
    price at all for a market order."""

    @pytest.mark.asyncio
    async def test_buy_fills_at_ask_not_mid_or_bid(self):
        """spread_pct=0.10 → half_spread=0.0005 → ask = 100 * 1.0005 =
        100.05. A market BUY (no `price` param) must fill at the ASK,
        proving real slippage is applied, not the raw candle mid."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle("NIFTY25JULFUT", close=100.0, volume=100000)
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 1,
                  "side": "BUY", "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["status"] == "FILLED"
        assert captured["initial_price"] == pytest.approx(100.05)
        assert captured["initial_price"] != pytest.approx(100.0)  # proves slippage, not mid

    @pytest.mark.asyncio
    async def test_sell_fills_at_bid_not_mid_or_ask(self):
        """Mirror of the BUY case: a market SELL must fill at the BID
        (99.95), the adverse side for a seller."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle("NIFTY25JULFUT", close=100.0, volume=100000)
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 1,
                  "side": "SELL", "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["status"] == "FILLED"
        assert captured["initial_price"] == pytest.approx(99.95)
        assert captured["initial_price"] != pytest.approx(100.0)

    @pytest.mark.asyncio
    async def test_market_order_gets_a_real_fill_price_never_none(self):
        """Pre-Sprint-26 bug: a market order (no `price` param) recorded
        `initial_price=None` unconditionally. With a candle loaded, it
        must now record a real, non-None price."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle("NIFTY25JULFUT", close=250.0, volume=5000)
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 1,
                  "side": "BUY", "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["initial_price"] is not None
        assert captured["status"] == "FILLED"

    @pytest.mark.asyncio
    async def test_zero_spread_reproduces_exact_candle_close(self):
        """spread_pct=0 is a regression guard: with slippage configured
        off, the realised fill must equal the historical candle's close
        exactly — proving the realism model changes nothing when
        disabled, per the plan's explicit requirement."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle(
            "NIFTY25JULFUT", close=100.0, volume=100000, spread_pct=0.0,
        )
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 1,
                  "side": "BUY", "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["initial_price"] == pytest.approx(100.0)
        assert captured["status"] == "FILLED"

    @pytest.mark.asyncio
    async def test_limit_order_never_fills_worse_than_its_own_limit(self):
        """BUY limit=100.0 with ask=100.05 (spread 0.10%) is NOT
        marketable — the limit is a threshold, never crossed, so this
        must land UNFILLED (no chase lifecycle in replay to re-quote and
        wait), never forced through at an adverse slipped price."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle("NIFTY25JULFUT", close=100.0, volume=100000)
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 1,
                  "side": "BUY", "price": 100.0, "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["status"] == "UNFILLED"
        assert captured["initial_price"] == pytest.approx(100.0)

    @pytest.mark.asyncio
    async def test_limit_order_fills_at_quote_never_above_its_own_limit(self):
        """BUY limit=100.10 is marketable (ask=100.05 <= limit) — fills
        at the real quote (100.05), which is itself <= the limit. Proves
        the cap: the realised fill can never exceed the limit price."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle("NIFTY25JULFUT", close=100.0, volume=100000)
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 1,
                  "side": "BUY", "price": 100.10, "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["status"] == "FILLED"
        assert captured["initial_price"] == pytest.approx(100.05)
        assert captured["initial_price"] <= 100.10

    @pytest.mark.asyncio
    async def test_no_candle_falls_back_to_requested_price(self):
        """No candle loaded for this symbol/tick (quote source returns
        (None, None)), but the agent gave an explicit `price` — fall
        back to it rather than skip or fabricate a different number."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = MagicMock()
        driver._quote_source = None  # no active replay / no candle
        agent = _replay_agent()
        params = {"symbol": "UNKNOWNSYM", "account": "REPLAY", "quantity": 1,
                  "side": "BUY", "price": 55.0, "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["status"] == "FILLED"
        assert captured["initial_price"] == pytest.approx(55.0)

    @pytest.mark.asyncio
    async def test_sell_limit_met_fills_at_bid(self):
        """SELL limit=99.90 with bid=99.95 (spread 0.10%) IS marketable
        (bid >= limit) — fills at the real bid, never a different
        number, and the realised fill is >= the limit (a seller's own
        cap direction)."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle("NIFTY25JULFUT", close=100.0, volume=100000)
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 1,
                  "side": "SELL", "price": 99.90, "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["status"] == "FILLED"
        assert captured["initial_price"] == pytest.approx(99.95)
        assert captured["initial_price"] >= 99.90

    @pytest.mark.asyncio
    async def test_sell_limit_unmet_lands_unfilled(self):
        """SELL limit=100.0 with bid=99.95 is NOT marketable (bid < limit)
        — must land UNFILLED, never forced through below the limit."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle("NIFTY25JULFUT", close=100.0, volume=100000)
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 1,
                  "side": "SELL", "price": 100.0, "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["status"] == "UNFILLED"
        assert captured["initial_price"] == pytest.approx(100.0)

    @pytest.mark.asyncio
    async def test_no_candle_and_no_price_skips_with_log_never_fabricates(self):
        """No candle AND no requested price — nothing to anchor a fill
        to. Must skip entirely (no AlgoOrder row written) with a clear
        warning log, never fabricate a price."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = MagicMock()
        driver._quote_source = None
        agent = _replay_agent()
        params = {"symbol": "UNKNOWNSYM", "account": "REPLAY", "quantity": 1,
                  "side": "BUY", "exchange": "NFO"}  # no price

        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.algo.actions_sim.logger") as mock_logger, \
             patch("backend.api.models.AlgoOrder") as mock_order_class:
            await _replay_paper_trade(agent, "place_order", params, {})

        mock_order_class.assert_not_called()
        mock_logger.warning.assert_called_once()
        assert "skipped" in mock_logger.warning.call_args[0][0]

    def test_active_quote_source_swallows_get_replay_driver_exception(self):
        """If `get_replay_driver()` itself raises (e.g. mid-teardown), the
        helper degrades to 'no quote source' rather than propagating —
        a diagnostic plumbing failure must never abort an agent's whole
        action dispatch."""
        from backend.api.algo.actions_sim import _replay_active_quote_source

        with patch("backend.api.algo.replay.driver.get_replay_driver",
                    side_effect=RuntimeError("boom")):
            assert _replay_active_quote_source() is None

    def test_quote_for_swallows_bid_ask_for_order_exception(self):
        """If the quote source's own `bid_ask_for_order()` raises, the
        helper degrades to (None, None) — the same 'no quote this tick'
        signal as a genuine cache miss, never a propagated exception."""
        from backend.api.algo.actions_sim import _replay_quote_for

        driver = MagicMock()
        driver._quote_source = MagicMock()
        driver._quote_source.bid_ask_for_order.side_effect = RuntimeError("boom")

        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver):
            assert _replay_quote_for("NIFTY25JULFUT") == (None, None)


class TestReplayVolumeSanityCheck:
    """`_replay_paper_trade()` rejects a fill whose `qty` is an
    unrealistic share of the current candle's own traded volume (the
    `_REPLAY_MAX_VOLUME_PARTICIPATION = 0.10` cap)."""

    @pytest.mark.asyncio
    async def test_realistic_qty_fills_normally(self):
        """qty=50 vs. candle volume=1000 (5%) is well under the 10% cap
        — regression: a normal-sized order still fills."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle(
            "NIFTY25JULFUT", close=100.0, volume=1000, spread_pct=0.0,
        )
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 50,
                  "side": "BUY", "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["status"] == "FILLED"
        assert captured["initial_price"] == pytest.approx(100.0)

    @pytest.mark.asyncio
    async def test_unrealistic_qty_is_rejected_not_fabricated_or_partial(self):
        """qty=200 vs. candle volume=1000 (20%) exceeds the 10% cap —
        rejected outright (no partial-fill bookkeeping in this
        no-lifecycle model), with no price recorded."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle(
            "NIFTY25JULFUT", close=100.0, volume=1000, spread_pct=0.0,
        )
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 200,
                  "side": "BUY", "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn):
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["status"] == "REJECTED"
        assert captured["initial_price"] is None
        assert captured["quantity"] == 200  # the full requested qty, not a cap-fraction

    @pytest.mark.asyncio
    async def test_volume_unavailable_skips_check_never_fabricates_a_volume(self):
        """Candle has no `volume` field at all (can genuinely happen for
        a thin MCX contract / partial feed) — the sanity check must be
        skipped (never substitute a fabricated volume), logged, and the
        fill proceeds normally even for a qty that would otherwise be
        flagged as unrealistic against some assumed volume."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle(
            "NIFTY25JULFUT", close=100.0, spread_pct=0.0, omit_volume=True,
        )
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 100000,
                  "side": "BUY", "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn), \
             patch("backend.api.algo.actions_sim.logger") as mock_logger:
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["status"] == "FILLED"
        assert captured["initial_price"] == pytest.approx(100.0)
        # "volume unavailable" is logged at INFO — never silently passed.
        assert mock_logger.info.called
        assert any("volume unavailable" in str(c) for c in mock_logger.info.call_args_list)

    @pytest.mark.asyncio
    async def test_zero_qty_action_skips_volume_check_entirely(self):
        """A non-sizing action (e.g. cancel_order with qty=0) must never
        be rejected by the volume gate — there's nothing to check."""
        from backend.api.algo.actions_sim import _replay_volume_check

        ok, note = _replay_volume_check("NIFTY25JULFUT", 0)
        assert ok is True
        assert note == ""

    @pytest.mark.asyncio
    async def test_explicit_zero_volume_is_treated_as_unavailable_not_rejected(self):
        """Per this sprint's own spec, `volume=None` OR `0` are BOTH
        "genuinely unavailable" — an explicit `volume=0` candle must take
        the identical skip-and-log path as a missing `volume` field,
        never a rejection (a `0` reading is as plausibly a data gap as a
        genuine zero-trade bar; this check isn't entitled to assume the
        latter)."""
        from backend.api.algo.actions_sim import _replay_paper_trade

        driver = _make_replay_driver_with_candle(
            "NIFTY25JULFUT", close=100.0, volume=0, spread_pct=0.0,
        )
        agent = _replay_agent()
        params = {"symbol": "NIFTY25JULFUT", "account": "REPLAY", "quantity": 500,
                  "side": "BUY", "exchange": "NFO"}

        mock_session, captured, capture_fn = _replay_mock_session_capturing()
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver), \
             patch("backend.api.database.async_session", return_value=mock_session), \
             patch("backend.api.models.AlgoOrder", side_effect=capture_fn), \
             patch("backend.api.algo.actions_sim.logger") as mock_logger:
            await _replay_paper_trade(agent, "place_order", params, {})

        assert captured["status"] == "FILLED"
        assert captured["initial_price"] == pytest.approx(100.0)
        assert any("volume unavailable" in str(c) for c in mock_logger.info.call_args_list)

    def test_unparsable_volume_is_treated_as_unavailable(self):
        """A non-numeric `volume` value (malformed feed data) must
        degrade to 'unavailable', never raise and never be coerced into
        a number that could fabricate a result."""
        from backend.api.algo.actions_sim import _replay_volume_check
        from backend.api.algo.quote.historical import HistoricalQuoteSource

        quote_source = HistoricalQuoteSource(spread_pct=0.0)
        quote_source.set_candles({"NIFTY25JULFUT": {"close": 100.0, "volume": "not-a-number"}})
        driver = MagicMock()
        driver._quote_source = quote_source

        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver):
            ok, note = _replay_volume_check("NIFTY25JULFUT", 99999, "NFO")

        assert ok is True
        assert "unavailable" in note

    def test_mcx_exchange_skips_check_unverified_units(self):
        """MCX's historical `volume` unit (lots vs. contracts) is
        unverified against this module's contracts-denominated `qty` —
        the check must skip (never silently reject on a possibly
        mis-scaled ratio) and say so explicitly."""
        from backend.api.algo.actions_sim import _replay_volume_check

        driver = _make_replay_driver_with_candle(
            "CRUDEOIL26JANFUT", close=100.0, volume=10, spread_pct=0.0,
        )
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver):
            ok, note = _replay_volume_check("CRUDEOIL26JANFUT", 99999, "MCX")

        assert ok is True
        assert "MCX" in note
        assert "unverified" in note

    def test_nco_exchange_also_skips_check_unverified_units(self):
        """Same exclusion applies to NCO (the other lots-denominated
        commodity exchange named in CLAUDE.md)."""
        from backend.api.algo.actions_sim import _replay_volume_check

        driver = _make_replay_driver_with_candle(
            "SOMENCOFUT", close=100.0, volume=10, spread_pct=0.0,
        )
        with patch("backend.api.algo.replay.driver.get_replay_driver", return_value=driver):
            ok, note = _replay_volume_check("SOMENCOFUT", 99999, "NCO")

        assert ok is True
        assert "NCO" in note


# ─────────────────────────────────────────────────────────────────────────────
# _shadow_trade tests
# ─────────────────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_shadow_trade_calls_shadow_engine():
    """Shadow trade delegates to shadow engine."""
    from backend.api.algo.actions_sim import _shadow_trade

    agent = MagicMock()
    agent.slug = "test-agent"

    params = {
        "account": "ZG0790",
        "symbol": "NIFTY25JULFUT",
        "quantity": 1,
        "price": 24500.0,
    }
    context = {}

    mock_engine = MagicMock()
    mock_engine.capture_order = AsyncMock(return_value={"ok": True})

    with patch("backend.api.algo.shadow.get_shadow_engine", return_value=mock_engine):
        await _shadow_trade(agent, "place_order", params, context)

    mock_engine.capture_order.assert_called_once()


@pytest.mark.asyncio
async def test_shadow_trade_qty_key_fallback_when_quantity_absent():
    """params={"qty": 50} with no 'quantity' key resolves to quantity=50,
    not 0 — mirrors the live executor's qty/quantity dual-key fallback."""
    from backend.api.algo.actions_sim import _shadow_trade

    agent = MagicMock()
    agent.slug = "test-agent"

    params = {
        "account": "ZG0790",
        "symbol": "NIFTY25JULFUT",
        "qty": 50,
        # no 'quantity' key — matches the Automation quick-add skeleton
        "price": 24500.0,
    }
    context = {}

    mock_engine = MagicMock()
    mock_engine.capture_order = AsyncMock(return_value={"ok": True})

    with patch("backend.api.algo.shadow.get_shadow_engine", return_value=mock_engine):
        await _shadow_trade(agent, "place_order", params, context)

    mock_engine.capture_order.assert_called_once()
    assert mock_engine.capture_order.call_args.kwargs["resolved"]["qty"] == 50


@pytest.mark.asyncio
async def test_shadow_trade_logs_rejection():
    """Shadow engine rejection → logged."""
    from backend.api.algo.actions_sim import _shadow_trade

    agent = MagicMock()
    agent.slug = "test-agent"

    params = {
        "account": "ZG0790",
        "symbol": "NIFTY25JULFUT",
        "quantity": 100,
        "price": 24500.0,
    }
    context = {}

    mock_engine = MagicMock()
    mock_engine.capture_order = AsyncMock(return_value={"ok": False, "margin_info": "insufficient"})

    with patch("backend.api.algo.shadow.get_shadow_engine", return_value=mock_engine), \
         patch("backend.api.algo.actions_sim.logger") as mock_logger:
        await _shadow_trade(agent, "place_order", params, context)

    mock_logger.warning.assert_called_once()
