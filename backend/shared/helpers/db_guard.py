"""Fail-closed DB guard for test runs on a server install (#47)."""
import os

PROD_DB = "ramboq"


def guard_test_db_name(db_name: str, *, pytest_running: "bool | None" = None,
                       install: "str | None" = None, env: "dict | None" = None) -> str:
    """Refuse the prod `ramboq` DB for a pytest process whose repo sits under a server install
    root (`/opt/ramboq*`, e.g. the deploy-time metrics capture): its fixtures write real rows
    (market-report digest, task markers). `RAMBOQ_TEST_DB_NAME` redirects to another database;
    `RAMBOQ_TEST_ALLOW_PROD_DB=1` is the explicit opt-in. A laptop/CI checkout is unaffected."""
    env = os.environ if env is None else env
    if pytest_running is None:
        pytest_running = bool(env.get("PYTEST_RUNNING"))
    if not pytest_running:
        return db_name
    if env.get("RAMBOQ_TEST_DB_NAME"):
        return env["RAMBOQ_TEST_DB_NAME"]
    if install is None:
        from backend.shared.helpers.utils import _branch_from_install_path
        install = _branch_from_install_path()
    if db_name == PROD_DB and install is not None and env.get("RAMBOQ_TEST_ALLOW_PROD_DB") != "1":
        raise RuntimeError("[TEST-DB-GUARD] refusing to run tests against the prod database from a "
                           "server install; set RAMBOQ_TEST_DB_NAME to another database")
    return db_name
