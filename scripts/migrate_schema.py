"""Apply the schema migrations before a deploy restarts the services (#219).

The connection service restarts before the API, and the API runs the migrations
only while it boots, so new conn code could query a column that did not exist
yet. `webhook/deploy.sh` runs this first, on prod, when a schema file changed.
Schema only: no seeds, no broker calls. Exit 0 = schema is current.
"""
from __future__ import annotations

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

# The old API is still serving: give up on a busy table instead of queueing
# every other query behind the ALTER. deploy.sh retries.
LOCK_TIMEOUT = "5s"


async def _run() -> None:
    from backend.api import database
    try:
        await database.migrate_schema(lock_timeout=LOCK_TIMEOUT)
    finally:
        await database.engine.dispose()
        await database._shared_engine.dispose()


def main() -> int:
    try:
        asyncio.run(_run())
    except Exception as e:  # noqa: BLE001 - any failure is a non-zero exit for deploy.sh
        print(f"schema migration failed: {type(e).__name__}: {e}", file=sys.stderr)
        return 1
    print("schema migration complete")
    return 0


if __name__ == "__main__":
    sys.exit(main())
