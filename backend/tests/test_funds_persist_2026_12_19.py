"""2026-12-19: firm NAV showed 1.35 Cr instead of 2.16 Cr after a deploy restart on a
closed day — the in-memory `funds` cache was cold, the cross-session gate refused the
broker call and the NAV cash leg became 0.0. The last good in-session funds response is
now persisted to disk and used as the closed-hours freeze value."""
import os

import pytest

from backend.api import cache as _cache
from backend.api.helpers import funds_persist as fp
from backend.api.schemas import FundsResponse, FundsRow


def _row(acct="ZG0001"):
    return FundsRow(account=acct, cash=100.0, avail_margin=1.0, used_margin=0.0, collateral=0.0)


@pytest.fixture(autouse=True)
def _isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(fp, "FUNDS_STATE_PATH", str(tmp_path / "funds.json"))
    _cache.invalidate("funds")
    yield
    _cache.invalidate("funds")


def _good():
    return FundsResponse(rows=[_row()], refreshed_at="t", stale_accounts=[])


def test_roundtrip_and_mode():
    assert fp.persist_funds(_good()) is True
    assert oct(os.stat(fp.FUNDS_STATE_PATH).st_mode & 0o777) == "0o600"
    back = fp.load_persisted_funds()
    assert back is not None and back.rows[0].cash == 100.0


@pytest.mark.parametrize("resp", [
    FundsResponse(rows=[], refreshed_at="t"),
    FundsResponse(rows=[_row()], refreshed_at="t", stale_accounts=["ZG0001"]),
    FundsResponse(rows=[_row()], refreshed_at="t", source="empty-cross-session", stale=True),
    None,
])
def test_incomplete_never_persisted(resp):
    assert fp.persist_funds(resp) is False
    assert fp.load_persisted_funds() is None


def test_corrupt_file_is_no_value():
    with open(fp.FUNDS_STATE_PATH, "w") as fh:
        fh.write("{not json")
    assert fp.load_persisted_funds() is None
    assert fp.prime_funds_cache_from_disk() is None


def test_prime_seeds_expired_entry_only():
    fp.persist_funds(_good())
    assert fp.prime_funds_cache_from_disk() is not None
    assert _cache.peek("funds") is None          # expired: never served as fresh
    assert _cache.peek_stale("funds") is not None  # but available to the closed-hours freeze


def test_prime_does_not_overwrite_existing():
    fresh = FundsResponse(rows=[_row("ZJ0002")], refreshed_at="n")
    _cache.put("funds", fresh, ttl_seconds=0)
    fp.persist_funds(_good())
    assert fp.prime_funds_cache_from_disk() is fresh


def test_nav_and_route_use_the_fallback():
    import inspect
    import backend.api.algo.nav as nav
    import backend.api.routes.funds as f
    assert "prime_funds_cache_from_disk" in inspect.getsource(nav._fetch_funds_phase)
    assert "prime_funds_cache_from_disk" in inspect.getsource(f)
    assert "persisting(" in inspect.getsource(f._fetch)


# ── 2026-12-20: session stamp + max-age (audit F10) ──────────────────────────
import json
import time

from backend.api.helpers import exchange_clock


def _capture(monkeypatch, in_session: bool, cash: float):
    monkeypatch.setattr(exchange_clock, "is_any_segment_open", lambda *a, **k: in_session)
    r = FundsResponse(rows=[FundsRow(account="ZG0001", cash=cash, avail_margin=1.0,
                                     used_margin=0.0, collateral=0.0)],
                      refreshed_at="t", stale_accounts=[])
    return fp.persist_funds(r)


def _cash():
    return fp.load_persisted_funds().rows[0].cash


def test_all_closed_capture_never_overwrites_in_session_file(monkeypatch):
    assert _capture(monkeypatch, True, 500.0) is True
    assert _capture(monkeypatch, False, 7.0) is False   # weekend/pre-open reset margins
    assert _cash() == 500.0


def test_in_session_overwrites_closed_and_closed_overwrites_closed(monkeypatch):
    assert _capture(monkeypatch, False, 1.0) is True
    assert _capture(monkeypatch, False, 2.0) is True
    assert _capture(monkeypatch, True, 3.0) is True
    assert _cash() == 3.0


def test_closed_capture_replaces_an_expired_in_session_file(monkeypatch):
    _capture(monkeypatch, True, 500.0)
    raw = json.load(open(fp.FUNDS_STATE_PATH))
    raw["captured_at"] = time.time() - (fp.MAX_AGE_DAYS + 1) * 86400
    json.dump(raw, open(fp.FUNDS_STATE_PATH, "w"))
    assert _capture(monkeypatch, False, 9.0) is True
    assert _cash() == 9.0


def test_prime_refuses_file_older_than_max_age_and_logs_once(monkeypatch):
    _capture(monkeypatch, True, 500.0)
    raw = json.load(open(fp.FUNDS_STATE_PATH))
    raw["captured_at"] = time.time() - (fp.MAX_AGE_DAYS + 1) * 86400
    json.dump(raw, open(fp.FUNDS_STATE_PATH, "w"))
    warned = []
    monkeypatch.setattr(fp, "_stale_logged", False)
    monkeypatch.setattr(fp.logger, "warning", lambda m, *a, **k: warned.append(m))
    assert fp.prime_funds_cache_from_disk() is None
    assert fp.prime_funds_cache_from_disk() is None
    assert len(warned) == 1
    assert _cache.peek_stale("funds") is None


def test_prime_accepts_fresh_stamped_file(monkeypatch):
    _capture(monkeypatch, True, 500.0)
    assert fp.prime_funds_cache_from_disk() is not None


def test_legacy_unstamped_file_loads_and_is_aged_by_mtime():
    from backend.api.helpers.funds_persist import msgspec as _m
    with open(fp.FUNDS_STATE_PATH, "wb") as fh:
        fh.write(_m.json.encode(_good()))
    assert fp.load_persisted_funds().rows[0].cash == 100.0
    old = time.time() - (fp.MAX_AGE_DAYS + 1) * 86400
    os.utime(fp.FUNDS_STATE_PATH, (old, old))
    assert fp.prime_funds_cache_from_disk() is None
