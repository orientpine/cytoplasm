"""mailon stops logging in once the webmail refused the account (2026-12-29).

The collection used to put the same credentials in every 10 minutes after a refusal, and mailon.kr
locks an account after a few. The fake page answers as the real integratedLogin.js reports it
(``result`` / ``tf`` / ``msg`` reduced to flags by the submit script); the submit script itself was
run against a fake server in a real browser for this change.
"""
from __future__ import annotations

import contextlib
import importlib.util
import json
import re
import stat
import sys
import types
from dataclasses import dataclass, replace
from pathlib import Path

import pytest

_MAIL = Path(__file__).resolve().parents[2] / "skills" / "mail"
if str(_MAIL / "scripts") not in sys.path:
    sys.path.insert(0, str(_MAIL / "scripts"))
# Only the vendored package: vendor/ on sys.path would let its `tests` shadow the repo's.
if "mailon" not in sys.modules:
    _spec = importlib.util.spec_from_file_location(
        "mailon", _MAIL / "vendor/mailon/__init__.py", submodule_search_locations=[str(_MAIL / "vendor/mailon")])
    assert _spec is not None and _spec.loader is not None
    sys.modules["mailon"] = importlib.util.module_from_spec(_spec)
    _spec.loader.exec_module(sys.modules["mailon"])
for _name in ("pyotp", "dotenv", "bs4"):  # the vendor venv has them, the CI image does not
    if _name not in sys.modules and importlib.util.find_spec(_name) is None:
        _stub = types.ModuleType(_name)
        _stub.TOTP = _stub.load_dotenv = _stub.BeautifulSoup = object  # type: ignore[attr-defined]
        sys.modules[_name] = _stub

import mail_wrapper_read  # noqa: E402
import mailon_failure  # noqa: E402
from mailon import login as login_mod  # noqa: E402
from mailon import login_guard, session_store  # noqa: E402
from mailon import main as mailon_main  # noqa: E402
from mailon.browser import BrowserError  # noqa: E402
from mailon.login_guard import LoginError, LoginStopped, LoginUnanswered  # noqa: E402

LOGIN = "https://mailon.kr/integrated/login"
MAIL = "https://mailon.kr/mail"


@dataclass(frozen=True)
class _Cfg:
    data_dir: Path
    mailon_id: str = "qa@example.invalid"
    mailon_pw: str = "dummy"
    totp_secret: str = "AAAAAAAAAAAAAAAA"
    login_url: str = "https://mailon.kr/"


def _no(field: str, **flags: bool) -> dict:
    return {"key": "ok", "sent": True, "answer": {"status": 200, "ok": False, "field": field, **flags}}


OK = {"key": "ok", "sent": True, "answer": {"status": 200, "ok": True}}
PASSWORD, OTP = _no("0"), _no("2")
NOTHING: dict = {"key": None, "sent": False, "answer": None}


class _Webmail:
    """One answer per submit; ``OK`` goes on to ``lands``."""

    def __init__(self, *answers: dict, lands: str = MAIL) -> None:
        self.answers, self.lands = list(answers), lands
        self.submits = self.opens = 0
        self.url, self.seen, self.codes = "about:blank", dict(NOTHING), []
        self.cookies: list[dict] = []

    def open(self, _url: str) -> None:
        self.opens += 1
        self.url = LOGIN

    def current_url(self) -> str:
        return self.url

    def wait_ms(self, ms: int) -> None:
        _CLOCK["now"] += ms / 1000

    def find_click(self, *_a, **_k) -> None:
        raise BrowserError("no popup")

    def fill(self, ref: str, value: str) -> None:
        if "otp" in ref:
            self.codes.append(value)

    def eval_js(self, js: str) -> str:
        if js != login_mod._SUBMIT_JS:
            return '"ready"'
        self.submits += 1
        self.seen = self.answers.pop(0)
        if self.seen is OK:
            self.url = self.lands
        return '"ok"'

    def eval_json(self, js: str):
        return self.seen if js == login_mod._ANSWER_JS else "Sign in"


_CLOCK = {"now": 0.0}


@pytest.fixture(autouse=True)
def cfg(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> _Cfg:
    _CLOCK["now"] = 0.0
    monkeypatch.delenv("MAILON_SESSION_MAX_AGE_S", raising=False)
    monkeypatch.setattr(login_mod.time, "monotonic", lambda: _CLOCK["now"])
    monkeypatch.setattr(login_mod.time, "sleep", lambda s: _CLOCK.__setitem__("now", _CLOCK["now"] + s))
    monkeypatch.setattr(login_mod, "seconds_until_next_code", lambda: 30 - int(_CLOCK["now"]) % 30)
    monkeypatch.setattr(login_mod, "generate_code", lambda _secret: f"code-{int(_CLOCK['now']) // 30}")
    return _Cfg(tmp_path)


@pytest.mark.parametrize("answer,kind", [
    (PASSWORD, "password"), (_no("0", locked=True), "locked"), (_no("1", email=True), "email_code"),
    (_no("undefined"), "refused"),
])
def test_a_refusal_stops_every_later_login(cfg: _Cfg, answer: dict, kind: str) -> None:
    page = _Webmail(answer)
    with pytest.raises(LoginStopped) as first:
        login_mod.login(page, cfg)
    assert (first.value.kind, page.submits) == (kind, 1)
    # When: the next collection, a send, a name lookup try again with the same settings.
    later = _Webmail()
    with pytest.raises(LoginStopped) as again:
        login_mod.login(later, cfg)
    # Then: the site is not even opened, and it is still the same stop.
    assert later.opens == 0 and again.value.since == first.value.since


@pytest.mark.parametrize("message,locked", [
    ("Account locked after 5 failed sign-in attempts.\nReset your password to unlock.", True),
    ("비밀번호를 5회 틀려 계정이 잠겼습니다.", True), ("잠금 처리된 계정입니다.", True),
    ("You have failed sign-in attempts 3 times.\nYour access will be limited if you fail more than 5 times.", False),
    ("Your account will be locked after 5 failed attempts.", False), ("5회 틀리면 계정이 잠금됩니다.", False),
    ("5회 이상 틀리면 계정이 잠금 처리됩니다.", False), ("한 번 더 틀리면 계정이 잠깁니다.", False),
    ("계정이 잠금 상태입니다.", True), ("계정이 잠겨 있습니다.", True),
])
def test_only_a_lock_that_happened_reads_as_locked(message: str, locked: bool) -> None:
    assert login_mod._LOCKED in login_mod._SUBMIT_JS
    assert bool(re.search(login_mod._LOCKED, message, re.I)) is locked


def test_an_expired_password_is_not_a_login(cfg: _Cfg) -> None:
    with pytest.raises(LoginStopped) as stopped:
        login_mod.login(_Webmail(OK, lands="https://mailon.kr/changePassword"), cfg)
    assert stopped.value.kind == "password_expired"


@pytest.mark.parametrize("field", ["mailon_id", "mailon_pw", "totp_secret"])
def test_changed_settings_are_tried_again(cfg: _Cfg, field: str) -> None:
    with pytest.raises(LoginStopped):
        login_mod.login(_Webmail(PASSWORD), cfg)
    login_mod.login(_Webmail(OK), replace(cfg, **{field: "changed"}))


def test_a_person_can_release_the_stop(cfg: _Cfg, monkeypatch, capsys) -> None:
    with pytest.raises(LoginStopped):
        login_mod.login(_Webmail(PASSWORD), cfg)
    monkeypatch.setattr(mailon_main, "load_config", lambda: cfg)
    assert mailon_main.main(["login-release"]) == 0
    login_mod.login(_Webmail(OK), cfg)


def test_a_refused_otp_gets_the_next_code_once(cfg: _Cfg) -> None:
    page = _Webmail(OTP, OK)
    login_mod.login(page, cfg)
    assert page.submits == 2 and len(set(page.codes)) == 2


def test_a_second_refused_otp_stops_with_no_third_try(cfg: _Cfg) -> None:
    page = _Webmail(OTP, OTP)
    with pytest.raises(LoginStopped) as stopped:
        login_mod.login(page, cfg)
    assert (stopped.value.kind, page.submits) == ("otp", 2)


def test_the_otp_retry_is_not_renewed_by_a_run_that_died_between(cfg: _Cfg) -> None:
    class _Dies(_Webmail):
        def open(self, url: str) -> None:
            if self.submits:
                raise BrowserError("gone")
            super().open(url)

    with pytest.raises(BrowserError):
        login_mod.login(_Dies(OTP), cfg)
    page = _Webmail(OTP)
    with pytest.raises(LoginStopped):
        login_mod.login(page, cfg)
    assert page.submits == 1


@pytest.mark.parametrize("seen", [
    {"key": "failed", "sent": False, "answer": None},
    {"key": "asked", "sent": False, "answer": None},
    {"key": "ok", "sent": True, "answer": None},
    {"key": "ok", "sent": True, "answer": {"status": 502, "failed": True}},
    {"key": "ok", "sent": True, "answer": {"status": 0, "failed": True}},
])
def test_a_failing_server_never_stops_the_logins(cfg: _Cfg, seen: dict) -> None:
    for _ in range(login_guard.UNDECIDED_LIMIT + 2):
        with pytest.raises(LoginUnanswered) as failed:
            login_mod.login(_Webmail(seen), cfg)
    signature = mail_wrapper_read.classify_stderr(f"FAIL: {failed.value}")
    assert mailon_failure.classify_exit_two(signature)[0] == "browser_error"
    login_mod.login(_Webmail(OK), cfg)


@pytest.mark.parametrize("seen", [NOTHING, {"key": "ok", "sent": True, "answer": {"status": 200, "failed": True}}])
def test_logins_nobody_can_read_stop_after_the_third(cfg: _Cfg, seen: dict) -> None:
    for _ in range(login_guard.UNDECIDED_LIMIT):
        with pytest.raises(LoginError, match="login did not leave"):
            login_mod.login(_Webmail(seen), cfg)
    page = _Webmail(OK)
    with pytest.raises(LoginStopped) as stopped:
        login_mod.login(page, cfg)
    assert (stopped.value.kind, page.submits) == ("undecided", 0)


@pytest.mark.parametrize("url_answers", [False, True])
@pytest.mark.parametrize("busy", ["stderr=\u2717 CDP command timed out: Runtime.evaluate",
                                  "stderr=\u2717 Failed to read: Resource temporarily unavailable"])
def test_a_page_too_busy_after_the_submit_never_stops_the_logins(cfg: _Cfg, busy: str, url_answers: bool) -> None:
    class _Busy(_Webmail):
        def _slow(self, *_a) -> str:
            _CLOCK["now"] += 30
            raise BrowserError(f"agent-browser failed (1): cmd=get {busy}")

        def current_url(self) -> str:
            return self._slow() if self.submits and not url_answers else super().current_url()

        def eval_json(self, js: str):
            return self._slow()

        def wait_ms(self, ms: int) -> None:
            return self._slow() if self.submits else None

    for _ in range(login_guard.UNDECIDED_LIMIT + 2):
        page = _Busy(NOTHING)
        with pytest.raises(LoginUnanswered):
            login_mod.login(page, cfg)
        assert page.submits == 1
    login_mod.login(_Webmail(OK), cfg)


def test_a_page_script_that_throws_at_submit_never_stops_the_logins(cfg: _Cfg) -> None:
    class _Throws(_Webmail):
        def eval_js(self, js: str) -> str:
            if js == login_mod._SUBMIT_JS:
                raise BrowserError("cmd=eval --stdin stderr=\u2717 Evaluation error: ReferenceError: $ is not defined")
            return super().eval_js(js)

    for _ in range(login_guard.UNDECIDED_LIMIT + 2):
        with pytest.raises(LoginUnanswered):
            login_mod.login(_Throws(), cfg)
    login_mod.login(_Webmail(OK), cfg)


def test_a_page_busy_for_a_moment_still_logs_in(cfg: _Cfg) -> None:
    class _Blinks(_Webmail):
        blinks = 1

        def current_url(self) -> str:
            if self.submits and self.blinks:
                self.blinks -= 1
                raise BrowserError("agent-browser timed out after 90s: get url")
            return super().current_url()

    login_mod.login(_Blinks(OK), cfg)


def test_a_submit_still_waiting_for_its_answer_is_no_reason_to_stop(cfg: _Cfg) -> None:
    # Given: one short of the limit, and a send whose submit the server has not answered yet.
    for _ in range(login_guard.UNDECIDED_LIMIT - 1):
        with pytest.raises(LoginError):
            login_mod.login(_Webmail(NOTHING), cfg)
    waiting = login_guard.LoginGuard(cfg)
    with waiting.exclusive():
        waiting.submitting()
        # When: a collection looks at the same record meanwhile, and the server then fails.
        login_guard.LoginGuard(cfg).check()
        assert session_store.restore(_Session(), cfg) is None
        waiting.not_judged()
    # Then: nothing was stopped.
    login_mod.login(_Webmail(OK), cfg)


def test_a_login_that_works_starts_the_count_over(cfg: _Cfg) -> None:
    for answers in ((NOTHING,), (NOTHING,), (OK,), (NOTHING,), (NOTHING,), (OK,)):
        with pytest.raises(LoginError) if answers == (NOTHING,) else contextlib.nullcontext():
            login_mod.login(_Webmail(*answers), cfg)


def test_the_state_file_is_private_and_holds_no_secret(cfg: _Cfg) -> None:
    with pytest.raises(LoginStopped):
        login_mod.login(_Webmail(PASSWORD), cfg)
    path = cfg.data_dir / login_guard.STATE_NAME
    text = path.read_text()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not any(secret in text for secret in (cfg.mailon_id, cfg.mailon_pw, cfg.totp_secret))


def test_an_unreadable_state_file_means_no_login(cfg: _Cfg) -> None:
    (cfg.data_dir / login_guard.STATE_NAME).write_text("{")
    page = _Webmail(OK)
    with pytest.raises(LoginStopped):
        login_mod.login(page, cfg)
    assert page.opens == 0


def test_the_wrapper_reads_the_stop_from_the_fail_line(cfg: _Cfg) -> None:
    with pytest.raises(LoginStopped) as stopped:
        login_mod.login(_Webmail(PASSWORD), cfg)
    line = f"FAIL: {stopped.value}"
    assert mail_wrapper_read.login_stop(line) == {"kind": "password", "since": stopped.value.since}
    signature = mail_wrapper_read.classify_stderr(line)
    assert mailon_failure.classify_exit_two(signature, slow_page_seen=True)[0] == "auth_error"
    assert mail_wrapper_read.login_stop("FAIL: x snippet='login stopped: kind=a since=1'") is None


# --------------------------------------------------- the collection's session


class _Scraper:
    all_folders = False

    def __init__(self, alive: bool = True) -> None:
        self.alive = alive

    def resolve_inbox_folder_uid(self) -> str:
        self.waited_for_rows = True
        self.folder_uid = "1"
        return "1"

    folder_uid: str | None = None

    def fetch_list_page(self, _page: int, timeout_s: int | None = None) -> dict | None:
        self.asked = (self.folder_uid, timeout_s)
        return {"result": True} if self.alive else None


class _Session(_Webmail):
    """A webmail whose cookie is good while ``valid``."""

    def __init__(self, *answers: dict, valid: bool = True) -> None:
        super().__init__(*answers)
        self.valid = valid

    def open(self, url: str) -> None:
        super().open(url)
        if self.cookies and self.valid:
            self.url = MAIL

    def load_state(self, path: Path) -> None:
        assert stat.S_IMODE(path.stat().st_mode) == 0o600
        self.cookies = json.loads(path.read_text())["cookies"]

    def save_state(self, path: Path) -> None:
        path.write_text(json.dumps({"cookies": [{"name": "s", "value": "v", "domain": "mailon.kr"},
                                                {"name": "ad", "value": "v", "domain": "other.example"}]}))

    def clear_cookies(self) -> None:
        self.cookies = []


def _collect_once(cfg: _Cfg, page: _Session, *, alive: bool = True) -> int:
    scraper = _Scraper(alive)
    session_store.save(page, cfg, mailon_main._enter_mailbox(page, cfg, scraper), scraper.folder_uid or "")
    return page.submits


class _SlowSession(_Session):
    """The mail page's load passes agent-browser's limit; ``reached`` is the address it shows then."""

    why = "✗ Operation timed out. The page may still be loading or the element may not exist."

    def __init__(self, *answers: dict, reached: str = MAIL, valid: bool = True) -> None:
        super().__init__(*answers, valid=valid)
        self.reached, self.url_waits = reached, []

    def open(self, url: str) -> None:
        super().open(url)
        if url == MAIL:
            self.url = self.reached
            raise BrowserError(f"agent-browser failed (1): cmd=open stderr={self.why}")

    def current_url(self, timeout: int | None = None) -> str:
        self.url_waits.append(timeout)
        if timeout and self.mute:
            raise BrowserError("agent-browser timed out after 5s: get url")
        return self.url

    mute = False
    no_tree: list | None = None
    tree_after: int | None = 0  # how many questions until the page has its folder tree; None: never
    asked = 0

    def eval_js(self, js: str, timeout: int | None = None) -> str:
        if "mailboxTree" not in js:
            return super().eval_js(js) if timeout is None else "null"
        self.asked += 1
        there = self.tree_after is not None and self.asked > self.tree_after
        return json.dumps([{"nodeId": "49529", "text": "Sent", "actionType": 4, "folderType": 0}] if there else self.no_tree)


def test_a_slow_mail_page_keeps_the_session_when_the_list_answers(cfg: _Cfg) -> None:
    _collect_once(cfg, _Session(OK))
    page, scraper = _SlowSession(), _Scraper()

    assert mailon_main._enter_mailbox(page, cfg, scraper) and page.submits == 0
    assert scraper.asked == ("1", session_store.SLOW_LIST_S) and not hasattr(scraper, "waited_for_rows")
    assert page.url_waits == [session_store.SLOW_URL_S]


@pytest.mark.parametrize(("reached", "alive"), [(MAIL, False), (LOGIN, True), ("about:blank", True)])
def test_a_slow_page_with_no_good_session_costs_exactly_one_login(cfg: _Cfg, reached: str, alive: bool) -> None:
    _collect_once(cfg, _Session(OK))
    page = _SlowSession(OK, reached=reached)
    assert _collect_once(cfg, page, alive=alive) == 1
    assert page.opens == 2  # the mail page once, the login page once


@pytest.mark.parametrize("no_tree", [None, []])
@pytest.mark.parametrize(("tree_after", "logins"), [(0, 0), (1, 0), (None, 1)])
def test_a_slow_page_is_kept_for_the_folders_only_with_its_folder_tree(
    cfg: _Cfg, tree_after: int | None, logins: int, no_tree: list | None,
) -> None:
    # Without the tree the user folders and the drafts would be skipped in a run that reads as a success.
    _collect_once(cfg, _Session(OK))
    page = _SlowSession(OK)
    page.tree_after, page.no_tree = tree_after, no_tree
    mailon_main._enter_mailbox(page, cfg, _Scraper(), tree=True)
    assert page.submits == logins and bool(page.cookies) == (logins == 0)


@pytest.mark.parametrize(("folders", "needed"), [(["inbox"], False), (["inbox", "sent"], True), (["inbox", "sent", "user"], True)])
def test_a_collection_of_more_than_the_inbox_asks_for_the_folder_tree(cfg: _Cfg, monkeypatch, folders, needed) -> None:
    class _Entered(Exception):
        pass

    def enter(*_a, tree: bool = False) -> float:
        raise _Entered(tree)

    monkeypatch.setattr(mailon_main, "_enter_mailbox", enter)
    monkeypatch.setattr(mailon_main, "InboxScraper", lambda *_a, **_k: None)
    settings = type("Settings", (), {"attachments_dir": cfg.data_dir})()
    with pytest.raises(_Entered) as entered:
        mailon_main._sync_once(None, settings, None, folders, None, None, [0])
    assert entered.value.args == (needed,)


@pytest.mark.parametrize("silent", ["address", "list"])
def test_a_slow_page_that_stops_answering_costs_exactly_one_login(cfg: _Cfg, silent: str) -> None:
    class _Silent(_Scraper):
        def fetch_list_page(self, _page: int, timeout_s: int | None = None) -> dict | None:
            if timeout_s:
                raise BrowserError(f"agent-browser timed out after {timeout_s}s: eval --stdin")
            return {"result": True}

    _collect_once(cfg, _Session(OK))
    page = _SlowSession(OK)
    page.mute = silent == "address"
    mailon_main._enter_mailbox(page, cfg, _Silent() if silent == "list" else _Scraper())
    assert page.submits == 1 and page.cookies == []


def test_an_address_that_never_answers_is_not_asked_again(cfg: _Cfg) -> None:
    _collect_once(cfg, _Session(OK))
    page = _SlowSession(OK)
    page.why = "✗ CDP command timed out: Page.navigate"
    assert _collect_once(cfg, page) == 1
    assert session_store.SLOW_URL_S not in page.url_waits


def test_a_slow_page_with_a_refused_login_still_stops(cfg: _Cfg) -> None:
    _collect_once(cfg, _Session(OK))
    with pytest.raises(LoginStopped):
        _collect_once(cfg, _SlowSession(PASSWORD, reached=LOGIN))
    with pytest.raises(LoginStopped):
        _collect_once(cfg, _SlowSession(OK))


def test_a_session_kept_before_the_inbox_was_noted_logs_in_when_the_page_is_slow(cfg: _Cfg) -> None:
    page = _Session(OK)
    session_store.save(page, cfg, mailon_main._enter_mailbox(page, cfg, _Scraper()))
    assert _collect_once(cfg, _SlowSession(OK)) == 1


def test_the_next_collection_reuses_the_session(cfg: _Cfg) -> None:
    assert _collect_once(cfg, _Session(OK)) == 1
    path = cfg.data_dir / session_store.SESSION_NAME
    assert stat.S_IMODE(path.stat().st_mode) == 0o600 and "other.example" not in path.read_text()
    assert _collect_once(cfg, _Session()) == 0


def test_an_expired_or_mute_session_costs_exactly_one_login(cfg: _Cfg) -> None:
    _collect_once(cfg, _Session(OK))
    assert _collect_once(cfg, _Session(OK, valid=False)) == 1
    assert _collect_once(cfg, _Session(OK), alive=False) == 1


@pytest.mark.parametrize("text", ["{", "[]", '{"logged_in_at": 1, "url": "u", "salt": "s", "fingerprint": "f"}'])
def test_a_broken_session_file_costs_one_login(cfg: _Cfg, text: str) -> None:
    (cfg.data_dir / session_store.SESSION_NAME).write_text(text)
    assert _collect_once(cfg, _Session(OK)) == 1


def test_a_collection_that_fails_leaves_no_session_behind(cfg: _Cfg) -> None:
    _collect_once(cfg, _Session(OK))
    mailon_main._enter_mailbox(_Session(), cfg, _Scraper())  # and then crashes before the save
    assert session_store.restore(_Session(), cfg) is None


def test_the_session_ends_with_its_age_the_settings_or_the_knob(cfg: _Cfg, monkeypatch) -> None:
    _collect_once(cfg, _Session(OK))
    assert _collect_once(replace(cfg, mailon_pw="changed"), _Session(OK)) == 1
    real = session_store.time.time
    monkeypatch.setattr(session_store.time, "time", lambda: real() + session_store.MAX_AGE_S + 1)
    assert _collect_once(replace(cfg, mailon_pw="changed"), _Session(OK)) == 1
    monkeypatch.setenv("MAILON_SESSION_MAX_AGE_S", "0")
    assert _collect_once(replace(cfg, mailon_pw="changed"), _Session(OK)) == 1
    assert not (cfg.data_dir / session_store.SESSION_NAME).exists()


def test_a_stopped_account_is_not_collected_through_an_old_session(cfg: _Cfg) -> None:
    _collect_once(cfg, _Session(OK))
    with pytest.raises(LoginStopped):
        login_mod.login(_Webmail(PASSWORD), cfg)  # a send that was refused
    page = _Session()
    with pytest.raises(LoginStopped):
        _collect_once(cfg, page)
    assert page.opens == 0
    # And a release does not bring it back: the credentials themselves must work.
    login_guard.release(cfg.data_dir)
    assert _collect_once(cfg, _Session(OK)) == 1
