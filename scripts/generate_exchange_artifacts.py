"""Generates the frontend/grammar mirrors of the canonical exchange registry
(`backend/shared/exchanges.py`).

WHY A GENERATED ARTIFACT, NOT A RUNTIME FETCH — per
`docs/audits/BACKLOG_COUNTRY_CODE_EXCHANGE.md` §4 Q7: the Console command
grammar (`frontend/src/lib/command/grammars/agents.js`) needs synchronous
availability at parse time, which rules out an async API call. This script
is the one place that mirrors the Python registry into two generated
targets:

  1. `frontend/src/lib/generated/exchanges.json` — plain JSON, consumed by
     the frontend's exchange-select surfaces (Console grammar, SymbolPanel's
     exchange filter, the admin settings `GATE_EXCHANGES` list).
  2. `backend/config/grammars/agent_grammar.yaml` — the `exchange` enum
     block inside the `place_order`/`order`/`close_position` action
     tokens' own `params_schema` (three byte-identical occurrences,
     confirmed via grep before writing this script). Deliberately does
     NOT touch `expiry_auto_close`'s own separate, narrower `[NFO, MCX]`
     enum — that one is ExpiryEngine's own two supported exchanges, a
     different concept from "which exchange can this order route to."

SURGICAL YAML EDIT, NEVER A FULL PARSE+DUMP — a `yaml.safe_load()` /
`yaml.dump()` round-trip would reformat every comment and key ordering in
a 1000+-line hand-authored file. `render_grammar_yaml()` matches the
block via an ANCHORED REGEX (the `exchange:`/`type: enum`/`enum:` header,
one-or-more `- CODE` lines, then `required: false`/`default: NFO`),
replacing the matched `- CODE` list with the registry's current content —
never a hardcoded literal of today's 8-exchange list. This means a FUTURE
registry change (a 9th exchange added) regenerates cleanly with no
generator-code edit needed; only the `default: NFO` tail is what
distinguishes this block from `expiry_auto_close`'s own separate, narrower
`[NFO, MCX]` enum (which has no `default:` line at all — it goes straight
from `required: false` to its own `description:`), so that one is never
matched. Raises loudly if the match count has drifted (found a different
count than `_EXPECTED_BLOCK_COUNT`) rather than silently no-op'ing or
guessing.

Every rendering function below is PURE (string in, string out, no I/O) so
`backend/tests/test_exchange_artifacts_drift.py` can diff the expected
output against the committed files entirely in memory — no subprocess, no
temp-directory round-trip needed for the test itself (this script's own
`--check` mode does the equivalent for a human/CI run from the shell).

Usage:
    venv/bin/python -m scripts.generate_exchange_artifacts          # write
    venv/bin/python -m scripts.generate_exchange_artifacts --check  # dry-run
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from backend.shared.exchanges import ALL_EXCHANGES, COMMODITY_EXCHANGES, FO_EXCHANGES  # noqa: E402

EXCHANGES_JSON_PATH = _REPO_ROOT / "frontend" / "src" / "lib" / "generated" / "exchanges.json"
GRAMMAR_YAML_PATH = _REPO_ROOT / "backend" / "config" / "grammars" / "agent_grammar.yaml"

# Matches the `exchange` enum block inside `place_order`/`order`/
# `close_position`'s own `params_schema` — confirmed via
# `grep -n '^      - NSE$' agent_grammar.yaml` to occur exactly 3 times,
# all byte-identical, before this script was first written. The trailing
# `default: NFO` anchor is what EXCLUDES `expiry_auto_close`'s own
# separate, narrower `[NFO, MCX]` enum, which has no `default:` line at
# all (it goes straight from `required: false` to its own
# `description:`) — see this module's own docstring. The `- [A-Z]+` list
# itself is NOT hardcoded to today's 8 codes, so a future registry change
# (a 9th exchange) is picked up with no edit to this pattern.
_EXCHANGE_ENUM_BLOCK_RE = re.compile(
    r"    exchange:\n"
    r"      type: enum\n"
    r"      enum:\n"
    r"(?:      - [A-Z]+\n)+"
    r"      required: false\n"
    r"      default: NFO\n"
)

# How many times `_EXCHANGE_ENUM_BLOCK_RE` must match before this script
# will touch the file — a safety rail against a silent no-op (0 found) or
# an unintentionally broad replace (a drifted count).
_EXPECTED_BLOCK_COUNT = 3


def render_exchanges_json() -> str:
    """Pure: the exact JSON text for `exchanges.json`. Fixed key order
    (`all_exchanges`, `fo_exchanges`, `commodity_exchanges`) and a trailing
    newline, so every regeneration from an unchanged registry produces a
    byte-identical file — required for the drift test below to be
    meaningful at all."""
    payload = {
        "all_exchanges": list(ALL_EXCHANGES),
        "fo_exchanges": list(FO_EXCHANGES),
        "commodity_exchanges": list(COMMODITY_EXCHANGES),
    }
    return json.dumps(payload, indent=2) + "\n"


def render_exchange_enum_block() -> str:
    """Pure: the replacement YAML block — same indentation/shape as
    `_OLD_EXCHANGE_ENUM_BLOCK`, with the full `ALL_EXCHANGES` list in the
    registry's own canonical order."""
    lines = ["    exchange:", "      type: enum", "      enum:"]
    lines += [f"      - {code}" for code in ALL_EXCHANGES]
    lines += ["      required: false", "      default: NFO"]
    return "\n".join(lines) + "\n"


def render_grammar_yaml(current_text: str) -> str:
    """Pure: applies the exchange-enum replacement to `current_text` (the
    full file content) via `_EXCHANGE_ENUM_BLOCK_RE`, returning the new
    full file content.

    Naturally idempotent — the regex matches the block by its STRUCTURE
    (header + any number of `- CODE` lines + the `default: NFO` tail),
    not by a hardcoded list of codes, so re-running this on an
    already-migrated file matches the SAME 3 blocks again and replaces
    them with the identical content, producing byte-identical output. A
    repeated run (e.g. this script's own `--check` mode, run after a
    prior successful write) therefore never needs a separate "already
    migrated" short-circuit, and a FUTURE registry change (a 9th exchange
    added to `backend/shared/exchanges.py`) regenerates cleanly with no
    edit to this function or its regex.

    Raises `RuntimeError` — never silently no-ops or over-matches — when
    the pattern doesn't match exactly `_EXPECTED_BLOCK_COUNT` times, since
    that means the YAML's own shape has drifted in some way this pattern
    doesn't anticipate (e.g. a 4th action token gained its own `exchange`
    enum, or one of the three was hand-edited to a different shape) and a
    human needs to look before this generator can safely touch the file."""
    count = len(_EXCHANGE_ENUM_BLOCK_RE.findall(current_text))
    if count != _EXPECTED_BLOCK_COUNT:
        raise RuntimeError(
            f"expected {_EXPECTED_BLOCK_COUNT} occurrence(s) of the exchange "
            f"enum block in agent_grammar.yaml, found {count} -- the YAML's "
            "own shape has drifted; inspect before regenerating, don't force it"
        )
    new_block = render_exchange_enum_block()
    return _EXCHANGE_ENUM_BLOCK_RE.sub(lambda _m: new_block, current_text)


def _diff_one(path: Path, expected: str, label: str) -> bool:
    """Returns True when `path`'s committed content already matches
    `expected`. Prints a one-line notice (not an exception) on drift —
    the caller decides what to do with a False return."""
    actual = path.read_text() if path.exists() else None
    if actual != expected:
        print(f"[DRIFT] {label} ({path}) is stale relative to the registry", file=sys.stderr)
        return False
    return True


def main(argv: "list[str] | None" = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check", action="store_true",
        help="Dry-run: print and exit nonzero if the committed artifacts are "
             "stale relative to the registry. Writes nothing.",
    )
    args = parser.parse_args(argv)

    json_text = render_exchanges_json()
    yaml_text = render_grammar_yaml(GRAMMAR_YAML_PATH.read_text())

    if args.check:
        json_ok = _diff_one(EXCHANGES_JSON_PATH, json_text, "exchanges.json")
        yaml_ok = _diff_one(GRAMMAR_YAML_PATH, yaml_text, "agent_grammar.yaml exchange enum")
        return 0 if (json_ok and yaml_ok) else 1

    EXCHANGES_JSON_PATH.parent.mkdir(parents=True, exist_ok=True)
    EXCHANGES_JSON_PATH.write_text(json_text)
    GRAMMAR_YAML_PATH.write_text(yaml_text)
    print(f"wrote {EXCHANGES_JSON_PATH}")
    print(f"wrote {GRAMMAR_YAML_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
