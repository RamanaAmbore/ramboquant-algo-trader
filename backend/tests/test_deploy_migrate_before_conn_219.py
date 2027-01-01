"""#219: on a prod deploy the schema is migrated before the conn service (which
restarts first) loads code that reads the new columns.

The real restart block of deploy.sh runs under bash with sudo, curl, timeout and
sleep stubbed; nothing touches a server, a database or a broker.
"""
from __future__ import annotations

import asyncio
import inspect
import re
import subprocess
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

import backend.api.database as db
from scripts import migrate_schema

ROOT = Path(__file__).resolve().parents[2]
SRC = (ROOT / "webhook" / "deploy.sh").read_text(encoding="utf-8")
BLOCK = SRC[SRC.index('  PORT=$([ "$ENV" = "prod" ] && echo 8000'):SRC.index("  # D11")]
SCHEMA = "backend/api/models_algo.py\nbackend/brokers/x.py"


def _run(tmp_path, *, changed=SCHEMA, env="prod", conn="true", migrate_rc=0, health_rc=0,
         sock=False):
    block = BLOCK
    if sock:  # the probe block, with the socket test forced true and no accounts returned
        block = block.replace("[ -S /tmp/ramboq_conn.sock ]", "true")
    script = f"""
set -e
TS=t; ENV={env}; APP_ROOT=/opt/app; API_SERVICE=ramboq_api.service
BACKEND_TOUCHED=true; CONN_TOUCHED={conn}; HEALTH_WAIT_SECS=1
CHANGED='{changed}'
sudo() {{ echo "SUDO $*"; }}
timeout() {{ echo "MIGRATE $* branch=$RAMBOQ_BRANCH"; return {migrate_rc}; }}
curl() {{ case "$*" in *unix-socket*) echo '{{}}';; *) return {health_rc};; esac; }}
sleep() {{ command sleep 0.3; }}
{block}
echo END status=$DEPLOY_STATUS
"""
    p = tmp_path / "s.sh"
    p.write_text(script)
    r = subprocess.run(["bash", str(p)], capture_output=True, text=True, timeout=60)
    assert "END status=" in r.stdout, r.stdout + r.stderr
    return r.stdout


CONN = "SUDO systemctl restart ramboq_conn.service"
API = "SUDO systemctl restart ramboq_api.service"


def test_schema_change_migrates_before_the_conn_restart(tmp_path):
    out = _run(tmp_path)
    assert "/opt/app/scripts/migrate_schema.py branch=main" in out
    assert out.index("MIGRATE") < out.index(CONN) < out.index(API)
    assert out.count(CONN) == 1


def test_no_schema_change_runs_no_migration(tmp_path):
    out = _run(tmp_path, changed="backend/brokers/x.py")
    assert "MIGRATE" not in out and out.index(CONN) < out.index(API)


def test_dev_never_migrates_here_or_restarts_conn(tmp_path):
    out = _run(tmp_path, env="dev", conn="false")
    assert "MIGRATE" not in out and CONN not in out


def test_failed_migration_defers_conn_until_the_api_is_healthy(tmp_path):
    out = _run(tmp_path, migrate_rc=1)
    assert out.count("MIGRATE") == 3
    assert out.index(API) < out.index("Health check OK") < out.index(CONN)


def test_failed_migration_and_dead_api_leave_conn_alone(tmp_path):
    out = _run(tmp_path, migrate_rc=1, health_rc=7)
    assert CONN not in out and "NOT restarted" in out


def test_probe_restart_follows_a_good_migration(tmp_path):
    out = _run(tmp_path, conn="false", sock=True)
    assert out.index("MIGRATE") < out.index(CONN) < out.index(API)


def test_probe_restart_waits_for_a_healthy_api_when_the_migration_failed(tmp_path):
    out = _run(tmp_path, conn="false", migrate_rc=1, sock=True)
    assert out.index(API) < out.index("Health check OK") < out.index(CONN)
    assert out.count(CONN) == 1


def test_migration_follows_reexec_and_dependency_install():
    at = SRC.index('"$APP_ROOT/scripts/migrate_schema.py"')
    assert SRC.index('exec bash "$APP_ROOT/webhook/deploy.sh"') < SRC.index("pip install --no-cache-dir") < at


def test_every_file_with_boot_migrations_is_in_the_trigger_pattern():
    pattern = re.compile(re.search(r"grep -qE '(\^backend/api/\(models[^']+)'", SRC).group(1))
    api = ROOT / "backend" / "api"
    files = [*api.glob("models*.py"), *api.glob("database*.py"), api / "persistence" / "migrations.py"]
    assert files and all(pattern.search(str(f.relative_to(ROOT))) for f in files)
    # every `_migrate_*` / DDL import of migrate_schema comes from one of those files
    modules = re.findall(r"^from (backend\.api\.\S+) import", inspect.getsource(db), re.M)
    ddl = [m for m in modules if "migrat" in m]
    assert ddl and all(pattern.search(m.replace(".", "/") + ".py") for m in ddl)


def test_init_db_takes_no_parameters_and_migrates_first():
    assert not inspect.signature(db.init_db).parameters  # Litestar would pass the app
    src = inspect.getsource(db.init_db)
    assert src.index("await migrate_schema()") < src.index("seed_grammar_tokens()")


def test_migrate_schema_runs_no_seeds():
    src = inspect.getsource(db.migrate_schema)
    for call in ("seed_grammar_tokens", "seed_agents", "seed_settings", "seed_global_pinned", "init_db()\n"):
        assert f"await {call}" not in src


@pytest.mark.parametrize("error, code", [(None, 0), (RuntimeError("lock timeout"), 1)])
def test_script_exit_code(error, code):
    run = AsyncMock(side_effect=error)
    with patch.object(db, "migrate_schema", new=run), \
         patch.object(db, "engine", AsyncMock()), patch.object(db, "_shared_engine", AsyncMock()):
        assert migrate_schema.main() == code
        db.engine.dispose.assert_awaited_once()
    run.assert_awaited_once_with(lock_timeout="5s")


def test_migration_transaction_is_time_boxed():
    src = inspect.getsource(db)
    assert "set_config('transaction_timeout', '30s', true)" in src
    assert inspect.getsource(db.migrate_schema).count("_limit_migration(conn, lock_timeout)") == 1
    assert "_limit_migration(conn, lock_timeout)" in inspect.getsource(db._ensure_shared_broker_schema)


@pytest.mark.parametrize("lock_timeout, calls", [(None, 0), ("5s", 1)])
def test_limits_are_set_only_for_the_deploy_step(lock_timeout, calls):
    conn = AsyncMock()
    asyncio.run(db._limit_migration(conn, lock_timeout))
    assert conn.execute.await_count == calls
