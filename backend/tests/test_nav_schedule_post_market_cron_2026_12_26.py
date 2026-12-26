"""The dead `post_market._task_nav_compute` loop was deleted 2026-12-26; this
pins the real NAV schedule instead."""


def test_nav_schedule_is_the_post_market_cron_2026_12_26():
    """The dead 16:00 `_task_nav_compute` loop is gone; the scheduled NAV
    writer is `_run_nav_compute_once`, polled by `_task_post_market_cron`,
    which is the task `on_startup` actually launches."""
    import inspect
    from backend.api import background
    from backend.api.background_tasks import post_market
    assert not hasattr(post_market, "_task_nav_compute")
    assert not hasattr(background, "_task_nav_compute")
    assert background._task_post_market_cron is post_market._task_post_market_cron
    assert background._run_nav_compute_once is post_market._run_nav_compute_once
    cron = inspect.getsource(post_market._task_post_market_cron)
    assert "await _run_nav_compute_once(state)" in cron
    # NAV runs first in the cron body, ahead of the close summary
    assert cron.index("_run_nav_compute_once(state)") < cron.index("_run_close_once(state)")
    startup = inspect.getsource(background)
    assert '_supervised(lambda: _task_post_market_cron(state), name="bg-post-market-cron")' in startup
    # no stale reference to the removed loop anywhere in the API layer
    from pathlib import Path
    api = Path(background.__file__).parent
    stale = [str(f.relative_to(api)) for f in api.rglob("*.py") if "_task_nav_compute" in f.read_text()]
    assert stale == []
