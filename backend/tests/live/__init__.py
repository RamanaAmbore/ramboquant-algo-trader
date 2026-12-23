"""Live / integration tests: need a real external service.

NOT collected by the default run (`pytest backend/tests/`): files here are
named `live_*.py`, which does not match `python_files = test_*.py` in
backend/pyproject.toml. Run one explicitly by path, e.g.

    venv/bin/pytest backend/tests/live/live_ntfy_integration.py -m integration -v

Rule (zero-skip goal, 2026-12-23): a default-run test must never skip. A test
that needs a live broker, the live dev server, a real ntfy topic or a
particular local database lives here with the reason in its docstring, and
the same logic keeps an offline, fake-backed equivalent under backend/tests/.
Credentials come from the environment (RAMBOQ_LIVE_USER / RAMBOQ_LIVE_PASS) or
secrets.yaml, never from source.
"""
