"""
Tests for the 2026-12-06 deploy.sh PREV_HEAD re-exec fix (D15).

Live incident this closes: a push that included both webhook/deploy.sh
and dozens of real backend/*.py files deployed as "fe-only" with zero
service restart. D4's own re-exec mechanism (`exec bash
"$APP_ROOT/webhook/deploy.sh" ...`, used whenever deploy.sh itself
changed in the push) replaces the running process but NOT its
environment-free state — the re-exec'd process computed its own fresh
`PREV_HEAD=$(git rev-parse HEAD)`, which by then was already the NEW
HEAD (the first invocation's `git reset --hard` had already landed it).
`CHANGED=$(git diff --name-only "$PREV_HEAD" HEAD)` was therefore always
empty on the re-exec'd hop, so BACKEND_TOUCHED/CONN_TOUCHED/DEPS_CHANGED
were always false whenever deploy.sh changed alongside real code — the
git checkout was correct, but the running service never restarted to
load it.

Fix: RAMBOQ_DEPLOY_PREV_HEAD carries the TRUE original PREV_HEAD through
the re-exec via the environment (which `exec` DOES preserve), and a
`-z "$RAMBOQ_DEPLOY_PREV_HEAD"` guard on the re-exec condition prevents
an infinite loop (the second hop's own CHANGED, now correctly computed,
would otherwise still show deploy.sh as changed relative to the true
original PREV_HEAD, re-triggering the same branch forever).

Two parts, matching this repo's own established convention for testing
deploy.sh (see test_deploy_script_conn_touched.py): a static source
check for the fix's shape, and a live subprocess reproduction of the
REAL bash parameter-expansion/control-flow logic extracted from the
file, not a Python reimplementation that could silently drift.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

DEPLOY_SH = Path(__file__).resolve().parents[2] / "webhook" / "deploy.sh"


class TestPrevHeadReexecStaticShape:
    @property
    def src(self) -> str:
        return DEPLOY_SH.read_text()

    def test_prev_head_prefers_inherited_env_var(self):
        assert (
            'PREV_HEAD="${RAMBOQ_DEPLOY_PREV_HEAD:-$(git rev-parse HEAD)}"'
            in self.src
        ), (
            "PREV_HEAD must prefer an inherited RAMBOQ_DEPLOY_PREV_HEAD "
            "(set only on a re-exec hop) over a fresh git rev-parse, or "
            "the re-exec'd process computes CHANGED against its own "
            "already-updated HEAD and sees an empty diff"
        )

    def test_reexec_guarded_against_infinite_loop(self):
        assert (
            'if [ -z "$RAMBOQ_DEPLOY_PREV_HEAD" ] && echo "$CHANGED" | '
            'grep -q "^webhook/deploy.sh$"; then'
            in self.src
        ), (
            "the re-exec branch must be guarded on RAMBOQ_DEPLOY_PREV_HEAD "
            "being UNSET — otherwise a correctly-computed CHANGED on the "
            "second hop (which legitimately still shows deploy.sh changed "
            "relative to the true original PREV_HEAD) re-triggers the same "
            "exec branch forever"
        )

    def test_prev_head_exported_before_exec(self):
        # The export must happen BEFORE the exec call, and must carry the
        # value PREV_HEAD was assigned on THIS hop (the true original on
        # a fresh run, or whatever it inherited on an already-re-exec'd
        # run — either way, `exec` never changes PREV_HEAD again after
        # this point, so re-exporting it is always a correct pass-through).
        m = re.search(
            r'export RAMBOQ_DEPLOY_PREV_HEAD="\$PREV_HEAD"\s*\n\s*exec bash',
            self.src,
        )
        assert m, (
            "RAMBOQ_DEPLOY_PREV_HEAD must be exported with PREV_HEAD's "
            "current value immediately before the exec call"
        )


class TestPrevHeadReexecLiveReproduction:
    """Runs the REAL bash parameter-expansion line extracted from
    deploy.sh in a subprocess, under different environment states, to
    prove the actual shell behavior — not a Python reimplementation."""

    def _extract_prev_head_line(self) -> str:
        src = DEPLOY_SH.read_text()
        m = re.search(
            r'PREV_HEAD="\$\{RAMBOQ_DEPLOY_PREV_HEAD:-\$\([^)]+\)\}"',
            src,
        )
        assert m, "could not extract the PREV_HEAD assignment line from deploy.sh"
        return m.group(0)

    def _run_with_env(self, env_extra: dict[str, str]) -> str:
        line = self._extract_prev_head_line()
        # `git rev-parse HEAD` needs a real repo; stub it with a sentinel
        # so the test isolates the parameter-expansion logic itself,
        # exactly like the CONN_TOUCHED test isolates its own grep call
        # rather than depending on a real deploy environment.
        script = (
            "git() { "
            '  if [ "$1" = "rev-parse" ]; then echo FRESH_HEAD_SENTINEL; fi; '
            "}\n"
            f"{line}\n"
            'echo "$PREV_HEAD"\n'
        )
        result = subprocess.run(
            ["bash", "-c", script],
            capture_output=True, text=True,
            env={**env_extra},
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    def test_no_inherited_value_falls_through_to_fresh_head(self):
        """A normal, non-re-exec'd run: RAMBOQ_DEPLOY_PREV_HEAD is unset,
        so PREV_HEAD must come from the fresh `git rev-parse HEAD` call —
        the original, pre-fix behavior, unchanged for a push that never
        touches deploy.sh itself."""
        out = self._run_with_env({})
        assert out == "FRESH_HEAD_SENTINEL"

    def test_inherited_value_wins_over_fresh_head(self):
        """The re-exec'd hop: RAMBOQ_DEPLOY_PREV_HEAD is set to the TRUE
        original commit — this must be used verbatim, never overwritten
        by a fresh git rev-parse (which would read the already-updated
        HEAD and reproduce the original bug)."""
        out = self._run_with_env({"RAMBOQ_DEPLOY_PREV_HEAD": "true_original_sha"})
        assert out == "true_original_sha"

    def test_empty_string_env_var_is_treated_as_unset(self):
        """Bash's ${VAR:-default} treats an empty string the same as
        unset — confirms this isn't accidentally relying on ${VAR-default}
        (which would NOT fall through for an explicitly-empty value)."""
        out = self._run_with_env({"RAMBOQ_DEPLOY_PREV_HEAD": ""})
        assert out == "FRESH_HEAD_SENTINEL"


class TestReexecGuardLiveReproduction:
    """Reproduces the actual `[ -z ... ] && echo ... | grep -q ...`
    guard condition from deploy.sh against sample states."""

    def _extract_guard_condition(self) -> str:
        src = DEPLOY_SH.read_text()
        m = re.search(
            r'if (\[ -z "\$RAMBOQ_DEPLOY_PREV_HEAD" \] && echo "\$CHANGED" '
            r'\| grep -q "\^webhook/deploy\.sh\$"); then',
            src,
        )
        assert m, "could not extract the re-exec guard condition from deploy.sh"
        return m.group(1)

    def _guard_fires(self, *, prev_head_env: str | None, changed: str) -> bool:
        cond = self._extract_guard_condition()
        env = {} if prev_head_env is None else {"RAMBOQ_DEPLOY_PREV_HEAD": prev_head_env}
        script = f'CHANGED="{changed}"\nif {cond}; then echo YES; else echo NO; fi\n'
        result = subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, env=env,
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip() == "YES"

    def test_fresh_run_with_deploy_sh_changed_fires_the_reexec(self):
        assert self._guard_fires(prev_head_env=None, changed="webhook/deploy.sh\nbackend/api/rbac.py")

    def test_already_reexeced_run_never_fires_again(self):
        """The exact infinite-loop guard: even though CHANGED still
        legitimately shows deploy.sh changed (correctly, relative to the
        true original PREV_HEAD), a hop that already re-exec'd once must
        not do it again."""
        assert not self._guard_fires(
            prev_head_env="true_original_sha",
            changed="webhook/deploy.sh\nbackend/api/rbac.py",
        )

    def test_fresh_run_without_deploy_sh_change_never_fires(self):
        assert not self._guard_fires(prev_head_env=None, changed="backend/api/rbac.py")
