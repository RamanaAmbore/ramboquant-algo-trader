"""#82: the F&O exchange default is `exch_or_default` (shared/exchanges.py), never an
inline `or "NFO"`."""
import io
import tokenize
from pathlib import Path

API = Path(__file__).resolve().parents[1] / "api"


def _inline_defaults(source: str) -> list:
    toks = [t for t in tokenize.generate_tokens(io.StringIO(source).readline)
            if t.type not in (tokenize.COMMENT, tokenize.NL)]
    return [b.start[0] for a, b in zip(toks, toks[1:])
            if a.string == "or" and b.string in ('"NFO"', "'NFO'")]


# Files at their size ceiling, where the import would grow them. Counts only go down.
LEFT = {"algo/actions.py": 1, "algo/actions_paper.py": 3, "algo/sim/driver.py": 1}


def test_no_inline_nfo_default_under_api():
    found = {p.relative_to(API).as_posix(): len(lines) for p in sorted(API.rglob("*.py"))
             if (lines := _inline_defaults(p.read_text()))}
    assert found == LEFT, "use backend.shared.exchanges.exch_or_default (or shrink LEFT)"


def test_the_scan_sees_code_but_not_text():
    assert _inline_defaults('x = y or "NFO"\n') == [1]
    assert _inline_defaults('"""a or "NFO" """\n# y or "NFO"\n') == []
