"""#56 G11: fire-and-forget tasks on the order path are retained (a bare
asyncio.create_task can be garbage-collected mid-flight and drop a DB write
or a take-profit arm)."""
import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
FILES = [
    "backend/api/routes/orders.py", "backend/api/routes/orders_postback.py",
    "backend/api/routes/orders_place.py", "backend/api/routes/orders_place_validate.py",
    "backend/api/routes/orders_place_persist.py", "backend/api/algo/chase_poll.py",
    "backend/api/algo/chase_cancel.py", "backend/api/algo/chase_errors.py",
]


def _bare_create_tasks(path):
    tree = ast.parse((ROOT / path).read_text())
    hits = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Attribute) \
                and n.func.attr == "create_task":
            hits.append(n.lineno)
    return hits


def test_no_bare_create_task_on_the_order_path():
    bad = {f: _bare_create_tasks(f) for f in FILES}
    bad = {f: v for f, v in bad.items() if v}
    assert not bad, f"use spawn_retained, not asyncio.create_task: {bad}"
