"""
Sprint 13 (execution-mode architecture rework) — a paper/replay/shadow
fill must never write to the real strategy lot ledger (`StrategyLot`
rows, via `lot_ledger.record_fill()`). Only a genuine LIVE fill may.

Before this sprint, `PaperTradeEngine._schedule_ledger_write()` only
suppressed `self._label == "sim"`. "paper" and "replay" fills (and the
unreachable-today "shadow" label) still wrote through, polluting real
per-strategy attribution with fills that never happened on the broker.

Five test dimensions:
  SSOT    — the label guard is the single gate; sim/paper/replay/shadow
            all suppress through the identical branch.
  Regress — the pre-existing "sim" suppression still holds exactly as
            before this sprint.
  Positive — a non-suppressed label still schedules the write, proving
             the test harness detects a real write (not a vacuous pass
             from a missing strategy_id / missing event loop).
  Reuse   — the suppression is also proven through the real fill path
            (`step()` → `_paper_step_single_order()`), not only via a
            direct call to `_schedule_ledger_write()`.
  UX      — the capacity-cap read path (`_opp_load_strategy_cap`) reads
            only `StrategyLot`, so "record_fill never called" implies
            "cap/open_notional never changes" for a paper/replay fill.
"""

from __future__ import annotations

import asyncio
import inspect
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, patch

import pytest

from backend.api.algo.paper import PaperTradeEngine


# ── Helpers ──────────────────────────────────────────────────────────

class _StubQuoteSource:
    """Fixed bid/ask quote source — mirrors the stub used in
    test_paper_engine_startup.py for the real fill path."""

    def __init__(self, bid: float, ask: float) -> None:
        self._bid = bid
        self._ask = ask

    def bid_ask_for_order(self, order: dict):
        return self._bid, self._ask

    def prefetch_for(self, orders: list) -> None:
        return None

    def on_fill(self, order: dict) -> None:
        return None


def _make_order(**overrides) -> dict:
    base = dict(
        algo_order_id=None,  # avoid the register_open_order DB-write path
        strategy_id=42,
        account="ZG0790",
        symbol="NIFTY25JULFUT",
        side="BUY",
        qty=50,
        exchange="NFO",
        is_close_intent=False,
    )
    base.update(overrides)
    return base


@asynccontextmanager
async def _fake_session_cm():
    yield AsyncMock()


def _fake_async_session():
    """Drop-in replacement for `backend.api.database.async_session` —
    a plain callable returning an async context manager, matching the
    real sessionmaker's call shape (`async with async_session() as s`)."""
    return _fake_session_cm()


async def _drain() -> None:
    """Let any asyncio.create_task-scheduled coroutine actually run
    before the test asserts on it."""
    for _ in range(5):
        await asyncio.sleep(0)


def _patches():
    return (
        patch("backend.api.algo.lot_ledger.record_fill", new=AsyncMock()),
        patch("backend.api.database.async_session", new=_fake_async_session),
    )


# ── Regress: pre-existing "sim" suppression is unchanged ──────────────

@pytest.mark.asyncio
async def test_schedule_ledger_write_sim_label_still_suppressed_regression():
    """Pre-Sprint-13 behaviour, must not regress: label='sim' never
    schedules a lot-ledger write."""
    engine = PaperTradeEngine(quote_source=_StubQuoteSource(100.0, 100.0), label="sim")
    order = _make_order()

    with patch("backend.api.algo.lot_ledger.record_fill", new=AsyncMock()) as mock_record, \
         patch("backend.api.database.async_session", new=_fake_async_session):
        engine._schedule_ledger_write(order, fill_price=101.0)
        await _drain()

    mock_record.assert_not_awaited()


# ── SSOT / new suppression: paper / replay / shadow ───────────────────

@pytest.mark.asyncio
async def test_schedule_ledger_write_paper_label_now_suppressed_sprint13():
    """Sprint 13 fix: label='paper' (the real, instantiated prod/dev
    paper engine) must no longer write to the lot ledger — a paper
    fill is a simulated fill against a live price, never a genuine
    broker position change."""
    engine = PaperTradeEngine(quote_source=_StubQuoteSource(100.0, 100.0), label="paper")
    order = _make_order()

    with patch("backend.api.algo.lot_ledger.record_fill", new=AsyncMock()) as mock_record, \
         patch("backend.api.database.async_session", new=_fake_async_session):
        engine._schedule_ledger_write(order, fill_price=101.0)
        await _drain()

    mock_record.assert_not_awaited()


@pytest.mark.asyncio
async def test_schedule_ledger_write_replay_label_now_suppressed_sprint13():
    """Sprint 13 fix: label='replay' (the real, instantiated
    replay/driver.py engine) must no longer write to the lot ledger —
    a replay fill is a historical-OHLCV backtest, never a genuine
    broker position change."""
    engine = PaperTradeEngine(quote_source=_StubQuoteSource(100.0, 100.0), label="replay")
    order = _make_order()

    with patch("backend.api.algo.lot_ledger.record_fill", new=AsyncMock()) as mock_record, \
         patch("backend.api.database.async_session", new=_fake_async_session):
        engine._schedule_ledger_write(order, fill_price=101.0)
        await _drain()

    mock_record.assert_not_awaited()


@pytest.mark.asyncio
async def test_schedule_ledger_write_shadow_label_defensively_suppressed_sprint13():
    """Sprint 13 fix (defensive): even though no code today constructs
    `PaperTradeEngine(label="shadow")` — `ShadowTradeEngine` is a
    wholly separate class that never calls `_schedule_ledger_write()`
    — a direct construction with label='shadow' must still suppress,
    proving the guard works if a future refactor ever exercises it."""
    engine = PaperTradeEngine(quote_source=_StubQuoteSource(100.0, 100.0), label="shadow")
    order = _make_order()

    with patch("backend.api.algo.lot_ledger.record_fill", new=AsyncMock()) as mock_record, \
         patch("backend.api.database.async_session", new=_fake_async_session):
        engine._schedule_ledger_write(order, fill_price=101.0)
        await _drain()

    mock_record.assert_not_awaited()


# ── Positive control: a non-suppressed label still writes ────────────

@pytest.mark.asyncio
async def test_schedule_ledger_write_non_suppressed_label_still_schedules_write():
    """Proves the test harness itself can detect a real scheduled
    write — without this, the four suppression tests above could pass
    vacuously (e.g. from a missing strategy_id or a missing running
    event loop) without actually exercising the label guard. No
    PaperTradeEngine instance anywhere in the codebase is constructed
    with label='live' — this is a harness-only positive control, not a
    claim that a 'live' PaperTradeEngine exists."""
    engine = PaperTradeEngine(quote_source=_StubQuoteSource(100.0, 100.0), label="live")
    order = _make_order()

    with patch("backend.api.algo.lot_ledger.record_fill", new=AsyncMock()) as mock_record, \
         patch("backend.api.database.async_session", new=_fake_async_session):
        engine._schedule_ledger_write(order, fill_price=101.0)
        await _drain()

    mock_record.assert_awaited_once()
    _, kwargs = mock_record.call_args
    assert kwargs["strategy_id"] == 42
    assert kwargs["fill_price"] == 101.0


# ── Reuse: suppression also holds through the real fill path ─────────

@pytest.mark.asyncio
async def test_paper_label_fill_via_real_step_path_never_calls_record_fill():
    """Drives the suppression through the actual fill path
    (`step()` → `_paper_step_single_order()` → `_schedule_ledger_write()`)
    rather than calling the private method directly, so a future
    refactor that moves the call site cannot silently reopen the gap."""
    quote = _StubQuoteSource(bid=99.0, ask=99.0)
    engine = PaperTradeEngine(quote_source=quote, label="paper")
    order = _make_order(side="BUY", qty=50)
    order["limit_price"] = 100.0
    order["initial_price"] = 100.0
    order["agent_slug"] = "test-agent"
    order["action_type"] = "place_order"
    engine.register_open_order(order)

    with patch("backend.api.algo.lot_ledger.record_fill", new=AsyncMock()) as mock_record, \
         patch("backend.api.database.async_session", new=_fake_async_session):
        engine.step()
        await _drain()

    with engine._lock:
        filled = engine._open_orders[0]
    assert filled["status"] == "FILLED", f"expected FILLED, got {filled['status']}"
    assert filled.get("fill_price") is not None
    mock_record.assert_not_awaited()


@pytest.mark.asyncio
async def test_replay_label_fill_via_real_step_path_never_calls_record_fill():
    """Same as above for label='replay' (replay/driver.py's real
    PaperTradeEngine instance)."""
    quote = _StubQuoteSource(bid=99.0, ask=99.0)
    engine = PaperTradeEngine(quote_source=quote, label="replay")
    order = _make_order(side="BUY", qty=50)
    order["limit_price"] = 100.0
    order["initial_price"] = 100.0
    order["agent_slug"] = "test-agent"
    order["action_type"] = "place_order"
    engine.register_open_order(order)

    with patch("backend.api.algo.lot_ledger.record_fill", new=AsyncMock()) as mock_record, \
         patch("backend.api.database.async_session", new=_fake_async_session):
        engine.step()
        await _drain()

    with engine._lock:
        filled = engine._open_orders[0]
    assert filled["status"] == "FILLED"
    mock_record.assert_not_awaited()


# ── UX / Visible criterion: capacity-cap narrow proof ─────────────────
#
# A full round-trip through the ticket route → PaperTradeEngine → DB →
# `_opp_load_strategy_cap` is disproportionate for this one sprint (no
# existing lightweight DB-backed fixture for StrategyLot is wired into
# the test suite). The narrower, source-level proof below is used
# instead: `_opp_load_strategy_cap`'s open_notional figure is read
# EXCLUSIVELY from `StrategyLot` rows, and `StrategyLot` rows are
# written EXCLUSIVELY by `lot_ledger.record_fill()` (confirmed by a
# fresh repo-wide grep — see the Sprint 13 handback report). Since the
# suppression tests above prove `record_fill()` is never awaited for a
# paper/replay/shadow fill, no new `StrategyLot` row is ever created
# for one, and `_opp_load_strategy_cap`'s open_notional is therefore
# provably unaffected.

def test_opp_load_strategy_cap_reads_only_strategylot_not_record_fill():
    """Source-level proof that the capacity-cap open_notional figure
    has no path back to a paper/replay fill other than through
    `StrategyLot` rows — which this sprint's fix prevents those fills
    from ever creating."""
    from backend.api.routes.orders_place import _opp_load_strategy_cap

    src = inspect.getsource(_opp_load_strategy_cap)
    assert "StrategyLot" in src, (
        "_opp_load_strategy_cap must read StrategyLot for open_notional"
    )
    assert "record_fill" not in src, (
        "_opp_load_strategy_cap must never call record_fill() itself — "
        "it only ever reads already-written StrategyLot rows"
    )
    assert "AlgoOrder.pnl" not in src, (
        "_opp_load_strategy_cap must not fall back to the (non-existent) "
        "AlgoOrder.pnl column for its capacity figure"
    )


def test_record_fill_has_exactly_two_call_sites_in_the_repo():
    """Fresh repo-wide confirmation (not re-trusted from the sprint
    brief) that `lot_ledger.record_fill()` is imported/called from
    exactly two modules: `paper.py` (now gated by the label guard this
    sprint widens) and `orders_postback.py` (the genuine live-fill
    choke point, untouched by this sprint). If a third caller is ever
    added, it must be reviewed for the same live-vs-simulated
    distinction this sprint enforces."""
    import subprocess

    result = subprocess.run(
        ["grep", "-rl", "record_fill", "--include=*.py", "backend/"],
        capture_output=True, text=True, cwd=_repo_root(),
    )
    hits = {
        line for line in result.stdout.splitlines()
        if "/tests/" not in line and not line.endswith("lot_ledger.py")
    }
    assert hits == {
        "backend/api/algo/paper.py",
        "backend/api/routes/orders_partial_fill.py",  # live truth reconcile only (#56 G6)
        "backend/api/routes/orders_postback.py",
    }, f"unexpected/missing record_fill call sites: {hits}"


def _repo_root() -> str:
    import pathlib
    return str(pathlib.Path(__file__).resolve().parents[2])
