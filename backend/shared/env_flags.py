"""Single parser for process-environment boolean flags."""
import os

_TRUE = ("1", "true", "yes", "on")


def env_flag(name: str) -> bool:
    """True when env var `name` is 1/true/yes/on (case-insensitive)."""
    return os.environ.get(name, "").strip().lower() in _TRUE


def conn_service_enabled() -> bool:
    """True when RAMBOQ_USE_CONN_SERVICE selects the conn-service mode.
    The one place this variable is read; '0'/'false' are OFF."""
    return env_flag("RAMBOQ_USE_CONN_SERVICE")
