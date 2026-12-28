"""#147: every long-running task and every seeded setting is classified in
`settings_registry.PROCESSES`. Adding either without classifying it fails here."""
import ast
from pathlib import Path

from backend.shared.helpers.settings import SEEDS
from backend.shared.helpers.settings_registry import PROCESSES, READ, RESTART, UNUSED
from backend.tests.test_background_startup_registry import EXPECTED_REGISTRY

_ROOT = Path(__file__).resolve().parents[2]


def test_every_api_background_task_is_registered():
    # EXPECTED_REGISTRY is pinned to what on_startup really creates
    missing = [name for name, _, _ in EXPECTED_REGISTRY if name not in PROCESSES]
    assert not missing, f"classify in settings_registry.PROCESSES: {missing}"


def _spawned(path: Path) -> "set[str]":
    names = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if not (isinstance(node, ast.Call)
                and getattr(node.func, "attr", getattr(node.func, "id", "")) in
                ("create_task", "spawn_retained")):
            continue
        label = next((k.value.value for k in node.keywords
                      if k.arg == "name" and isinstance(k.value, ast.Constant)), None)
        inner = node.args[0]
        names.add(label or getattr(inner.func, "id", getattr(inner.func, "attr", "?")))
    return names


def test_every_conn_service_task_is_registered():
    service = _ROOT / "backend/brokers/service"
    spawned = set().union(*(_spawned(service / f) for f in ("app.py", "app_lifecycle.py")))
    assert "_ticker_watchdog" in spawned
    missing = sorted(spawned - set(PROCESSES))
    assert not missing, f"classify in settings_registry.PROCESSES: {missing}"


def test_every_seeded_key_has_a_consumer():
    used = {k for _, keys in PROCESSES.values() for k in keys}
    seeded = {row[1] for row in SEEDS}
    assert not sorted(seeded - used), "add the key to settings_registry.PROCESSES"
    assert not sorted(used - seeded - {"execution.dev_active"}), "registry names an unknown key"


def test_restart_tasks_have_an_idle_point():
    text = "".join(p.read_text() for p in (_ROOT / "backend/api").rglob("*.py"))
    for name, (mode, keys) in PROCESSES.items():
        if mode == RESTART:
            assert f'idle("{name}"' in text and keys, name


def test_classifications_are_known():
    assert {m for m, _ in PROCESSES.values()} <= {READ, RESTART, UNUSED, "retime", "rebuild"}


def test_every_long_running_start_is_registered():
    """Any spawned coroutine with a `while True` loop, anywhere in the services."""
    trees = [ast.parse(p.read_text()) for d in ("backend/api", "backend/brokers/service",
                                                "backend/shared")
             for p in (_ROOT / d).rglob("*.py")]
    nodes = [n for t in trees for n in ast.walk(t)]
    loops = {n.name for n in nodes if isinstance(n, ast.AsyncFunctionDef) and any(
        isinstance(w, ast.While) and getattr(w.test, "value", None) is True for w in ast.walk(n))}
    started = set()
    for c in nodes:
        if (isinstance(c, ast.Call) and c.args and isinstance(c.args[0], ast.Call)
                and getattr(c.func, "attr", getattr(c.func, "id", "")) in
                ("create_task", "spawn_retained", "ensure_future")):
            inner = c.args[0].func
            name = getattr(inner, "id", getattr(inner, "attr", ""))
            if name in loops and name != "_supervised":   # names checked above
                started.add(name)
    assert not sorted(started - set(PROCESSES)), "classify in settings_registry.PROCESSES"
