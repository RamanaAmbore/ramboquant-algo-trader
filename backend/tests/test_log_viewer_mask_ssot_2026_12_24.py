"""#40 (DRV-08): the unified log viewer masks through the account registry
helpers (mask_account / mask_account_in_text), not a private regex.
Synthetic codes only."""
from pathlib import Path

import pytest

from backend.api.routes import logs as logs_mod
from backend.shared.helpers import utils
from backend.shared.helpers.utils import mask_account, mask_account_in_text, register_accounts


@pytest.fixture
def registry():
    saved = dict(utils._REGISTRY)
    register_accounts(["DH1111", "DH2222", "ZG3333", "GR44AB"])
    yield
    utils._REGISTRY.clear()
    utils._REGISTRY.update(saved)


def test_scalar_mask_matches_registry(registry):
    assert logs_mod._mask_account("DH1111") == mask_account("DH1111") == "D1####"
    assert logs_mod._mask_account("DH2222") == "D2####"


def test_payload_mask_matches_registry_and_alphanumeric(registry):
    raw = '{"a":"DH2222","b":"GR44AB"}'
    out = logs_mod._mask_payload(raw)
    assert out == mask_account_in_text(raw)
    assert "DH2222" not in out and "GR44AB" not in out
    assert "D2####" in out


def test_none_passthrough():
    assert logs_mod._mask_account(None) is None
    assert logs_mod._mask_payload(None) is None


def test_no_private_regex_left():
    src = Path(logs_mod.__file__).read_text()
    assert "_ACCOUNT_RE" not in src


def test_agent_row_message_masked(registry):
    from types import SimpleNamespace
    ae = SimpleNamespace(id=1, event_type="agent_fire", timestamp=None,
                         detail="breach on GR44AB today", trigger_condition=None,
                         sim_mode=False)
    row = logs_mod._build_agent_row(ae, "s", mask=logs_mod._mask_account,
                                    mask_p=logs_mod._mask_payload)
    assert "GR44AB" not in row.message
