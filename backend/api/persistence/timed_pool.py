"""Database connection pool that counts how long a checkout waits (#197).

Measurement only: sizes and order of service are SQLAlchemy's. Read it with the
other waits (`wait_stats`, resource "db-pool"). The time includes opening a new
connection when the pool grows.
"""
from __future__ import annotations

import time
from typing import Any

from sqlalchemy.pool import AsyncAdaptedQueuePool

from backend.shared.helpers import wait_stats


class TimedQueuePool(AsyncAdaptedQueuePool):
    def _do_get(self) -> Any:
        start = time.monotonic()
        try:
            return super()._do_get()
        finally:
            wait_stats.record("db-pool", time.monotonic() - start)
