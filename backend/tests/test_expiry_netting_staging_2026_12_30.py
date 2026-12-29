"""A book partly netted by one future, through the real staging path:
scan_positions() (classification and netting) -> close_positions() -> the held
rows. Only the broker reads and the database write are replaced. Quantities are
illustrative; netting is per account. Both near-money bands are 0.1% as
configured live: at the 2.0% code default the 125000 put (1.6% in the money)
would read NTM and net with nothing."""
from datetime import date, datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from backend.api.algo import chase as _chase  # noqa: F401  (import order)
from backend.api.algo import expiry
from backend.api.algo.expiry import ExpiryEngine, FuturePosition, OptionPosition

DAY = date(2026, 12, 29)
NOW = datetime(2026, 12, 29, 22, 0, tzinfo=ZoneInfo("Asia/Kolkata"))
A, B = "ZG0000", "ZJ0000"           # A holds the future, B has none


def _opt(acct, strike, typ, qty):
    return OptionPosition(account=acct, tradingsymbol=f"GOLDM26DEC{strike}{typ}", exchange="MCX",
                          instrument_type=typ, underlying="GOLDM", strike=float(strike),
                          expiry=DAY, quantity=qty, product="NRML")


async def _held(options, futures):
    staged = AsyncMock(return_value=1)
    with patch.object(ExpiryEngine, "_fetch_option_positions", lambda self: list(options)), \
         patch.object(ExpiryEngine, "_fetch_future_positions", lambda self: list(futures)), \
         patch.object(ExpiryEngine, "_fetch_underlying_ltps", lambda self, p: {"GOLDM": 122970.0}), \
         patch.object(expiry, "_future_matches_option_devolvement", lambda o, f: True), \
         patch.object(expiry, "buffer_pct_for", lambda u: 0.1), \
         patch.object(expiry, "timestamp_indian", lambda: NOW), \
         patch.object(expiry, "expiry_close_held", lambda: True), \
         patch.object(expiry, "record_held_order", staged), \
         patch.object(expiry, "_exp_leg_in_flight_this_session", AsyncMock(return_value=False)), \
         patch("backend.api.algo.actions_live._al_agent_close_recently_cancelled_this_session",
               AsyncMock(return_value=False)), \
         patch.object(ExpiryEngine, "_flush_staged_hold_alerts", AsyncMock()):
        engine = ExpiryEngine(agent_id=1)
        engine._ntm_buffer = 0.1     # the live setting (algo.expiry_ntm_buffer_pct)
        await engine.close_positions(engine.scan_positions())
    return {(c.kwargs["account"], c.kwargs["symbol"].removeprefix("GOLDM26DEC")):
            (c.kwargs["side"], c.kwargs["qty"]) for c in staged.await_args_list}


@pytest.mark.asyncio
@pytest.mark.parametrize("put_qty,left", [(-150, 110), (-100, 60)])
async def test_put_closes_only_what_the_future_does_not_cover(put_qty, left):
    held = await _held(
        [_opt(A, 123000, "CE", -70), _opt(A, 125000, "PE", put_qty), _opt(A, 127000, "PE", -20),
         _opt(B, 123000, "CE", -40), _opt(B, 125000, "PE", -60), _opt(B, 126000, "PE", -10)],
        [FuturePosition(account=A, tradingsymbol="GOLDM27JANFUT", underlying="GOLDM",
                        quantity=-60, product="NRML")])
    assert held == {
        (A, "123000CE"): ("BUY", 70),       # inside the ITM buffer: never netted
        (A, "125000PE"): ("BUY", left),     # 127000PE takes 20 of the future first
        (B, "123000CE"): ("BUY", 40),       # B gets nothing from A's future
        (B, "125000PE"): ("BUY", 60),
        (B, "126000PE"): ("BUY", 10),
    }
