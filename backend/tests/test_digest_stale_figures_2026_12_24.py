"""#49: a digest whose index figures are a session or more old carries a visible
stale banner and is never status 'ok' (status recomputed per request)."""
from datetime import date, datetime, timedelta, timezone

from backend.api.routes.market import compute_market_status
from backend.api.schemas import MarketResponse
from backend.shared.helpers.market_digest import (
    digest_figures_status, render_market_digest, sessions_missed)

THU = date(2026, 12, 24)


def _idx(as_of):
    return [{"name": "NIFTY 50", "last": 24000.0, "change_pct": 0.1, "as_of": as_of}]


def test_sessions_missed():
    assert sessions_missed(date(2026, 12, 21), THU) == 2        # Tue, Wed
    assert sessions_missed(date(2026, 12, 23), THU) == 0        # yesterday's close
    assert sessions_missed(date(2026, 12, 18), date(2026, 12, 21)) == 0  # Fri close, Mon morning
    assert sessions_missed(date(2026, 9, 25), THU) > 50


def test_banner_for_old_figures_and_none_for_fresh():
    old = render_market_digest(today=THU, indices=_idx("2026-12-21"))
    assert "STALE DATA" in old and "2026-12-21 close" in old and "2 sessions old" in old
    assert old.index("STALE DATA") < old.index("### Market Summary")
    fresh = render_market_digest(today=THU, indices=_idx("2026-12-23"))
    assert "STALE DATA" not in fresh
    assert "as of 2026-12-23 close" in fresh  # per-line label unchanged


def test_date_object_as_of_supported():
    assert "STALE DATA" in render_market_digest(today=THU, indices=_idx(date(2026, 9, 25)))


def test_status_not_ok_for_stale_digest_but_ok_otherwise():
    now = datetime(2026, 12, 24, 13, 0, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    content = render_market_digest(today=THU, indices=_idx("2026-12-21"))
    r = compute_market_status(MarketResponse(content=content, cycle_date="2026-12-24",
                                             refreshed_at="x", generated_by="digest"), now=now)
    assert r.status == "stale" and r.age_days == 3
    ok = compute_market_status(MarketResponse(content=content, cycle_date="2026-12-24",
                                              refreshed_at="x", generated_by="ai"), now=now)
    assert ok.status == "ok" and ok.age_days == 0
    fresh = render_market_digest(today=THU, indices=_idx("2026-12-23"))
    r2 = compute_market_status(MarketResponse(content=fresh, cycle_date="2026-12-24",
                                              refreshed_at="x", generated_by="digest"), now=now)
    assert r2.status == "ok"


def test_digest_without_indices_stays_ok():
    assert digest_figures_status("Auto-generated\n* headline", "digest", THU) is None
