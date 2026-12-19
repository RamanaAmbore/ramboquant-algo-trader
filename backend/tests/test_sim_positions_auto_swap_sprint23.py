"""
Sprint 23 — backend half: automatic Pulse positions swap to the paper/sim
engine's own synthetic book when a non-live session is active on a
non-prod branch.

Five quality dimensions:
  1. SSOT        — `_resolve_auto_swap_mode()` is the ONE gate deciding
                   whether `/api/positions` swaps; `non_live_mode` is set
                   only on the automatic-swap branch, never on the
                   pre-existing explicit `?mode=paper`/`?mode=both` paths.
  2. Performance — the auto-swap branch never calls `_resolve_positions_
                   source()`/`get_or_fetch()` — it can't read or
                   populate the route-level TTL cache (key "positions").
  3. Stale code  — grep-based regression proving `nav.py` /
                   `routes/auth.py` still call the exact original
                   `_positions_snapshot()` seam, never anything this
                   sprint added.
  4. Reusable    — `_build_sim_positions_response()` is a standalone
                   module-level async function (mirrors
                   `_build_paper_positions_response()`'s own shape) that
                   any other caller can import independently.
  5. Correctness — PositionRow construction from a real SimDriver
                   instance's `_positions_rows`, exactly-once masking
                   discipline, and the hard prod gate.
"""

from __future__ import annotations

import re
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

_POS_SRC    = Path(__file__).parent.parent / "api" / "routes" / "positions.py"
_SCHEMA_SRC = Path(__file__).parent.parent / "api" / "schemas.py"
_NAV_SRC    = Path(__file__).parent.parent / "api" / "algo"    / "nav.py"
_AUTH_SRC   = Path(__file__).parent.parent / "api" / "routes"  / "auth.py"


def _src(p: Path) -> str:
    s = p.read_text(encoding="utf-8")
    if p == _POS_SRC:  # positions.py was split into positions_*.py siblings (re-exported)
        for sib in sorted(p.parent.glob("positions_*.py")):
            s += sib.read_text(encoding="utf-8")
    return s


# ---------------------------------------------------------------------------
# Dimension 3 + 4 — static source checks
# ---------------------------------------------------------------------------

def test_build_sim_response_is_standalone():
    assert "async def _build_sim_positions_response" in _src(_POS_SRC)


def test_schema_has_non_live_mode_field_default_none():
    src = _src(_SCHEMA_SRC)
    assert "non_live_mode: Optional[str] = None" in src


def test_resolve_auto_swap_mode_is_standalone():
    assert "async def _resolve_auto_swap_mode" in _src(_POS_SRC)


def test_nav_py_still_calls_positions_snapshot_directly():
    """`nav.py`'s closed-hours fallback must still import/call the
    original `_positions_snapshot` seam — untouched by this sprint."""
    src = _src(_NAV_SRC)
    assert "from backend.api.routes.positions import _positions_snapshot" in src
    assert "_build_sim_positions_response" not in src
    assert "_resolve_auto_swap_mode" not in src
    assert "non_live_mode" not in src


def test_auth_py_still_calls_positions_snapshot_directly():
    """`routes/auth.py`'s firm-NAV path must still import/call the
    original `_positions_snapshot` seam — untouched by this sprint."""
    src = _src(_AUTH_SRC)
    assert "from backend.api.routes.positions import _positions_snapshot" in src
    assert "_build_sim_positions_response" not in src
    assert "_resolve_auto_swap_mode" not in src
    assert "non_live_mode" not in src


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _sim_row(**overrides) -> dict:
    row = {
        "account": "ZG0790",
        "tradingsymbol": "NIFTY24DECFUT",
        "exchange": "NFO",
        "product": "NRML",
        "quantity": 50,
        "average_price": 23000.0,
        "last_price": 23500.0,
        "close_price": 23000.0,
        "pnl": 25000.0,
        "day_change": 500.0,
        "day_change_val": 25000.0,
        "bid": 23499.0,
        "ask": 23501.0,
    }
    row.update(overrides)
    return row


@pytest.fixture
def sim_driver():
    """Real SimDriver singleton with `_positions_rows` swapped out for the
    duration of the test, restored afterward so other tests (which share
    the same process-wide singleton) never see leaked state."""
    from backend.api.algo.sim.driver import get_driver
    driver = get_driver()
    saved = driver._positions_rows
    driver._positions_rows = []
    yield driver
    driver._positions_rows = saved


# ---------------------------------------------------------------------------
# Dimension 4 + 5 — _build_sim_positions_response() unit tests
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_build_sim_response_empty_driver_returns_empty(sim_driver):
    from backend.api.routes.positions import _build_sim_positions_response
    sim_driver._positions_rows = []
    resp = await _build_sim_positions_response()
    assert resp.rows == []
    assert resp.summary == []


@pytest.mark.asyncio
async def test_build_sim_response_builds_positionrow_from_driver_rows(sim_driver):
    """Real SimDriver instance → real PositionRow, mode='sim', fields
    carried through unchanged (sim already mark-to-markets its own book;
    no ticker/snapshot patch applied here)."""
    sim_driver._positions_rows = [_sim_row()]
    from backend.api.routes.positions import _build_sim_positions_response
    resp = await _build_sim_positions_response()

    assert len(resp.rows) == 1
    row = resp.rows[0]
    assert row.mode == "sim"
    assert row.account == "ZG0790"           # RAW — not masked by the builder
    assert row.tradingsymbol == "NIFTY24DECFUT"
    assert row.exchange == "NFO"
    assert row.product == "NRML"
    assert row.quantity == 50
    assert row.average_price == pytest.approx(23000.0)
    assert row.last_price == pytest.approx(23500.0)
    assert row.pnl == pytest.approx(25000.0)
    # `_sim_row()`'s default carries a real close_price (23000.0, equal
    # to average_price) — a genuine baseline. prev_settlement_pnl is
    # derived as pnl - day_change_val = 25000 - 25000 = 0 (flat at
    # close, all of today's move is since-close), not None — see the
    # dedicated "no baseline yet" test below for the close_price<=0 case.
    assert row.prev_close == pytest.approx(23000.0)
    assert row.prev_settlement_pnl == pytest.approx(0.0)


@pytest.mark.asyncio
async def test_build_sim_response_fresh_position_no_close_price_has_no_baseline(sim_driver):
    """A fresh/custom position with no `close_price` at all (the
    `_sd_parse_custom_row` shape — no baseline exists yet) must get
    `prev_settlement_pnl=None`, the same 'opened today' convention
    `_build_paper_positions_response` uses for a same-day paper
    position — never a fabricated 0."""
    sim_driver._positions_rows = [_sim_row(close_price=0.0, day_change_val=25000.0)]
    from backend.api.routes.positions import _build_sim_positions_response
    resp = await _build_sim_positions_response()
    assert len(resp.rows) == 1
    assert resp.rows[0].prev_settlement_pnl is None
    assert resp.rows[0].prev_close == 0.0


@pytest.mark.asyncio
async def test_build_sim_response_multiple_accounts_and_symbols(sim_driver):
    sim_driver._positions_rows = [
        _sim_row(account="ZG0790", tradingsymbol="NIFTY24DECFUT", quantity=50),
        _sim_row(account="ZJ6294", tradingsymbol="BANKNIFTY24DECFUT", quantity=15,
                  average_price=51000.0, last_price=51500.0, pnl=7500.0),
    ]
    from backend.api.routes.positions import _build_sim_positions_response
    resp = await _build_sim_positions_response()

    assert len(resp.rows) == 2
    accounts = {r.account for r in resp.rows}
    assert accounts == {"ZG0790", "ZJ6294"}
    assert all(r.mode == "sim" for r in resp.rows)
    assert len(resp.summary) >= 2   # per-account + TOTAL


@pytest.mark.asyncio
async def test_build_sim_response_live_seeded_row_day_pnl_tracks_ticking_pnl_not_stale_broker_unrealised(
    sim_driver,
):
    """Regression for a real correctness bug found in review: a
    LIVE-seeded sim row (the common real-world shape — scenarios.yaml
    ships no `initial:` block, so `_sd_autoload_or_raise` falls through
    to the live broker book for nearly every real sim run) carries the
    broker's own `realised`/`unrealised` columns, frozen at seed time.
    `_recompute_position_row()` only ever rewrites `pnl`/`day_change_val`
    /`day_change`/`bid`/`ask` on every scenario tick — it never touches
    `realised`/`unrealised`. If those stale, nonzero values were carried
    through to `PositionRow`, `positions_helpers.py:
    _row_baseline_diff_day_pnl`'s SSOT would use them instead of falling
    back to `pnl` (the fallback only fires when realised AND unrealised
    are BOTH exactly 0) — freezing the account rollup's Day P&L at its
    seed-time value while sim keeps ticking `pnl`. This test proves the
    builder drops realised/unrealised so the rollup moves WITH the tick."""
    from backend.api.algo.sim.driver import _recompute_position_row

    # Simulate the moment of live-seeding: broker's own frozen combined
    # figures (pnl already reflects realised+unrealised at that instant).
    row = {
        "account": "ZG0790",
        "tradingsymbol": "NIFTY24DECFUT",
        "exchange": "NFO",
        "product": "NRML",
        "quantity": 50,
        "average_price": 23000.0,
        "last_price": 23000.0,
        "close_price": 23000.0,   # yesterday's settlement — real baseline
        "realised": 1000.0,
        "unrealised": 500.0,
        "pnl": 1500.0,            # == realised + unrealised, pre-tick
    }
    # seed_live() always runs _recompute_position_row on every row —
    # mirror that exactly (rewrites pnl/day_change_val/day_change/bid/ask;
    # realised/unrealised are untouched, by design of that function).
    _recompute_position_row(row)
    assert row["pnl"] == pytest.approx(0.0)       # (23000-23000)*50
    assert row["day_change_val"] == pytest.approx(0.0)

    # Now sim ticks the price up — only _recompute_position_row's own
    # fields move; realised/unrealised stay frozen at seed-time values.
    row["last_price"] = 23500.0
    _recompute_position_row(row)
    assert row["pnl"] == pytest.approx(25000.0)          # (23500-23000)*50
    assert row["day_change_val"] == pytest.approx(25000.0)
    # realised/unrealised are UNTOUCHED by _recompute_position_row:
    assert row["realised"] == 1000.0
    assert row["unrealised"] == 500.0

    sim_driver._positions_rows = [row]
    from backend.api.routes.positions import _build_sim_positions_response
    resp = await _build_sim_positions_response()

    assert len(resp.rows) == 1
    out = resp.rows[0]
    # realised/unrealised must NOT have been carried through as the
    # stale broker-frozen values — PositionRow's bare defaults (0.0)
    # trigger the pnl-fallback in the SSOT formula.
    assert out.realised == 0.0
    assert out.unrealised == 0.0
    assert out.prev_close == pytest.approx(23000.0)
    # prev_settlement_pnl = pnl - day_change_val = 25000 - 25000 = 0,
    # consistent with "flat going into today" at close=avg=23000.
    assert out.prev_settlement_pnl == pytest.approx(0.0)

    from backend.api.routes.positions_helpers import build_summary_from_rows
    summary = build_summary_from_rows(resp.rows)
    total = next(s for s in summary if s.account == "TOTAL")
    # The SSOT rollup must equal sim's own ticking day_change_val
    # (25000), never the stale frozen realised+unrealised (1500).
    assert total.day_change_val == pytest.approx(25000.0), (
        f"expected the rollup to track sim's own ticking day_change_val "
        f"(25000.0), got {total.day_change_val!r} — looks frozen at the "
        f"stale broker-seeded realised+unrealised (1500.0)"
    )


@pytest.mark.asyncio
async def test_build_sim_response_skips_malformed_legacy_patch_stub_rows(sim_driver):
    """`_apply_legacy_patch()` (sim/driver.py) can append a bare stub —
    `{"account": ..., <col>: val}` with NO `tradingsymbol` at all —
    straight into `_positions_rows`. The builder must skip such a row
    rather than constructing a PositionRow with a NaN `tradingsymbol`
    (a required field with no default) that would poison downstream
    JSON serialisation, and must still return every well-formed row."""
    good_row = _sim_row(account="ZG0790", tradingsymbol="NIFTY24DECFUT")
    stub_row = {"account": "ZG0790", "last_price": 100.0}  # no tradingsymbol
    sim_driver._positions_rows = [good_row, stub_row]

    from backend.api.routes.positions import _build_sim_positions_response
    resp = await _build_sim_positions_response()

    assert len(resp.rows) == 1, (
        f"expected the malformed stub row to be dropped, got "
        f"{len(resp.rows)} rows: {resp.rows!r}"
    )
    assert resp.rows[0].tradingsymbol == "NIFTY24DECFUT"


@pytest.mark.asyncio
async def test_build_sim_response_all_rows_malformed_returns_empty(sim_driver):
    """Every row lacking `tradingsymbol` (the column never even exists
    in the frame) must degrade to an empty response, not a crash."""
    sim_driver._positions_rows = [
        {"account": "ZG0790", "last_price": 100.0},
        {"account": "ZJ6294", "last_price": 200.0},
    ]
    from backend.api.routes.positions import _build_sim_positions_response
    resp = await _build_sim_positions_response()
    assert resp.rows == []


@pytest.mark.asyncio
async def test_build_sim_response_masking_applied_at_most_once_real_account(sim_driver):
    """A real unmasked account must come out of the builder RAW (no
    masking inside the builder itself — same discipline as
    `_build_paper_positions_response`), and after the SAME single
    `apply_scope_and_mask()` pass every other response shape goes
    through, it must be masked EXACTLY the expected single-pass value —
    never double-masked garbage. Uses an ordinal mask WITH a digit
    ('Z1####') via a scoped `_REGISTRY` patch (never mutating the real
    global registry) precisely because that shape IS corruptible by a
    second mask pass (`mask_account('Z1####') == 'Z#####'`), unlike a
    digit-less mask — so this test can actually fail if double-masking
    were ever reintroduced."""
    fake_registry = {"ZG0790": "Z1####", "ZJ6294": "Z2####"}
    with patch("backend.shared.helpers.utils._REGISTRY", fake_registry):
        sim_driver._positions_rows = [_sim_row(account="ZG0790")]
        from backend.api.routes.positions import _build_sim_positions_response
        resp = await _build_sim_positions_response()

        # Builder itself must NOT have masked it.
        assert resp.rows[0].account == "ZG0790"

        from backend.api.routes.positions_helpers import apply_scope_and_mask
        fake_request = AsyncMock()
        fake_request.state = type("S", (), {"token_payload": None})()
        fake_request.headers = {}
        masked = await apply_scope_and_mask(resp, fake_request)

        assert masked.rows[0].account == "Z1####", (
            f"expected a single mask pass to yield 'Z1####', got "
            f"{masked.rows[0].account!r} (a double-mask would corrupt "
            f"the digit to '#', yielding 'Z#####')"
        )


@pytest.mark.asyncio
async def test_build_sim_response_masking_default_placeholder_account_not_corrupted(sim_driver):
    """sim/driver.py's custom-position default account literal
    ('ZG####') has no digits, so even a single real mask pass leaves it
    unchanged — confirms the builder's "don't mask, let the caller mask
    once" discipline never corrupts this placeholder value."""
    sim_driver._positions_rows = [_sim_row(account="ZG####")]
    from backend.api.routes.positions import _build_sim_positions_response
    resp = await _build_sim_positions_response()
    assert resp.rows[0].account == "ZG####"

    from backend.api.routes.positions_helpers import apply_scope_and_mask
    fake_request = AsyncMock()
    fake_request.state = type("S", (), {"token_payload": None})()
    fake_request.headers = {}
    masked = await apply_scope_and_mask(resp, fake_request)
    assert masked.rows[0].account == "ZG####"


# ---------------------------------------------------------------------------
# _resolve_auto_swap_mode() — the gate
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_resolve_auto_swap_mode_prod_never_calls_session_read():
    """THE single most important test: on prod, `_resolve_auto_swap_mode`
    must return None WITHOUT ever calling `current_mode_session()` — the
    gate is explicit (`is_prod_branch()` checked FIRST), not implicitly
    reliant on "no session can exist on prod"."""
    from backend.api.routes.positions import _resolve_auto_swap_mode

    session_spy = AsyncMock(return_value={"mode": "paper"})
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.api.routes.execution.current_mode_session", session_spy):
        result = await _resolve_auto_swap_mode()

    assert result is None
    assert session_spy.call_count == 0, (
        "current_mode_session() must never be called when is_prod_branch() is True"
    )


@pytest.mark.asyncio
async def test_resolve_auto_swap_mode_paper_session_on_dev():
    from backend.api.routes.positions import _resolve_auto_swap_mode
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution.current_mode_session",
               AsyncMock(return_value={"mode": "paper"})):
        result = await _resolve_auto_swap_mode()
    assert result == "paper"


@pytest.mark.asyncio
async def test_resolve_auto_swap_mode_sim_session_on_dev():
    from backend.api.routes.positions import _resolve_auto_swap_mode
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution.current_mode_session",
               AsyncMock(return_value={"mode": "sim"})):
        result = await _resolve_auto_swap_mode()
    assert result == "sim"


@pytest.mark.asyncio
@pytest.mark.parametrize("active_mode", ["shadow", "replay", None])
async def test_resolve_auto_swap_mode_shadow_replay_and_no_session_return_none(active_mode):
    """Shadow and replay deliberately get NO positions-data swap — see
    docs/reference/execution-modes.md's 'Critical scoping' narrowing for this sprint."""
    from backend.api.routes.positions import _resolve_auto_swap_mode
    session_val = {"mode": active_mode} if active_mode is not None else None
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution.current_mode_session",
               AsyncMock(return_value=session_val)):
        result = await _resolve_auto_swap_mode()
    assert result is None


@pytest.mark.asyncio
async def test_resolve_auto_swap_mode_session_read_failure_fails_safe_to_none():
    from backend.api.routes.positions import _resolve_auto_swap_mode
    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
         patch("backend.api.routes.execution.current_mode_session",
               AsyncMock(side_effect=RuntimeError("db down"))):
        result = await _resolve_auto_swap_mode()
    assert result is None


# ---------------------------------------------------------------------------
# Route-handler integration — the automatic-swap branch end to end
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_route_auto_swaps_to_paper_when_paper_session_active(app, async_client):
    from backend.api.schemas import PositionRow, PositionsResponse

    paper_row = PositionRow(
        account="ZG0790", tradingsymbol="NIFTY24DECFUT", exchange="NFO",
        product="NRML", quantity=50, average_price=23000.0, prev_close=23000.0,
        last_price=23500.0, pnl=25000.0, mode="paper",
    )
    paper_resp = PositionsResponse(rows=[paper_row], summary=[], refreshed_at="now")

    live_spy = AsyncMock()

    with patch("backend.api.routes.positions._resolve_auto_swap_mode",
               AsyncMock(return_value="paper")), \
         patch("backend.api.routes.positions._build_paper_positions_response",
               AsyncMock(return_value=paper_resp)), \
         patch("backend.api.routes.positions._resolve_positions_source", live_spy):
        r = await async_client.get("/api/positions")

    assert r.status_code == 200
    data = r.json()
    assert data["non_live_mode"] == "paper"
    assert len(data["rows"]) == 1
    assert data["rows"][0]["tradingsymbol"] == "NIFTY24DECFUT"
    assert live_spy.call_count == 0, (
        "the auto-swap branch must never fall through to the live-fetch path"
    )


@pytest.mark.asyncio
async def test_route_auto_swaps_to_sim_when_sim_session_active(app, async_client):
    from backend.api.schemas import PositionRow, PositionsResponse

    sim_row = PositionRow(
        account="ZJ6294", tradingsymbol="BANKNIFTY24DECFUT", exchange="NFO",
        product="NRML", quantity=15, average_price=51000.0, prev_close=51000.0,
        last_price=51500.0, pnl=7500.0, mode="sim",
    )
    sim_resp = PositionsResponse(rows=[sim_row], summary=[], refreshed_at="now")

    live_spy = AsyncMock()

    with patch("backend.api.routes.positions._resolve_auto_swap_mode",
               AsyncMock(return_value="sim")), \
         patch("backend.api.routes.positions._build_sim_positions_response",
               AsyncMock(return_value=sim_resp)), \
         patch("backend.api.routes.positions._resolve_positions_source", live_spy):
        r = await async_client.get("/api/positions")

    assert r.status_code == 200
    data = r.json()
    assert data["non_live_mode"] == "sim"
    assert len(data["rows"]) == 1
    assert data["rows"][0]["tradingsymbol"] == "BANKNIFTY24DECFUT"
    assert live_spy.call_count == 0


@pytest.mark.asyncio
async def test_route_no_active_session_live_behavior_unchanged(app, async_client):
    """No active paper/sim session → completely unchanged live path.
    `non_live_mode` must be absent/None and the normal live resolver must
    be the one that ran."""
    from backend.api.schemas import PositionsResponse

    live_resp = PositionsResponse(rows=[], summary=[], refreshed_at="now", as_of=None)
    live_spy = AsyncMock(return_value=live_resp)

    with patch("backend.api.routes.positions._resolve_auto_swap_mode",
               AsyncMock(return_value=None)), \
         patch("backend.api.routes.positions._resolve_positions_source", live_spy):
        r = await async_client.get("/api/positions")

    assert r.status_code == 200
    data = r.json()
    assert data.get("non_live_mode") is None
    assert live_spy.call_count == 1, (
        "with no active non-live session, the normal live resolver must run exactly once"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit_mode", ["paper", "both"])
async def test_explicit_mode_param_bypasses_auto_swap_regardless_of_session(
    app, async_client, explicit_mode,
):
    """An EXPLICIT ?mode=paper or ?mode=both request must behave exactly
    as before this sprint, REGARDLESS of whatever session is active —
    the auto-swap branch (`mode is None` gate) must never even be
    consulted. `non_live_mode` semantics per explicit mode:
      - ?mode=paper: EVERY row is synthetic, same as the auto-swap case
        — `non_live_mode` IS set to "paper" (new, additive this sprint;
        the field didn't exist on this response at all before, so this
        is not a behaviour change for any pre-existing consumer, only
        an added field).
      - ?mode=both: a MIX of live + paper rows — `non_live_mode` stays
        None because "every row in this response is synthetic" would be
        false for a merged response.
    """
    from backend.api.schemas import PositionRow, PositionsResponse

    paper_row = PositionRow(
        account="ZG0790", tradingsymbol="NIFTY24DECFUT", exchange="NFO",
        product="NRML", quantity=50, average_price=23000.0, prev_close=23000.0,
        last_price=23500.0, pnl=25000.0, mode="paper",
    )
    paper_resp = PositionsResponse(rows=[paper_row], summary=[], refreshed_at="now")
    live_resp = PositionsResponse(rows=[], summary=[], refreshed_at="now", as_of=None)

    # If a 'sim' session happened to be active, the auto-swap gate must
    # never even be asked — spy on it to prove that.
    auto_swap_spy = AsyncMock(return_value="sim")

    with patch("backend.api.routes.positions._resolve_auto_swap_mode", auto_swap_spy), \
         patch("backend.api.routes.positions._build_paper_positions_response",
               AsyncMock(return_value=paper_resp)), \
         patch("backend.api.routes.positions.closed_hours_or_broker",
               AsyncMock(return_value=(live_resp, "live"))):
        r = await async_client.get(f"/api/positions?mode={explicit_mode}")

    assert r.status_code == 200
    data = r.json()
    expected_non_live_mode = "paper" if explicit_mode == "paper" else None
    assert data.get("non_live_mode") == expected_non_live_mode, (
        f"?mode={explicit_mode} expected non_live_mode={expected_non_live_mode!r}, "
        f"got {data.get('non_live_mode')!r}"
    )
    assert auto_swap_spy.call_count == 0, (
        "_resolve_auto_swap_mode must never be called when an explicit "
        "?mode= param is present"
    )


@pytest.mark.asyncio
async def test_route_prod_regression_swap_never_fires_even_with_forced_session_state_helper_level():
    """`_resolve_auto_swap_mode()` on its own: prod + a synthetically
    forced active session must still resolve to None, and must never
    even call `current_mode_session()`."""
    from backend.api.routes.positions import _resolve_auto_swap_mode

    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.api.routes.execution.current_mode_session",
               AsyncMock(return_value={"mode": "sim"})) as session_mock:
        result = await _resolve_auto_swap_mode()

    assert result is None
    assert session_mock.call_count == 0


@pytest.mark.asyncio
async def test_route_prod_regression_swap_never_fires_end_to_end(app, async_client):
    """Prod regression — THE single most important test, exercised at
    the real HTTP route level (not just the helper). Even with
    `is_prod_branch()` forced True AND a paper/sim session row
    synthetically forced to exist (simulating a misconfiguration where
    a session row somehow survives on prod), `GET /api/positions` with
    no `?mode=` must take the plain live path: `non_live_mode` stays
    null, the live resolver runs exactly once, and NEITHER synthetic
    builder is ever invoked (each raises `AssertionError` if called, so
    this test fails loudly rather than silently passing on a swap that
    happened to return the same shape as live)."""
    from backend.api.schemas import PositionsResponse

    live_resp = PositionsResponse(rows=[], summary=[], refreshed_at="now", as_of=None)
    live_spy = AsyncMock(return_value=live_resp)

    def _must_not_be_called(*_a, **_kw):
        raise AssertionError("a synthetic builder must never run on prod")

    with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
         patch("backend.api.routes.execution.current_mode_session",
               AsyncMock(return_value={"mode": "sim"})) as session_mock, \
         patch("backend.api.routes.positions._build_paper_positions_response",
               AsyncMock(side_effect=_must_not_be_called)), \
         patch("backend.api.routes.positions._build_sim_positions_response",
               AsyncMock(side_effect=_must_not_be_called)), \
         patch("backend.api.routes.positions._resolve_positions_source", live_spy):
        r = await async_client.get("/api/positions")

    assert r.status_code == 200
    data = r.json()
    assert data.get("non_live_mode") is None
    assert live_spy.call_count == 1
    assert session_mock.call_count == 0, (
        "is_prod_branch() must gate BEFORE current_mode_session() is ever read"
    )


# ---------------------------------------------------------------------------
# Dimension 2 — caching: a swapped response must never touch the
# route-level TTL cache (cache.py:get_or_fetch, key "positions").
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_auto_swap_never_populates_route_level_cache(app, async_client):
    from backend.api import cache as cache_mod
    from backend.api.schemas import PositionRow, PositionsResponse

    # Clean slate for the "positions" cache key.
    cache_mod.invalidate("positions")
    assert cache_mod._store.get("positions") is None

    paper_row = PositionRow(
        account="ZG0790", tradingsymbol="NIFTY24DECFUT", exchange="NFO",
        product="NRML", quantity=50, average_price=23000.0, prev_close=23000.0,
        last_price=23500.0, pnl=25000.0, mode="paper",
    )
    paper_resp = PositionsResponse(rows=[paper_row], summary=[], refreshed_at="now")

    get_or_fetch_spy = AsyncMock(side_effect=RuntimeError(
        "get_or_fetch must never be called on the auto-swap branch"
    ))

    with patch("backend.api.routes.positions._resolve_auto_swap_mode",
               AsyncMock(return_value="paper")), \
         patch("backend.api.routes.positions._build_paper_positions_response",
               AsyncMock(return_value=paper_resp)), \
         patch("backend.api.routes.positions.get_or_fetch", get_or_fetch_spy):
        r = await async_client.get("/api/positions")

    assert r.status_code == 200
    assert get_or_fetch_spy.call_count == 0
    # The route-level cache must still be empty — nothing was written.
    assert cache_mod._store.get("positions") is None
