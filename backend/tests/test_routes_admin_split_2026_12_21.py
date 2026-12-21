"""Facade identity for the routes/admin.py split (no behaviour change)."""
import ast
import importlib
import inspect
import subprocess
import sys

import pytest

facade = importlib.import_module("backend.api.routes.admin")

_MODULES = {
    "admin_schemas": [
        "CreateUserRequest",
        "EmailPartnersRequest",
        "ExecRequest",
        "ExecResponse",
        "GlobalSwitchesRequest",
        "GlobalSwitchesResponse",
        "LogsResponse",
        "PnlBenchmarkResponse",
        "PnlBenchmarkSeries",
        "PnlCsvUploadResponse",
        "PnlRangeResponse",
        "SnapshotRequest",
        "SnapshotResponse",
        "UpdateUserRequest",
        "UserInfo",
        "UsersResponse",
    ],
    "admin_user_fields": [
        "_INTERNAL_ROLES",
        "_SKIP",
        "_UPDATABLE_FIELDS",
        "_admin_apply_scalar_coercions",
        "_admin_build_user_row",
        "_admin_check_admin_role",
        "_admin_coerce_field_value",
        "_admin_resolve_create_role",
        "_apply_user_field_updates",
        "_coerce_assigned_accounts",
        "_coerce_assigned_strategies",
        "_coerce_date_str",
        "_maybe_bump_token_and_auto_verify",
        "_validate_designated_only_field",
        "_validate_email_verified_field",
        "_validate_role_field",
    ],
    "admin_pnl_helpers": [
        "BENCHMARK_TOKENS",
        "_PNL_COL",
        "_TS_ALIASES",
        "_admin_benchmark_date_strs",
        "_admin_benchmark_parse_window",
        "_admin_build_close_series",
        "_admin_pnl_sample_rows",
        "_benchmark_cache_key",
        "_build_pnl_upsert_row",
        "_csv_col_val",
        "_csv_float",
        "_decode_csv_bytes",
        "_extract_upload_fields",
        "_pnl_build_where",
        "_pnl_safe_float",
        "_resolve_upload_date",
        "_validate_csv_headers",
    ],
    "admin_global_switches": [
        "_gs_collect_bool_hold_changes",
        "_gs_collect_hold_changes",
        "_gs_collect_paper_trading_mode_change",
        "_gs_reject_wrong_branch_fields",
        "_gs_snapshot",
    ],
}

_CASES = [(m, n) for m, names in _MODULES.items() for n in names]


@pytest.mark.parametrize("mod,name", _CASES)
def test_facade_reexports_same_object(mod, name):
    new = importlib.import_module(f"backend.api.routes.{mod}")
    assert getattr(facade, name) is getattr(new, name)


@pytest.mark.parametrize("mod", list(_MODULES))
def test_new_module_does_not_import_facade(mod):
    new = importlib.import_module(f"backend.api.routes.{mod}")
    tree = ast.parse(inspect.getsource(new))
    for n in ast.walk(tree):
        if isinstance(n, ast.ImportFrom):
            assert (n.module or "").rsplit(".", 1)[-1] != "admin"
            assert not any(a.name == "admin" for a in n.names)


@pytest.mark.parametrize("mod", list(_MODULES))
def test_new_module_imports_in_fresh_interpreter(mod):
    r = subprocess.run([sys.executable, "-c", f"import backend.api.routes.{mod}"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
