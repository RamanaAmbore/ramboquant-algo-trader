"""Regression: NAV realized P&L never counts the current session's realized
profit twice (once via imported Console history, once via the positions
`realised` leg that is part of Day P&L).

`broker_pnl_history` is aggregated per symbol-month (no per-trade date), so the
overlap cannot be filtered row-by-row in the reader; it is prevented by (a) the
pnl-sync session-roll gate (history is imported only after the 08:00 roll, so
it never holds the still-live session) and (b) `_rpp_resolve_account_total`'s
either/or rule pinned here."""
from __future__ import annotations

from datetime import date

from backend.api.algo.nav import _rpp_resolve_account_total

_TODAY = date(2026, 12, 21)
_PRIOR = date(2026, 12, 18)
_ID = lambda a: a  # noqa: E731


def _resolve(max_end, today_leg=40.0, base=1000.0):
    errors: list = []
    val, covered = _rpp_resolve_account_total(
        "ZA1", today_leg, _ID, set(), {"ZA1": base}, {"ZA1": max_end}, _TODAY, errors,
    )
    return val, covered


def test_history_through_today_is_used_as_is_never_plus_today_leg():
    val, covered = _resolve(_TODAY)
    assert covered and val == 1000.0  # today's leg NOT added on top


def test_history_ending_before_today_adds_today_leg_exactly_once():
    val, _ = _resolve(_PRIOR)
    assert val == 1040.0


def test_nav_realized_modules_do_not_import_trade_fills():
    import pathlib
    root = pathlib.Path(__file__).resolve().parents[1] / "api" / "algo"
    for name in ("nav.py", "pnl_history.py"):
        assert "trade_fills" not in (root / name).read_text().lower().replace("trade_fills_", "")
