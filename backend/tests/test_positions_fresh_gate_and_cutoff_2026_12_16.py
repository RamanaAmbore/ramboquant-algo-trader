"""NavStrip audit D1 (2026-12-16): `?fresh=1` must not bypass the closed-hours
gate across a trading-session boundary, and `_fetch_snapshot_close_map` must
use the CALLER's settlement cutoff (not a wall-clock `now.replace(hour=8)`,
which between 00:00 and 08:00 IST is a future 08:00 and collapsed Day P&L)."""
import asyncio
from datetime import datetime
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

import pandas as pd
import pytest

from backend.api.routes import positions as pos
from backend.api.schemas import PositionsResponse

IST = ZoneInfo("Asia/Kolkata")


def _resp():
    return PositionsResponse(rows=[], summary=[], refreshed_at="x", as_of="2026-12-15T10:00:00+00:00")


def _run_resolve(fresh, allowed):
    broker_fetch = AsyncMock(return_value=_resp())
    gate = AsyncMock(return_value=(_resp(), "snapshot"))
    with patch("backend.api.helpers.snapshot_gate.fresh_live_call_allowed", AsyncMock(return_value=allowed)), \
         patch.object(pos, "_fetch", broker_fetch), \
         patch.object(pos, "_any_segment_open", return_value=False), \
         patch.object(pos, "closed_hours_or_broker", gate), \
         patch.object(pos, "_enrich_position_greeks"), \
         patch.object(pos, "_enrich_model_day_pnl", AsyncMock()):
        asyncio.run(pos._resolve_positions_source(MagicMock(), fresh, False))
    return broker_fetch, gate


class TestFreshGate:
    def test_fresh_in_a_different_closed_session_is_gated_no_broker_call(self):
        broker_fetch, gate = _run_resolve(fresh=True, allowed=False)
        broker_fetch.assert_not_called()
        gate.assert_awaited()                     # served through the normal gated path

    def test_fresh_in_the_same_session_still_hits_the_broker(self):
        broker_fetch, gate = _run_resolve(fresh=True, allowed=True)
        broker_fetch.assert_awaited()
        gate.assert_not_called()

    def test_non_fresh_unchanged(self):
        broker_fetch, gate = _run_resolve(fresh=False, allowed=True)
        gate.assert_awaited()


class TestSnapshotCloseMapCutoff:
    def _bound_cutoff(self, cutoff, now):
        raw = pd.DataFrame([{"account": "A", "tradingsymbol": "X"}])
        captured = {}
        session = AsyncMock()
        res = MagicMock()
        res.all.return_value = []
        session.execute = AsyncMock(side_effect=lambda stmt, *a, **k: (captured.setdefault("stmt", stmt), res)[1])
        session.__aenter__ = AsyncMock(return_value=session)
        session.__aexit__ = AsyncMock(return_value=False)
        with patch("backend.api.database.async_session", return_value=session), \
             patch("backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now):
            asyncio.run(pos._fetch_snapshot_close_map(raw, cutoff))
        return captured["stmt"].compile().params["today_08"]

    def test_passed_cutoff_is_bound_at_01_00_ist(self):
        # 01:00 IST on Wed 16 Dec: the open MCX session began Tue 08:00 -> cutoff Tue 08:00,
        # NOT today's (future) 08:00 that the old wall-clock code produced.
        cutoff = datetime(2026, 12, 15, 8, 0, tzinfo=IST)
        got = self._bound_cutoff(cutoff, datetime(2026, 12, 16, 1, 0, tzinfo=IST))
        assert got == cutoff

    def test_no_cutoff_falls_back_to_last_passed_08_00_never_a_future_one(self):
        got = self._bound_cutoff(None, datetime(2026, 12, 16, 1, 0, tzinfo=IST))
        assert got == datetime(2026, 12, 15, 8, 0, tzinfo=IST)
        got2 = self._bound_cutoff(None, datetime(2026, 12, 16, 9, 0, tzinfo=IST))
        assert got2 == datetime(2026, 12, 16, 8, 0, tzinfo=IST)


class TestOverlayPrevCloseR4:
    def _row(self, **kw):
        d = dict(account="A", tradingsymbol="NIFTY26DECFUT", exchange="NFO", product="NRML", quantity=50,
                 average_price=100.0, pnl=0.0, last_price=110.0, prev_close=95.0)
        d.update(kw)
        from backend.api.schemas import PositionRow
        return PositionRow(**d)

    def _run(self, row, ref):
        with patch.object(pos, "_replace_row_price", side_effect=lambda r, *a, **k: r):
            return asyncio.run(pos._process_overlay_row(
                row, "positions", {("A", "NIFTY26DECFUT"): (110.0, 500.0)}, ref, {"NFO": True}))

    def test_opened_today_row_keeps_its_own_prev_close(self):
        out = self._run(self._row(), {})
        assert out.prev_close == 95.0 and out.day_change_val == 500.0

    def test_real_ref_close_still_overwrites(self):
        out = self._run(self._row(), {("A", "NIFTY26DECFUT"): 100.0})
        assert out.prev_close == 100.0


class TestClosedHoursSpotsNoRest:
    """R3: the closed-hours snapshot path must not call broker.quote()."""

    def test_closed_hours_uses_frozen_ticker_then_lkg_never_rest(self):
        ticker = MagicMock()
        ticker.get_ltp_by_sym.side_effect = lambda s: {"GOLD27FEBFUT": 124333.0}.get(s)
        broker = MagicMock()
        with patch("backend.brokers.kite_ticker.get_ticker", return_value=ticker), \
             patch("backend.brokers.broker_apis.get_last_good_ltp",
                   side_effect=lambda s, max_age_s=None, exchange=None: 25000.0 if s == "NIFTY 50" else None), \
             patch("backend.brokers.registry.get_market_data_broker", return_value=broker):
            out = pos._batch_fetch_spots({"MCX:GOLD27FEBFUT", "NSE:NIFTY 50", "NSE:UNKNOWN"}, closed_hours=True)
        assert out == {"MCX:GOLD27FEBFUT": 124333.0, "NSE:NIFTY 50": 25000.0}
        broker.quote.assert_not_called()

    def test_open_path_still_quotes(self):
        broker = MagicMock()
        broker.quote.return_value = {"MCX:X": {"last_price": 5.0}}
        with patch("backend.brokers.registry.get_market_data_broker", return_value=broker):
            assert pos._batch_fetch_spots({"MCX:X"}) == {"MCX:X": 5.0}
        broker.quote.assert_called_once()


class TestResponseSourceTagR1:
    """R1: the response carries the gate's source so snapshot-fallback and
    stale-live frames are distinguishable from a normal snapshot / live read."""

    def _resolve(self, source):
        gate = AsyncMock(return_value=(_resp(), source))
        with patch.object(pos, "_any_segment_open", return_value=False), \
             patch.object(pos, "closed_hours_or_broker", gate), \
             patch.object(pos, "_enrich_position_greeks"), \
             patch.object(pos, "_enrich_model_day_pnl", AsyncMock()):
            return asyncio.run(pos._resolve_positions_source(MagicMock(), False, False))

    @pytest.mark.parametrize("src", ["snapshot", "snapshot-fallback", "stale-live", "live"])
    def test_source_tag_is_carried(self, src):
        assert self._resolve(src).source == src

    def test_default_is_live_and_round_trips(self):
        import msgspec
        r = PositionsResponse(rows=[], summary=[], refreshed_at="x")
        assert r.source == "live"
        assert msgspec.json.decode(msgspec.json.encode(r))["source"] == "live"
