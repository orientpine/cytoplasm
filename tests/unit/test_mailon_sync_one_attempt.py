"""A sync is one attempt, also when the page was only slow: the next tick is the retry.

From 2026-12-01 to 2026-12-30 a slow page got a second attempt in the same run. Of 15 that were
recorded 8 failed as well, the others took 4 to 9 minutes, and they cost the slow webmail 9 more logins.
"""
from __future__ import annotations

import sys
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

_ROOT = Path(__file__).resolve().parents[2]
_VENDOR = _ROOT / "skills" / "mail" / "vendor"

for _name in ("pyotp", "dotenv", "bs4"):
    if _name not in sys.modules:
        try:
            __import__(_name)
        except ImportError:
            _stub = types.ModuleType(_name)
            _stub.TOTP = _stub.load_dotenv = _stub.BeautifulSoup = object  # type: ignore[attr-defined]
            sys.modules[_name] = _stub
for _path in (_VENDOR, _ROOT / "skills" / "mail" / "scripts"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from mailon import main as mailon_main  # noqa: E402
from mailon.browser import BrowserError  # noqa: E402
from mailon.login import LoginError  # noqa: E402

CDP_TIMEOUT = BrowserError(
    "agent-browser failed (1): cmd=eval --stdin stderr=✗ CDP command timed out: Runtime.evaluate",
    command="eval")
DAEMON_BUSY = BrowserError(
    "agent-browser failed (1): cmd=open https://webmail.example.invalid/ stderr=✗ Failed to read: "
    "Resource temporarily unavailable (os error 11) (after 5 retries - daemon may be busy or "
    "unresponsive)", command="open")
NO_INBOX_UID = RuntimeError("could not resolve inbox folderUid from DOM after 31 attempt(s)")


class _Run:
    def __init__(self, outcomes: list[BaseException | None]) -> None:
        self.outcomes = list(outcomes)
        self.opened = 0
        self.closed = 0
        self.pauses: list[float] = []
        self.finished: list[tuple[str, int, str]] = []

    def browser(self, _cfg):
        self.opened += 1
        run = self

        class _Browser:
            def close(self) -> None:
                run.closed += 1

        return _Browser()

    def sync_once(self, _browser, _cfg, _db, _folders, _args, _since, counted, *, retry_until):
        counted[0] += 1  # each attempt saves one new mail before its outcome
        outcome = self.outcomes.pop(0)
        if outcome is not None:
            raise outcome
        return 0, 0


@pytest.fixture
def run_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    def _run(outcomes: list[BaseException | None], run_cls: type[_Run] = _Run) -> tuple[int, _Run]:
        run = run_cls(outcomes)

        class _Db:
            def __init__(self, _path) -> None:
                pass

            def start_run(self) -> int:
                return 1

            def finish_run(self, _run_id, *, status, new_mails=0, error=None) -> None:
                run.finished.append((status, new_mails, error or ""))

            def attachment_stats(self) -> dict:
                return {"ok": 0, "fail": 0}

        monkeypatch.setattr(mailon_main, "load_config", lambda: SimpleNamespace(
            logs_dir=tmp_path / "logs", state_db_path=tmp_path / "state.db"))
        monkeypatch.setattr(mailon_main, "_setup_logging", lambda *_a, **_k: None)
        monkeypatch.setattr(mailon_main, "StateDB", _Db)
        monkeypatch.setattr(mailon_main, "_make_browser", run.browser)
        monkeypatch.setattr(mailon_main, "_sync_once", run.sync_once)
        monkeypatch.setattr(mailon_main.time, "sleep", run.pauses.append)
        args = SimpleNamespace(folders="inbox", limit=1, full_scan=False, since_days=None)
        return mailon_main.cmd_sync(args), run

    return _run


@pytest.mark.parametrize(("failure", "rc"), (
    (CDP_TIMEOUT, 2), (DAEMON_BUSY, 2), (NO_INBOX_UID, 3), (LoginError("login did not leave /integrated/login"), 2),
))
def test_a_run_that_fails_ends_after_one_attempt(run_sync, capsys, failure, rc) -> None:
    code, run = run_sync([failure, None])

    assert code == rc
    assert (run.opened, run.closed, run.pauses) == (1, 1, [])
    # The mail it saved before it broke is counted.
    [(status, new, error)] = run.finished
    assert (status, new) == ("fail", 1) and str(failure) in error
    assert f"FAIL: {failure}" in capsys.readouterr().err


def test_a_run_that_works_is_recorded_once(run_sync, capsys) -> None:
    rc, run = run_sync([None])

    assert (rc, run.opened, run.closed, run.finished) == (0, 1, 1, [("ok", 1, "")])
    assert capsys.readouterr().out.startswith("OK: 1 new mail(s)")
