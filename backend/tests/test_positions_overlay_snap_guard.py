"""Closed-exchange overlay guard in `positions._process_overlay_row`:
a missing snapshot LTP must leave the broker's day_change_val untouched, a
present one recomputes it from the reference close."""
import pytest
from unittest.mock import patch

# ---------------------------------------------------------------------------
# Bug Fix: snap_ltp=None overlay guard (no snapshot -> keep broker day_change_val)
# ---------------------------------------------------------------------------

def _overlay_row_struct():
    import msgspec

    class _Row(msgspec.Struct):
        account: str; tradingsymbol: str; exchange: str; quantity: int  # noqa: E702
        last_price: float; day_change_val: float; day_change_percentage: float  # noqa: E702
        prev_close: float = 0.0; price_source: str = ""  # noqa: E702
        current_price: float = 0.0; is_animating: bool = False  # noqa: E702

    return _Row


@pytest.mark.asyncio
async def test_snap_ltp_none_skips_overlay():
    """When snap_ltp is None (no snapshot for the pair), the closed-exchange
    overlay must NOT recompute day_change_val — the broker values are kept."""
    from backend.api.routes import positions as positions_module

    Row = _overlay_row_struct()
    r = Row(account="ZG0790", tradingsymbol="RELIANCE", exchange="NSE", quantity=100,
            last_price=2850.50, day_change_val=5050.0, day_change_percentage=1.807)

    with patch.object(positions_module, "is_exchange_closed_now", return_value=True):
        out = await positions_module._process_overlay_row(
            r, "positions", snap_map={}, ref_close_map={("ZG0790", "RELIANCE"): 2800.0},
            exchange_closed={},
        )

    assert out.day_change_val == 5050.0, f"day_change_val overwritten: {out.day_change_val}"
    assert out.day_change_percentage == 1.807, out.day_change_percentage


@pytest.mark.asyncio
async def test_snap_ltp_present_recomputes_day_change_from_ref_close():
    """With a snapshot LTP + reference close: day_change_val = (snap - ref) * qty."""
    from backend.api.routes import positions as positions_module

    Row = _overlay_row_struct()
    r = Row(account="ZG0790", tradingsymbol="RELIANCE", exchange="NSE", quantity=100,
            last_price=2850.50, day_change_val=5050.0, day_change_percentage=1.807)
    key = ("ZG0790", "RELIANCE")

    with patch.object(positions_module, "is_exchange_closed_now", return_value=True):
        out = await positions_module._process_overlay_row(
            r, "positions", snap_map={key: (2860.0, None)}, ref_close_map={key: 2800.0},
            exchange_closed={},
        )

    assert out.day_change_val == pytest.approx(6000.0), out.day_change_val
    assert out.prev_close == 2800.0
