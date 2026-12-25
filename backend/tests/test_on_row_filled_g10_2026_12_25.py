"""#56 G10: every FILLED writer ends with the one on_row_filled hook."""
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from backend.api.routes import orders_postback as pb
from backend.api.routes.orders_fill_hook import on_row_filled


def test_hook_arms_take_profit_and_pushes_fill_event():
    row = SimpleNamespace(account="A", symbol="S")
    with patch.object(pb, "_pb_wants_take_profit_arm", return_value=True), \
         patch.object(pb, "_pb_dispatch_take_profit_arm") as arm, \
         patch("backend.api.routes.ws.broadcast") as ws:
        on_row_filled([row])
    arm.assert_called_once_with(row)
    assert '"fill_event"' in ws.call_args.args[0]


def test_hook_never_raises():
    with patch.object(pb, "_pb_dispatch_take_profit_and_template", side_effect=RuntimeError("x")):
        on_row_filled([MagicMock()])
