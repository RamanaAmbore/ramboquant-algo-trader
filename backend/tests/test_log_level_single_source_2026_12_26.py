"""#105: logging.*_log_level seed defaults equal the YAML boot levels."""
import logging

from backend.shared.helpers import ramboq_logger as rl
from backend.shared.helpers.settings import SEEDS


def _seed(key):
    return next(s for s in SEEDS if s[1] == key)[3]


def test_seed_defaults_match_boot_levels():
    assert _seed("logging.file_log_level") == logging.getLevelName(rl.FILE_LOG_LEVEL)
    assert _seed("logging.console_log_level") == logging.getLevelName(rl.CONSOLE_LOG_LEVEL)
    assert _seed("logging.error_log_level") == logging.getLevelName(rl.ERROR_LOG_LEVEL)


def test_console_default_is_error_as_yaml():
    assert _seed("logging.console_log_level") == "ERROR"
