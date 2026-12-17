"""Evidence check for the About page's "What's new" strip: every entry's `ref`
must be a real commit in this repository (so each claim can be `git show`n)."""
import re
import subprocess
from pathlib import Path

_ROOT = Path(__file__).resolve().parent.parent.parent
_SRC = (_ROOT / "frontend" / "src" / "lib" / "data" / "whatsNew.js").read_text()


def test_every_whats_new_ref_is_a_real_commit():
    refs = re.findall(r"ref:\s*'([0-9a-f]{7,40})'", _SRC)
    assert 4 <= len(refs) <= 6
    for ref in refs:
        out = subprocess.run(
            ["git", "cat-file", "-t", ref], cwd=_ROOT, capture_output=True, text=True,
        )
        assert out.stdout.strip() == "commit", f"whatsNew ref {ref} is not a commit: {out.stderr}"
