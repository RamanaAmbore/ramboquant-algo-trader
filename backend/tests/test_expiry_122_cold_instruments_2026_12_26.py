"""#122 (G12): a cold instruments cache right after a restart must not make
the expiry close miss the real expiry day.

The condition gate (`_is_exchange_expiring_exactly_today`) reads the real
expiry from the instruments cache and falls back to the parser's guess on a
miss, so a cold cache could read "not today". Since #110 R6 the cycles are
staged by the one-minute trigger, which does not go through that gate: it
warms the instruments cache and then asks the engine's own scan (real expiry
from the broker's instrument list). These tests pin that.
"""
from datetime import date
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from backend.api.algo import expiry_cycle_trigger as trig
from backend.api.algo.grammar import _real_expiry_date_for_symbol

CE = "GOLDM26DEC130000CE"


def test_characterise_a_cold_cache_gives_the_gate_no_real_expiry():
    with patch("backend.api.cache.peek_stale", return_value=None):
        assert _real_expiry_date_for_symbol(CE) is None      # the gate would use the parser guess


@pytest.mark.asyncio
async def test_trigger_scan_warms_instruments_first_and_needs_no_gate_rows():
    order: list[str] = []
    leg = SimpleNamespace(exchange="MCX", tradingsymbol=CE, account="ZG0790", moneyness="ITM",
                          expiry=date(2026, 12, 29))

    async def _warm():
        order.append("warm")
        return []

    class _Engine:
        state = SimpleNamespace(positions=[leg])
        _position_frames: list = []

        def scan_positions(self):
            order.append("scan")
            return [leg]

    shim = SimpleNamespace(now=None, segment_flags={}, position_rows=[])   # no gate rows at all
    with patch("backend.api.algo.derivatives._load_instruments_items", _warm):
        legs, expiring = await trig._scan(_Engine(), SimpleNamespace(slug="expiry-close-cycles"),
                                          shim, "MCX")
    assert order == ["warm", "scan"]
    assert legs == [leg] and expiring is True
