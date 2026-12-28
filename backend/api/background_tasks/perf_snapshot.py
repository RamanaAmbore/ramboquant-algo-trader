"""perf_snapshot: split out of backend/api/background.py (zero behaviour change).

See backend/api/background.py for the facade that re-exports every name."""

import asyncio
from datetime import datetime, timedelta, timezone
from typing import Optional
from backend.shared.helpers.date_time_utils import timestamp_indian
from backend.api.background_tasks.retention import _apply_retention
from backend.api.background_tasks._common import logger


def _parse_perf_snapshot_rows(snap: dict) -> list:
    """Convert a perf_baseline JSON dict to a list of PerfSnapshot ORM rows.

    Module-level so it can be imported directly by tests and other callers
    without pulling in the full background-task machinery.

    Args:
        snap: Parsed JSON from ``scripts/perf_baseline.py``. Expected shape::

            {
                "captured_at": "2026-07-01T04:00:00Z",
                "commit": "<sha>",
                "frontend": {"pages": {"<route>": {...}}},
                "backend":  {"routes": {"<label>": {...}}},
            }

    Returns:
        List of unsaved ``PerfSnapshot`` instances ready for
        ``session.add_all(...)``.
    """
    from backend.api.models import PerfSnapshot

    rows: list[PerfSnapshot] = []
    try:
        raw_ts = snap.get("captured_at", "")
        # Normalise trailing Z → +00:00 for fromisoformat on Python ≤ 3.10
        captured_at = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
    except (ValueError, AttributeError):
        captured_at = datetime.now(timezone.utc)

    commit_sha: Optional[str] = snap.get("commit") or None
    if commit_sha and len(commit_sha) > 40:
        commit_sha = commit_sha[:40]

    # Frontend pages + lib components
    for route, row in snap.get("frontend", {}).get("pages", {}).items():
        cc_avg: Optional[float] = row.get("cyclomatic_avg")
        cc_max: Optional[int]   = row.get("cyclomatic_max")
        hotspots = row.get("cyclomatic_hotspots") or None
        # Runtime block (present only when _merge_runtime_into_rows() was called)
        rt = row.get("runtime") or {}
        lcp_ms:  Optional[int]   = rt.get("lcp_ms")
        tbt_ms:  Optional[int]   = rt.get("tbt_ms")
        heap_mb: Optional[float] = rt.get("heap_mb")
        rows.append(PerfSnapshot(
            captured_at=captured_at,
            commit_sha=commit_sha,
            side="FE",
            page_or_route=route,
            loc=row.get("loc"),
            effect_count=row.get("effect_count"),
            state_count=row.get("state_count"),
            derived_count=row.get("derived_count"),
            cc_max=cc_max,
            cc_avg=cc_avg,
            hotspots_json=hotspots,
            lcp_ms=lcp_ms,
            tbt_ms=tbt_ms,
            heap_mb=heap_mb,
        ))

    # Backend routes
    for route, row in snap.get("backend", {}).get("routes", {}).items():
        rows.append(PerfSnapshot(
            captured_at=captured_at,
            commit_sha=commit_sha,
            side="BE",
            page_or_route=route,
            loc=row.get("loc"),
            cc_max=row.get("cyclomatic_max"),
            cc_avg=row.get("cyclomatic_avg"),
            hotspots_json=row.get("cyclomatic_hotspots") or None,
        ))
    return rows


def _merge_runtime_into_rows(rows: list, capture_json: dict) -> int:
    """Patch LCP/TBT/heap from a ``perf_capture_latest.json`` blob into the
    already-parsed PerfSnapshot ORM row list.

    Module-level so tests can import and exercise it directly.

    The capture JSON has the same ``frontend.pages.<route>.runtime.*`` shape
    as ``perf_baseline.py``'s ``--with-runtime`` merge step.  We match by
    ``page_or_route`` (FE side only) and set the three runtime fields in
    place.

    Args:
        rows:         List of ``PerfSnapshot`` instances from
                      :func:`_parse_perf_snapshot_rows`.
        capture_json: Parsed ``.log/perf_capture_latest.json``.

    Returns:
        Number of FE rows that received at least one non-None runtime field.
    """
    cap_pages: dict = (
        capture_json.get("frontend", {}).get("pages", {})
    )
    patched = 0
    for row in rows:
        if row.side != "FE":
            continue
        rt = cap_pages.get(row.page_or_route, {}).get("runtime") or {}
        if not rt:
            continue
        lcp  = rt.get("lcp_ms")
        tbt  = rt.get("tbt_ms")
        heap = rt.get("heap_mb")
        if lcp is None and tbt is None and heap is None:
            continue
        row.lcp_ms  = lcp
        row.tbt_ms  = tbt
        row.heap_mb = heap
        patched += 1
    return patched


def _runtime_credentials(secrets: dict) -> Optional[tuple[str, str]]:
    """Login for the runtime capture, or None unless both keys are set.

    There is deliberately no built-in default: this repository is public.
    """
    user = str(secrets.get("playwright_user") or "")
    password = str(secrets.get("playwright_pass") or "")
    if not user.strip() or not password.strip():
        return None
    return user, password


async def _task_perf_snapshot() -> None:
    """Daily 04:00 IST — run perf_baseline.py and persist results to perf_snapshots.

    Two-step execution for graceful degradation:

    **Step 1 — static baseline (~5 s)**
    ``scripts/perf_baseline.py --with-cyclomatic --no-build`` is run first.
    It writes ``.log/perf_baseline_<ts>.json`` to disk. If this step fails
    no rows are inserted for this cycle and the error is logged.

    **Step 2 — Playwright runtime capture (~2-4 min, optional)**
    When ``perf_snapshot.runtime_enabled`` is True in the settings DB,
    ``scripts/perf_capture_run.sh`` is executed as a separate subprocess with
    ``PLAYWRIGHT_USER`` / ``PLAYWRIGHT_PASS`` injected from ``secrets.yaml``.
    Its output ``.log/perf_capture_latest.json`` is then merged into the
    static rows via :func:`_merge_runtime_into_rows` before the DB insert.

    **Graceful degradation**:
    - Playwright timeout (``perf_snapshot.runtime_timeout_s``, default 600)
      → static-only rows are inserted; a WARNING is logged.
    - Playwright non-zero exit or network unreachable → same static-only path.
    - ``runtime_enabled = False`` → static-only (no subprocess launched).
    - ``playwright_user`` / ``playwright_pass`` not both set in ``secrets.yaml``
      → static-only (no subprocess launched); a WARNING is logged.
    - Static step failure → no rows inserted; error logged.

    Startup backfill: any ``.log/perf_baseline_*.json`` files found at boot
    that have not yet been ingested are imported once. After that the cron
    is the sole writer. Idempotency: a (captured_at, side, page_or_route)
    combination can appear multiple times without constraint (each nightly
    run inserts fresh rows); the /latest endpoint uses DISTINCT ON to
    surface the most recent.
    """
    import json as _json
    import os as _os
    from pathlib import Path
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int, get_bool

    ROOT = Path(__file__).resolve().parent.parent.parent.parent
    LOG_DIR = ROOT / ".log"
    SCRIPT = ROOT / "scripts" / "perf_baseline.py"
    RT_SCRIPT = ROOT / "scripts" / "perf_capture_run.sh"
    VENV_PY = ROOT / "venv" / "bin" / "python"
    PYTHON = str(VENV_PY) if VENV_PY.exists() else "python"

    async def _run_static() -> Optional[dict]:
        """Run perf_baseline.py --with-cyclomatic --no-build.

        Returns the parsed JSON dict on success, None on any failure.
        The JSON is written to .log/ by the script before we read it.
        """
        cmd = [PYTHON, str(SCRIPT), "--with-cyclomatic", "--no-build"]
        logger.info("Background: _task_perf_snapshot static: %s", " ".join(cmd))
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=str(ROOT),
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=120)
            except asyncio.TimeoutError:
                proc.kill()
                logger.error(
                    "Background: _task_perf_snapshot static step timed out after 120s"
                )
                return None
        except Exception as exc:
            logger.error(
                "Background: _task_perf_snapshot static step launch failed: %s", exc
            )
            return None

        if proc.returncode != 0:
            logger.error(
                "Background: perf_baseline.py exited %d — stderr: %s",
                proc.returncode,
                (stderr or b"").decode("utf-8", "replace")[:500],
            )
            return None

        # Find the freshest perf_baseline_*.json written by this run.
        try:
            latest = max(
                LOG_DIR.glob("perf_baseline_*.json"),
                key=lambda p: p.stat().st_mtime,
                default=None,
            )
            if latest is None:
                logger.warning("Background: _task_perf_snapshot — no baseline JSON found")
                return None
            return _json.loads(latest.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.error(
                "Background: _task_perf_snapshot failed to read static JSON: %s", exc
            )
            return None

    async def _run_runtime(timeout_s: int) -> Optional[dict]:
        """Run scripts/perf_capture_run.sh against dev.ramboq.com.

        Returns the parsed perf_capture_latest.json dict on success,
        None on timeout / non-zero exit / missing JSON.  Merging into
        static rows is the caller's responsibility.
        """
        if not RT_SCRIPT.exists():
            logger.warning(
                "Background: _task_perf_snapshot runtime: %s missing — skipping",
                RT_SCRIPT.name,
            )
            return None

        from backend.shared.helpers.utils import secrets as _secrets
        creds = _runtime_credentials(_secrets)
        if creds is None:
            logger.warning(
                "Background: _task_perf_snapshot runtime: playwright_user /"
                " playwright_pass not set in secrets.yaml — skipping runtime capture"
            )
            return None
        pw_user, pw_pass = creds

        # Merge env — keep full PATH (cron may have a stripped environment).
        runtime_env = {
            **_os.environ,
            "PLAYWRIGHT_USER": pw_user,
            "PLAYWRIGHT_PASS": pw_pass,
            "PLAYWRIGHT_BASE_URL": "https://dev.ramboq.com",
            "PERF_CAPTURE_QUIET": "1",
        }

        logger.info(
            "Background: _task_perf_snapshot runtime: bash %s (timeout %ds)",
            RT_SCRIPT.name, timeout_s,
        )
        try:
            proc = await asyncio.create_subprocess_exec(
                "bash", str(RT_SCRIPT),
                cwd=str(ROOT),
                env=runtime_env,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _stdout, stderr = await asyncio.wait_for(
                    proc.communicate(), timeout=float(timeout_s)
                )
            except asyncio.TimeoutError:
                proc.kill()
                logger.warning(
                    "Background: _task_perf_snapshot runtime timed out after %ds"
                    " — inserting static-only rows",
                    timeout_s,
                )
                return None
        except Exception as exc:
            logger.error(
                "Background: _task_perf_snapshot runtime launch failed: %s", exc
            )
            return None

        if proc.returncode not in (0, 1):
            # Exit 1 = partial run (spec completed but individual pages errored).
            # The script still writes perf_capture_latest.json in that case —
            # attempt a best-effort read. Exits 2/3/4 are hard failures.
            logger.warning(
                "Background: perf_capture_run.sh exited %d — stderr: %s",
                proc.returncode,
                (stderr or b"").decode("utf-8", "replace")[:400],
            )
            if proc.returncode >= 2:
                return None

        cap_latest = LOG_DIR / "perf_capture_latest.json"
        if not cap_latest.exists():
            logger.warning(
                "Background: _task_perf_snapshot — perf_capture_latest.json"
                " missing after runtime run; inserting static-only rows"
            )
            return None
        try:
            return _json.loads(cap_latest.read_text(encoding="utf-8"))
        except Exception as exc:
            logger.error(
                "Background: _task_perf_snapshot failed to read capture JSON: %s", exc
            )
            return None

    async def _run_and_insert() -> None:
        """Full nightly cycle: static → optional runtime → DB insert."""
        from backend.shared.helpers.settings import get_int, get_bool

        # ── Step 1: static (always) ────────────────────────────────────────
        snap = await _run_static()
        if snap is None:
            logger.error(
                "Background: _task_perf_snapshot static step failed — skipping cycle"
            )
            return

        orm_rows = _parse_perf_snapshot_rows(snap)
        if not orm_rows:
            logger.warning("Background: _task_perf_snapshot — empty row set from JSON")
            return

        # ── Step 2: runtime (optional) ────────────────────────────────────
        runtime_enabled = get_bool("perf_snapshot.runtime_enabled", False)
        runtime_count = 0
        if runtime_enabled:
            timeout_s = get_int("perf_snapshot.runtime_timeout_s", 600)
            cap_json = await _run_runtime(timeout_s=timeout_s)
            if cap_json is not None:
                runtime_count = _merge_runtime_into_rows(orm_rows, cap_json)
                logger.info(
                    "Background: _task_perf_snapshot runtime merged %d FE row(s)",
                    runtime_count,
                )
            else:
                logger.info(
                    "Background: _task_perf_snapshot runtime unavailable"
                    " — inserting static-only rows"
                )

        # ── Step 3: insert ────────────────────────────────────────────────
        async with async_session() as session:
            session.add_all(orm_rows)
            await session.commit()
        logger.info(
            "Background: _task_perf_snapshot inserted %d row(s) for capture %s"
            " (%d with runtime metrics)",
            len(orm_rows),
            snap.get("captured_at", "?"),
            runtime_count,
        )

    async def _backfill_from_disk() -> None:
        """One-shot: ingest any existing .log/perf_baseline_*.json files.

        Runs only when the perf_snapshots table is empty. Idempotent:
        once any row is present the backfill is skipped on subsequent
        boots.
        """
        async with async_session() as session:
            from sqlalchemy import select as _sel, func as _func
            from backend.api.models import PerfSnapshot
            count = (await session.execute(
                _sel(_func.count()).select_from(PerfSnapshot)
            )).scalar_one()
        if count > 0:
            logger.info(
                "Background: perf_snapshot backfill skipped (%d rows already present)", count
            )
            return

        files = sorted(LOG_DIR.glob("perf_baseline_*.json"), key=lambda p: p.name)
        if not files:
            logger.info("Background: perf_snapshot backfill — no .log/perf_baseline_*.json found")
            return

        total = 0
        for f in files:
            try:
                snap = _json.loads(f.read_text(encoding="utf-8"))
                orm_rows = _parse_perf_snapshot_rows(snap)
                if orm_rows:
                    async with async_session() as session:
                        session.add_all(orm_rows)
                        await session.commit()
                    total += len(orm_rows)
                    logger.info(
                        "Background: perf_snapshot backfill: ingested %s (%d rows)",
                        f.name, len(orm_rows),
                    )
            except Exception as exc:
                logger.warning("Background: perf_snapshot backfill: error on %s: %s", f.name, exc)

        logger.info("Background: perf_snapshot backfill complete — %d total rows inserted", total)

    # Startup: one-shot disk backfill (deferred 120s to let DB settle).
    await asyncio.sleep(120)
    try:
        await _backfill_from_disk()
    except Exception as exc:
        logger.error("Background: perf_snapshot backfill failed: %s", exc)

    # Daily cron at 04:00 IST.
    while True:
        now = timestamp_indian()
        next_run = now.replace(hour=4, minute=0, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(
            "Background: _task_perf_snapshot sleeping %.1fh until 04:00 IST", sleep_s / 3600
        )
        await asyncio.sleep(sleep_s)
        try:
            await _run_and_insert()
        except Exception as exc:
            logger.error("Background: _task_perf_snapshot iteration failed: %s", exc)


async def _task_purge_perf_snapshots() -> None:
    """Daily 04:05 IST — purge old perf_snapshots rows.

    Scheduled 5 minutes after ``_task_perf_snapshot`` (04:00) so the
    nightly insert lands before the purge window fires.

    Setting ``retention.perf_snapshots_days = 0`` disables the purge
    so the table grows indefinitely (useful for long-term trend analysis).
    """
    from backend.api.database import async_session
    from backend.shared.helpers.settings import get_int

    async def _purge_once():
        days = get_int("retention.perf_snapshots_days", 365)
        if days <= 0:
            logger.info("Background: perf_snapshots retention disabled (days=0)")
            return
        try:
            async with async_session() as session:
                deleted = await _apply_retention(session, "perf_snapshots", "captured_at", days)
                await session.commit()
            logger.info(
                "Background: perf_snapshots purged %d row(s) older than %d days",
                deleted, days,
            )
        except Exception as exc:
            logger.error("Background: perf_snapshots purge failed: %s", exc)

    await asyncio.sleep(300)  # startup settle — 5 min after process start

    await _purge_once()

    while True:
        now = timestamp_indian()
        next_run = now.replace(hour=4, minute=5, second=0, microsecond=0)
        if now >= next_run:
            next_run += timedelta(days=1)
        sleep_s = (next_run - now).total_seconds()
        logger.info(
            "Background: perf_snapshots purge sleeping %.1fh until 04:05 IST", sleep_s / 3600
        )
        await asyncio.sleep(sleep_s)
        await _purge_once()
