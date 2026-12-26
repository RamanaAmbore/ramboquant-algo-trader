"""#56: a broker-side CANCELLED the platform did not request ends the chase
(status CANCELLED, no replacement); EXPIRED keeps the old re-place behaviour."""
import asyncio
from unittest.mock import AsyncMock, patch

from backend.api.algo.chase import ChaseResult, ChaseStatus, _ch_poll_handle_cancelled


def _run(status):
    result = ChaseResult(order_id="EXT-1")
    async def go():
        with patch("backend.api.algo.chase._emit_chase_terminal", new=AsyncMock()) as term:
            out = _ch_poll_handle_cancelled(
                result, {"status": status, "status_message": ""}, 1, 5,
                "EXT-1", "NIFTY", "BUY", 5, None, lambda *a, **k: None)
            await asyncio.sleep(0)
        return out, term
    (signal, rem), term = asyncio.run(go())
    return result, signal, rem, term


def test_external_cancel_is_terminal_and_not_replaced():
    result, signal, rem, term = _run("CANCELLED")
    assert signal == "killed"
    assert result.status == ChaseStatus.CANCELLED
    assert "outside the platform" in result.detail
    term.assert_called_once()
    assert term.call_args.args[1] == "chase_cancelled"


def test_expired_still_continues_characterisation():
    result, signal, rem, term = _run("EXPIRED")
    assert signal == "cancelled_continue"
    assert rem == 5
    term.assert_not_called()
