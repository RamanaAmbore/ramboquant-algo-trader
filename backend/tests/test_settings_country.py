"""#147: country-scoped settings. IN keeps the plain keys; another country has its own
rows and never reads IN's value. "XX" is a stand-in country, only in these tests."""
from types import SimpleNamespace

import pytest
from litestar.exceptions import HTTPException

from backend.api.routes import settings as route
from backend.api.routes import settings_country_view as view
from backend.shared.helpers import settings
from backend.shared.helpers.settings import SEEDS
from backend.shared.helpers.settings_country import (
    COUNTRY_SCOPED, GLOBAL, base_key, country_value, storage_key)
from backend.tests.test_settings_live import _patch, _row, table  # noqa: F401

KEY = "expiry.itm_buffer_pct"


def test_every_seeded_key_is_marked_global_or_country():
    seeded = {row[1] for row in SEEDS}
    assert not sorted(seeded - COUNTRY_SCOPED - GLOBAL), "mark it in settings_country"
    assert not sorted(COUNTRY_SCOPED & GLOBAL)
    assert not sorted((COUNTRY_SCOPED | GLOBAL) - seeded)


def test_keys_of_in_stay_and_others_are_qualified():
    assert storage_key(KEY) == storage_key(KEY, "IN") == KEY
    assert storage_key(KEY, "XX") == "expiry.xx.itm_buffer_pct"
    assert base_key("expiry.xx.itm_buffer_pct") == KEY
    assert storage_key("perf.window_minutes", "XX") == "perf.window_minutes"


def test_only_in_is_registered():
    """Tripwire: today's readers of scoped keys live in IN's modules and read the plain
    key. Adding a country means making them call `country_value(key, code)` first."""
    assert view.countries() == ["IN"]


def test_unknown_country_is_rejected():
    assert view.country_code(None) == "IN"
    with pytest.raises(HTTPException) as err:
        view.country_code("XX")
    assert err.value.status_code == 400


@pytest.fixture
def two_countries(monkeypatch):
    monkeypatch.setattr(view, "countries", lambda: ["IN", "XX"])


@pytest.mark.asyncio
async def test_other_country_saves_its_own_row_and_leaves_in_alone(table, two_countries,  # noqa: F811
                                                                  monkeypatch):
    table[KEY] = _row(KEY, "0.5", "float")
    await settings.reload_cache()
    with pytest.raises(LookupError):
        country_value(KEY, "XX")                       # never IN's value
    created = []

    async def fake_row(session, row, code):
        own = _row(storage_key(row.key, code), "", row.value_type)
        created.append(own)
        return own

    monkeypatch.setattr(route, "country_row", fake_row)
    handler = route.SettingsController.update.fn
    info = await handler(None, key=KEY, data=route.SettingPatch(value="1.5"), country="XX")
    assert (info.key, info.value, info.scope) == (KEY, "1.5", "country")
    assert created[0].key == "expiry.xx.itm_buffer_pct"
    assert country_value(KEY, "XX") == "1.5"
    assert country_value(KEY, "IN") == "0.5" and table[KEY].value == "0.5"


@pytest.mark.asyncio
async def test_in_save_uses_the_plain_key(table):  # noqa: F811
    table[KEY] = _row(KEY, "0.5", "float")
    await settings.reload_cache()
    info = await _patch(KEY, "0.7")
    assert info.scope == "country" and country_value(KEY) == "0.7"


def test_list_hides_other_rows_and_leaves_unset_values_empty():
    rows = [route._to_info(SimpleNamespace(**vars(_row(k, v, "float"))))
            for k, v in ((KEY, "0.5"), ("expiry.xx.itm_buffer_pct", "2"),
                         ("perf.window_minutes", "15"), ("expiry.close_max_through_pct", "3"))]
    assert [(i.key, i.value) for i in view.country_view(rows, "IN")] == [
        (KEY, "0.5"), ("perf.window_minutes", "15"), ("expiry.close_max_through_pct", "3")]
    assert [(i.key, i.value) for i in view.country_view(rows, "XX")] == [
        (KEY, "2"), ("perf.window_minutes", "15"), ("expiry.close_max_through_pct", "")]


@pytest.mark.asyncio
async def test_seeder_keeps_country_rows():
    from unittest.mock import AsyncMock
    session = SimpleNamespace(execute=AsyncMock())
    existing = {"expiry.xx.itm_buffer_pct": 1}
    assert await settings._prune_retired_keys(session, existing, {KEY}) == 0


@pytest.mark.asyncio
async def test_another_country_has_no_default_and_reset_is_refused(table, two_countries):  # noqa: F811
    table[KEY] = _row(KEY, "0.5", "float")
    seen = view.country_view([route._to_info(table[KEY])], "XX")[0]
    assert (seen.value, seen.default_value) == ("", "")
    with pytest.raises(HTTPException) as err:
        await route.SettingsController.reset.fn(None, key=KEY, country="XX")
    assert err.value.status_code == 400 and table[KEY].value == "0.5"


@pytest.mark.asyncio
async def test_country_row_creates_once_then_reuses():
    found, added = [], []

    class Session:
        async def execute(self, _query):
            return SimpleNamespace(scalar_one_or_none=lambda: found[0] if found else None)

        def add(self, row):
            added.append(row)

    seeded = SimpleNamespace(**vars(_row(KEY, "0.5", "float")))
    assert await view.country_row(Session(), seeded, "IN") is seeded and not added
    made = await view.country_row(Session(), seeded, "XX")
    assert (made.key, made.value, made.default_value) == ("expiry.xx.itm_buffer_pct", "", "")
    assert added == [made]
    found.append(made)
    assert await view.country_row(Session(), seeded, "XX") is made and added == [made]


def test_a_country_row_reaches_the_same_services_as_its_key(monkeypatch):
    from backend.shared.helpers import settings_live
    hits = []
    monkeypatch.setattr(settings_live, "_SUBSCRIBERS", [])
    monkeypatch.setattr(settings_live, "_VERSIONS", {})
    monkeypatch.setattr(settings_live, "PROCESSES",
                        {"svc": (settings_live.RESTART, ("market_lifecycle.settled_offset_min",))})
    settings_live.subscribe(("market_lifecycle.settled_offset_min",), hits.append)
    settings_live.notify({"market_lifecycle.xx.settled_offset_min"})
    assert settings_live.started("svc") == 1
    assert hits == [{"market_lifecycle.xx.settled_offset_min"}]


@pytest.mark.asyncio
async def test_exchange_schedule_is_indian_only(two_countries):
    from backend.api.routes.exchange_schedule import ExchangeScheduleController as C
    assert await C.list_schedules.fn(None, country="XX") == []
    with pytest.raises(HTTPException) as err:
        await C.delete_schedule.fn(None, schedule_id=1, country="XX")
    assert err.value.status_code == 400
    with pytest.raises(HTTPException):
        await C.list_schedules.fn(None, country="ZZ")
