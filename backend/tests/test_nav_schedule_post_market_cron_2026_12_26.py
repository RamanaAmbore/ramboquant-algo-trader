"""The dead `post_market._task_nav_compute` loop was deleted 2026-12-26; this
pins the real NAV schedule instead: the market cycle's `nav_final` task (#135)."""


def test_nav_schedule_is_the_nav_final_task():
    """The scheduled NAV writer is `_run_nav_compute_once`, run by `nav_final`."""
    import inspect
    from pathlib import Path

    from backend.api import background
    from backend.api.algo import market_cycle as mc
    from backend.api.background_tasks import post_market
    assert not hasattr(post_market, "_task_nav_compute")
    assert not hasattr(background, "_task_nav_compute")
    assert not hasattr(post_market, "_task_post_market_cron")
    assert background._run_nav_compute_once is post_market._run_nav_compute_once
    task = mc.engine().cycle.tasks["nav_final"]
    assert task.stage == "2330-mcx-close"
    assert "_run_nav_compute_once" in inspect.getsource(task.run)
    # no stale reference to the removed loop anywhere in the API layer
    api = Path(background.__file__).parent
    stale = [str(f.relative_to(api)) for f in api.rglob("*.py") if "_task_nav_compute" in f.read_text()]
    assert stale == []
