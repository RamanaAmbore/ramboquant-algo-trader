"""Login-path helpers for the Kite Console sync (#32), kept out of the oversized main script."""
import logging

logger = logging.getLogger(__name__)


def reports_after_reload(page, looks_like_challenge) -> bool:
    """One bounded reload + wait after the Reports link timed out. A slow Console SPA render is
    the common cause; a reload re-uses the session, submits no credentials and never touches
    the login endpoint, so it cannot feed the cooloff. Never reloads over a challenge page."""
    from playwright.sync_api import Error as PwErr, TimeoutError as PwTimeout
    try:
        if looks_like_challenge():
            return False
        page.reload(wait_until="domcontentloaded", timeout=20000)
        page.get_by_role("link", name="Reports", exact=True).wait_for(timeout=20000)
        return True
    except (PwTimeout, PwErr):
        return False


def attempt_login(conn, cross_process_lock, masked: str) -> bool:
    """Run the cooloff-tracked login. `_attempt_login_with_cooloff` arms the cooloff and RE-RAISES,
    which used to escape the batch as an 'unexpected failure' crash; return False instead so the
    caller reports the handled `login_failed` outcome."""
    try:
        with conn._login_lock, cross_process_lock(conn.account):
            conn._attempt_login_with_cooloff()
        return True
    except Exception as e:
        logger.warning("[KITE-CONSOLE-SYNC] %s: browser login failed (%s)", masked, type(e).__name__)
        return False
