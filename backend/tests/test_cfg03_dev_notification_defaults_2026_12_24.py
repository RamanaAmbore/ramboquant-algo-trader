"""CFG-03: dev notification toggles default off on non-main branches."""
import pytest
from backend.shared.helpers.settings import SEEDS

KEYS = ["notifications.telegram_enabled", "notifications.notify_on_deploy",
        "notifications.email_enabled"]


@pytest.mark.parametrize("key", KEYS)
def test_dev_default_false_prod_default_true(key):
    row = next(r for r in SEEDS if r[1] == key)
    assert row[3] is True
    assert len(row) > 7 and row[7] is False
