"""P5: gateway-free bounded scan; real SQLite claims arbitrate overlapping ticks."""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import threading
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, unquote, urlsplit

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills/mail/scripts"))
import digest_reaction_actions as actions  # noqa: E402
import digest_reaction_scan as scan  # noqa: E402
import mail_triage_watch as wrapper  # noqa: E402
import triage_cli  # noqa: E402
import triage_confirm  # noqa: E402
import triage_gate  # noqa: E402
import triage_store  # noqa: E402
from test_mail_digest_reactions import _NOW, BOT, OWNER  # noqa: E402

from automation.cron_schedule import ScheduleError, on_calendar  # noqa: E402
from automation.cron_timer import Job, render  # noqa: E402
from automation.cron_timer_run import SCRIPT_SKIP, trouble  # noqa: E402
from automation.deploy_declarations import all_declarations  # noqa: E402


def test_mode_calls_only_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given: every full-tick effect would fail.
    calls = []
    monkeypatch.setattr(triage_cli.triage_mode, "effective_mode", lambda: "full-go")
    monkeypatch.setattr(scan, "run", lambda: calls.append("scan"))
    monkeypatch.setattr(triage_cli.triage_gate, "list_drafts", lambda: pytest.fail("draft polling"))
    monkeypatch.setattr(triage_cli, "cmd_watch", lambda _a: pytest.fail("full watch"))
    # When: the dedicated CLI handler executes.
    assert triage_cli.cmd_digest_reactions_only(argparse.Namespace()) == 0
    # Then: only the reaction scan ran.
    assert calls == ["scan"]


def test_wrapper_mode_selects_only_reaction_cli(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given: a mounted CLI and intercepted subprocess.
    calls = []
    monkeypatch.setattr(wrapper, "CLI", Path(__file__))
    monkeypatch.setattr(wrapper, "_load_env_secrets", lambda: None)
    monkeypatch.setattr(wrapper, "_announce", lambda **_kw: pytest.fail("full-tick streak"))
    monkeypatch.setattr(sys, "argv", ["mail_triage_watch.py", "--digest-reactions-only"])
    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "", "")
    monkeypatch.setattr(wrapper.subprocess, "run", run)
    # When: the public wrapper mode runs.
    assert wrapper.main() == 0
    # Then: credentials/runtime propagation uses the same wrapper, never watch.
    assert calls[0][0][-1] == "digest-reactions-only"
    assert "AUTOPHAGY_REPO_ROOT" in calls[0][1]["env"]


class Discord(BaseHTTPRequestHandler):
    """A Discord that answers message lists and reactor lists, or refuses; it keeps every path it was asked."""

    threads: dict[str, list[dict]]
    pressed: dict[tuple[str, str], list[dict]]
    refuse: dict[str, int]
    broken: dict[str, int]
    token: str
    asked: list[str]

    def do_GET(self) -> None:  # noqa: N802 — http.server's name
        self.asked.append(self.path)
        url = urlsplit(self.path)
        parts = url.path.strip("/").split("/")  # channels/<id>/messages[/<id>/reactions/<emoji>]
        code = 401 if self.headers["Authorization"] != f"Bot {self.token}" else self.refuse.get(parts[1], 200)
        body: object = {"code": 0, "message": "refused"}
        if code == 200 and len(parts) == 3:
            query = parse_qs(url.query)
            later = [m for m in self.threads[parts[1]] if int(m["id"]) > int(query.get("after", ["0"])[0])]
            body = later[:int(query["limit"][0])][::-1]  # the hundred next after it, newest first, as Discord does
        elif code == 200:
            code = self.broken.get(parts[3], 200)
            body = self.pressed[parts[3], unquote(parts[5])]
        data = json.dumps(body).encode()
        self.send_response(code)
        if code == 429:
            self.send_header("Retry-After", "0")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: object) -> None:
        pass


@pytest.fixture
def discord(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    handler = type("Fake", (Discord,), {"threads": {}, "pressed": {}, "refuse": {}, "broken": {}, "token": "good", "asked": []})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setenv("TRIAGE_DB", str(tmp_path / "triage.db"))
    monkeypatch.setattr(triage_confirm, "API", f"http://127.0.0.1:{server.server_port}")
    monkeypatch.setattr(triage_confirm, "bot_token", lambda: "good")
    monkeypatch.setattr(triage_confirm, "owner_id", lambda: OWNER["id"])
    yield handler
    server.shutdown()
    server.server_close()


def _cards(discord, thread: str, first: int, count: int, *, others: int = 0) -> list[str]:
    """``count`` mail cards in ``thread``, each followed by ``others`` plain messages; nobody pressed anything."""
    ids = [str(first + n * (others + 1)) for n in range(count)]
    untouched = [{"emoji": {"name": emoji}, "count": 1, "me": True} for emoji in actions.EMOJIS]
    discord.threads.setdefault(thread, []).extend(
        {"id": str(n), "reactions": untouched if str(n) in ids else []}
        for n in range(first, first + count * (others + 1)))
    triage_store.record_digest_run(triage_gate.db_path(), "2026-10-15T23:00:00Z", [{
        "item_no": n, "uid": f"u-{message}", "subject": "s", "sender_masked": "h", "category": "important",
        "flags": "", "summary": "", "note": "", "recv_date": "", "reply_key": f"k-{message}",
        "message_id": message, "channel_id": thread} for n, message in enumerate(ids, 1)])
    return ids


def _press(discord, thread: str, card: str, emoji: str = actions.BODY_EMOJI) -> None:
    message = next(m for m in discord.threads[thread] if m["id"] == card)
    message["reactions"] = [{"emoji": {"name": e}, "count": 1 + (e == emoji), "me": True} for e in actions.EMOJIS]
    discord.pressed[card, emoji] = [BOT, OWNER]


@pytest.fixture
def ran(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []
    monkeypatch.setattr(actions, "_run", lambda action, card, _n: seen.append((card["message_id"], action)) or "done")
    return seen


def test_twenty_cards_of_one_thread_cost_one_read(discord, ran) -> None:
    cards = _cards(discord, "7", 1000, 20)

    assert scan.run(now=_NOW) == 0
    assert len(discord.asked) == 1
    _press(discord, "7", cards[13])
    assert scan.run(now=_NOW) == 1
    assert ran == [(cards[13], "body")]
    assert len(discord.asked) == 3  # the thread, and who pressed


def test_a_press_already_handled_is_not_asked_about_again(discord, ran) -> None:
    cards = _cards(discord, "7", 1000, 2)
    _press(discord, "7", cards[0])
    scan.run(now=_NOW)
    discord.asked.clear()

    assert [scan.run(now=_NOW) for _ in range(5)] == [0] * 5
    assert len(discord.asked) == 5 and len(ran) == 1


def test_cards_past_the_first_hundred_messages_are_reached(discord, ran) -> None:
    cards = _cards(discord, "7", 1000, 9, others=40)  # 369 messages
    _press(discord, "7", cards[8])

    assert scan.run(now=_NOW) == 1
    assert ran == [(cards[8], "body")]
    assert len([path for path in discord.asked if "/reactions/" not in path]) <= 5


def test_a_deleted_card_is_passed_over(discord, ran) -> None:
    cards = _cards(discord, "7", 1000, 3)
    discord.threads["7"] = [m for m in discord.threads["7"] if m["id"] != cards[1]]
    _press(discord, "7", cards[2])

    assert scan.run(now=_NOW) == 1
    assert ran == [(cards[2], "body")]


@pytest.mark.parametrize("trouble_with_one", [404, 500])
def test_one_card_that_cannot_be_read_does_not_hold_up_its_thread(discord, ran, trouble_with_one) -> None:
    cards = _cards(discord, "7", 1000, 2)
    for card in cards:
        _press(discord, "7", card)
    discord.broken = {cards[0]: trouble_with_one}

    assert scan.run(now=_NOW) == 1
    assert ran == [(cards[1], "body")]
    discord.broken = {}
    assert scan.run(now=_NOW + timedelta(seconds=20)) == 1  # and its own press is not lost


def test_a_pass_that_ends_inside_a_thread_goes_on_there(discord, ran, monkeypatch) -> None:
    monkeypatch.setattr(scan, "READ_LIMIT", 3)
    for thread in ("7", "8"):
        _cards(discord, thread, int(thread) * 1000, 1)
    long = _cards(discord, "9", 9000, 3, others=80)  # 243 messages, and one read left when its turn comes
    _press(discord, "9", long[2])

    assert sum(scan.run(now=_NOW + timedelta(seconds=20 * n)) for n in range(3)) == 1


def test_a_thread_whose_cards_were_all_deleted_is_no_refusal(discord, ran) -> None:
    cards = _cards(discord, "7", 1000, 2)
    discord.threads["7"] = [{"id": "999", "reactions": []}]  # only what stood above the cards is left

    assert [scan.run(now=_NOW), scan.run(now=_NOW + timedelta(seconds=20))] == [0, 0] and cards


def test_a_missing_token_fails_the_tick_aloud(discord, ran, monkeypatch) -> None:
    _cards(discord, "7", 1000, 1)

    def none() -> str:
        raise triage_gate.GateError("no token", 3)

    monkeypatch.setattr(triage_confirm, "bot_token", none)
    with pytest.raises(triage_gate.GateError):
        scan.run(now=_NOW)
    assert discord.asked == []


def test_threads_take_turns_when_one_pass_cannot_read_them_all(discord, ran, monkeypatch) -> None:
    monkeypatch.setattr(scan, "READ_LIMIT", 2)
    for thread in ("7", "8", "9"):
        _press(discord, thread, _cards(discord, thread, int(thread) * 1000, 1)[0])

    assert [scan.run(now=_NOW) for _ in range(2)] == [2, 1]
    assert [card for card, _ in ran] == ["7000", "8000", "9000"]


def test_a_running_action_is_not_started_twice(discord, monkeypatch) -> None:
    _press(discord, "7", _cards(discord, "7", 1000, 1)[0])
    calls = []

    def run(action, _card, _attempt):
        calls.append(action)
        assert scan.run(now=_NOW) == 0  # the scan's own lock
        assert actions.run_card("1000", now=_NOW) == 0  # the gateway hears the same press
        return "done"

    monkeypatch.setattr(actions, "_run", run)
    monkeypatch.setattr(triage_confirm, "_api", _with_single_reads(triage_confirm._api, discord))
    assert scan.run(now=_NOW) == 1
    assert calls == ["body"]


def _with_single_reads(api, discord):
    def call(method, path, payload=None):
        parts = path.strip("/").split("/")
        if method == "GET" and len(parts) == 4 and parts[2] == "messages":
            return next(m for m in discord.threads[parts[1]] if m["id"] == parts[3])
        return api(method, path, payload)
    return call


def test_a_refused_token_stops_the_reads_and_a_new_one_starts_them_at_once(discord, ran, monkeypatch) -> None:
    _press(discord, "7", _cards(discord, "7", 1000, 20)[0])
    discord.token = "changed"

    with pytest.raises(scan.Stopped) as first:
        scan.run(now=_NOW)
    assert first.value.asked and first.value.code == 401 and len(discord.asked) == 1
    for seconds in range(20, 3600, 20):  # the next hour's passes
        with pytest.raises(scan.Stopped) as later:
            scan.run(now=_NOW + timedelta(seconds=seconds))
        assert not later.value.asked
    assert len(discord.asked) == 1

    monkeypatch.setattr(triage_confirm, "bot_token", lambda: "changed")
    assert scan.run(now=_NOW + timedelta(seconds=3580)) == 1
    assert len(ran) == 1


def test_a_refusal_that_ends_by_itself_is_noticed_within_the_hour(discord, ran) -> None:
    _press(discord, "7", _cards(discord, "7", 1000, 1)[0])
    discord.token = "elsewhere"
    for moment in (_NOW, _NOW + timedelta(hours=1, seconds=1)):  # still refused: asked once more
        with pytest.raises(scan.Stopped) as stop:
            scan.run(now=moment)
    assert stop.value.asked and len(discord.asked) == 2

    discord.token = "good"
    assert scan.run(now=_NOW + timedelta(hours=2, seconds=2)) == 1


def test_one_closed_thread_waits_an_hour_and_the_others_go_on(discord, ran) -> None:
    _cards(discord, "7", 7000, 1)
    open_card = _cards(discord, "8", 8000, 1)[0]
    discord.refuse["7"] = 403

    for seconds in range(0, 200, 20):
        assert scan.run(now=_NOW + timedelta(seconds=seconds)) == 0
    assert sum("/7/" in path for path in discord.asked) == 1
    _press(discord, "8", open_card)
    assert scan.run(now=_NOW + timedelta(seconds=220)) == 1
    discord.refuse.clear()
    scan.run(now=_NOW + timedelta(seconds=3601))
    assert sum("/7/" in path for path in discord.asked) == 2


def test_a_bot_shut_out_of_every_thread_stops(discord, ran) -> None:
    for thread in ("7", "8"):
        _cards(discord, thread, int(thread) * 1000, 1)
        discord.refuse[thread] = 403
    news = []
    for seconds in range(0, 400, 20):
        with pytest.raises(scan.Stopped) as stop:
            scan.run(now=_NOW + timedelta(seconds=seconds))
        news.append((stop.value.code, stop.value.asked))
    assert news == [(403, True)] + [(403, False)] * 19 and len(discord.asked) == 2

    discord.refuse.clear()
    assert scan.run(now=_NOW + timedelta(seconds=3601)) == 0
    assert len(discord.asked) == 4


@pytest.mark.parametrize("new_token", [False, True])
@pytest.mark.parametrize("between", ["503", "429", "no cards"])
def test_a_check_that_proves_nothing_is_no_recovery(discord, ran, monkeypatch, between, new_token) -> None:
    _cards(discord, "7", 1000, 1)
    discord.refuse["7"] = 401
    with pytest.raises(scan.Stopped):
        scan.run(now=_NOW)

    if between == "no cards":
        monkeypatch.setattr(actions, "recent_threads", lambda _now: {})
    else:
        discord.refuse["7"] = int(between)
    if new_token:
        monkeypatch.setattr(triage_confirm, "bot_token", lambda: "changed")
        discord.token = "changed"
    for minutes in range(61, 71):
        with pytest.raises(scan.Stopped) as stop:
            scan.run(now=_NOW + timedelta(minutes=minutes))
        assert not stop.value.asked


def test_the_runner_opens_one_fault_and_closes_it_only_when_a_thread_was_read(
        discord, ran, monkeypatch, tmp_path, capsys) -> None:
    """The timer's own delivery over a day: refused, an unclear check, refused again, then let in."""
    from automation import cron_timer_run as runner

    monkeypatch.setattr("automation.notice_bot.fault_channel", lambda *_a, **_k: "1")
    monkeypatch.setattr(triage_cli.triage_mode, "effective_mode", lambda: "full-go")
    _cards(discord, "7", 1000, 1)
    job, real = Job("mail-digest-reactions", "every 20s", "x.py", deliver="discord"), scan.run

    def tick(minutes: int, answer: int) -> None:
        discord.refuse["7"] = answer
        monkeypatch.setattr(scan, "run", lambda: real(now=_NOW + timedelta(minutes=minutes)))
        rc = triage_cli.cmd_digest_reactions_only(argparse.Namespace())
        said = capsys.readouterr()
        text = said.err if rc else said.out  # what the wrapper passes on
        if not (rc == 0 and SCRIPT_SKIP.fullmatch(text.strip())):
            runner.deliver(tmp_path, job, rc, text, now=_NOW + timedelta(minutes=minutes))

    for minutes, answer in ((0, 401), (1, 401), (61, 503), (62, 503), (130, 401), (131, 200), (200, 200)):
        tick(minutes, answer)
    ledger = (tmp_path / ".hermes/state/zz-alerts/faults.jsonl").read_text(encoding="utf-8").splitlines()
    assert [json.loads(line)["kind"] for line in ledger] == ["fault-open", "fault-close"]
    assert json.loads(ledger[1])["ts"].startswith((_NOW + timedelta(minutes=200)).strftime("%Y-%m-%dT%H"))


def test_a_thread_longer_than_one_pass_is_read_on_where_it_stopped(discord, ran, monkeypatch) -> None:
    monkeypatch.setattr(scan, "READ_LIMIT", 2)
    cards = _cards(discord, "7", 1000, 9, others=99)  # 900 messages
    _press(discord, "7", cards[8])

    assert sum(scan.run(now=_NOW + timedelta(seconds=20 * n)) for n in range(5)) == 1


def test_a_thread_whose_history_is_hidden_is_no_empty_thread(discord, ran) -> None:
    card = _cards(discord, "7", 1000, 1)[0]
    messages, discord.threads["7"] = discord.threads["7"], []  # what Discord answers without the right to read history

    with pytest.raises(scan.Stopped) as stop:
        scan.run(now=_NOW)
    assert stop.value.asked and stop.value.code == 403
    discord.threads["7"] = messages
    _press(discord, "7", card)
    assert scan.run(now=_NOW + timedelta(seconds=3601)) == 1


def test_a_discord_that_is_down_is_asked_less_and_less_and_then_as_before(discord, ran) -> None:
    _cards(discord, "7", 1000, 1)
    discord.refuse["7"] = 503
    for seconds in range(0, 3600, 20):
        assert scan.run(now=_NOW + timedelta(seconds=seconds)) == 0
    assert 3 < len(discord.asked) < 25  # 180 passes

    discord.refuse.clear()
    later = _NOW + timedelta(hours=2)
    before = len(discord.asked)
    for seconds in range(0, 100, 20):
        scan.run(now=later + timedelta(seconds=seconds))
    assert len(discord.asked) == before + 5


def test_a_rate_limit_puts_the_next_passes_off(discord, ran, monkeypatch) -> None:
    _cards(discord, "7", 1000, 1)
    calls = []

    def limited(*_args):
        calls.append(1)
        raise HTTPError("https://discord.invalid", 429, "rate limited", {"Retry-After": "75"}, None)

    monkeypatch.setattr(triage_confirm, "_api", limited)
    assert [scan.run(now=_NOW + timedelta(seconds=s)) for s in (0, 20, 60, 76)] == [0] * 4
    assert len(calls) == 2


def test_the_state_of_the_former_scan_is_read(discord, ran) -> None:
    _press(discord, "7", _cards(discord, "7", 1000, 1)[0])
    triage_gate.db_path().with_suffix(".reaction-scan.json").write_text('{"cursor": 17, "after": 0}')

    assert scan.run(now=_NOW) == 1


@pytest.mark.parametrize("code", [401, 403])
def test_the_owner_is_told_once_in_words_the_runner_keeps(code, monkeypatch, capsys) -> None:
    monkeypatch.setattr(triage_cli.triage_mode, "effective_mode", lambda: "full-go")
    asked = iter([True, False])

    def stopped():
        raise scan.Stopped(code, asked=next(asked))

    monkeypatch.setattr(scan, "run", stopped)
    assert triage_cli.cmd_digest_reactions_only(argparse.Namespace()) == 1
    line = capsys.readouterr().err.strip()
    found = trouble(Job("mail-digest-reactions", "every 20s", "x.py"), 1, [line])
    assert "error_code=auth_error" in found.kind.split("|")[1]
    assert found.reason == line.removeprefix("error_code=auth_error ")  # nothing cut off or left out
    assert triage_cli.cmd_digest_reactions_only(argparse.Namespace()) == 0
    assert SCRIPT_SKIP.fullmatch(capsys.readouterr().out.strip())


@pytest.mark.parametrize(("rc", "out", "err", "shown"), [
    (0, "DIGEST-REACTION action=body\n", "", ""),
    (0, "CRON-TIMER-SKIP reason=discord-refused\n", "", "CRON-TIMER-SKIP reason=discord-refused\n"),
    (0, "DIGEST-REACTION action=body\nCRON-TIMER-SKIP reason=discord-refused\n", "",
     "CRON-TIMER-SKIP reason=discord-refused\n"),
    (1, "", "error_code=auth_error 멈췄어요\n", "error_code=auth_error 멈췄어요\n"),
])
def test_the_wrapper_passes_on_only_what_the_runner_needs(rc, out, err, shown, monkeypatch, capsys) -> None:
    monkeypatch.setattr(wrapper, "CLI", Path(__file__))
    monkeypatch.setattr(wrapper, "_load_env_secrets", lambda: None)
    monkeypatch.setattr(wrapper.subprocess, "run", lambda argv, **_k: subprocess.CompletedProcess(argv, rc, out, err))
    assert wrapper.digest_card("", scan=True) == rc
    assert capsys.readouterr().out == shown


def test_a_failed_read_leaves_a_line_in_the_journal(monkeypatch, capsys) -> None:
    monkeypatch.setattr(wrapper, "CLI", Path(__file__))
    monkeypatch.setattr(wrapper, "_load_env_secrets", lambda: None)
    monkeypatch.setattr(wrapper.subprocess, "run", lambda argv, **_k: subprocess.CompletedProcess(
        argv, 0, "", "DIGEST-REACTION-READ-FAIL thread=7 err=HTTP 503\n"))
    assert wrapper.digest_card("", scan=True) == 0
    said = capsys.readouterr()
    assert said.out == "" and "err=HTTP 503" in said.err


def test_twenty_second_declaration_renders_timer() -> None:
    # Given: the production manifest.
    root = Path(__file__).resolve().parents[2]
    row = next(row for row in all_declarations(root) if row.destination == "mail-digest-reactions")
    # When: the real timer renderer converts its declaration.
    service, timer = render(Job(row.destination, row.attr("schedule"), row.attr("script")), root="/runtime", timezone="")
    # Then: the runner uses its existing named-job lock and a 20-second calendar.
    assert row.account == "agent" and row.attr("runner") == "systemd"
    assert row.attr("schedule") == "every 20s"
    assert "OnCalendar=*-*-* *:*:00/20\n" in timer
    assert "--name mail-digest-reactions --script mail_digest_reactions_watch.py" in service
    assert on_calendar("every 60s") == "*-*-* *:*:00"
    with pytest.raises(ScheduleError):
        on_calendar("every 17s")
