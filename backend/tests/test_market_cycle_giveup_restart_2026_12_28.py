"""A restart between a content failure and the give-up alert: the process that saw
`content_market` fail ends before the give-up point; the next one raises exactly one
give-up alert (#132). Real bodies over SQLite (market_cycle_live_world)."""
import pytest

from backend.tests.market_cycle_helpers import DAY, when
from backend.tests.market_cycle_live_world import Outside, World

pytestmark = pytest.mark.asyncio

GIVEUP = "daily_content_giveup"
MARKER = "daily_content_giveup_alert_date"


async def fail_then_die(w):
    """Three market attempts fail; the process ends before 08:00 with no alert out."""
    await w.tick(when(5, 30), boot=True)
    for t in (when(6), when(6, 30), when(7), when(7, 30), when(7, 45)):
        await w.tick(t)
    row = w.rows[(DAY, "content_market")]
    assert row.attempts == 3 and row.last_error and row.status == "waiting", row
    assert not w.outside.sends[GIVEUP] and not await w.marked(MARKER), w.outside.sends
    assert not w.alerted, w.alerted


def assert_one_alert(w, note=""):
    assert w.outside.sends[GIVEUP] == 1, f"{note} {dict(w.outside.sends)} {w.status()}"
    assert not [k for k in w.alerted if k.startswith("content_")], f"{note} {w.alerted}"


@pytest.mark.parametrize("back", [when(7, 50), when(8), when(8, 31), when(12), when(23, 50)])
async def test_restart_after_a_failure_raises_exactly_one_give_up(tmp_path, back):
    async with World(tmp_path / "db", Outside(ai=lambda: False)) as w:
        await fail_then_die(w)
        await w.tick(back, boot=True)
        for t in (when(8), when(8, 31), when(9, 2), when(23, 59)):
            if t > back:
                await w.tick(t)
        await w.tick(when(23, 59), boot=True)           # a second restart repeats nothing
        assert_one_alert(w)
        assert await w.marked(MARKER) == DAY.isoformat()


@pytest.mark.parametrize("mode", ["graceful", "hard"])
async def test_kill_at_every_boundary_of_the_give_up_pass_after_a_failure(tmp_path, mode):
    """The restarted process is itself killed at each commit of its pass. Exactly one
    alert; only a kill between the log record and its marker may repeat it."""
    k, hits = 0, set()
    while True:
        k += 1
        async with World(tmp_path / f"db{k}", Outside(ai=lambda: False)) as w:
            await fail_then_die(w)
            await w.tick(when(8, 1), boot=True, arm=(mode, k))
            hit = w.hit
            await w.kill()
            unmarked = w.outside.sends[GIVEUP] == 1 and not await w.marked(MARKER)
            for t in (when(8, 2), when(8, 33), when(9, 4)):
                await w.tick(t, boot=t == when(8, 2))
            if unmarked:                                  # at-least-once, never lost
                assert w.outside.sends[GIVEUP] == 2, f"boundary {k} {w.outside.sends}"
            else:
                assert_one_alert(w, f"boundary {k} in {hit}")
        if not hit:
            break
        hits.add(hit)
    assert "content_digest" in hits, hits
