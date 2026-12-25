"""GAP-53 (#25 Sprint 5): the instrument dump persists to a dated file and a
restart reuses it instead of re-downloading."""
from __future__ import annotations

import json

import pytest

from backend.api.persistence import instruments_file_cache as ifc
from backend.api.routes.instruments import Instrument, InstrumentsResponse


def _resp(day="2026-12-25", n=2):
    items = [Instrument(s=f"S{i}", e="NFO", t="FUT", ls=50, ts=0.05) for i in range(n)]
    return InstrumentsResponse(cycle_date=day, count=n, items=items)


@pytest.fixture(autouse=True)
def _tmp_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(ifc, "_DIR", tmp_path)
    return tmp_path


def test_round_trip_today():
    assert ifc.save(_resp()) is True
    got = ifc.load_today("2026-12-25")
    assert got is not None and got.count == 2 and got.items[1].s == "S1"


def test_previous_day_file_not_reused_and_pruned(_tmp_dir):
    ifc.save(_resp("2026-12-24"))
    assert ifc.load_today("2026-12-25") is None
    ifc.save(_resp("2026-12-25"))
    assert [p.name for p in _tmp_dir.glob("instruments_dump_*.json")] == [
        "instruments_dump_2026-12-25.json"]


def test_empty_or_undated_not_saved(_tmp_dir):
    assert ifc.save(_resp(n=0)) is False
    assert ifc.save(_resp(day="")) is False
    assert not list(_tmp_dir.iterdir())


def test_corrupt_or_inconsistent_file_ignored(_tmp_dir):
    (_tmp_dir / "instruments_dump_2026-12-25.json").write_text("{not json")
    assert ifc.load_today("2026-12-25") is None
    (_tmp_dir / "instruments_dump_2026-12-25.json").write_text(json.dumps(
        {"cycle_date": "2026-12-25", "count": 5, "items": []}))
    assert ifc.load_today("2026-12-25") is None


def test_missing_file_is_none():
    assert ifc.load_today("2026-12-25") is None


def test_wrappers_delegate(_tmp_dir):
    from backend.api.background_tasks import data_refresh as dr
    assert dr._save_instruments_file(_resp()) is True
    assert dr._load_instruments_file is not None
    with pytest.MonkeyPatch.context() as m:
        m.setattr(ifc, "_today_iso", lambda: "2026-12-25")
        assert dr._load_instruments_file().count == 2


@pytest.mark.asyncio
async def test_restart_reuses_persisted_dump_and_skips_download(monkeypatch):
    import asyncio
    from unittest.mock import MagicMock
    from backend.api.background_tasks import data_refresh as dr
    from backend.api.cache import _store
    from backend.api.routes import instruments as ins
    monkeypatch.setattr(ifc, "_today_iso", lambda: "2026-12-25")
    ifc.save(_resp())
    fetch = MagicMock()
    monkeypatch.setattr(ins, "_fetch_instruments", fetch)
    monkeypatch.setattr(dr, "_instruments_warm_fresh", lambda e: bool(e))
    saved = _store.pop("instruments", None)
    calls = []

    async def fake_sleep(s):
        calls.append(s)
        if len(calls) > 1:
            raise asyncio.CancelledError
    monkeypatch.setattr(dr.asyncio, "sleep", fake_sleep)
    try:
        with pytest.raises(asyncio.CancelledError):
            await dr._task_instruments()
        assert _store["instruments"][1].count == 2
        fetch.assert_not_called()
    finally:
        _store.pop("instruments", None)
        if saved:
            _store["instruments"] = saved
