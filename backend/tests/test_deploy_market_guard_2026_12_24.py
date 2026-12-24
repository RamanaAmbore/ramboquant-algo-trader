"""GAP-16: market-hours guard for webhook/deploy.sh (warn always, defer only on flag)."""
from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _guard():
    spec = importlib.util.spec_from_file_location("deploy_market_guard", ROOT / "scripts" / "deploy_market_guard.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_open_exchanges_lists_open_and_survives_a_failing_probe():
    g = _guard()

    def probe(ex):
        if ex == "NCO":
            raise RuntimeError("boom")
        return ex in ("NSE", "MCX")

    assert g.open_exchanges(probe) == ["NSE", "MCX"]
    assert g.open_exchanges(lambda ex: False) == []
    assert g.OPEN_EXIT == 10


def test_main_fails_open_when_schedule_unreadable(monkeypatch, capsys):
    g = _guard()
    import backend.api.helpers.exchange_clock as ec

    async def boom():
        raise RuntimeError("db down")

    monkeypatch.setattr(ec, "refresh", boom)
    assert g.main() == 0
    assert "assuming closed" in capsys.readouterr().out


def test_main_reports_open_segments(monkeypatch, capsys):
    g = _guard()
    import backend.api.helpers.exchange_clock as ec

    async def ok():
        return None

    monkeypatch.setattr(ec, "refresh", ok)
    monkeypatch.setattr(ec, "is_exchange_open", lambda ex: ex == "MCX")
    assert g.main() == g.OPEN_EXIT
    assert "MCX" in capsys.readouterr().out


def test_deploy_sh_wires_the_guard_flag_gated_and_parses():
    src = (ROOT / "webhook" / "deploy.sh").read_text()
    assert "deploy_market_guard.py" in src
    assert 'DEPLOY_DEFER_IN_MARKET_HOURS:-0}" = "1"' in src      # defer is opt-in
    assert subprocess.run(["bash", "-n", str(ROOT / "webhook" / "deploy.sh")]).returncode == 0
