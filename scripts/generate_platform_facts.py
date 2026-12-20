"""Generates `frontend/src/lib/generated/platformFacts.json`, the counts shown
in the algo About page (/showcase) facts strip and the MCP card.

WHY GENERATED: the page used to hard-code "26 MCP tools", "3 broker adapters",
"5 modes + HALT". They drifted (the MCP server is now 34 tools). Each count is
read from the source of truth, by AST / JSON parse only (never an import: the
registry and routes modules pull in Connections / Litestar, which is heavy and
side-effecting for a script or a test):

  * MCP tools      - `@app.tool()` functions in backend/mcp/kite_server.py.
                     gated = takes a `confirm_token` parameter; persist = name
                     starts with `save_`; everything else is read.
  * broker adapters - distinct class names in the `_ADAPTERS` dict literal of
                     backend/brokers/registry.py (the legacy `kite` alias and
                     canonical `zerodha_kite` both map to KiteBroker).
  * execution modes - `_DEV_MODES` / `_PROD_MODES` list literals in
                     backend/api/routes/execution.py. `idle` (no mode) and
                     `halt` (the production kill switch, reported separately)
                     are not counted as modes.
  * chart libraries - frontend/package.json dependencies matching a chart
                     library denylist (ag-grid is a data grid, not a chart lib).

NOT derived (no registry exists; the page keeps them as literals): the
"2 processes" fact and "1 architect".

Every `render_*` function is pure so backend/tests/test_platform_facts_drift.py
can diff it against the committed JSON in memory.

Usage:
    venv/bin/python -m scripts.generate_platform_facts          # write
    venv/bin/python -m scripts.generate_platform_facts --check  # dry-run
"""

from __future__ import annotations

import argparse
import ast
import json
import re
import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent

MCP_SERVER_PATH = _REPO_ROOT / "backend" / "mcp" / "kite_server.py"
REGISTRY_PATH = _REPO_ROOT / "backend" / "brokers" / "registry.py"
EXECUTION_ROUTES_PATH = _REPO_ROOT / "backend" / "api" / "routes" / "execution.py"
PACKAGE_JSON_PATH = _REPO_ROOT / "frontend" / "package.json"
OUTPUT_PATH = _REPO_ROOT / "frontend" / "src" / "lib" / "generated" / "platformFacts.json"

# Pseudo-modes that are not execution destinations.
_NOT_A_MODE = {"idle", "halt"}
_CHART_LIB_RE = re.compile(
    r"chart|d3|plotly|echarts|highcharts|apexcharts|lightweight-charts|visx|recharts|uplot|dygraphs",
    re.I,
)


def _tree(path: Path) -> ast.Module:
    return ast.parse(path.read_text())


def mcp_tool_breakdown(path: Path = MCP_SERVER_PATH) -> dict:
    read, persist, gated = [], [], []
    for node in _tree(path).body:
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        if not any(".tool" in ast.unparse(d) for d in node.decorator_list):
            continue
        params = [a.arg for a in node.args.args + node.args.kwonlyargs]
        if "confirm_token" in params:
            gated.append(node.name)
        elif node.name.startswith("save_"):
            persist.append(node.name)
        else:
            read.append(node.name)
    return {
        "total": len(read) + len(persist) + len(gated),
        "read": len(read),
        "persist": len(persist),
        "gated": len(gated),
        "persistTools": sorted(persist),
        "gatedTools": sorted(gated),
    }


def _module_assign(path: Path, name: str) -> ast.expr:
    for node in _tree(path).body:
        targets = []
        if isinstance(node, ast.Assign):
            targets = [t.id for t in node.targets if isinstance(t, ast.Name)]
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            targets = [node.target.id]
        if name in targets:
            return node.value
    raise LookupError(f"{name} not found in {path}")


def broker_adapters(path: Path = REGISTRY_PATH) -> list[str]:
    value = _module_assign(path, "_ADAPTERS")
    assert isinstance(value, ast.Dict)
    return sorted({ast.unparse(v) for v in value.values})


def execution_modes(path: Path = EXECUTION_ROUTES_PATH) -> list[str]:
    modes: set[str] = set()
    for name in ("_DEV_MODES", "_PROD_MODES"):
        modes.update(ast.literal_eval(_module_assign(path, name)))
    return sorted(modes - _NOT_A_MODE)


def chart_libraries(path: Path = PACKAGE_JSON_PATH) -> list[str]:
    pkg = json.loads(path.read_text())
    deps = {**pkg.get("dependencies", {}), **pkg.get("devDependencies", {})}
    return sorted(n for n in deps if _CHART_LIB_RE.search(n) and not n.startswith("ag-grid"))


def build_facts() -> dict:
    adapters = broker_adapters()
    modes = execution_modes()
    charts = chart_libraries()
    return {
        "mcpTools": mcp_tool_breakdown(),
        "brokerAdapters": {"count": len(adapters), "classes": adapters},
        "executionModes": {"count": len(modes), "modes": modes, "killSwitch": "halt"},
        "chartLibraries": {"count": len(charts), "packages": charts},
    }


def render_platform_facts_json() -> str:
    return json.dumps(build_facts(), indent=2) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--check", action="store_true", help="exit 1 if the committed JSON is stale")
    args = ap.parse_args(argv)
    expected = render_platform_facts_json()
    current = OUTPUT_PATH.read_text() if OUTPUT_PATH.exists() else None
    if args.check:
        if current != expected:
            print(f"STALE: {OUTPUT_PATH} - run `venv/bin/python -m scripts.generate_platform_facts`")
            return 1
        print("platformFacts.json is up to date")
        return 0
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    if current != expected:
        OUTPUT_PATH.write_text(expected)
        print(f"wrote {OUTPUT_PATH}")
    else:
        print("no change")
    return 0


if __name__ == "__main__":
    sys.exit(main())
