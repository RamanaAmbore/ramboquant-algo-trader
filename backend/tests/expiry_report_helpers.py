"""In-memory store for the held after-close report, and the morning delivery."""
from datetime import datetime, timedelta, timezone

from backend.api.algo import expiry_report_hold as hold


def patch_hold_store(monkeypatch) -> dict:
    store: dict[str, str] = {}

    async def _write(key, value):
        store[key] = value

    async def _no_status():
        return None
    hold.reset_state()
    monkeypatch.setattr(hold, "_read", lambda key: store.get(key, ""))
    monkeypatch.setattr(hold, "_write", _write)
    monkeypatch.setattr(hold, "_status_marker", _no_status)
    return store


async def morning():
    """Deliver by the fallback, well after any held report is due."""
    t = datetime(2027, 1, 5, 6, 30, tzinfo=timezone.utc)
    await hold.deliver_due(t)
    await hold.deliver_due(t + timedelta(minutes=4))
