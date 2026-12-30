"""Stop logging in once the webmail refused the account, until someone changes something.

WHY (2026-12-29): the collection logs in afresh every 10 minutes, 102 times a day, and a refused
login changed nothing about the next one. mailon.kr locks an account after a few failed sign-ins
(its login page can say "Account locked after {0} failed sign-in attempts. Reset your password to
unlock."), so a changed password
would have locked the owner's mail within the hour.

One private file in the runtime's data directory holds the decision for every command that logs in
(sync, send, resolve, the attachment fetch): they all go through ``login.login``. A stop ends when
the id, password, TOTP secret or login address differ from the refused ones, or when a person runs
``python -m mailon.main login-release``. A webmail that is down or slow never stops anything here.
"""
from __future__ import annotations

import contextlib
import fcntl
import hashlib
import json
import logging
import os
import secrets
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Final

from .config import Config


log = logging.getLogger(__name__)

STATE_NAME: Final = "login-guard.json"
LOCK_NAME: Final = "login-guard.lock"
#: Submitted logins in a row that ended with no readable answer (neither refused, nor accepted, nor
#: a server failure). Node logs 2026-07-30..12-29: 8,674 of 8,691 submits ended as a login, so a
#: third one in a row is a page this code no longer understands.
UNDECIDED_LIMIT: Final = 3


class LoginError(RuntimeError):
    pass


class LoginStopped(LoginError):
    """The webmail refused this account, now or earlier: no login until something changes.

    The message is a contract: skills/mail/scripts/mailon_interface.py reads
    ``login stopped: kind=<kind> since=<time>`` from the FAIL line.
    """

    def __init__(self, kind: str, since: str) -> None:
        super().__init__(f"login stopped: kind={kind} since={since} "
                         "(no login until the login settings change or `login-release` is run)")
        self.kind = kind
        self.since = since


class LoginUnanswered(LoginError):
    """The login page or its server failed before judging the credentials."""


def write_private(path: Path, body: dict) -> None:
    """Atomic owner-only write: the same mode as the file the credentials live in."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        json.dump(body, handle)
    os.replace(tmp, path)


def fingerprint(cfg: Config, salt: str) -> str:
    """Tells changed login settings from the same ones; the settings cannot be read back.

    The TOTP secret is random and long, so hashing it along with the password leaves nothing to guess.
    """
    raw = json.dumps([salt, cfg.mailon_id, cfg.mailon_pw, cfg.totp_secret, cfg.login_url])
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def release(data_dir: Path) -> bool:
    """A person decided to try again. True when a stop or a count was there to clear."""
    path = Path(data_dir) / STATE_NAME
    existed = path.exists()
    path.unlink(missing_ok=True)
    return existed


class LoginGuard:
    def __init__(self, cfg: Config) -> None:
        self._cfg = cfg
        self._path = Path(cfg.data_dir) / STATE_NAME

    @contextlib.contextmanager
    def exclusive(self) -> Iterator[None]:
        """One submit at a time across processes, so a refusal is known before the next submit.

        The kernel drops the lock with its holder, and every holder is ended by its caller's timeout.
        """
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with (self._path.parent / LOCK_NAME).open("a") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)
            yield

    def check(self) -> None:
        """Raise LoginStopped when this account is stopped. Reads only, so it needs no lock."""
        stop = self._load().get("stop")
        if stop:
            raise LoginStopped(str(stop["kind"]), str(stop["since"]))

    def submitting(self) -> None:
        """Count the submit before it goes out, so a run killed in the middle still counts.

        Under ``exclusive`` like every write here: only then is the count free of a submit that is
        still waiting for its answer, and may three of them become a stop.
        """
        self.check()
        state = self._load()
        if state.get("undecided", 0) >= UNDECIDED_LIMIT:
            raise self.stop("undecided")
        self._save({**state, "undecided": state.get("undecided", 0) + 1})

    def not_judged(self) -> None:
        """The last submit reached no verdict because the page or the server failed."""
        state = self._load()
        self._save({**state, "undecided": max(0, state.get("undecided", 0) - 1)})

    def otp_retry_left(self) -> bool:
        """True once per run of failures: a code can miss by clock skew, a second miss is no skew."""
        state = self._load()
        if state.get("otp_refused"):
            return False
        self._save({**state, "otp_refused": True, "undecided": max(0, state.get("undecided", 0) - 1)})
        return True

    def stop(self, kind: str) -> LoginStopped:
        since = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._save({**self._load(), "stop": {"kind": kind, "since": since}})
        log.error("the webmail refused the login (%s); no further login", kind)
        return LoginStopped(kind, since)

    def accepted(self) -> None:
        self._path.unlink(missing_ok=True)

    def _load(self) -> dict:
        """The state of the current login settings; another account's or password's is dropped."""
        try:
            state = json.loads(self._path.read_text(encoding="utf-8"))
            same = state["fingerprint"] == fingerprint(self._cfg, state["salt"])
        except FileNotFoundError:
            return {}
        except (ValueError, KeyError, TypeError):
            # Written atomically, so this is not ours. Not knowing is no reason to log in.
            since = datetime.fromtimestamp(self._path.stat().st_mtime, timezone.utc)
            raise LoginStopped("state_unreadable", since.isoformat(timespec="seconds")) from None
        return state if same else {}

    def _save(self, state: dict) -> None:
        salt = state.get("salt") or secrets.token_hex(16)
        write_private(self._path, {**state, "salt": salt, "fingerprint": fingerprint(self._cfg, salt)})
