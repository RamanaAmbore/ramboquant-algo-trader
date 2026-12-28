"""#147: the connection service loads the DB settings at boot and keeps reloading."""
import asyncio
from types import SimpleNamespace

import pytest

from backend.brokers.service import app_lifecycle
from backend.shared.helpers import settings, settings_live


@pytest.mark.asyncio
async def test_settings_sync_loads_then_keeps_reloading(monkeypatch):
    loads, started = [], asyncio.Event()

    async def fake_reload():
        loads.append(1)

    async def fake_forever():
        started.set()
        await asyncio.sleep(3600)

    monkeypatch.setattr(settings, "reload_cache", fake_reload)
    monkeypatch.setattr(settings_live, "reload_forever", fake_forever)
    app = SimpleNamespace(state=SimpleNamespace())
    await app_lifecycle._start_settings_sync(app)
    await asyncio.wait_for(started.wait(), 1)
    app.state.settings_sync.cancel()
    assert loads == [1]


def test_conn_app_registers_the_sync_hook():
    from backend.brokers.service.app import create_app
    names = [getattr(h, "__name__", "") for h in create_app().on_startup]
    assert "_start_settings_sync" in names
