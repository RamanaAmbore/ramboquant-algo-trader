"""Compact Kite sync-completed alert pins (moved out of the size-capped main test file)."""

from __future__ import annotations

from datetime import date

import pytest

from scripts import kite_console_pnl_sync as mod


class TestCompactSyncCompletedAlert:
    """2026-12-20: the Kite sync alert is a short completion notice naming
    what ran (P&L, tradebook, ledger), not a per-group dump."""

    def _summary(self):
        groups = {("Z1####", "GOLD", date(2026, 12, 25)): {
            "ground_truth_pnl": 5.0, "daily_book_pnl": 1.0, "delta": 4.0, "status": "disagree"}}
        return {"groups": groups, "groups_compared": 1, "missing_count": 0, "disagree_count": 1}

    def test_reports_switches_to_compact_notice(self):
        title, body, extra = mod._build_reconciliation_alert(
            self._summary(), reports=("P&L", "tradebook", "ledger"))
        assert title == "Kite Console sync completed (P&L, tradebook, ledger)"
        assert "1 group(s)" in body and "GOLD" not in body and "\n" not in body
        assert extra["groups"][0]["symbol_root"] == "GOLD"  # full detail kept

    def test_default_format_unchanged(self):
        title, body, _ = mod._build_reconciliation_alert(self._summary())
        assert "disagree" in title and "GOLD" in body

    @pytest.mark.asyncio
    async def test_run_reconciliation_passes_reports(self, monkeypatch):
        async def _recon():
            return {**self._summary(), "discrepancy_count": 1}
        seen = {}
        async def _alert(summary, **kw):
            seen.update(kw)
        monkeypatch.setattr(mod, "reconcile_against_daily_book", _recon)
        monkeypatch.setattr(mod, "alert_pnl_reconciliation_disagreement", _alert)
        await mod._run_reconciliation_and_alert()
        assert seen["reports"] == ("P&L", "tradebook", "ledger")
