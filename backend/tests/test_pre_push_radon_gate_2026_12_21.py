"""tools/hooks/pre-push runs the radon complexity gate on changed backend files (2026-12-21).

Before this, only /dprod, /refact and the weekly hygiene command ran radon, so a plain `git push` of a
backend change skipped the documented 'blocks push if D/E/F' gate. Source-scan test plus a real run of the
hook's radon invocation against a synthetic D-grade file."""
import subprocess
import sys
import textwrap
from pathlib import Path

HOOK = Path(__file__).resolve().parents[2] / "tools" / "hooks" / "pre-push"


def _src() -> str:
    return HOOK.read_text(encoding="utf-8")


def test_hook_runs_radon_on_changed_backend_py_only():
    src = _src()
    assert "radon cc" in src and "-s -n D" in src
    assert "^backend/.*\\.py$" in src
    # inside the hygiene block (so RAMBOQ_SKIP_HYGIENE_GATE is the one documented bypass)
    assert src.index("radon cc") > src.index("Hygiene ratchets")
    assert src.index("radon cc") < src.index("BLOCKED by hygiene ratchets")


def test_hook_failure_sets_fail_flag_and_names_the_gate():
    src = _src()
    seg = src[src.index("Complexity gate"):src.index("BLOCKED by hygiene ratchets")]
    assert "fail=1" in seg
    assert "complexity gate FAILED" in seg


def test_radon_flags_a_synthetic_d_grade_function(tmp_path):
    # 25+ independent branches -> grade D or worse; the hook treats any output as failure.
    body = "\n".join(f"    if x == {i}:\n        return {i}" for i in range(30))
    f = tmp_path / "big.py"
    f.write_text(f"def f(x):\n{body}\n    return -1\n", encoding="utf-8")
    out = subprocess.run([sys.executable, "-m", "radon", "cc", str(f), "-s", "-n", "D"],
                         capture_output=True, text=True).stdout
    assert "f" in out and out.strip(), out


def test_radon_is_silent_for_a_simple_function(tmp_path):
    f = tmp_path / "ok.py"
    f.write_text(textwrap.dedent("""
        def f(x):
            return x + 1
    """), encoding="utf-8")
    out = subprocess.run([sys.executable, "-m", "radon", "cc", str(f), "-s", "-n", "D"],
                         capture_output=True, text=True).stdout
    assert out.strip() == ""
