"""A sync gets one more attempt inside the same run when the page was only slow.

From 2026-11-30 the 10-minute collection failed about one run in four (2026-12-01: 6 of 20
afternoon runs) while login worked every time: agent-browser ends an eval at a fixed 30 s CDP
limit and an open at a fixed 30 s socket read, and the webmail page had become slow enough to
cross them. One fresh attempt in the same run recovers it; a second failure, or any failure
that is not a slow page (a rejected login above all), ends the run exactly as before.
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

from mailon import login as login_mod  # noqa: E402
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


@pytest.mark.parametrize("first", (CDP_TIMEOUT, DAEMON_BUSY, NO_INBOX_UID))
def test_a_slow_page_once_is_recovered_inside_the_same_run(run_sync, capsys, first) -> None:
    # When: the first attempt dies on a slow page and the second goes through.
    rc, run = run_sync([first, None])

    # Then: the run succeeds, after a TOTP-step pause, with a fresh browser each time, and the
    # mail the first attempt saved is still counted.
    assert rc == 0
    assert (run.opened, run.closed) == (2, 2)
    assert run.pauses == [mailon_main.SYNC_RETRY_PAUSE_S] == [30.0]
    assert run.finished == [("ok", 2, "")]
    assert capsys.readouterr().out.startswith("OK: 2 new mail(s)")


@pytest.mark.parametrize(("failure", "rc"), ((CDP_TIMEOUT, 2), (NO_INBOX_UID, 3)))
def test_a_page_slow_twice_fails_the_run_as_before(run_sync, capsys, failure, rc) -> None:
    # When: both attempts die on the slow page.
    code, run = run_sync([failure, failure])

    # Then: exactly one retry, and the run ends with the exit code and record it had before.
    assert code == rc
    assert (run.opened, run.closed, len(run.pauses)) == (2, 2, 1)
    assert [status for status, _new, _err in run.finished] == ["fail"]
    assert str(failure) in run.finished[0][2]
    assert f"FAIL: {failure}" in capsys.readouterr().err


@pytest.mark.parametrize("failure", (
    LoginError("login did not leave /integrated/login. url=https://webmail.example.invalid/"),
    # The rejection carries the page's own text, which may quote a slow-page marker.
    LoginError("login did not leave /integrated/login. snippet='CDP command timed out'"),
    BrowserError("agent-browser failed (1): cmd=eval --stdin stderr=Evaluation error: x is null"),
))
def test_a_rejected_login_or_another_failure_is_never_retried(run_sync, failure) -> None:
    # When: the first attempt fails on something that is not a slow page.
    rc, run = run_sync([failure, None])

    # Then: no second login is tried - a credential rejection must never be repeated.
    assert rc == 2
    assert (run.opened, run.closed, run.pauses) == (1, 1, [])
    assert [status for status, _new, _err in run.finished] == ["fail"]


def test_a_failure_after_the_credentials_were_submitted_is_never_retried(run_sync) -> None:
    # Given: the page timed out while the login outcome was being read, after the submit.
    after_submit = BrowserError(str(CDP_TIMEOUT), command="get")
    after_submit.credentials_submitted = True

    # When
    rc, run = run_sync([after_submit, None])

    # Then: the credentials are not sent a second time - the first may have been a rejection.
    assert rc == 2
    assert (run.opened, run.pauses) == (1, [])


@pytest.mark.parametrize(("first_attempt_s", "retried"), ((299.0, True), (301.0, False)))
def test_only_a_first_attempt_inside_the_budget_is_retried(
    run_sync, monkeypatch, first_attempt_s, retried,
) -> None:
    # Given: a first attempt that took this long by the run's own clock (default budget 300 s,
    # so 300 + 30 s pause + the slowest whole run seen, 537 s, fits the wrapper's 900 s).
    # Only mailon.main reads the synthetic clock: other threads (xdist's worker channel) call
    # time.monotonic too and must neither consume it nor see it.
    clock = iter((0.0, first_attempt_s))
    real_monotonic = mailon_main.time.monotonic

    def monotonic() -> float:
        if sys._getframe(1).f_globals.get("__name__") == mailon_main.__name__:
            return next(clock, first_attempt_s)
        return real_monotonic()

    monkeypatch.setattr(mailon_main.time, "monotonic", monotonic)

    # When: it dies on a slow page.
    rc, run = run_sync([CDP_TIMEOUT, None])

    # Then
    assert (rc == 0, run.opened) == ((True, 2) if retried else (False, 1))


def test_the_waits_follow_the_node_settings(run_sync, monkeypatch) -> None:
    # Given: a node that tunes the pause; an unparsable value falls back, never to zero.
    monkeypatch.setenv("MAILON_SYNC_RETRY_PAUSE_S", "45")
    assert run_sync([CDP_TIMEOUT, None])[1].pauses == [45.0]
    monkeypatch.setenv("MAILON_SYNC_RETRY_PAUSE_S", "soon")
    assert run_sync([CDP_TIMEOUT, None])[1].pauses == [30.0]


def test_the_second_attempt_is_cut_before_the_wrapper_timeout(run_sync, monkeypatch) -> None:
    # Given: a first attempt that failed at 299 s by the run's clock, and a second attempt that
    # would hang; the alarm is recorded instead of armed so nothing waits on real time.
    clock = iter((0.0, 299.0))
    real_monotonic = mailon_main.time.monotonic

    def monotonic() -> float:
        if sys._getframe(1).f_globals.get("__name__") == mailon_main.__name__:
            return next(clock, 299.0)
        return real_monotonic()

    alarms: list[int] = []
    monkeypatch.setattr(mailon_main.time, "monotonic", monotonic)
    monkeypatch.setattr(mailon_main.signal, "alarm", alarms.append)

    class _Hang(_Run):
        def sync_once(self, *a, retry_until):
            if self.opened == 2:
                # The alarm fires inside a per-mail loop that logs any Exception and goes on,
                # like _sync_user_folders and the attachment retries do.
                for _mail in range(3):
                    try:
                        mailon_main.signal.getsignal(mailon_main.signal.SIGALRM)(None, None)
                    except Exception:  # noqa: BLE001, S112 - the loop under test swallows these
                        continue
            return super().sync_once(*a, retry_until=retry_until)

    previous = mailon_main.signal.getsignal(mailon_main.signal.SIGALRM)
    try:
        rc, hang = run_sync([CDP_TIMEOUT, None], _Hang)
    finally:
        mailon_main.signal.signal(mailon_main.signal.SIGALRM, previous)

    # Then: the alarm left 840 - 299 = 541 s, it ended the run as a recorded failure and was
    # cleared, and both browsers were closed.
    assert alarms == [541, 0]
    assert rc == 3
    assert (hang.opened, hang.closed) == (2, 2)


class _SubmittingBrowser:
    """Login page that takes the submit, then times out reading where it went."""

    def open(self, _url, timeout=180) -> None:
        pass

    def eval_js(self, js: str) -> str:
        return '"ok"' if "typeof login" in js else '"ready"'

    def find_click(self, *_a, **_k) -> None:
        raise BrowserError("no popup")

    def wait_ms(self, _ms) -> None:
        pass

    def fill(self, _ref, _value) -> None:
        pass

    def eval_json(self, _js: str):
        raise BrowserError(str(CDP_TIMEOUT), command="eval")

    def current_url(self) -> str:
        raise BrowserError(str(CDP_TIMEOUT), command="get")


def test_login_marks_a_failure_after_the_submit(tmp_path, monkeypatch) -> None:
    # Given: a login whose form went out before the page timed out, or before the browser broke.
    monkeypatch.setenv("MAILON_LOGIN_LEAVE_S", "0")
    monkeypatch.setattr(login_mod, "seconds_until_next_code", lambda: 25)
    monkeypatch.setattr(login_mod, "generate_code", lambda _secret: "000000")
    cfg = SimpleNamespace(login_url="https://webmail.example.invalid/", mailon_id="qa",
                          mailon_pw="qa", totp_secret="qa", data_dir=tmp_path)

    broken = _SubmittingBrowser()
    broken.current_url = lambda: (_ for _ in ()).throw(BrowserError("gone", command="get"))

    # When
    with pytest.raises(login_mod.LoginUnanswered) as busy:
        login_mod.login(_SubmittingBrowser(), cfg)
    with pytest.raises(BrowserError) as raised:
        login_mod.login(broken, cfg)

    # Then: the sync can tell it must not log in again.
    assert raised.value.credentials_submitted is True
    assert not mailon_main._transient_sync_failure(raised.value)
    assert not mailon_main._transient_sync_failure(busy.value)
