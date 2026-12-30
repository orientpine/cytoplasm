"""no_agent wrapper for `mail-sync-watch` — MailOn collection every 10 minutes, 07:00-24:00 KST.

2026-10-19 (owner 00:04 KST asked for every minute; one run takes a median 61 s with a fresh
login, so the lead chose 10 minutes): ticks never overlap a running collection (a busy lock
skips the tick), and ``--now`` is YooDori's on-request collection that waits for a running one.

Every tick returns the real collection result (a failure prints one masked line and exits 1;
the timer runner owns failure counting). Successful zero-new-mail results are kept privately
in ``~/.local/state/autophagy/mail-sync/collection.json`` for doctor scheduled-jobs; only workday 09:00-19:59
KST ticks advance that quiet count, so evenings, weekends and public holidays never raise it. The retired
watch-failure ledger is neither read nor updated.

Issue #251: with the released ``mail-user-folders`` switch on, every collection also takes the
user folders (trash, spam and drafts never) of the last few days; off keeps the argv above.
``--now --user-folders [--since-days N]`` is the same scope asked through the YooDori gate.

Issue #256: other syncs store mail too (``--now``, the agent's own ``list --sync``, a node's
project-board sync), so a tick that finds nothing new proves nothing on its own. The quiet count
also starts over when the store's newest mail (the newest date the tick lists back) moved since
the last tick; only a store that stays as it was keeps counting. Every ``list --sync`` takes this
file's collection lock, so two syncs never write the store at once: the tick hands its held lock
to the wrapper it runs (``MAIL_SYNC_LOCK_FD``) instead of waiting on itself.

2026-12-29: a login the webmail refused stops every login on the mailon side (``login_guard``: the
page locks an account after a few failures), and this watcher tells the owner once, in his words.
Ticks after that say ``CRON-TIMER-SKIP``, so the open fault stays open, until the login settings
change or a person runs ``mail_wrapper.py login-release``. A webmail that is down is asked
again after 10, 20, 40, 80, then every 120 minutes, and every 10 again once a collection works.

2026-12-30: a slow webmail is not a dead one. When it answered in the failed run (the login fields were there,
or the kept session opened), the wait stops growing at 30 minutes, at 20 from 09:00 to 19:00 KST.
A run is one attempt; the next tick is the retry. Failures that go on for an hour open a fault, once
(``cron_timer_run.SLOW_SITE_OPEN_AFTER``).
"""
from __future__ import annotations

import fcntl
import importlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Final, NamedTuple

sys.path.insert(0, str(Path(__file__).resolve().parent))

WATCH_NAME: Final = "mail-sync-watch"
QUIET_NAME: Final = "mail-sync-quiet"
CLI: Final = Path("/srv/autophagy-skills/live/mail/scripts/mail_wrapper.py")
CLI_ENV: Final = "MAIL_SYNC_WRAPPER_CLI"
ALERT_AFTER_ENV: Final = "MAIL_SYNC_ALERT_AFTER"
QUIET_AFTER_ENV: Final = "MAIL_SYNC_QUIET_AFTER"
#: Most new mails one tick fetches; a backlog after an outage drains over a few ticks.
SYNC_LIMIT: Final = 50
#: Above the wrapper's own mailon timeout (MAIL_WRAPPER_TIMEOUT, default 900 s) plus its
#: SIGTERM grace, so the wrapper — not this tick — ends a slow sync.
TICK_TIMEOUT_SECONDS: Final = 1200
_ENV_SECRETS: Final = Path.home() / ".env.secrets"
LOCK_ENV: Final = "MAIL_SYNC_LOCK"
#: The held collection lock this tick hands to the wrapper it runs.
LOCK_FD_ENV: Final = "MAIL_SYNC_LOCK_FD"
#: --now waits at most this long for a running collection before giving up.
NOW_WAIT_SECONDS: Final = 1500
KST: Final = timezone(timedelta(hours=9))
RETRY_FIRST: Final = timedelta(minutes=10)
RETRY_MAX: Final = timedelta(hours=2)
#: The same for a webmail that answers but is slow, and between 09:00 and 19:00 KST.
RETRY_MAX_SLOW: Final = timedelta(minutes=30)
RETRY_MAX_SLOW_DAY: Final = timedelta(minutes=20)
#: A wait of whole ticks must not miss its tick by the timer's own jitter.
TICK_SLACK: Final = timedelta(minutes=1)
#: Failures the webmail had no part in (not_found: it answered, the store is still empty).
_LOCAL_FAILURES: Final = frozenset({"not_mounted", "config_error", "environment_error", "usage_error", "not_found"})
#: mailon ``login_guard`` stop kinds in the owner's words; an unknown one reads as a plain refusal.
_REFUSALS: Final = {
    "password": "아이디나 비밀번호가 맞지 않는다고 해요",
    "otp": "OTP 번호가 맞지 않는다고 해요(다음 번호로 한 번 더 해 봤어요)",
    "locked": "여러 번 틀려서 계정이 잠겼다고 해요",
    "email_code": "이메일로 보낸 인증번호를 넣으라고 해요",
    "password_expired": "비밀번호를 새로 바꾸라고 해요",
    "undecided": "세 번 연달아 로그인되지 않았는데 까닭을 알려 주지 않아요",
}
_REFUSED: Final = "로그인을 받아 주지 않아요"
_EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_LONG_DIGITS = re.compile(r"\d{5,}")


def _load_env_secrets(path: Path = _ENV_SECRETS) -> None:
    """no-agent cron hands the wrapper no secrets; the mailon login needs them (규약 b)."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return
    for raw in lines:
        key, separator, value = raw.strip().partition("=")
        if separator and key and not key.startswith("#") and key not in os.environ:
            os.environ[key] = value.strip().strip('"').strip("'")


def _redact(text: str) -> str:
    return _LONG_DIGITS.sub("[MASKED-NUM]", _EMAIL.sub("[MASKED-EMAIL]", text))


def _threshold(name: str, default: int) -> int:
    try:
        return max(1, int(os.environ.get(name, "")))
    except ValueError:
        return default


def _cli() -> Path:
    override = os.environ.get(CLI_ENV, "").strip()
    return Path(override).expanduser() if override else CLI


def _live_module(name: str):
    """A mail module, found beside the wrapper in the live mail skill.

    The node runs this file as a lone copy in ~/.hermes/scripts (automation.cron_timer_run), so a mail
    module it imports is not beside it; v2.7.41 failed every tick with No module named
    'mail_user_folders_mode' (owner card Q60, 2026-11-16).
    """
    live = str(_cli().parent)
    if live not in sys.path:
        sys.path.append(live)
    return importlib.import_module(name)


def _folders_mode():
    """The mail-user-folders switch module."""
    return _live_module("mail_user_folders_mode")


def _payload(stdout: str) -> dict:
    for line in reversed(stdout.strip().splitlines()):
        try:
            parsed = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(parsed, dict):
            return parsed
    return {}


def _scope() -> list[str]:
    """The periodic scope: the user folders only under the released switch."""
    mail_user_folders_mode = _folders_mode()

    return ["--user-folders"] if mail_user_folders_mode.mode() == "on" else []


def _now_scope(words: list[str]) -> list[str] | None:
    """``--now`` takes none, ``--user-folders`` or ``--user-folders --since-days N``; None refuses."""
    mail_user_folders_mode = _folders_mode()

    if not words:
        return _scope()
    if words in (["--user-folders"], ["--drafts"]):
        return words
    if (len(words) == 3 and words[:2] == ["--user-folders", "--since-days"] and words[2].isdigit()
            and 1 <= int(words[2]) <= mail_user_folders_mode.MAX_SINCE_DAYS):
        return [*words[:2], str(int(words[2]))]
    return None


def _newest(payload: dict) -> str | None:
    """The newest mail date the wrapper listed back from the store (rows come newest first)."""
    mails = payload.get("mails")
    dates = [mail["date"] for mail in mails if isinstance(mail, dict) and isinstance(mail.get("date"), str)
             and mail["date"]] if isinstance(mails, list) else []
    return max(dates, default=None)


class Collection(NamedTuple):
    """What one sync did. ``stop`` is mailon's refusal to log in (``kind``, ``since``); ``slow``: the webmail
    answered in the run that failed, so it is slow and not down."""

    collected: bool
    new: int | None = None
    newest: str | None = None
    detail: str = ""
    code: str = ""
    stop: dict | None = None
    slow: bool = False


def _collect(scope: list[str], held) -> Collection:
    """Run one sync under the held lock."""
    cli = _cli()
    if not cli.exists():
        return Collection(False, detail="mail skill is not mounted", code="not_mounted")
    try:
        result = subprocess.run(  # noqa: S603 — fixed argv, agent-owned script
            [sys.executable, str(cli), "list", "--sync", "--limit", str(SYNC_LIMIT), *scope],
            capture_output=True, text=True, timeout=TICK_TIMEOUT_SECONDS, check=False,
            cwd=str(Path.home()), env={**os.environ, LOCK_FD_ENV: str(held.fileno())},
            pass_fds=(held.fileno(),),
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        return Collection(False, detail=type(error).__name__)
    payload = _payload(result.stdout)
    sync = payload.get("sync") if isinstance(payload.get("sync"), dict) else {}
    if result.returncode == 0 and sync.get("exit_code") == 0:
        new = sync.get("new_mails")
        return Collection(True, new if isinstance(new, int) else None, _newest(payload))
    parts = [f"rc={result.returncode}"]
    error_code, signature = payload.get("error_code"), payload.get("failure_signature")
    if sync.get("fallback"):
        # mailon exit 3 (sync crashed) comes back as rc 0 with the store read instead, and its
        # signature sits in `sync`; it never met the exit 2 split. 2026-12-18: a slow webmail
        # crashed two ticks on the inbox folderUid after a CDP timeout and opened a fault on the
        # second one, because the line carried no browser_error for the timer runner's slow-site
        # hour. The same split names it now, with the wrapper's `slow_page_seen` (the run met a
        # slow page first): a crash on the page waits that hour, any other crash still opens on the
        # second tick. The flag goes only when set, so an older live mail skill keeps its call.
        signature = signature or sync.get("failure_signature") or "unclassified"
        if not error_code:
            split = _live_module("mailon_failure").classify_exit_two
            code = (split(signature, True) if sync.get("slow_page_seen") is True else split(signature))[0]
            error_code = code if code == "browser_error" else None
    if error_code:
        parts.append(f"error_code={error_code}")
    if signature:
        parts.append(f"failure_signature={signature}")
    if sync.get("fallback"):
        parts.append(f"fallback={sync['fallback']}")
    stop = payload.get("login_stop")
    answered = payload.get("webmail_answered") is True or sync.get("webmail_answered") is True
    return Collection(False, detail=_redact(" ".join(parts))[:200], code=error_code or "",
                      stop=stop if isinstance(stop, dict) else None,
                      slow=answered and error_code in ("browser_error", "timeout"))


def _now() -> datetime:
    return datetime.now(KST)


def _workday(moment: datetime, home: Path) -> bool:
    """Neither a weekend nor a Korean public holiday; the release tree holds the calendar."""
    root = str(_live_module("mail_runtime").repo_root())
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        from automation.kr_workday import is_workday
    except ImportError:
        # A code tree older than this copy has no calendar: weekends only, as before.
        print("KR-WORKDAY-UNAVAILABLE: 공휴일 모듈이 없어 주말만 뺍니다", file=sys.stderr)
        return moment.weekday() < 5
    return is_workday(moment.date(), home)


def collection_lock(wait_seconds: float):
    """The one collection at a time: return the held lock file, or None when still busy.

    ``mail_wrapper.py list --sync`` takes it too. A wrapper run by a tick that holds it gets the
    held lock's descriptor in ``MAIL_SYNC_LOCK_FD`` and keeps it, once that descriptor is the lock
    file itself; anything else queues like any other collection.
    """
    # Outside ~/.hermes on purpose: that tree is being retired on the node (no new paths there).
    path = Path(os.environ.get(LOCK_ENV, "")
                or Path.home() / ".local/state/autophagy/mail-sync.lock").expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    inherited = os.environ.get(LOCK_FD_ENV, "")
    if inherited.isdigit():
        try:
            same = os.path.samestat(os.fstat(int(inherited)), path.stat())
            if same:
                fcntl.flock(int(inherited), fcntl.LOCK_EX | fcntl.LOCK_NB)
                return os.fdopen(int(inherited), "a", closefd=False)
        except OSError:
            pass  # not the held lock after all: wait for it below
    handle = path.open("a")
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return handle
        except BlockingIOError:
            if time.monotonic() >= deadline:
                handle.close()
                return None
            time.sleep(2)


def now(words: list[str] | None = None) -> int:
    """YooDori's on-request collection: wait for a running one, then collect once."""
    scope = _now_scope(words or [])
    if scope is None:
        print(f"MAIL-SYNC-NOW refused: --now takes only --drafts or --user-folders "
              f"[--since-days 1-{_folders_mode().MAX_SINCE_DAYS}]")
        return 2
    _load_env_secrets()
    held = collection_lock(NOW_WAIT_SECONDS)
    if held is None:
        print("MAIL-SYNC-NOW busy: a collection is still running; try again shortly")
        return 1
    with held:
        done = _collect(scope, held)
    if done.collected:
        _collection_works()
        print(f"MAIL-SYNC-NOW ok new={done.new if done.new is not None else '?'}")
        return 0
    if done.stop:  # no waiting out a slow webmail any more: the next tick tells the owner
        _state_path("retry.json").unlink(missing_ok=True)
    print(f"MAIL-SYNC-NOW failed {done.detail}"[:300])
    return 1


def _state_path(name: str) -> Path:
    return Path.home() / ".local/state/autophagy/mail-sync" / name


def _read_state(name: str) -> dict:
    try:
        state = json.loads(_state_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return state if isinstance(state, dict) else {}


def _write_state(name: str, state: dict) -> None:
    path = _state_path(name)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(state) + "\n")
    os.replace(tmp, path)


def _collection_works() -> None:
    _state_path("retry.json").unlink(missing_ok=True)
    _state_path("login-stop.json").unlink(missing_ok=True)


def _waiting(now: datetime) -> bool:
    """Is a webmail that failed the last ticks still left alone?"""
    try:
        until = datetime.fromisoformat(str(_read_state("retry.json").get("not_before")))
    except ValueError:
        return False
    return now < until <= now + RETRY_MAX


def _wait_longer(started: datetime, *, slow: bool) -> None:
    last = _read_state("retry.json")
    # A webmail that was only slow until now and is down starts at the first wait again.
    failures = 1 if last.get("slow") is True and not slow else int(last.get("failures", 0)) + 1
    day = 9 <= started.astimezone(KST).hour < 19
    longest = (RETRY_MAX_SLOW_DAY if day else RETRY_MAX_SLOW) if slow else RETRY_MAX
    wait = min(RETRY_FIRST * 2 ** min(failures - 1, 10), longest)
    _write_state("retry.json", {"failures": failures, "slow": slow,
                                "not_before": (started + wait - TICK_SLACK).isoformat()})


def stop_text(kind: str) -> str:
    """What stopped and what the owner does to start it again."""
    why = _REFUSALS.get(kind, _REFUSED)
    return (f"기관메일(메일온) 받기를 멈췄어요. 메일온이 {why}. 계속 시도하면 계정이 잠길 수 있어서 "
            "더는 로그인하지 않아요. 보내기도 멈춰서, 그동안 ✅ 누르신 기관메일은 나가지 않으니 풀린 뒤 다시 요청해 주세요. "
            "먼저 mailon.kr 에 직접 로그인해 봐 주세요. 비밀번호나 OTP를 새로 바꾸셨으면 짱돌에게 "
            "\"메일온 비밀번호 바꿨어\"라고 말해 주세요. 새 값을 넣는 곳을 알려 드리고, 넣으면 저절로 다시 받아요. "
            "바꾼 것 없이 로그인이 잘 되면 짱돌에게 \"메일 다시 받아\"라고 말해 주세요.")


def _tell_owner(kind: str) -> bool:
    """One notice through the owner facade; False is tried again on the next tick."""
    root = str(_live_module("mail_runtime").repo_root())
    if root not in sys.path:
        sys.path.insert(0, root)
    try:
        from automation.interop import owner_message
        from automation.interop.owner_message import Action, OwnerMessage, Ref, Result
        from automation.owner_notice import notify_owner
    except ImportError as error:
        print(f"NOTIFY-FAIL {type(error).__name__}", file=sys.stderr)
        return False
    text = stop_text(kind)
    return notify_owner(text, message=OwnerMessage(
        subject_key="mail-sync-login-stop", subject="기관메일 받기 멈춤", fact=text,
        location=Ref(scope="none"), owner=Action("none"), agent_next=None, recovery="not_applicable",
        detail=Result("executed"),
        render_version="owner-ko-v5" if "owner-ko-v5" in getattr(owner_message, "RENDER_VERSIONS", ()) else "owner-ko-v1",
    ))


def _stopped(stop: dict) -> bool:
    """Tell the owner about this stop. True when he already knew, so the tick has nothing to add."""
    if _read_state("login-stop.json") == stop:
        return True
    if _tell_owner(str(stop.get("kind"))):
        _write_state("login-stop.json", stop)
    return False


def main() -> int:
    _load_env_secrets()
    started = _now()
    if _waiting(started):
        print("CRON-TIMER-SKIP reason=webmail-wait")
        return 0
    held = collection_lock(0)
    if held is None:
        # A collection (an on-request one) is running; the next tick follows it. The runner must not
        # count this tick as a success, or it closes an open fault without any login having worked.
        print("CRON-TIMER-SKIP reason=collection-busy")
        return 0
    with held:
        done = _collect(_scope(), held)
    if done.stop and _stopped(done.stop):
        print("CRON-TIMER-SKIP reason=login-stopped")
        return 0
    _record_collection(done, _now())
    if done.collected:
        _collection_works()
        return 0
    if done.stop:
        _state_path("retry.json").unlink(missing_ok=True)
    elif done.code not in _LOCAL_FAILURES:
        _wait_longer(started, slow=done.slow)
    print(f"{WATCH_NAME} error: {done.detail}"[:300])
    return 1


def _record_collection(done: Collection, now: datetime) -> None:
    """Keep the result doctor's meaning check needs, not another failure incident.

    The quiet count starts over when this tick stored mail or the store's newest mail moved since
    the last tick (another sync stored it first, issue #256); a store that stays put keeps counting.
    """
    previous = _read_state("collection.json")
    streak = int(previous.get("zero_weekday_streak", 0))
    seen = previous.get("newest_mail") if isinstance(previous.get("newest_mail"), str) else None
    moved = done.newest is not None and seen is not None and done.newest > seen
    local = now.astimezone(KST)
    if not _workday(local, Path.home()) or (done.collected and (done.new != 0 or moved)):
        streak = 0  # a day off or new mail starts over; Friday's count never alarms on Monday
    elif done.collected and 9 <= local.hour < 20:
        streak += 1
    _write_state("collection.json", {
        "last_run_at": now.isoformat(), "last_status": "ok" if done.collected else "error",
        "new_mails": done.new, "zero_weekday_streak": streak, "newest_mail": done.newest or seen})


if __name__ == "__main__":
    try:
        sys.exit(now(sys.argv[2:]) if sys.argv[1:2] == ["--now"] else main())
    except Exception as error:  # noqa: BLE001 — cron alert path: one masked line
        print(f"{WATCH_NAME} error: {_redact(str(error))[:300]}")
        sys.exit(1)
