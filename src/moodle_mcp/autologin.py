"""Sign in again automatically when the token is missing or expired.

Setting MOODLE_SSO_USERNAME and MOODLE_SSO_PASSWORD turns this on. It uses the same
SSO sign-in as ``moodle-mcp-login --sso`` and saves the new token to MOODLE_TOKEN_FILE.

Safeguards, so a server cannot lock the account by signing in over and over:

- One sign-in at a time. Calls that find the token expired together wait for that one
  sign-in and then use its token.
- A rejected sign-in (wrong password, a CAPTCHA) is never retried with the same
  credentials, not even after a restart: it is recorded next to the token file until
  the username or password changes.
- After any other failure (network, an unexpected page) the next try waits RETRY_AFTER.
- At most one sign-in per MIN_INTERVAL, even when each one succeeds.
"""

import hashlib
import json
import os
from pathlib import Path
import tempfile
import threading
import time

from .logger import logger
from .utils import getenv

USERNAME_ENV = "MOODLE_SSO_USERNAME"
PASSWORD_ENV = "MOODLE_SSO_PASSWORD"
RETRY_AFTER = 15 * 60
MIN_INTERVAL = 5 * 60
STATE_FILE = "login-state.json"

_lock = threading.Lock()
_last_attempt: float | None = None
_retry_at = 0.0
_last_error = ""


def enabled() -> bool:
    return bool(getenv(USERNAME_ENV) and getenv(PASSWORD_ENV))


def _reset() -> None:
    """Forget in-memory state (for tests; a restart does the same)."""
    global _last_attempt, _retry_at, _last_error
    _last_attempt, _retry_at, _last_error = None, 0.0, ""


def _fingerprint(site: str, username: str, password: str) -> str:
    return hashlib.sha256(f"{site}\0{username}\0{password}".encode()).hexdigest()


def _state_path(token_path: Path) -> Path:
    return token_path.with_name(STATE_FILE)


def _rejected_reason(token_path: Path, fingerprint: str) -> str | None:
    try:
        state = json.loads(_state_path(token_path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(state, dict) and state.get("rejected") == fingerprint:
        return state.get("reason") or "rejected"
    return None


def _record_rejection(token_path: Path, fingerprint: str, reason: str) -> None:
    path = _state_path(token_path)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".state-")
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump({"rejected": fingerprint, "reason": reason, "at": int(time.time())}, handle)
        os.replace(temporary, path)
    except OSError as e:
        # Without the record a restart could try the same password once more.
        logger.error(f"Could not record the rejected sign-in in {path}: {e.strerror}")


def _clear_rejection(token_path: Path) -> None:
    try:
        _state_path(token_path).unlink(missing_ok=True)
    except OSError:
        pass


def refresh(stale_token: str | None) -> str:
    """Sign in and return a new token, or raise MoodleAPIError saying why not.

    stale_token is the token that just failed (None when there was none), so a call
    that waited for another call's sign-in can use its token instead of signing in again.
    """
    global _last_attempt, _retry_at, _last_error
    from . import login, moodle

    with _lock:
        try:
            current = moodle.get_token()
        except moodle.MoodleAPIError:
            current = None
        if current and current != stale_token:
            return current

        try:
            site = login.site_root(moodle.MOODLE_URL or "")
        except login.LoginError as e:
            raise moodle.MoodleAPIError("login_failed", f"Automatic sign-in impossible: {e}", "auto_login") from None
        username, password = getenv(USERNAME_ENV), getenv(PASSWORD_ENV)
        token_path = moodle.token_file()
        fingerprint = _fingerprint(site, username, password)

        reason = _rejected_reason(token_path, fingerprint)
        if reason:
            raise moodle.MoodleAPIError(
                "login_rejected",
                f"Automatic sign-in was rejected before ({reason}) and is not retried with the same "
                f"credentials. Fix {USERNAME_ENV}/{PASSWORD_ENV} and restart, or sign in with moodle-mcp-login.",
                "auto_login")
        now = time.monotonic()
        if now < _retry_at:
            minutes = max(1, round((_retry_at - now) / 60))
            raise moodle.MoodleAPIError(
                "login_failed", f"Automatic sign-in failed recently ({_last_error}); "
                f"the next try is in about {minutes} min.", "auto_login")
        if _last_attempt is not None and now - _last_attempt < MIN_INTERVAL:
            raise moodle.MoodleAPIError(
                "login_too_soon", "Signed in again a moment ago, but Moodle still rejects the token. "
                "Check that the account can use the Moodle mobile web service.", "auto_login")

        _last_attempt = now
        logger.info("Moodle token missing or expired; signing in again")
        try:
            token, info = login.login_with_password(site, username, password, token_path)
        except login.LoginRejected as e:
            _record_rejection(token_path, fingerprint, str(e))
            logger.error(f"Automatic sign-in rejected: {e}")
            raise moodle.MoodleAPIError(
                "login_rejected", f"Automatic sign-in was rejected: {e}. It will not be retried with "
                "these credentials.", "auto_login") from None
        except (login.LoginError, OSError) as e:
            _last_error = str(e) if isinstance(e, login.LoginError) else f"cannot save the token: {e.strerror}"
            _retry_at = now + RETRY_AFTER
            logger.error(f"Automatic sign-in failed: {_last_error}")
            raise moodle.MoodleAPIError("login_failed", f"Automatic sign-in failed: {_last_error}",
                                        "auto_login") from None
        _clear_rejection(token_path)
        logger.info(f"Signed in again as {info.get('username')}; new token saved")
        return token
