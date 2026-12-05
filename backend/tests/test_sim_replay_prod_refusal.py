"""
Sprint 7 (D6) — sim and replay are refused on prod IN CODE, before the
capability flag (`is_enabled("simulator"|"replay")`) is even consulted.

Rationale (see CLAUDE.md / backend/api/algo/sim/driver.py:assert_enabled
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
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from unittest.mock import patch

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

    def test_prod_raises_regardless_of_capability_flag_true(self):
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=True) as mock_enabled:
            with pytest.raises(RuntimeError, match="prod-disabled"):
                drv.start(symbols=["NIFTY"], date_from=None, date_to=None)
        mock_enabled.assert_not_called()
        # Must never have flipped `active` on the refused attempt.
        assert drv.active is False

    def test_prod_raises_regardless_of_capability_flag_false(self):
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=True), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=False) as mock_enabled:
            with pytest.raises(RuntimeError, match="prod-disabled"):
                drv.start(symbols=["NIFTY"], date_from=None, date_to=None)
        mock_enabled.assert_not_called()

    def test_dev_enabled_false_raises_original_disabled_message(self):
        """Regression: dev's pre-existing disabled-message raise is
        unchanged when the capability flag is off."""
        from backend.api.algo.replay.driver import ReplayDriver

        drv = ReplayDriver()
        with patch("backend.shared.helpers.utils.is_prod_branch", return_value=False), \
             patch("backend.shared.helpers.utils.is_enabled", return_value=False), \
             patch("backend.shared.helpers.utils.resolved_deploy_branch", return_value="workshop"):
            with pytest.raises(RuntimeError, match="Replay is disabled"):
                drv.start(symbols=["NIFTY"], date_from=None, date_to=None)

    def test_dev_enabled_true_proceeds_past_the_gate(self):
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
                drv.start(symbols=["NIFTY"], date_from=None, date_to=None)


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
