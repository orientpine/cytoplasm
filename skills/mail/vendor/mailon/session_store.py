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
from dataclasses import dataclass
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
#: agent-browser's words for a page that was reached but did not finish loading. An address that never answered ends
#: with "CDP command timed out: Page.navigate" instead; asking anything of that tab only waits longer.
_STILL_LOADING: Final = "page may still be loading"
#: After a page that did not finish loading: how long its address, then the mail list, may take to answer (seconds).
SLOW_URL_S: Final = 5
SLOW_LIST_S: Final = 10


@dataclass(frozen=True, slots=True)
class Saved:
    """A session that reached the mail page. ``slow``: the page did not finish loading, so ask the mail list for
    ``inbox_uid`` itself instead of waiting for the rows."""

    logged_in_at: float
    inbox_uid: str = ""
    slow: bool = False


def _path(cfg: Config) -> Path:
    return Path(cfg.data_dir) / SESSION_NAME


def restore(browser: AgentBrowser, cfg: Config) -> Saved | None:
    """Open the mailbox with the saved session, or return None to log in.

    ``open`` waits for the full page load under agent-browser's 25 s limit, which mailon.kr passes on slow days while
    the session is good (2026-12-30: from 01:50 UTC on, every collection logged in again). An address that already is
    the mail page's is kept, as the login page's is.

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
        inbox_uid = str(saved.get("inbox_uid") or "")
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
            slow = _open(browser, url, inbox_uid)
            now_at = browser.current_url(SLOW_URL_S) if slow else browser.current_url()
        except BrowserError as error:
            log.warning("the saved session did not open: %s", error)
            browser.clear_cookies()
            return None
    if _on_login_page(now_at) or urlsplit(now_at).path != urlsplit(url).path:
        log.info("the saved session has expired")
        browser.clear_cookies()
        return None
    log.info("reusing the session of %.0f min ago%s", (time.time() - logged_in_at) / 60,
             "; the page is still loading" if slow else "")
    return Saved(logged_in_at, inbox_uid, slow)


def _open(browser: AgentBrowser, url: str, inbox_uid: str) -> bool:
    """Open the mail page; True when it did not finish loading in time but the mail list can be asked without it."""
    try:
        browser.open(url)
    except BrowserError as error:
        if not inbox_uid or _STILL_LOADING not in str(error).lower():
            raise
        return True
    return False


def save(browser: AgentBrowser, cfg: Config, logged_in_at: float, inbox_uid: str = "") -> None:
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
        write_private(_path(cfg), {"logged_in_at": logged_in_at, "url": url, "cookies": cookies, "inbox_uid": inbox_uid,
                                   "salt": salt, "fingerprint": fingerprint(cfg, salt)})
    except (BrowserError, OSError, ValueError) as error:
        log.warning("the session was not kept for the next collection: %s", error)
