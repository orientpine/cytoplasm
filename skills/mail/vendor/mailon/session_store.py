"""Hand one collection's webmail session to the next, so most collections need no login.

The session cookies are worth a login until they expire, so they get what the credentials beside
them have: the same account, a 0600 file in a 0700 directory. Only the collection uses them; it runs
one at a time under its own lock, while sends and name lookups keep logging in for themselves
(2026-09-07: two runs sharing one session broke each other).

The file is taken away before it is used and written again only after a collection that worked, so a
session that misbehaves costs one login and is never tried twice.
"""
from __future__ import annotations

import json
import logging
import secrets
import tempfile
import time
from pathlib import Path
from typing import Final
from urllib.parse import urlsplit

from .browser import AgentBrowser, BrowserError
from .config import Config, env_seconds
from .login import _on_login_page
from .login_guard import LoginGuard, LoginStopped, fingerprint, write_private


log = logging.getLogger(__name__)

SESSION_NAME: Final = "sync-session.json"
#: A full login at least this often; 0 (node knob MAILON_SESSION_MAX_AGE_S) logs in every time.
MAX_AGE_S: Final = 8 * 3600.0


def _path(cfg: Config) -> Path:
    return Path(cfg.data_dir) / SESSION_NAME


def restore(browser: AgentBrowser, cfg: Config) -> float | None:
    """Open the mailbox with the saved session. Returns when its login was, or None to log in.

    Reaching the mail page is not yet proof: the caller still asks the mail list for an answer. A
    session that fails leaves no cookie behind, or the login page would send the browser past its form.
    """
    path = _path(cfg)
    try:
        LoginGuard(cfg).check()
    except LoginStopped:
        path.unlink(missing_ok=True)  # after a release the credentials themselves must work
        raise
    try:
        saved = json.loads(path.read_text(encoding="utf-8"))
        path.unlink()
        logged_in_at, url, cookies = float(saved["logged_in_at"]), str(saved["url"]), list(saved["cookies"])
        usable = (saved["fingerprint"] == fingerprint(cfg, saved["salt"])
                  and 0 <= time.time() - logged_in_at < env_seconds("MAILON_SESSION_MAX_AGE_S", MAX_AGE_S))
    except FileNotFoundError:
        return None
    except (ValueError, KeyError, TypeError):
        path.unlink(missing_ok=True)
        return None
    if not usable:
        return None
    with tempfile.TemporaryDirectory(dir=cfg.data_dir) as folder:
        state = Path(folder) / "state.json"
        write_private(state, {"cookies": cookies, "origins": []})
        try:
            browser.load_state(state)
            browser.open(url)
            now_at = browser.current_url()
        except BrowserError as error:
            log.warning("the saved session did not open: %s", error)
            browser.clear_cookies()
            return None
    if _on_login_page(now_at) or urlsplit(now_at).path != urlsplit(url).path:
        log.info("the saved session has expired")
        browser.clear_cookies()
        return None
    log.info("reusing the session of %.0f min ago", (time.time() - logged_in_at) / 60)
    return logged_in_at


def save(browser: AgentBrowser, cfg: Config, logged_in_at: float) -> None:
    """Keep the cookies of a collection that worked. Best effort: the mail is already stored."""
    if env_seconds("MAILON_SESSION_MAX_AGE_S", MAX_AGE_S) == 0:
        return
    host = urlsplit(cfg.login_url).hostname or ""
    try:
        url = browser.current_url()
        with tempfile.TemporaryDirectory(dir=cfg.data_dir) as folder:
            state = Path(folder) / "state.json"
            browser.save_state(state)
            cookies = json.loads(state.read_text(encoding="utf-8")).get("cookies") or []
        cookies = [c for c in cookies if str(c.get("domain", "")).lstrip(".") == host]
        if not cookies or _on_login_page(url) or urlsplit(url).hostname != host:
            log.info("no session to keep for the next collection")
            return
        salt = secrets.token_hex(16)
        write_private(_path(cfg), {"logged_in_at": logged_in_at, "url": url, "cookies": cookies,
                                   "salt": salt, "fingerprint": fingerprint(cfg, salt)})
    except (BrowserError, OSError, ValueError) as error:
        log.warning("the session was not kept for the next collection: %s", error)
