"""#101: the call-site literal tier of the settings default chain.

For a seeded key the chain is DB row -> flat/nested YAML -> call-site literal.
The seed row is the SSOT default; a call-site literal that DIFFERS from it is
silent drift (DB-less boot and a missing row would read the literal, the UI
would show the seed). This test enforces:
  * zero call-site literals that disagree with the seed default, and
  * the count of call-site literals that merely repeat the seed default is
    per-file and may only shrink (`settings_callsite_defaults_allowlist.json`;
    regenerate with UPDATE_SETTINGS_CALLSITE_ALLOWLIST=1 only after REMOVING
    duplicates).
"""
import ast
import json
import os
import re
from pathlib import Path

from backend.shared.helpers.settings import SEEDS

ROOT = Path(__file__).resolve().parents[2]
ALLOW = Path(__file__).with_name("settings_callsite_defaults_allowlist.json")
_PAT = re.compile(r"(?<![A-Za-z])_{0,2}get_(?:int|float|bool|string)\(\s*[\"']([\w.]+)[\"']\s*,\s*([^,()]+?)\s*\)")


def scan(sources=None):
    seed = {t[1]: t[3] for t in SEEDS}
    dup, mismatch = {}, []
    files = sources if sources is not None else {
        str(p.relative_to(ROOT)): p.read_text(errors="replace")
        for p in (ROOT / "backend").rglob("*.py")
        if "/tests/" not in str(p) and "__pycache__" not in str(p)
    }
    for rel, src in files.items():
        for i, line in enumerate(src.splitlines(), 1):
            if line.lstrip().startswith("#"):
                continue
            for m in _PAT.finditer(line):
                key, lit = m.group(1), m.group(2)
                if key not in seed:
                    continue
                try:
                    v = ast.literal_eval(lit)
                except Exception:
                    continue
                if v == seed[key] and type(v) is type(seed[key]):
                    dup[rel] = dup.get(rel, 0) + 1
                else:
                    mismatch.append((rel, i, key, v, seed[key]))
    return dup, mismatch


def _allow():
    return json.loads(ALLOW.read_text()) if ALLOW.exists() else {}


if os.environ.get("UPDATE_SETTINGS_CALLSITE_ALLOWLIST") == "1":
    cur, old = scan()[0], _allow()
    ALLOW.write_text(json.dumps({k: (min(v, old[k]) if old and k in old else v) for k, v in cur.items()
                                 if not old or k in old}, indent=2, sort_keys=True) + "\n")


def test_no_call_site_literal_disagrees_with_the_seed_default():
    _, mismatch = scan()
    assert mismatch == [], f"call-site default drifted from the seed row: {mismatch}"


def test_duplicate_call_site_defaults_only_shrink():
    allow = _allow()
    bad = {k: f"{v} > {allow.get(k, 0)}" for k, v in scan()[0].items() if v > allow.get(k, 0)}
    assert not bad, f"new call-site literal default for a seeded key (read the seed instead): {bad}"


def test_scanner_flags_drift_and_counts_duplicates():
    key = next(t[1] for t in SEEDS if t[2] == "int")
    seedv = next(t[3] for t in SEEDS if t[1] == key)
    dup, mis = scan({"x.py": f'a = get_int("{key}", {seedv})\nb = _get_int("{key}", {seedv + 1})\n'})
    assert dup == {"x.py": 1} and len(mis) == 1 and mis[0][2] == key


def test_seed_default_reads_the_seed_row_and_visitor_sites_use_it(monkeypatch):
    from backend.shared.helpers import settings as S
    assert S.seed_default("visitors.ignore_companies") == "Hostinger"
    import pytest
    with pytest.raises(KeyError):
        S.seed_default("no.such.key")
    monkeypatch.delitem(S._CACHE, "visitors.ignore_ips", raising=False)
    from backend.scripts.visitor_report import _parse_ignore_ips_setting, _parse_ignore_companies_setting
    assert "69.62.78.136" in _parse_ignore_ips_setting()
    assert _parse_ignore_companies_setting() == ["hostinger"]
