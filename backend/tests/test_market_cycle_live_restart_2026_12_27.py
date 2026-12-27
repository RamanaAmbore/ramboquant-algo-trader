"""A whole day of the real `day_start` bodies with a restart at every minute: a plain
restart between passes, and a graceful cancel or a hard kill (row left `running`) at a
commit boundary of a running body. The test world runs one body at a time (SQLite has
one writer). The kill test takes one boundary and mode per minute, rotating."""
from unittest.mock import patch

import pytest

from backend.api.algo import market_cycle_exec as ex
from backend.tests.market_cycle_helpers import DAY, minutes, when
from backend.tests.market_cycle_live_world import Outside, World

pytestmark = pytest.mark.asyncio

FIRST, STATUS_END, LAST = when(5, 30), when(9), when(23, 59)
GRID = [when(5, 35), when(6), when(8), when(8, 31), when(8, 59), when(9, 30), when(12),
        when(18), when(23), LAST]


async def finish(w, t):
    """Boot at `t`, then +1 and +3 minutes (lease lapse) and the rest of the day."""
    await w.tick(t, boot=True)
    for after in (1, 3):                # may cross midnight: the dead lease has to lapse
        await w.tick(t + (when(0, after) - when(0)))
    for later in [g for g in GRID if g > t]:
        await w.tick(later)


async def verdict(w, t, *, ai_up=True, hit=None):
    """Problems of a finished day whose last restart was at `t`."""
    bad, sends, got = [], w.outside.sends, await w.content()
    status = w.status()
    if sends["market_status"] > 1 or sends["daily_content_giveup"] > 1:
        bad.append(f"repeated send {dict(sends)}")
    if "running" in status.values():
        bad.append(f"row left running {status}")
    if not sends["market_status"] and not w.alerted["market_status_report"]:
        bad.append(f"status report neither sent nor alerted {status}")
    if any(n > 1 for n in w.alerted.values()):
        bad.append(f"repeated row alert {dict(w.alerted)}")
    if t <= when(23, 55):               # time left to catch up
        want = ("ai", "AI outlook") if ai_up else ("digest", None)
        if (got["market"], got["outlook"]) != want or not got["news"] or not got["calendar"]:
            bad.append(f"content not caught up {got} {status}")
        # marker committed, alert not yet logged: asserted by
        # test_give_up_alert_is_not_lost_by_a_kill, which fails today
        marked = hit == "content_digest" and await w.marked("daily_content_giveup_alert_date")
        if not ai_up and sends["daily_content_giveup"] != 1 and not marked:
            bad.append(f"give-up alert lost {dict(sends)} {status}")
    return bad


def report(failures):
    assert not failures, f"{len(failures)} restart times failed: " + "; ".join(
        f"{k}: {v}" for k, v in list(failures.items())[:6])


@pytest.mark.parametrize("ai_up", [True, False])
async def test_restart_between_passes_at_every_minute(tmp_path, ai_up):
    snaps, failures = [], {}
    async with World(tmp_path / "db", Outside(ai=lambda: ai_up)) as base:
        for n, t in enumerate(minutes(when(0), LAST)):
            snaps.append((t, base.snapshot(tmp_path / f"snap{n}")))
            await base.tick(t, boot=n == 0)
        assert await verdict(base, when(0), ai_up=ai_up) == []
    for t, snap in snaps:
        async with snap as w:
            await finish(w, t)
            if bad := await verdict(w, t, ai_up=ai_up):
                failures[f"{t:%H:%M}"] = bad
        snap.path.unlink()
    report(failures)


async def killed_run(path, t, mode, k, dead_pid, ai_up=True, quota=False, wrap=False):
    """First boot at `t`, killed at boundary `k`, restarted a minute later. With `wrap`,
    a `k` past the minute's last boundary is taken modulo that count."""
    hit, seen, bad = await _killed_once(path, t, mode, k, dead_pid, ai_up, quota)
    if wrap and not hit and seen:
        path.unlink()
        hit, seen, bad = await _killed_once(path, t, mode, 1 + (k - 1) % seen, dead_pid,
                                            ai_up, quota)
    return hit, bad


async def _killed_once(path, t, mode, k, dead_pid, ai_up, quota):
    with patch.object(ex, "_dead_on_this_host", return_value=dead_pid):
        async with World(path, Outside(ai=lambda: ai_up, quota=quota)) as w:
            await w.tick(t, boot=True, arm=(mode, k))
            hit, seen = w.hit, w.boundary
            await w.kill()
            if mode == "hard" and hit:
                assert w.status()[hit] == "running", f"{hit} {w.status()}"
            await finish(w, t + (when(0, 1) - when(0)))
            return hit, seen, await verdict(w, t, ai_up=ai_up, hit=hit)


async def test_kill_inside_a_body_at_every_minute(tmp_path):
    failures, hits = {}, set()
    for n, t in enumerate(minutes(FIRST, when(23, 58))):
        mode, k = ("graceful", "hard")[n % 2], 1 + (n // 2) % 23
        hit, bad = await killed_run(tmp_path / f"db{n}", t, mode, k, n % 4 < 2, wrap=True)
        hits.add(hit)
        (tmp_path / f"db{n}").unlink()
        if bad:
            failures[f"{t:%H:%M} {mode} boundary {k} in {hit}"] = bad
    assert {"calendar_refresh", "content_market", "content_news", "content_outlook",
            "market_status_report"} <= hits and None not in hits, hits
    report(failures)


@pytest.mark.parametrize("ai_up,quota", [(True, False), (False, False), (False, True)])
@pytest.mark.parametrize("mode,dead_pid", [("graceful", True), ("hard", True), ("hard", False)])
@pytest.mark.parametrize("t", [FIRST, when(5, 35), when(8), when(8, 59)])
async def test_kill_at_every_commit_boundary(tmp_path, t, mode, dead_pid, ai_up, quota):
    failures, k = {}, 0
    while True:
        k += 1
        hit, bad = await killed_run(tmp_path / f"db{k}", t, mode, k, dead_pid, ai_up, quota)
        if not hit:
            break
        if bad:
            failures[f"boundary {k} in {hit}"] = bad
    assert k > 5, f"only {k - 1} boundaries"
    report(failures)


async def test_give_up_alert_is_not_lost_by_a_kill(tmp_path):
    """DEFECT (open): `_daily_content_giveup_alert` commits its once-a-day marker
    before it logs the CRITICAL, and the marker also marks `content_digest` done. A
    process that dies between the two never sends the alert."""
    lost, k = [], 0
    while True:
        k += 1
        with patch.object(ex, "_dead_on_this_host", return_value=True):
            async with World(tmp_path / f"db{k}", Outside(ai=lambda: False)) as w:
                await w.tick(when(8), boot=True, arm=("hard", k))
                hit = w.hit
                await w.kill()
                await finish(w, when(8, 1))
                if not w.outside.sends["daily_content_giveup"]:
                    lost.append(f"boundary {k} in {hit}")
        if not hit:
            break
    assert not lost, f"give-up alert never sent after a kill at {lost}"
