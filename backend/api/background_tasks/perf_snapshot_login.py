"""Login for the perf-snapshot runtime capture (see perf_snapshot.py)."""

from typing import Optional

from backend.api.background_tasks._common import logger


def _runtime_credentials(secrets: dict) -> Optional[tuple[str, str]]:
    """``playwright_user`` / ``playwright_pass`` from ``secrets.yaml``.

    Returns None and logs a WARNING unless both are set; the runtime capture
    is then skipped. There is deliberately no built-in default: this
    repository is public.
    """
    user = str(secrets.get("playwright_user") or "")
    password = str(secrets.get("playwright_pass") or "")
    if not user.strip() or not password.strip():
        logger.warning(
            "Background: _task_perf_snapshot runtime: playwright_user /"
            " playwright_pass not set in secrets.yaml — skipping runtime capture"
        )
        return None
    return user, password
