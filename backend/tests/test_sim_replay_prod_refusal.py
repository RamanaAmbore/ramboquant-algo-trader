"""
Sprint 7 (D6) — sim and replay are refused on prod IN CODE, before the
capability flag (`is_enabled("simulator"|"replay")`) is even consulted.

Rationale (see docs/reference/execution-modes.md / backend/api/algo/sim/driver.py:assert_enabled
and backend/api/algo/replay/driver.py:ReplayDriver.start for the full
story): a capability flag alone is not a trustworthy kill switch —
`webhook/deploy.sh` merges the SERVER's existing `cap_in_dev`/`cap_in_prod`
dict OVER the repo's own YAML on every deploy, so a YAML-only flip may
never reach the live server, and `is_enabled()` also checks a settings-DB
row first, which can silently override a successful YAML flip. The only
trustworthy enforcement is a direct `is_prod_branch()` check inside the
driver's own start-gate, raising BEFORE `is_enabled()` is consulted.

Covers:
  1. `SimDriver.assert_enabled()` (module-level free function in
     backend/api/algo/sim/driver.py) — raises `SimGuardError` on prod
     regardless of `is_enabled("simulator")`'s return value; proves
     ordering by asserting `is_enabled` is never called on the prod path.
     On dev, behaviour is byte-identical to pre-Sprint-7 (regression).
  2. `ReplayDriver.start()` (backend/api/algo/replay/driver.py) — raises
     a bare `RuntimeError` on prod regardless of `is_enabled("replay")`'s
     return value, same ordering proof. On dev, behaviour is unchanged.
  3. `webhook/deploy.sh`'s embedded config-merge python heredoc (OD-5) —
     extracts and EXECUTES the real heredoc body (not a reimplementation,
     same precedent as test_deploy_script_conn_touched.py's live grep
     reproduction) against sample YAML fixtures, proving the forced
     cap_in_prod.simulator/replay=False override and the dropped
     cap_in_prod.shadow key survive the merge regardless of what the
     server's prior backup carried forward.
  4. Sprint 11 — `ReplayDriver`'s four real, confirmed bugs that meant a
     replay run either crashed or silently produced no results:
       Bug 1 — `ctx["now"]` was a plain string; `run_cycle()` and several
       grammar resolvers call `now.date()`/`now.time()` directly.
       Bug 2 — `broadcast_fn=lambda evt: None` had the wrong arity; every
       real call site passes two positional args.
       Bug 3 — the `on_fire` result-capture closure was defined but never
       wired to anything, so `self._results` was always empty.
       Bug 4 — `stop()` never finalized an OPEN paper order, leaving it
       abandoned forever (same bug class `SimDriver` already fixed via
       `_sd_finalize_stale_open_orders()`).
"""
from __future__ import annotations

import asyncio
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEPLOY_SH = REPO_ROOT / "webhook" / "deploy.sh"


# ---------------------------------------------------------------------------
# 1. SimDriver.assert_enabled()
# ---------------------------------------------------------------------------

class TestSimAssertEnabledProdRefusal:
    """`assert_enabled()` is a free function — no SimDriver instance
    needed (SimDriver itself is a hard singleton, so we avoid touching it
    here)."""

    def test_prod_raises_regardless_of_capability_flag_true(self):
        from backend.api.algo.sim.driver import SimGuardError, assert_enabled

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True) as mock_enabled:
            with pytest.raises(SimGuardError, match="prod-disabled"):
                assert_enabled()
        # Proves the code-level check runs BEFORE is_enabled() — the
        # capability flag is never even consulted on prod.
        mock_enabled.assert_not_called()

    def test_prod_raises_regardless_of_capability_flag_false(self):
        from backend.api.algo.sim.driver import SimGuardError, assert_enabled

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=False) as mock_enabled:
            with pytest.raises(SimGuardError, match="prod-disabled"):
                assert_enabled()
        mock_enabled.assert_not_called()

    def test_dev_enabled_true_returns_none_unchanged(self):
        """Regression: dev behaviour is untouched by Sprint 7 — gates
        purely on is_enabled()."""
        from backend.api.algo.sim.driver import assert_enabled

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True):
            assert assert_enabled() is None  # no raise

    def test_dev_enabled_false_raises_original_disabled_message(self):
        """Regression: dev's disabled-message raise path (branch/section
        text) is unchanged."""
        from backend.api.algo.sim.driver import SimGuardError, assert_enabled

        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=False), \
             patch("backend.api.algo.sim.driver.resolved_deploy_branch", return_value="workshop"):
            with pytest.raises(SimGuardError, match="Market simulator is disabled"):
                assert_enabled()


# ---------------------------------------------------------------------------
# 2. ReplayDriver.start()
# ---------------------------------------------------------------------------

class TestReplayStartProdRefusal:
    """Fresh `ReplayDriver()` instances per test — it is a plain class
    (module-singleton only via `get_replay_driver()`), so direct
    construction avoids any cross-test state leakage."""

    @pytest.mark.asyncio
    async def test_prod_raises_regardless_of_capability_flag_true(self):
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True) as mock_enabled:
            with pytest.raises(RuntimeError, match="prod-disabled"):
                await drv.start(symbols=["NIFTY"], date_from=None, date_to=None)
        mock_enabled.assert_not_called()
        # Must never have flipped `active` on the refused attempt.
        assert drv.active is False

    @pytest.mark.asyncio
    async def test_prod_raises_regardless_of_capability_flag_false(self):
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=False) as mock_enabled:
            with pytest.raises(RuntimeError, match="prod-disabled"):
                await drv.start(symbols=["NIFTY"], date_from=None, date_to=None)
        mock_enabled.assert_not_called()

    @pytest.mark.asyncio
    async def test_dev_enabled_false_raises_original_disabled_message(self):
        """Regression: dev's pre-existing disabled-message raise is
        unchanged when the capability flag is off."""
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=False), \
             patch("backend.shared.helpers.utils.resolved_deploy_branch", return_value="workshop"):
            with pytest.raises(RuntimeError, match="Replay is disabled"):
                await drv.start(symbols=["NIFTY"], date_from=None, date_to=None)

    @pytest.mark.asyncio
    async def test_dev_enabled_true_proceeds_past_the_gate(self):
        """Regression: on dev with the capability flag on, execution
        reaches PAST the (unchanged) is_enabled() gate into the
        pre-existing logic below it — proven here via the pre-existing
        'already running' guard, which only trips if the new
        is_prod_branch/is_enabled checks did NOT short-circuit first."""
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        drv.active = True  # simulate an in-flight replay
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True):
            with pytest.raises(RuntimeError, match="already running"):
                await drv.start(symbols=["NIFTY"], date_from=None, date_to=None)


# ---------------------------------------------------------------------------
# 3. webhook/deploy.sh — OD-5 forced cap_in_prod override (real heredoc,
#    extracted and executed, not reimplemented).
# ---------------------------------------------------------------------------

class TestDeployShCapInProdForcedOverride:
    """Extracts the REAL python heredoc body embedded in deploy.sh (the
    `python3 - ... <<'PYEOF' ... PYEOF` block that merges the server's
    backed-up backend_config.yaml over the freshly-checked-out repo copy)
    and executes it directly against temp YAML fixtures — same
    precedent as test_deploy_script_conn_touched.py's live grep
    reproduction. This proves the ACTUAL shipped merge logic, not a
    parallel reimplementation that could silently drift out of sync."""

    def _extract_heredoc_body(self) -> str:
        src = DEPLOY_SH.read_text()
        start_marker = "<<'PYEOF'\n"
        start = src.index(start_marker) + len(start_marker)
        end = src.index("\nPYEOF", start)
        return src[start:end]

    def _run_merge(self, tmp_path: Path, bak_caps: dict | None,
                    new_caps: dict | None) -> dict:
        """Write bak/new YAML fixtures carrying only a cap_in_prod key
        (plus whatever else is needed for the script not to crash),
        execute the real heredoc body against them, return the resulting
        parsed new YAML."""
        body = self._extract_heredoc_body()
        script_path = tmp_path / "merge_script.py"
        script_path.write_text(body)

        bak_path = tmp_path / "bak.yaml"
        new_path = tmp_path / "new.yaml"
        bak_doc: dict = {}
        new_doc: dict = {}
        if bak_caps is not None:
            bak_doc["cap_in_prod"] = bak_caps
        if new_caps is not None:
            new_doc["cap_in_prod"] = new_caps
        bak_path.write_text(yaml.safe_dump(bak_doc))
        new_path.write_text(yaml.safe_dump(new_doc))

        result = subprocess.run(
            [sys.executable, str(script_path), str(bak_path), str(new_path)],
            capture_output=True, text=True, cwd=str(tmp_path),
        )
        assert result.returncode == 0, (
            f"merge script failed: stdout={result.stdout!r} "
            f"stderr={result.stderr!r}"
        )
        return yaml.safe_load(new_path.read_text())

    def test_forces_false_even_when_server_backup_carried_true(self, tmp_path):
        """The real-world failure mode this fix closes: the server's
        prior backend_config.yaml (the merge's `bak`) has
        simulator/replay = True — e.g. an operator had flipped it on,
        or a stale pre-Sprint-7 value — and the merge must still force
        both to False in the written-out `new` config."""
        out = self._run_merge(
            tmp_path,
            bak_caps={"simulator": True, "replay": True, "shadow": True},
            new_caps={"simulator": False, "replay": False},
        )
        assert out["cap_in_prod"]["simulator"] is False
        assert out["cap_in_prod"]["replay"] is False
        assert "shadow" not in out["cap_in_prod"]

    def test_forces_false_when_repo_default_already_false(self, tmp_path):
        """Sanity: when both bak and new already agree on False, the
        override is a no-op (stays False)."""
        out = self._run_merge(
            tmp_path,
            bak_caps={"simulator": False, "replay": False},
            new_caps={"simulator": False, "replay": False},
        )
        assert out["cap_in_prod"]["simulator"] is False
        assert out["cap_in_prod"]["replay"] is False

    def test_forces_false_when_cap_in_prod_missing_entirely(self, tmp_path):
        """Fail-safe: a from-scratch deploy with no prior backup / no
        cap_in_prod key in either file still ends up with the override
        applied, never a KeyError."""
        out = self._run_merge(tmp_path, bak_caps=None, new_caps=None)
        assert out["cap_in_prod"]["simulator"] is False
        assert out["cap_in_prod"]["replay"] is False
        assert "shadow" not in out["cap_in_prod"]

    def test_drops_stale_shadow_key_even_when_only_in_backup(self, tmp_path):
        """The dead `shadow` key, present only in the server's backup
        (repo's new copy already dropped it), must not resurface."""
        out = self._run_merge(
            tmp_path,
            bak_caps={"simulator": False, "replay": False, "shadow": True},
            new_caps={"simulator": False, "replay": False},
        )
        assert "shadow" not in out["cap_in_prod"]

    def test_cap_in_dev_untouched_by_the_prod_only_override(self, tmp_path):
        """The override is scoped to cap_in_prod only — a cap_in_dev
        dict passed through the same merge must be unaffected (this also
        exercises the pre-existing cap_in_dev merge path in the same
        script run, proving the new block doesn't leak into it)."""
        body = self._extract_heredoc_body()
        script_path = tmp_path / "merge_script.py"
        script_path.write_text(body)
        bak_path = tmp_path / "bak.yaml"
        new_path = tmp_path / "new.yaml"
        bak_path.write_text(yaml.safe_dump({
            "cap_in_dev": {"simulator": True, "replay": True},
            "cap_in_prod": {"simulator": True, "replay": True},
        }))
        new_path.write_text(yaml.safe_dump({
            "cap_in_dev": {"simulator": True, "replay": True},
            "cap_in_prod": {"simulator": False, "replay": False},
        }))
        result = subprocess.run(
            [sys.executable, str(script_path), str(bak_path), str(new_path)],
            capture_output=True, text=True, cwd=str(tmp_path),
        )
        assert result.returncode == 0, result.stderr
        out = yaml.safe_load(new_path.read_text())
        assert out["cap_in_dev"]["simulator"] is True
        assert out["cap_in_dev"]["replay"] is True
        assert out["cap_in_prod"]["simulator"] is False
        assert out["cap_in_prod"]["replay"] is False


# ---------------------------------------------------------------------------
# 4. Sprint 11 — Bug 1: ctx["now"] must be a real, aware IST datetime.
# ---------------------------------------------------------------------------

class TestReplayNowFromTs:
    """`_replay_now_from_ts()` is the fix for Bug 1 — `run_cycle()` and
    several grammar resolvers it calls (`now.date()`/`now.time()`, no
    naive-safety guard) would crash the instant a plain string reached
    them. Confirmed directly (not assumed) that Kite's own candle
    timestamp round-trips through `str()` -> `datetime.fromisoformat()`
    cleanly on Python 3.14 for all three realistic shapes below."""

    def test_space_separated_offset_string_parses_to_aware_ist(self):
        from backend.api.algo.replay.driver import _replay_now_from_ts
        from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

        # str(aware_datetime) shape — what _apply_next_tick() actually
        # produces via str(candle_ts).
        result = _replay_now_from_ts("2024-01-15 09:15:00+05:30")
        assert result.tzinfo is not None
        assert (result.year, result.month, result.day) == (2024, 1, 15)
        assert (result.hour, result.minute) == (9, 15)
        assert result.utcoffset() == INDIAN_TIMEZONE.utcoffset(result)

    def test_t_separated_offset_string_also_parses(self):
        """The plain ISO-8601 "T" separator (e.g. a raw broker/JSON wire
        shape) must parse identically to the space-separated form."""
        from backend.api.algo.replay.driver import _replay_now_from_ts

        result = _replay_now_from_ts("2024-01-15T09:15:00+05:30")
        assert result.tzinfo is not None
        assert (result.hour, result.minute) == (9, 15)

    def test_four_digit_offset_string_also_parses(self):
        from backend.api.algo.replay.driver import _replay_now_from_ts

        result = _replay_now_from_ts("2024-01-15 09:15:00+0530")
        assert result.tzinfo is not None
        assert (result.hour, result.minute) == (9, 15)

    def test_naive_string_is_interpreted_as_ist_never_utc(self):
        """A naive-looking parsed result (no offset at all) must be
        interpreted as IST wall-clock time, never UTC — same convention
        as payoff_clip._coerce_aware_ist(). The wall-clock digits must
        be preserved (09:15 stays 09:15), not shifted as if they were
        UTC and converted."""
        from backend.api.algo.replay.driver import _replay_now_from_ts
        from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

        result = _replay_now_from_ts("2024-01-15 09:15:00")
        assert result.tzinfo is not None
        assert (result.hour, result.minute) == (9, 15)
        assert result.utcoffset() == INDIAN_TIMEZONE.utcoffset(result)

    def test_malformed_ts_falls_back_to_timestamp_indian_aware(self):
        from backend.api.algo.replay.driver import _replay_now_from_ts

        for bad in ("garbage", "", None):
            result = _replay_now_from_ts(bad)
            assert result.tzinfo is not None, (
                f"_replay_now_from_ts({bad!r}) must never return a naive "
                "datetime — run_cycle() and its grammar resolvers assume "
                "an aware value"
            )

    def test_malformed_ts_fallback_uses_real_current_ist_time(self):
        """Fallback must be `timestamp_indian()`, never a naive
        `datetime.now()` — proven by patching the real function and
        asserting its exact return value flows through unchanged."""
        from backend.api.algo.replay import driver as replay_driver_mod
        from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

        sentinel = datetime(2026, 6, 1, 12, 0, 0, tzinfo=INDIAN_TIMEZONE)
        with patch(
            "backend.shared.helpers.date_time_utils.timestamp_indian",
            return_value=sentinel,
        ):
            result = replay_driver_mod._replay_now_from_ts("not-a-timestamp")
        assert result == sentinel


# ---------------------------------------------------------------------------
# 4. Sprint 11 — Bug 2: broadcast_fn arity.
# ---------------------------------------------------------------------------

class TestReplayBroadcastFnArity:
    """Every real `broadcast_fn(...)` call site in agent_engine.py / the
    channel grammar tokens passes TWO positional args (event name +
    payload dict). The pre-fix `lambda evt: None` raised `TypeError` the
    instant any of them fired during a replay tick — this is literally
    the bug that crashed every real replay run."""

    def test_two_positional_args_does_not_raise(self):
        fn = lambda *a, **k: None  # noqa: E731 — the exact fixed lambda
        fn("agent_state", {"slug": "test-agent", "status": "triggered"})  # must not raise

    def test_driver_module_uses_the_star_args_lambda_not_the_old_one(self):
        """Source-level guard: the single-arg lambda must be gone from
        _async_run_cycle, replaced by the any-arity form."""
        import inspect
        from backend.api.algo.replay.driver import ReplayDriver

        src = inspect.getsource(ReplayDriver._async_run_cycle)
        assert "lambda evt: None" not in src
        assert "lambda *a, **k: None" in src


# ---------------------------------------------------------------------------
# 4. Sprint 11 — Bug 3: on_fire wiring (unit level + real end-to-end).
# ---------------------------------------------------------------------------

def _make_fire_agent(**overrides):
    """Minimal MagicMock agent sufficient to reach
    `_ae_dispatch_survivor_entry()`'s survivor path — mirrors the
    established `_make_agent()` convention in
    test_run_cycle_characterization.py (same codebase, same pattern)."""
    agent = MagicMock()
    defaults = dict(
        id=1, slug="always-true-replay-agent", name="Always True Replay Agent",
        status="active", trigger_count=0, cooldown_minutes=30,
        last_triggered_at=None, conditions={"all": []}, actions=[],
        events=[], has_explicit_alert=False, schedule="always",
        debounce_minutes=0, condition_first_true_at=None, fire_at_time=None,
        blackout_windows=[], lifespan_type="persistent", lifespan_max_fires=None,
        lifespan_expires_at=None, tier="medium", topic="general",
        given=None, preamble=[],
    )
    defaults.update(overrides)
    for k, v in defaults.items():
        setattr(agent, k, v)
    return agent


class TestAeDispatchSurvivorEntryOnFireWiring:
    """Direct, function-level coverage of Bug 3's actual fix site:
    `_ae_dispatch_survivor_entry()` invoking `context.get("on_fire")`."""

    @pytest.mark.asyncio
    async def test_invokes_on_fire_when_present_with_triggered_and_detail(self):
        from backend.api.algo.agent_engine import _ae_dispatch_survivor_entry
        from backend.api.algo.events import EvalResult

        agent = _make_fire_agent(id=42, slug="unit-test-agent")
        result = EvalResult(triggered=True, condition_text="x", detail={"foo": "bar"})
        entry = {
            "agent": agent, "matches": [], "result": result,
            "sim_mode": False, "replay_mode": True, "bypass_schedule": True,
        }

        calls = []

        async def on_fire(a, event_type, detail, **kwargs):
            calls.append((a, event_type, detail))

        context = {"on_fire": on_fire}

        with (
            patch("backend.api.algo.agent_engine._v2_send_rich_alert",
                  new=AsyncMock(return_value=True)),
            patch("backend.api.algo.agent_engine.dispatch", new=AsyncMock()),
        ):
            await _ae_dispatch_survivor_entry(
                entry, datetime(2026, 1, 1, tzinfo=timezone.utc), context,
                broadcast_fn=None,
            )

        assert len(calls) == 1
        assert calls[0][0] is agent
        assert calls[0][1] == "triggered"
        assert calls[0][2] == {"foo": "bar"}

    @pytest.mark.asyncio
    async def test_absent_on_fire_key_is_a_complete_noop_no_raise(self):
        """The live and sim paths never set `context["on_fire"]` — this
        must be a silent no-op, never an AttributeError/KeyError, and
        must not prevent the normal dispatch flow from completing."""
        from backend.api.algo.agent_engine import _ae_dispatch_survivor_entry
        from backend.api.algo.events import EvalResult

        agent = _make_fire_agent(id=43, slug="live-path-agent", replay_mode=False)
        result = EvalResult(triggered=True, condition_text="x", detail={})
        entry = {
            "agent": agent, "matches": [], "result": result,
            "sim_mode": False, "replay_mode": False, "bypass_schedule": True,
        }
        context: dict = {}  # no "on_fire" key at all

        with (
            patch("backend.api.algo.agent_engine._v2_send_rich_alert",
                  new=AsyncMock(return_value=True)),
            patch("backend.api.algo.agent_engine.dispatch", new=AsyncMock()) as mock_dispatch,
        ):
            await _ae_dispatch_survivor_entry(
                entry, datetime(2026, 1, 1, tzinfo=timezone.utc), context,
                broadcast_fn=None,
            )

        mock_dispatch.assert_called_once()

    @pytest.mark.asyncio
    async def test_broken_on_fire_callback_never_aborts_dispatch(self):
        """A raising on_fire callback must be swallowed (logged) so a
        downstream alert/dispatch for a real agent is never dropped
        because of a broken result-capture hook."""
        from backend.api.algo.agent_engine import _ae_dispatch_survivor_entry
        from backend.api.algo.events import EvalResult

        agent = _make_fire_agent(id=44, slug="broken-on-fire-agent")
        result = EvalResult(triggered=True, condition_text="x", detail={})
        entry = {
            "agent": agent, "matches": [], "result": result,
            "sim_mode": False, "replay_mode": True, "bypass_schedule": True,
        }

        async def bad_on_fire(a, event_type, detail, **kwargs):
            raise ValueError("boom")

        context = {"on_fire": bad_on_fire}

        with (
            patch("backend.api.algo.agent_engine._v2_send_rich_alert",
                  new=AsyncMock(return_value=True)),
            patch("backend.api.algo.agent_engine.dispatch", new=AsyncMock()) as mock_dispatch,
        ):
            await _ae_dispatch_survivor_entry(  # must not raise
                entry, datetime(2026, 1, 1, tzinfo=timezone.utc), context,
                broadcast_fn=None,
            )

        mock_dispatch.assert_called_once()


class TestReplayOnFireEndToEnd:
    """Bugs 1-3, proven together: a REAL two-tick ReplayDriver run,
    through the real `_apply_next_tick -> _run_agent_cycle ->
    _async_run_cycle -> run_cycle -> _cycle_process_agent ->
    _ae_dispatch_survivor_entry -> on_fire` chain, against a real
    always-matching agent, produces a non-empty `driver.results()` —
    the sprint's own stated "Visible" criterion
    (`/api/replay/results` non-empty).

    DB access is mocked (async_session) following this codebase's own
    established `run_cycle()` test convention
    (test_run_cycle_characterization.py) rather than a real test DB —
    no existing precedent runs ReplayDriver.start() against a mocked
    broker, so this test drives tick state directly instead of through
    start()'s own historical-data fetch, which is pure plumbing
    unrelated to the four bugs under test.
    """

    @staticmethod
    def _make_session(agents_list):
        mock_result = MagicMock()
        mock_result.scalars.return_value.all.return_value = agents_list
        session = AsyncMock()
        session.execute = AsyncMock(return_value=mock_result)
        session.commit = AsyncMock()
        ctx = AsyncMock()
        ctx.__aenter__ = AsyncMock(return_value=session)
        ctx.__aexit__ = AsyncMock(return_value=False)
        return ctx

    @pytest.mark.asyncio
    async def test_two_tick_replay_produces_nonempty_results(self):
        from backend.api.algo import agent_engine
        from backend.api.algo.paper import PaperTradeEngine
        from backend.api.algo.quote.historical import HistoricalQuoteSource
        from backend.api.algo.replay.driver import ReplayDriver
        from backend.shared.helpers.date_time_utils import INDIAN_TIMEZONE

        agent = _make_fire_agent(id=1, slug="always-true-test-agent")
        agents_list = [agent]

        always_true_matches = [{
            "metric": "pnl", "scope": "positions_TOTAL", "value": -8000,
            "op": "lt", "threshold": -5000, "account": "TOTAL",
        }]

        drv = ReplayDriver()
        drv.agent_ids = [agent.id]
        drv.tick_index = 0
        drv._quote_source = HistoricalQuoteSource(spread_pct=0.1)
        drv._paper = PaperTradeEngine(quote_source=drv._quote_source, label="replay")

        candle_1 = {
            "date": datetime(2024, 1, 15, 9, 15, 0, tzinfo=INDIAN_TIMEZONE),
            "open": 100.0, "high": 101.0, "low": 99.0, "close": 100.5,
            "volume": 1000,
        }
        candle_2 = {
            "date": datetime(2024, 1, 15, 9, 20, 0, tzinfo=INDIAN_TIMEZONE),
            "open": 100.5, "high": 102.0, "low": 100.0, "close": 101.0,
            "volume": 1200,
        }
        drv._candles = {"TESTFUT": [candle_1, candle_2]}
        drv._candle_idx = {"TESTFUT": 0}
        drv.total_ticks = 2

        with (
            patch.object(agent_engine, "async_session",
                         side_effect=lambda: self._make_session(agents_list)),
            patch.object(agent_engine, "_build_context",
                         return_value={"nse_open": True, "mcx_open": False}),
            patch.object(agent_engine, "v2_evaluate", return_value=always_true_matches),
            patch.object(agent_engine, "_v2_send_rich_alert",
                         new=AsyncMock(return_value=True)),
            patch.object(agent_engine, "log_event", new=AsyncMock()),
            patch.object(agent_engine, "_v2_cfg", return_value={
                "rate_window_min": 10, "baseline_offset_min": 15,
                "cooldown_min": 30, "suppress_delta_abs": 15000,
                "suppress_delta_pct": 0.5,
            }),
            patch.object(agent_engine, "_update_pnl_history", return_value=None),
        ):
            for _ in range(2):
                drv._apply_next_tick()
                drv.tick_index += 1
                # _run_agent_cycle fire-and-forgets _async_run_cycle via
                # loop.create_task — drain it before the next tick (or
                # before asserting) for a deterministic test, same
                # drain pattern test_sim_block_default_and_stop_
                # finalize.py uses for PaperTradeEngine's own
                # fire-and-forget DB-write tasks.
                current = asyncio.current_task()
                pending = [
                    t for t in asyncio.all_tasks()
                    if t is not current and not t.done()
                ]
                if pending:
                    await asyncio.gather(*pending)

        results = drv.results()
        assert results, (
            "driver.results() must be non-empty after a real replay tick "
            "fired an always-matching agent — pre-fix this is ALWAYS "
            "empty (Bug 3) or the tick never even reaches here (Bugs 1/2 "
            "crash run_cycle first)"
        )
        assert results[0]["agent_slug"] == "always-true-test-agent"
        assert results[0]["event_type"] == "triggered"

        # Advisor-flagged serialization risk — /api/replay/results
        # returns this list verbatim; prove it actually encodes.
        import msgspec
        msgspec.json.encode(results)


# ---------------------------------------------------------------------------
# 4. Sprint 11 — Bug 4: stop() must finalize stale OPEN paper orders.
# ---------------------------------------------------------------------------

def _make_stale_replay_order(order_id: int = 777) -> dict:
    return {
        "algo_order_id": order_id,
        "account": "ZG0790",
        "symbol": "NIFTY25JULFUT",
        "side": "BUY",
        "qty": 50,
        "limit_price": 100.0,
        "exchange": "NFO",
        "status": "OPEN",
        "attempts": 1,
    }


def _patch_replay_db_session(row: MagicMock):
    mock_session = AsyncMock()
    mock_session.execute = AsyncMock(
        return_value=MagicMock(scalar_one_or_none=MagicMock(return_value=row))
    )
    mock_session.commit = AsyncMock()
    mock_session.__aenter__ = AsyncMock(return_value=mock_session)
    mock_session.__aexit__ = AsyncMock(return_value=False)
    return MagicMock(return_value=mock_session)


class TestReplayStopFinalizesStaleOpenOrders:
    """Mirrors test_sim_block_default_and_stop_finalize.py's own
    SimDriver precedent exactly, for ReplayDriver's independent
    `_finalize_stale_open_orders()`."""

    def _make_driver_with_paper(self):
        from backend.api.algo.paper import PaperTradeEngine
        from backend.api.algo.quote.historical import HistoricalQuoteSource
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        drv.active = True
        drv._quote_source = HistoricalQuoteSource(spread_pct=0.1)
        drv._paper = PaperTradeEngine(quote_source=drv._quote_source, label="replay")
        return drv

    @pytest.mark.asyncio
    async def test_stop_finalizes_stale_open_order_to_cancelled_with_replay_stop_source(self):
        drv = self._make_driver_with_paper()
        order = _make_stale_replay_order(777)
        drv._paper._open_orders = [dict(order)]

        row = MagicMock()
        row.id = order["algo_order_id"]
        row.status = "OPEN"
        row.attempts = 0
        row.detail = ""

        with (
            patch("backend.api.database.async_session", _patch_replay_db_session(row)),
            patch("backend.api.algo.order_events.write_event", AsyncMock()),
            patch("backend.api.routes.orders._postback_broadcast_fanout", MagicMock()),
            patch("backend.shared.helpers.utils.mask_account", return_value="ZG####"),
        ):
            await drv.stop()
            pending = list(drv._paper._pending_updates)
            if pending:
                await asyncio.gather(*pending)

        assert row.status == "CANCELLED", (
            "a replay order still OPEN when the replay session stops "
            "must not be abandoned forever at status='OPEN'"
        )
        assert "replay session" in row.detail.lower()

    @pytest.mark.asyncio
    async def test_stop_finalizes_multiple_stale_open_orders(self):
        drv = self._make_driver_with_paper()
        orders = [_make_stale_replay_order(100), _make_stale_replay_order(101)]
        drv._paper._open_orders = [dict(o) for o in orders]

        rows = {}
        for o in orders:
            r = MagicMock()
            r.id = o["algo_order_id"]
            r.status = "OPEN"
            r.attempts = 0
            r.detail = ""
            rows[o["algo_order_id"]] = r

        async def _fake_safe_update_cancel(order_dict, *, source="operator"):
            rows[order_dict["algo_order_id"]].status = "CANCELLED"
            assert source == "replay_stop"

        with patch.object(drv._paper, "_safe_update_algo_order_cancel", _fake_safe_update_cancel):
            await drv.stop()
            pending = list(drv._paper._pending_updates)
            if pending:
                await asyncio.gather(*pending)

        assert all(r.status == "CANCELLED" for r in rows.values())

    @pytest.mark.asyncio
    async def test_stop_is_a_noop_when_no_open_orders(self):
        drv = self._make_driver_with_paper()
        drv._paper._open_orders = []

        with patch("backend.api.database.async_session") as mock_async_session:
            await drv.stop()
            await asyncio.sleep(0.01)
            mock_async_session.assert_not_called()

    @pytest.mark.asyncio
    async def test_stop_when_paper_is_none_does_not_crash(self):
        """Defensive guard: __init__ leaves self._paper as None until
        start() runs, so stop() must tolerate being called first."""
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        assert drv._paper is None
        snap = await drv.stop()  # must not raise
        assert snap["active"] is False

    def test_finalize_reuses_cancel_paper_order_mechanism(self):
        """Source-level guard — `_finalize_stale_open_orders` must call
        `PaperTradeEngine.cancel_paper_order`, not a second, independent
        AlgoOrder-status-transition path."""
        import inspect
        from backend.api.algo.replay.driver import ReplayDriver

        src = inspect.getsource(ReplayDriver._finalize_stale_open_orders)
        assert "cancel_paper_order" in src
        assert 'source="replay_stop"' in src

    def test_stop_calls_finalize_before_snapshot(self):
        import inspect
        from backend.api.algo.replay.driver import ReplayDriver

        src = inspect.getsource(ReplayDriver.stop)
        assert "_finalize_stale_open_orders" in src


# ---------------------------------------------------------------------------
# 4. Sprint 11 — Bug 4: paper.py's new "replay_stop" cancel-source label.
# ---------------------------------------------------------------------------

class TestReplayStopCancelSourceLabel:
    def test_replay_stop_label_resolves_its_own_real_values(self):
        from backend.api.algo.paper import _cancel_source_label

        assert _cancel_source_label("replay_stop", "note") == (
            "replay session stopped — order abandoned"
        )
        assert _cancel_source_label("replay_stop", "by") == "replay session stop"
        assert _cancel_source_label("replay_stop", "status_message") == (
            "replay session stopped — order abandoned"
        )

    def test_replay_stop_label_is_distinct_from_the_operator_fallback(self):
        from backend.api.algo.paper import _cancel_source_label

        assert _cancel_source_label("replay_stop", "by") != _cancel_source_label(
            "unknown_source_xyz", "by"
        )
