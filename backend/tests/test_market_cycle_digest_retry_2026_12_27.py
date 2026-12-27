"""A give-up whose digest could not be published alerts once and keeps `content_digest`
retryable until a digest or an AI report exists. Real bodies over a SQLite database."""
from contextlib import contextmanager
from unittest.mock import patch

import pytest

from backend.api.background_tasks import market_content as mc
from backend.shared.helpers import settings
from backend.tests.market_cycle_helpers import when
from backend.tests.market_cycle_live_world import Outside, World

pytestmark = pytest.mark.asyncio


@contextmanager
def digest_save_broken(broken):
    real = mc._save_market_to_db

    async def save(resp):
        return False if broken[0] and resp.generated_by == "digest" else await real(resp)

    with patch.object(mc, "_save_market_to_db", save):
        yield


@pytest.mark.parametrize("restart", [False, True])
async def test_failed_digest_publish_is_retried_and_alerts_once(tmp_path, restart):
    broken = [True]
    async with World(tmp_path / "db", Outside(ai=lambda: False)) as w:
        with digest_save_broken(broken):
            await w.tick(when(5, 30), boot=True)
            await w.tick(when(8))
            assert (await w.content())["market"] is None
            assert w.outside.sends["daily_content_giveup"] == 1
            assert w.status()["content_digest"] == "waiting", w.rows
            broken[0] = False
            await w.tick(when(8, 31), boot=restart)
        assert (await w.content())["market"] == "digest"
        assert w.status()["content_digest"] == "done", w.rows
        assert w.outside.sends["daily_content_giveup"] == 1, w.outside.sends


async def test_digest_still_retried_late_in_the_evening(tmp_path):
    broken = [True]
    async with World(tmp_path / "db", Outside(ai=lambda: False, quota=True)) as w:
        with digest_save_broken(broken):
            await w.tick(when(5, 30), boot=True)
            for hour in range(6, 23):
                await w.tick(when(hour))
                await w.tick(when(hour, 30))
            broken[0] = False
            await w.tick(when(23, 1))
        assert (await w.content())["market"] == "digest", w.rows
        assert w.outside.sends["daily_content_giveup"] == 1, w.outside.sends


async def test_an_ai_report_ends_the_digest_retries(tmp_path):
    ok = [False]
    async with World(tmp_path / "db", Outside(ai=lambda: ok[0])) as w:
        with digest_save_broken([True]):
            await w.tick(when(5, 30), boot=True)
            await w.tick(when(8))
            ok[0] = True
            await w.tick(when(8, 31), boot=True)
            await w.tick(when(9, 2))
        assert (await w.content())["market"] == "ai"
        assert w.status()["content_digest"] == "done", w.rows
        assert w.outside.sends["daily_content_giveup"] == 1, w.outside.sends


async def test_a_failing_marker_write_never_repeats_the_alert_in_one_process(tmp_path):
    real = settings.set_string

    async def set_string(key, value, **kw):
        if key == mc._GIVEUP_MARKER_KEY:
            raise RuntimeError("db")
        return await real(key, value, **kw)

    async with World(tmp_path / "db", Outside(ai=lambda: False)) as w:
        with patch.object(settings, "set_string", set_string):
            await w.tick(when(5, 30), boot=True)
            for minute in (0, 31):
                await w.tick(when(8, minute))
                await w.tick(when(9, minute))
        assert w.outside.sends["daily_content_giveup"] == 1, w.outside.sends
