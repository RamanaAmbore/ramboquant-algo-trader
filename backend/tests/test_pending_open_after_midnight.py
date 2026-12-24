"""#25 OBS-01 (2026-12-24): pending-open pin never applies after midnight."""
from __future__ import annotations

from datetime import datetime
from unittest.mock import patch

import pandas as pd
import pytest

from backend.tests.test_pending_open_pin import (
    IST, _patch_calendar, TestPositionsPendingOpenPin,
)


class TestPendingOpenNotAfterMidnight:
    """#25 OBS-01 (2026-12-24): the pre-open pin must apply only between the
    08:00 IST session reset and the segment's own open, never in the closed
    window after midnight. Before the fix `now.time() < open_t` was True at
    00:10 (00:10 < 09:00), so 24/24 MCX rows were pinned to the 08:00-cutoff
    baseline (the previous session's close) right after the 23:55 close:
    LTP == previous close, Day P&L 0, total P&L from the older batch."""

    @pytest.mark.parametrize("exchange,hour,minute,expected", [
        ("MCX", 23, 58, False),   # just after the winter MCX close
        ("MCX", 0, 1, False),     # first poll after midnight (prod log 00:01)
        ("MCX", 0, 10, False),    # the operator's screenshot time
        ("NSE", 0, 10, False),
        ("MCX", 7, 59, False),    # still before the 08:00 reset
        ("NSE", 7, 59, False),
        ("MCX", 8, 5, True),      # 2026-10-22 pre-open pin still holds
        ("NSE", 8, 30, True),
        ("MCX", 9, 0, False),
    ])
    def test_gate_across_midnight_and_reset(self, exchange, hour, minute, expected):
        from backend.api.helpers.snapshot_gate import is_segment_pending_open
        # 2026-12-23 is a Wednesday; the small-hours cases are Thursday 12-24
        # (an 08:xx case below uses 12-23 as an ordinary weekday morning).
        day = 24 if hour < 8 else 23
        now = datetime(2026, 12, day, hour, minute, tzinfo=IST)
        p1, p2 = _patch_calendar()
        with p1, p2, patch(
            "backend.shared.helpers.date_time_utils._segment_is_open", return_value=False,
        ):
            assert is_segment_pending_open(exchange, now) is expected

    def test_rows_not_pinned_after_midnight(self):
        from backend.api.routes.positions import (
            _resolve_pending_open_exchanges, _pin_pending_open_rows,
        )
        row = TestPositionsPendingOpenPin._row(TestPositionsPendingOpenPin)
        df = pd.DataFrame([row])
        now = datetime(2026, 12, 24, 0, 10, tzinfo=IST)
        p1, p2 = _patch_calendar()
        with p1, p2, patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian", return_value=now,
        ), patch("backend.shared.helpers.date_time_utils._segment_is_open", return_value=False):
            pending = _resolve_pending_open_exchanges(df)
            assert pending == set()
            _pin_pending_open_rows(df, pending)
        assert df.at[0, "last_price"] == pytest.approx(439.0)
        assert df.at[0, "day_change_val"] == pytest.approx(190.0)
