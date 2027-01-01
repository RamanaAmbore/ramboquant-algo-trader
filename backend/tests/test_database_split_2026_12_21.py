"""database.py -> database_migrations.py facade split (no behaviour change)."""
import ast
import inspect

import backend.api.database as facade
import backend.api.database_migrations as mig
import backend.api.database_migrations_agents as mig2

_STAYED = {"_migrate_create_tables", "_migrate_algo_orders_sprint1a_indexes_concurrent"}


def _moved_names(m=mig) -> list[str]:
    tree = ast.parse(inspect.getsource(m))
    return [n.name for n in tree.body if isinstance(n, ast.AsyncFunctionDef)]


def test_every_moved_migration_is_the_same_object():
    names = _moved_names()
    assert len(names) >= 40
    for n in names:
        assert getattr(facade, n) is getattr(mig, n), n
    names2 = _moved_names(mig2)
    assert len(names2) == 13
    for n in names2:
        assert getattr(facade, n) is getattr(mig2, n), n
        assert not hasattr(mig, n)


def test_stayed_names_not_in_new_module():
    for n in _STAYED:
        assert not hasattr(mig, n)
        assert hasattr(facade, n)
    assert hasattr(facade, "_SPRINT1A_CONCURRENT_INDEX_STATEMENTS")


def test_new_module_does_not_import_facade():
    src = inspect.getsource(mig)
    assert "from backend.api.database import" not in src
    assert "import backend.api.database\n" not in src


def test_logger_name_preserved():
    assert mig.logger.name == mig2.logger.name == facade.logger.name == "backend.api.database"


def test_init_db_calls_resolve_through_facade():
    src = inspect.getsource(facade.migrate_schema)
    assert "_migrate_rename_kite_console_pnl_sync_to_broker_pnl_history" in src
