"""Earlier digest cards catch up with what happened after their run (owner 2026-12-11).

Owner: "회신 완료 하지 않았어?" — the reply check ran once, when a mail first joined a
digest, so a reply sent after that run left its card at "↩️ 회신 필요". Each run now
looks again at recent cards still waiting, and a mail handled through another reply can
be marked "✅ 처리됨" by its reply key. New file: test_mail_digest.py is pinned by an FS3
completion record (tests/AGENTS.md).
"""

from __future__ import annotations

import argparse
import io
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.error import HTTPError

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills/mail/scripts"))

import triage_cli  # noqa: E402
import triage_confirm  # noqa: E402
import triage_digest  # noqa: E402
import triage_gate  # noqa: E402
import triage_mode  # noqa: E402
import triage_store  # noqa: E402

from tests.unit.test_mail_digest_kst import host_zone as host_zone  # noqa: E402

_OWNER = "owner@inst.example"
_PARTNER = '"상대" <partner@corp.example>'
_SUBJECT = "[기관] 부재사유 문의"
_RECV = "2026-12-11T10:30:00"  # naive, as MailOn stores it on the node (KST)
_KEY = "1211-1300-1"


@pytest.fixture(autouse=True)
def _seoul_host(host_zone) -> None:
    host_zone("Asia/Seoul")


def _body(to: str) -> str:
    return f'---\nto: "{to}"\ncc: ""\n---\n\nSynthetic body'


def _sent(uid: str, date: str, subject: str = "Re: " + _SUBJECT) -> dict:
    return {"uid": uid, "folder": "sent", "subject": subject, "sender": _OWNER, "date": date}


class _Node:
    def __init__(self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
        self.db = tmp_path / "triage.db"
        self.sent: list[dict] = []
        self.edits: list[tuple[str, str, str]] = []
        self.edit_error: Exception | None = None
        self.archived = False
        self.rearchive_error = False
        self.failing_messages: dict[str, Exception] = {}
        self.thread_patches: list[dict] = []
        self.bodies = {"u-1": _body(_OWNER)}
        monkeypatch.setenv("TRIAGE_DB", str(self.db))
        monkeypatch.setenv("MAILON_ID", _OWNER)
        monkeypatch.setattr(triage_mode, "effective_mode", lambda: "full-go")
        transport = triage_digest.triage_transport
        monkeypatch.setattr(transport, "_list_mails", lambda _limit, _sync: [])
        monkeypatch.setattr(transport, "_sent_mails", lambda _limit: list(self.sent))
        monkeypatch.setattr(transport, "_get_mail", self._get_mail)
        monkeypatch.setattr(triage_confirm, "edit_message", self._edit)
        monkeypatch.setattr(triage_confirm, "_api", self._api)

    def _get_mail(self, uid: str) -> dict:
        if uid.startswith("u-"):
            return {"uid": uid, "subject": _SUBJECT, "sender": _PARTNER, "date": _RECV,
                    "body": self.bodies.get(uid, _body(_OWNER))}
        return {"uid": uid, "body": self.bodies[uid]}

    def _api(self, method: str, path: str, payload: dict) -> dict:
        assert (method, path) == ("PATCH", "/channels/c-thread")
        self.thread_patches.append(payload)
        if payload["archived"] and self.rearchive_error:
            raise OSError("discord down")
        self.archived = bool(payload["archived"])
        return {}

    def _edit(self, channel_id: str, message_id: str, content: str) -> None:
        if self.edit_error is not None:
            raise self.edit_error
        if message_id in self.failing_messages:
            raise self.failing_messages[message_id]
        if self.archived:
            raise HTTPError("https://discord.invalid", 400, "Bad Request", None,  # type: ignore[arg-type]
                            io.BytesIO(b'{"code": 50083}'))
        self.edits.append((channel_id, message_id, content))

    def seed(self, *, flags: str = "reply_needed", sent_at: datetime | None = None,
             note: str = "", calendar_card: str = "", cards: int = 1, message_id: str = "m-1") -> None:
        stamp = (sent_at or datetime.now(UTC)).isoformat()
        triage_store.record_digest_run(self.db, stamp, [{
            "item_no": n, "uid": f"u-{n}", "subject": _SUBJECT, "sender_masked": "h",
            "category": "important", "flags": flags, "summary": "부재사유를 묻는 메일",
            "note": note, "recv_date": _RECV, "reply_key": _KEY[:-1] + str(n),
            "message_id": message_id if n == 1 else f"m-{n}",
            "channel_id": "c-thread", "calendar_card": calendar_card,
            "calendar_when": "12/12(금) 10:00–11:00" if calendar_card else "",
            "calendar_title": "점검 회의" if calendar_card else "",
        } for n in range(1, cards + 1)])

    def reply(self, date: str = "2026-12-11T16:55:00") -> None:
        self.sent.append(_sent("s-1", date))
        self.bodies["s-1"] = _body("partner@corp.example")

    def run(self) -> None:
        assert triage_digest.run_digest(limit=10, sync=False, dry_run=False) == 0


@pytest.fixture
def node(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> _Node:
    return _Node(monkeypatch, tmp_path)


def _heading(content: str) -> str:
    return content.splitlines()[0]


def test_a_reply_sent_after_the_run_turns_the_earlier_card_to_replied(node: _Node) -> None:
    # Given: the 13:00 card says 회신 필요; the owner answers at 16:55.
    node.seed()
    node.reply()

    # When: the 19:00 run comes (no new mail).
    node.run()

    # Then: that card now says when it was answered, keeps its reply key and summary.
    [(channel, message, content)] = node.edits
    assert (channel, message) == ("c-thread", "m-1")
    assert _heading(content) == "### 1. ✅ 회신 완료(12-11 16:55) · \\[기관\\] 부재사유 문의"
    assert "📤 회신함 · 12-11 16:55" in content and "회신 필요" not in content
    assert f"회신 키 `{_KEY}`" in content and "부재사유를 묻는 메일" in content
    assert triage_store.reply_waiting_cards(node.db, since="2000-01-01T00:00:00+00:00") == []


def test_a_card_is_edited_once(node: _Node) -> None:
    node.seed()
    node.reply()
    node.run()
    node.run()
    assert len(node.edits) == 1


def test_an_unanswered_card_is_left_alone_until_the_reply_comes(node: _Node) -> None:
    node.seed()
    node.run()
    assert node.edits == []
    node.reply()
    node.run()
    assert len(node.edits) == 1


def test_a_failed_card_edit_is_tried_again_on_the_next_run(
    node: _Node, capsys: pytest.CaptureFixture[str],
) -> None:
    node.seed()
    node.reply()
    node.edit_error = OSError("discord down")
    node.run()
    assert "DIGEST-RECHECK-FAIL" in capsys.readouterr().err
    assert len(triage_store.reply_waiting_cards(node.db, since="2000-01-01T00:00:00+00:00")) == 1

    node.edit_error = None
    node.run()
    assert len(node.edits) == 1


def test_a_card_in_an_archived_thread_is_edited_and_the_thread_closed_again(node: _Node) -> None:
    # Given: yesterday's digest thread is archived; the reply came this morning.
    node.seed()
    node.archived = True
    node.reply()

    node.run()

    [(_, _, content)] = node.edits
    assert _heading(content).startswith("### 1. ✅ 회신 완료(12-11 16:55)")
    assert node.thread_patches == [{"archived": False}, {"archived": True}]
    assert triage_store.reply_waiting_cards(node.db, since="2000-01-01T00:00:00+00:00") == []


def test_a_failed_re_archive_still_counts_the_edit(
    node: _Node, capsys: pytest.CaptureFixture[str],
) -> None:
    node.seed()
    node.archived = True
    node.rearchive_error = True
    node.reply()
    node.run()
    assert len(node.edits) == 1
    assert "CARD-THREAD-REARCHIVE-FAIL channel=c-thread" in capsys.readouterr().err
    assert triage_store.reply_waiting_cards(node.db, since="2000-01-01T00:00:00+00:00") == []


def test_an_unreadable_mail_is_logged_apart_from_a_card_edit_failure(
    node: _Node, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    node.seed()
    node.reply()
    real = node._get_mail

    def moved(uid: str) -> dict:
        if uid == "u-1":
            raise triage_gate.GateError("gone", 4)
        return real(uid)

    monkeypatch.setattr(triage_digest.triage_transport, "_get_mail", moved)
    node.run()
    assert f"DIGEST-RECHECK-FAIL key={_KEY} reason=mail-unreadable" in capsys.readouterr().err
    assert node.edits == []


def test_one_card_failing_never_stops_the_next(node: _Node) -> None:
    node.seed(cards=2)
    node.failing_messages["m-1"] = OSError("discord down")
    node.reply()
    node.run()
    assert [message for _, message, _ in node.edits] == ["m-2"]
    waiting = triage_store.reply_waiting_cards(node.db, since="2000-01-01T00:00:00+00:00")
    assert [card["message_id"] for card in waiting] == ["m-1"]


def test_an_unexpected_mail_read_error_never_stops_the_run(
    node: _Node, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    node.seed(cards=2)
    node.reply()
    real = node._get_mail

    def flaky(uid: str) -> dict:
        if uid == "u-1":
            raise TimeoutError("slow")
        return real(uid)

    monkeypatch.setattr(triage_digest.triage_transport, "_get_mail", flaky)
    node.run()
    assert [message for _, message, _ in node.edits] == ["m-2"]
    assert f"key={_KEY} reason=mail-read err=TimeoutError" in capsys.readouterr().err


def test_another_discord_refusal_is_not_taken_for_an_archived_thread(node: _Node) -> None:
    node.seed()
    node.failing_messages["m-1"] = HTTPError(
        "https://discord.invalid", 400, "Bad Request", None,  # type: ignore[arg-type]
        io.BytesIO(b'{"code": 50035}'))
    node.reply()
    node.run()
    assert node.thread_patches == []
    assert len(triage_store.reply_waiting_cards(node.db, since="2000-01-01T00:00:00+00:00")) == 1


def test_an_edit_failing_after_the_thread_reopened_closes_it_again(
    node: _Node, monkeypatch: pytest.MonkeyPatch,
) -> None:
    node.seed()
    node.archived = True
    node.reply()
    real = node._edit
    calls = []

    def edit_then_fail(channel_id: str, message_id: str, content: str) -> None:
        calls.append(message_id)
        if len(calls) == 2:
            raise OSError("discord down")
        real(channel_id, message_id, content)

    monkeypatch.setattr(triage_confirm, "edit_message", edit_then_fail)
    node.run()
    assert node.thread_patches == [{"archived": False}, {"archived": True}]
    assert len(triage_store.reply_waiting_cards(node.db, since="2000-01-01T00:00:00+00:00")) == 1


def test_a_dry_run_edits_no_card(node: _Node) -> None:
    node.seed()
    node.reply()
    assert triage_digest.run_digest(limit=10, sync=False, dry_run=True) == 0
    assert node.edits == []


def test_a_card_marked_handled_after_the_run_read_its_list_is_left_alone(node: _Node) -> None:
    node.seed()
    node.reply()
    stale = triage_store.reply_waiting_cards(node.db, since="2000-01-01T00:00:00+00:00")
    assert _handled() == 0
    assert triage_digest.recheck_replies(node.db, stale, node.sent) == 0
    [(_, _, content)] = node.edits
    assert _heading(content).startswith("### 1. ✅ 처리됨")


def test_other_flags_keep_their_place_around_the_new_mark() -> None:
    assert triage_digest._card_flags("schedule_needed,reply_needed,cc,classification_failed", "replied") == (
        "schedule_needed", "replied", "cc", "classification_failed")


def test_a_new_digest_stores_what_a_later_card_edit_needs(
    node: _Node, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given: a new reply-needed mail with a dated meeting, delivered into the day's thread.
    import triage_core
    import triage_digest_thread
    import triage_llm

    url = "https://discord.com/channels/1/2/3"
    monkeypatch.setattr(triage_digest.triage_transport, "_list_mails", lambda _limit, _sync: [
        {"uid": "u-9", "subject": _SUBJECT, "sender": _PARTNER, "date": _RECV}])
    monkeypatch.setattr(triage_llm, "summarize", lambda **kwargs: "요약")
    monkeypatch.setattr(triage_llm, "classify", lambda **kwargs: (triage_core.Classification(
        category="important", reply_needed=True, schedule_needed=True, budget=False,
        schedule_text="12/12 10시 회의", reason="synthetic"), "stub"))
    monkeypatch.setattr(triage_digest.triage_transport, "_delegate_schedule", lambda *a, **k: (
        triage_digest.triage_transport.ScheduleNote(
            "calendar:d-1", card_url=url, start="2026-12-12T10:00:00+09:00",
            end="2026-12-12T11:00:00+09:00", title="점검 회의")))
    monkeypatch.setattr(triage_digest, "_deliver", lambda parts, items, now: (["m-0", "m-9"], "c-thread"))
    monkeypatch.setattr(triage_digest, "_attach_reactions", lambda channel, message: None)
    monkeypatch.setattr(triage_digest_thread, "opened_before", lambda now: "")
    monkeypatch.setattr(triage_digest_thread, "settle", lambda: None)

    # When: the digest runs.
    node.run()

    # Then: the ledger keeps the calendar card link for a later re-render.
    [card] = triage_store.reply_waiting_cards(node.db, since="2000-01-01T00:00:00+00:00")
    assert (card["message_id"], card["calendar_card"], card["calendar_title"]) == ("m-9", url, "점검 회의")
    assert card["calendar_when"] == "12/12(토) 10:00–11:00"


def test_a_card_older_than_the_window_is_not_checked(node: _Node) -> None:
    node.seed(sent_at=datetime.now(UTC) - triage_digest.RECHECK_WINDOW - timedelta(hours=1))
    triage_store.record_digest_run(node.db, datetime.now(UTC).isoformat(), [])
    node.reply()
    node.run()
    assert node.edits == []


def test_the_edited_card_keeps_its_calendar_link(node: _Node) -> None:
    url = "https://discord.com/channels/1/2/3"
    node.seed(note="calendar:d-1", calendar_card=url)
    node.reply()
    node.run()
    [(_, _, content)] = node.edits
    assert f"[승인 카드](<{url}>)" in content and "점검 회의" in content


def _handled(key: str = _KEY, by: str = "짱돌") -> int:
    return triage_cli.cmd_digest_handled(argparse.Namespace(key=key, by=by))


def test_digest_handled_marks_the_card_handled_by_its_reply_key(
    node: _Node, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given: a 회신 필요 card whose mail was dealt with inside another reply.
    node.seed()

    # When: 짱돌 marks it handled by its reply key.
    assert _handled() == 0

    # Then: the card says so first, the ledger records who, and a later run leaves it alone.
    [(channel, message, content)] = node.edits
    assert (channel, message) == ("c-thread", "m-1")
    assert _heading(content) == "### 1. ✅ 처리됨 · \\[기관\\] 부재사유 문의"
    assert "회신 필요" not in content
    assert f"DIGEST-HANDLED key={_KEY} status=handled" in capsys.readouterr().out
    assert triage_store.digest_card(node.db, _KEY)["handled_by"] == "짱돌"
    node.reply()
    node.run()
    assert len(node.edits) == 1


def test_digest_handled_leaves_a_replied_card_as_it_is(
    node: _Node, capsys: pytest.CaptureFixture[str],
) -> None:
    node.seed()
    node.reply()
    node.run()
    assert _handled() == 0
    assert len(node.edits) == 1
    assert f"DIGEST-HANDLED key={_KEY} status=unchanged" in capsys.readouterr().out


def test_digest_handled_marks_a_card_whose_mail_is_gone(
    node: _Node, monkeypatch: pytest.MonkeyPatch,
) -> None:
    node.seed()

    def gone(uid: str) -> dict:
        raise triage_gate.GateError("gone", 4)

    monkeypatch.setattr(triage_digest.triage_transport, "_get_mail", gone)
    assert _handled() == 0
    [(_, _, content)] = node.edits
    assert _heading(content).startswith("### 1. ✅ 처리됨")


def test_digest_handled_without_a_posted_card_says_ledger_only(
    node: _Node, capsys: pytest.CaptureFixture[str],
) -> None:
    node.seed(message_id="")
    assert _handled() == 0
    assert node.edits == []
    assert f"DIGEST-HANDLED key={_KEY} status=ledger-only" in capsys.readouterr().out


def test_digest_handled_leaves_the_ledger_when_the_card_edit_fails(node: _Node) -> None:
    node.seed()
    node.edit_error = OSError("discord down")
    with pytest.raises(OSError):
        _handled()
    assert triage_store.digest_card(node.db, _KEY)["handled_at"] == ""


def test_digest_handled_reopens_an_archived_thread(node: _Node) -> None:
    node.seed()
    node.archived = True
    assert _handled() == 0
    assert node.thread_patches == [{"archived": False}, {"archived": True}]
    assert len(node.edits) == 1


def test_digest_handled_needs_an_actor(node: _Node) -> None:
    node.seed()
    with pytest.raises(triage_gate.GateError) as refused:
        _handled(by="  ")
    assert refused.value.exit_code == 2
    assert node.edits == []


def test_digest_handled_is_refused_in_no_go_mode(node: _Node, monkeypatch: pytest.MonkeyPatch) -> None:
    node.seed()
    monkeypatch.setattr(triage_mode, "effective_mode", lambda: "no-go")
    with pytest.raises(triage_gate.GateError) as refused:
        _handled()
    assert refused.value.exit_code == 3
    assert node.edits == []


def test_digest_handled_refuses_an_unknown_key(node: _Node) -> None:
    node.seed()
    with pytest.raises(triage_gate.GateError) as refused:
        _handled(key="0101-0900-9")
    assert refused.value.exit_code == 3
    assert node.edits == []
