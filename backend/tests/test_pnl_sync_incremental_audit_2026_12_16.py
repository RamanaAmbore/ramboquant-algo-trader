"""2026-12-16 audit of the P&L / tradebook / ledger incremental refresh.

Pins the robustness fixes found against real prod evidence:
  * MTD plan month-boundary catch-up (marker in an earlier month),
  * narrowed manual runs (--account/--segment/--ledger-only/--since) never
    advance the global markers (Kite and Dhan),
  * Dhan marker never skips a gap or regresses,
  * an EMPTY ledger pull never deletes stored rows,
  * single-instance flock for the Console scraper,
  * cycle restart-resume predicate + staleness watchdog + done marker.
"""
from __future__ import annotations

import fcntl
import types
from datetime import date, datetime, time as dtime
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from scripts import kite_console_pnl_sync as mod
from scripts import dhan_pnl_sync as dmod


# --------------------------------------------------------------------------
# MTD plan: month-boundary catch-up
# --------------------------------------------------------------------------
class TestMtdPlanMonthBoundaryCatchUp:
    def test_marker_in_prior_month_reanchors_to_marker_month(self):
        """Real hazard: marker Nov 27 (every attempt on Nov 30/Dec 1 failed),
        end Dec 1 -> must re-pull Nov 28-30, never just Dec 1."""
        plan = mod.build_mtd_plan(date(2026, 12, 1), date(2026, 11, 27))
        for seg in ("equity", "derivatives", "commodities"):
            assert plan[seg] == (date(2026, 11, 1), date(2026, 12, 1))
        assert mod.chunk_by_calendar_month(*plan["equity"]) == [
            (date(2026, 11, 1), date(2026, 11, 30)),
            (date(2026, 12, 1), date(2026, 12, 1)),
        ]

    def test_marker_on_last_day_of_prior_month_needs_no_reanchor(self):
        plan = mod.build_mtd_plan(date(2026, 12, 1), date(2026, 11, 30))
        assert plan["equity"] == (date(2026, 12, 1), date(2026, 12, 1))

    def test_same_month_marker_unchanged(self):
        plan = mod.build_mtd_plan(date(2026, 12, 15), date(2026, 12, 11))
        assert plan["commodities"] == (date(2026, 12, 1), date(2026, 12, 15))

    def test_very_stale_marker_is_clipped_to_lookback(self, caplog):
        plan = mod.build_mtd_plan(date(2026, 12, 1), date(2026, 5, 1))
        start, end = plan["equity"]
        assert end == date(2026, 12, 1)
        assert start == date(2026, 9, 1)  # (Dec 1 - 70d) = Sep 22 -> month start

    def test_marker_never_set_uses_end_month(self):
        plan = mod.build_mtd_plan(date(2026, 12, 1), None)
        assert plan["equity"] == (date(2026, 12, 1), date(2026, 12, 1))


# --------------------------------------------------------------------------
# Narrowed runs never advance markers
# --------------------------------------------------------------------------
class TestRunIsPartialAndSince:
    def _args(self, **kw):
        base = dict(account=None, segment=None, ledger_only=False, since=None)
        base.update(kw)
        return types.SimpleNamespace(**base)

    @pytest.mark.parametrize("kw", [
        {"account": ["Z1"]}, {"segment": ["equity"]},
        {"ledger_only": True}, {"since": date(2026, 6, 1)},
    ])
    def test_narrowed_runs_are_partial(self, kw):
        assert mod._run_is_partial(self._args(**kw)) is True

    def test_unfiltered_run_is_not_partial(self):
        assert mod._run_is_partial(self._args()) is False

    def test_apply_since_clamps_and_drops(self):
        plan = {"equity": (date(2026, 4, 1), date(2026, 12, 15)),
                "derivatives": (date(2026, 4, 1), date(2026, 5, 10))}
        out = mod._apply_since(plan, date(2026, 6, 1))
        assert out == {"equity": (date(2026, 6, 1), date(2026, 12, 15))}
        assert mod._apply_since(plan, None) == plan

    def test_since_never_goes_before_backfill_start(self):
        out = mod._apply_since(mod.backfill_plan(date(2026, 12, 15)), date(2020, 1, 1))
        assert out["equity"][0] == mod._BACKFILL_START


class TestMainNarrowedRunLeavesMarkersAlone:
    def _patch(self, monkeypatch, outcome_ok=True):
        row = types.SimpleNamespace(account="ZAUDIT01")
        monkeypatch.setattr(mod, "load_active_kite_accounts", AsyncMock(return_value=[row]))
        monkeypatch.setattr(mod, "resolve_combined_sync_plan", AsyncMock(return_value={
            "plan": {"commodities": (date(2026, 12, 1), date(2026, 12, 15))},
            "expiry_plan": {}, "mtd_plan": {"commodities": (date(2026, 12, 1), date(2026, 12, 15))},
            "mtd_end": date(2026, 12, 15),
        }))
        monkeypatch.setattr(mod, "sync_account", AsyncMock(
            return_value=mod.SyncOutcome(account="Z1####", ok=outcome_ok)))
        monkeypatch.setattr(mod, "check_pnl_duplicates_and_gaps", AsyncMock())
        monkeypatch.setattr(mod, "_acquire_single_instance_lock", lambda *a, **k: True)
        adv = AsyncMock()
        monkeypatch.setattr(mod, "_advance_sync_mode_markers", adv)
        return adv

    @pytest.mark.asyncio
    async def test_segment_filtered_sync_does_not_advance(self, monkeypatch):
        adv = self._patch(monkeypatch)
        rc = await mod.main(["--mode", "sync", "--segment", "commodities"])
        assert rc == 0
        adv.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unfiltered_sync_advances(self, monkeypatch):
        adv = self._patch(monkeypatch)
        rc = await mod.main(["--mode", "sync"])
        assert rc == 0
        adv.assert_awaited_once()

    @pytest.mark.asyncio
    async def test_since_backfill_does_not_mark_or_reconcile(self, monkeypatch):
        self._patch(monkeypatch)
        marks = AsyncMock()
        monkeypatch.setattr(mod, "mark_synced_through", marks)
        monkeypatch.setattr(mod, "mark_mtd_synced_through", marks)
        recon = AsyncMock()
        monkeypatch.setattr(mod, "_run_reconciliation_and_alert", recon)
        rc = await mod.main(["--mode", "backfill", "--since", "2026-06-01"])
        assert rc == 0
        marks.assert_not_awaited()
        recon.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_second_instance_exits_75_without_scraping(self, monkeypatch):
        self._patch(monkeypatch)
        monkeypatch.setattr(mod, "_acquire_single_instance_lock", lambda *a, **k: False)
        sync = AsyncMock()
        monkeypatch.setattr(mod, "sync_account", sync)
        rc = await mod.main(["--mode", "sync"])
        assert rc == mod._EXIT_ALREADY_RUNNING == 75
        sync.assert_not_awaited()


class TestSingleInstanceLock:
    def test_held_lock_blocks_a_second_holder(self, tmp_path, monkeypatch):
        path = str(tmp_path / "k.lock")
        monkeypatch.setattr(mod, "_single_instance_fd", None)
        other = open(path, "a+")
        fcntl.flock(other, fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            assert mod._acquire_single_instance_lock(path) is False
        finally:
            other.close()
        assert mod._acquire_single_instance_lock(path) is True
        # idempotent within the process
        assert mod._acquire_single_instance_lock(path) is True
        mod._single_instance_fd.close()
        monkeypatch.setattr(mod, "_single_instance_fd", None)


# --------------------------------------------------------------------------
# Ledger: an empty pull never deletes stored rows
# --------------------------------------------------------------------------
class TestEmptyLedgerPullNeverDeletes:
    def _session(self, existing: int):
        session = AsyncMock()
        res = MagicMock()
        res.scalar.return_value = existing
        session.execute.return_value = res
        return session

    @pytest.mark.asyncio
    async def test_empty_pull_over_stored_rows_is_refused(self):
        session = self._session(12)
        n = await mod.ingest_ledger_rows(
            session, "Z1####", [], pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 30),
        )
        assert n == 0
        assert session.execute.await_count == 1  # the existence SELECT only
        session.commit.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_sentinel_only_pull_still_replaces(self):
        """A real flat month carries Opening/Closing sentinels: rows is
        non-empty, so the replace contract is unchanged."""
        session = AsyncMock()
        sentinel = {"particulars": "Opening Balance", "posting_date": "", "cost_center": "",
                    "voucher_type": "", "debit": "", "credit": "", "net_balance": "1.0"}
        await mod.ingest_ledger_rows(
            session, "Z1####", [sentinel], pull_start=date(2026, 11, 1), pull_end=date(2026, 11, 30),
        )
        session.commit.assert_awaited_once()


# --------------------------------------------------------------------------
# Dhan marker gating
# --------------------------------------------------------------------------
class TestDhanMarkerMayAdvance:
    def _args(self, **kw):
        base = dict(ledger_only=False, trades_only=False, account=None)
        base.update(kw)
        return types.SimpleNamespace(**base)

    def test_contiguous_full_run_advances(self):
        assert dmod._dhan_marker_may_advance(
            self._args(), 0, date(2026, 12, 15), date(2026, 12, 14)) is True

    def test_first_ever_run_from_default_start_advances(self):
        assert dmod._dhan_marker_may_advance(
            self._args(), 0, dmod._DEFAULT_BACKFILL_START, None) is True

    def test_account_filtered_run_never_advances(self):
        assert dmod._dhan_marker_may_advance(
            self._args(account=["DH1"]), 0, date(2026, 12, 15), date(2026, 12, 14)) is False

    def test_explicit_later_start_leaving_a_gap_never_advances(self):
        assert dmod._dhan_marker_may_advance(
            self._args(), 0, date(2026, 12, 15), date(2026, 12, 1)) is False

    def test_failed_run_never_advances(self):
        assert dmod._dhan_marker_may_advance(
            self._args(), 1, date(2026, 12, 15), date(2026, 12, 14)) is False

    @pytest.mark.asyncio
    async def test_main_never_regresses_marker(self, monkeypatch):
        row = types.SimpleNamespace(account="DHAUDIT1")
        monkeypatch.setattr(dmod, "load_active_dhan_accounts", AsyncMock(return_value=[row]))
        monkeypatch.setattr(dmod, "_register_all_active_dhan_masks", lambda r: None)
        monkeypatch.setattr(dmod, "load_dhan_last_synced_through",
                            AsyncMock(return_value=date(2026, 12, 14)))
        monkeypatch.setattr(dmod, "sync_account", AsyncMock(
            return_value=dmod.DhanSyncOutcome(account="D1####", ok=True)))
        monkeypatch.setattr(dmod, "_dhan_run_reconciliation", AsyncMock())
        mark = AsyncMock()
        monkeypatch.setattr(dmod, "mark_dhan_synced_through", mark)
        with patch("backend.brokers.connections.Connections") as conns:
            conns.return_value.rebuild_from_db = AsyncMock()
            # explicit end in the past: new marker (Dec 9) < stored (Dec 14)
            rc = await dmod.main(["--end", "2026-12-10"])
        assert rc == 0
        mark.assert_not_awaited()


# --------------------------------------------------------------------------
# Cycle: restart resume predicate, staleness watchdog, done marker
# --------------------------------------------------------------------------
class TestRestartResumePredicate:
    T = dtime(5, 30)

    def _now(self, h=9, m=0):
        return datetime(2026, 12, 16, h, m)

    def test_interrupted_cycle_resumes(self):
        from backend.api import background as bg
        assert bg._pnl_sync_needs_resume(
            self._now(), date(2026, 12, 16), date(2026, 12, 15), self.T) is True

    def test_finished_today_does_not_resume(self):
        from backend.api import background as bg
        assert bg._pnl_sync_needs_resume(
            self._now(), date(2026, 12, 16), date(2026, 12, 16), self.T) is False

    def test_no_cycle_marker_ever_does_not_resume(self):
        from backend.api import background as bg
        assert bg._pnl_sync_needs_resume(
            self._now(), date(2026, 12, 16), None, self.T) is False

    def test_wakeup_not_yet_run_defers_to_hr_catchup(self):
        from backend.api import background as bg
        assert bg._pnl_sync_needs_resume(
            self._now(), date(2026, 12, 15), date(2026, 12, 15), self.T) is False

    def test_before_target_time_does_not_resume(self):
        from backend.api import background as bg
        assert bg._pnl_sync_needs_resume(
            self._now(4, 0), date(2026, 12, 16), date(2026, 12, 15), self.T) is False

    @pytest.mark.asyncio
    async def test_resume_hook_spawns_only_when_needed(self):
        from backend.api import background as bg
        with patch("backend.shared.helpers.settings.get_string", return_value="2026-12-15"), \
             patch.object(bg, "_spawn_daily_pnl_sync") as spawn:
            assert await bg._pnl_sync_resume_after_restart(
                self._now(), date(2026, 12, 16), self.T) is True
            spawn.assert_called_once()
        with patch("backend.shared.helpers.settings.get_string", return_value="2026-12-16"), \
             patch.object(bg, "_spawn_daily_pnl_sync") as spawn:
            assert await bg._pnl_sync_resume_after_restart(
                self._now(), date(2026, 12, 16), self.T) is False
            spawn.assert_not_called()


class TestStalenessWatchdog:
    async def _run(self, synced, expected, caplog):
        from backend.api import background as bg
        sess = MagicMock()
        sess.__aenter__ = AsyncMock(return_value=sess)
        sess.__aexit__ = AsyncMock(return_value=False)
        with patch("backend.api.database.async_session", return_value=sess), \
             patch("backend.api.algo.entry_baseline_reconcile._tr_read_mtd_synced_through",
                   AsyncMock(return_value=synced)), \
             patch("backend.api.routes.brokers._last_completed_trading_session_date",
                   AsyncMock(return_value=expected)):
            with patch.object(bg.logger, "critical") as crit:
                await bg._check_pnl_sync_staleness()
        return [c for c in crit.call_args_list
                if c.kwargs.get("extra", {}).get("alert_event") == "pnl_sync_stale"]

    @pytest.mark.asyncio
    async def test_eight_day_stall_alerts(self, caplog):
        recs = await self._run(date(2026, 12, 3), date(2026, 12, 11), caplog)
        assert len(recs) == 1

    @pytest.mark.asyncio
    async def test_single_missed_morning_is_quiet(self, caplog):
        assert await self._run(date(2026, 12, 11), date(2026, 12, 14), caplog) == []

    @pytest.mark.asyncio
    async def test_weekend_is_not_lag(self, caplog):
        assert await self._run(date(2026, 12, 11), date(2026, 12, 11), caplog) == []

    def test_weekdays_after(self):
        from backend.api import background as bg
        assert bg._weekdays_after(date(2026, 12, 11), date(2026, 12, 14)) == 1
        assert bg._weekdays_after(date(2026, 12, 3), date(2026, 12, 11)) == 6
        assert bg._weekdays_after(date(2026, 12, 14), date(2026, 12, 14)) == 0

    @pytest.mark.asyncio
    async def test_missing_marker_is_quiet(self, caplog):
        assert await self._run(None, date(2026, 12, 14), caplog) == []


class TestCycleWritesDoneMarker:
    @pytest.mark.asyncio
    async def test_finish_checks_staleness_then_writes_marker(self):
        from backend.api import background as bg
        with patch.object(bg, "_check_pnl_sync_staleness", AsyncMock()) as chk, \
             patch("backend.shared.helpers.settings.set_string", AsyncMock()) as setter:
            await bg._pnl_sync_finish(date(2026, 12, 16))
        chk.assert_awaited_once()
        assert setter.await_args.args[:2] == (bg._PNL_SYNC_CYCLE_MARKER_KEY, "2026-12-16")

    @pytest.mark.asyncio
    async def test_every_cycle_exit_calls_finish(self):
        from backend.api import background as bg

        async def ok(label, argv, *, root, timeout_s=None):
            return True

        async def bad(label, argv, *, root, timeout_s=None):
            return "dhan" in label  # kite always fails

        for step, expect in ((ok, 1), (bad, 1)):
            with patch.object(bg, "_run_pnl_sync_step", step), \
                 patch("backend.api.algo.entry_baseline_reconcile.run_entry_baseline_reconciliation",
                       AsyncMock()), \
                 patch.object(bg, "_check_tradebook_month_coverage_gap", AsyncMock()), \
                 patch.object(bg.asyncio, "sleep", AsyncMock()), \
                 patch.object(bg, "_pnl_sync_finish", AsyncMock()) as fin:
                await bg._daily_pnl_sync_cycle()
            assert fin.await_count == expect

    @pytest.mark.asyncio
    async def test_cancel_leaves_marker_unwritten(self):
        """A shutdown CancelledError mid-retry must not mark the cycle done."""
        import asyncio
        from backend.api import background as bg

        async def bad(label, argv, *, root, timeout_s=None):
            return "dhan" in label

        async def cancel(*_a, **_k):
            raise asyncio.CancelledError()

        with patch.object(bg, "_run_pnl_sync_step", bad), \
             patch("backend.api.algo.entry_baseline_reconcile.run_entry_baseline_reconciliation",
                   AsyncMock()), \
             patch.object(bg, "_check_tradebook_month_coverage_gap", AsyncMock()), \
             patch.object(bg.asyncio, "sleep", cancel), \
             patch.object(bg, "_pnl_sync_finish", AsyncMock()) as fin:
            with pytest.raises(asyncio.CancelledError):
                await bg._daily_pnl_sync_cycle()
        fin.assert_not_awaited()


class TestGapAlertCarriesSinceHint:
    def test_message_has_since_flag(self, caplog):
        from backend.api import background as bg
        with patch.object(bg.logger, "critical") as crit:
            bg._pnl_gap_alert_one("ZG####", "commodities", [(2026, 6), (2026, 7)])
        msg = crit.call_args.kwargs["extra"]["body"]
        assert "--since 2026-06-01" in msg and "--segment commodities" in msg
