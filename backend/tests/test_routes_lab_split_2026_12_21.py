"""Facade identity for the routes/lab.py split (no behaviour change)."""
import ast
import importlib
import inspect
import subprocess
import sys

import pytest

facade = importlib.import_module("backend.api.routes.lab")

_MODULES = {
    "lab_schemas": [
        "AgentStatusRequest",
        "AgentStatusResponse",
        "AgentUpdateRequest",
        "AuditRow",
        "CancelOrderRequest",
        "ChatRequest",
        "ChatResponse",
        "DraftInfo",
        "MintTokenRequest",
        "MintTokenResponse",
        "ModifyOrderRequest",
        "PlaceOrderRequest",
        "PlaceOrderResponse",
        "PromoteRequest",
        "SimpleOrderResponse",
        "ThreadCreate",
        "ThreadInfo",
        "ThreadSummary",
        "ThreadUpdate",
        "TokenDraftOut",
        "TokenDraftRequest",
    ],
    "lab_tokens": [
        "_AGENT_UPDATE_FIELDS",
        "_MINT_KIND_WHITELIST",
        "_ORDER_KINDS",
        "_TOKEN_TTL_SECONDS",
        "_canonical_changes",
        "_mint_agent_status_hash_and_purpose",
        "_mint_cancel_hash_and_purpose",
        "_mint_modify_hash_and_purpose",
        "_mint_place_hash_and_purpose",
        "_mint_update_hash_and_purpose",
        "_purpose_hash_agent_status",
        "_purpose_hash_cancel",
        "_purpose_hash_modify",
        "_purpose_hash_place",
        "_purpose_hash_update_agent",
        "_res_mint_dispatch",
        "_res_prune_expired_tokens",
    ],
    "lab_helpers": [
        "_VALID_CONF",
        "_VALID_SCOPE",
        "_audit_link_html",
        "_build_agent",
        "_parse_lifespan",
        "_public_base_url",
        "_res_agent_action_labels",
        "_res_make_place_ticket",
        "_res_modify_chunks",
        "_res_normalize_cancel_inputs",
        "_res_normalize_modify_inputs",
        "_res_normalize_place_inputs",
        "_slugify",
        "_to_info",
        "_to_summary",
        "_validate_promote_request",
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
            assert (n.module or "").rsplit(".", 1)[-1] != "lab"
            assert not any(a.name == "lab" for a in n.names)


@pytest.mark.parametrize("mod", list(_MODULES))
def test_new_module_imports_in_fresh_interpreter(mod):
    r = subprocess.run([sys.executable, "-c", f"import backend.api.routes.{mod}"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
