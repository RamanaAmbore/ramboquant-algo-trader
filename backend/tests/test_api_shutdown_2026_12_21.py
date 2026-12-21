"""Regression: `systemctl restart ramboq_api` hung the full 90s stop timeout
because uvicorn waits forever for open SSE connections (/api/quotes/stream
never ends) before lifespan shutdown. The unit must cap that wait."""
import re
from pathlib import Path

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_UNITS = ["webhook/ramboq_api.service", "webhook/ramboq_dev_api.service"]


@pytest.mark.parametrize("unit", _UNITS)
def test_unit_caps_graceful_shutdown(unit):
    text = (_ROOT / unit).read_text()
    m = re.search(r"--timeout-graceful-shutdown\s+(\d+)", text)
    assert m, "uvicorn must bound graceful shutdown (SSE streams never close)"
    graceful = int(m.group(1))
    stop = re.search(r"^TimeoutStopSec=(\d+)", text, re.M)
    assert stop, "explicit TimeoutStopSec required"
    # lifespan hooks (write_queue 2s drain, log_store drain, event queues)
    # need headroom after the graceful wait.
    assert int(stop.group(1)) >= graceful + 15


def test_sse_stream_has_no_natural_end():
    """Documents the root cause: the quote stream loops forever, so only the
    uvicorn timeout can end it."""
    src = (_ROOT / "backend/api/routes/quote.py").read_text()
    assert "async def _event_gen" in src and "while True:" in src
