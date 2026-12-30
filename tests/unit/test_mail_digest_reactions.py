"""Digest card 📄/✍️ reactions (2026-10-16 owner request).

The bot pre-attaches both emoji to every mail card; the watch tick acts only on
the owner's reaction, once per card and action. 📄 posts the full text split
under Discord's limit; ✍️ writes a draft through the existing draft gate and
never sends it. All names, ids and addresses are synthetic.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(_REPO))
sys.path.insert(0, str(_REPO / "skills" / "mail" / "scripts"))

import digest_reaction_actions as actions  # noqa: E402
import digest_reaction_scan as scan  # noqa: E402
import mail_preflight  # noqa: E402
import triage_approval  # noqa: E402
import triage_cli  # noqa: E402
import triage_confirm  # noqa: E402
import triage_core  # noqa: E402
import triage_digest  # noqa: E402
import triage_gate  # noqa: E402
import triage_llm  # noqa: E402
import triage_mode  # noqa: E402
import triage_pipeline  # noqa: E402
import triage_store  # noqa: E402
import triage_transport  # noqa: E402

OWNER_ID = "100000000000000001"
CARD = "500000000000000001"
BOT = {"id": "200000000000000002", "bot": True}
OWNER = {"id": OWNER_ID}
STRANGER = {"id": "300000000000000003"}
GUILD = "100000000000000009"
BODY_THREAD = "400000000000000004"
#: Full-text threads opened by the fake Discord (reset per test by ``_discord``).
OPENED: list[dict] = []
_NOW = datetime(2026, 10, 16, 1, 0, tzinfo=UTC)
_BODY = (
    '---\nuid: "u-1"\nsubject: "합성 제목"\nfrom: "sender@example.invalid"\n'
    'to: "owner@example.invalid"\ndate: "2026-10-15T23:00:00"\n'
    'attachments:\n  - "계획서.pdf"\n  - "예산 표.xlsx"\n---\n\n'
)


def _mail(uid: str, text: str = "안녕하세요. 합성 본문입니다.") -> dict:
    return {
        "uid": uid, "subject": "합성 제목", "sender": "가상발신 <sender@example.invalid>",
        "date": "2026-10-15T23:00:00Z", "body": _BODY + text,
    }


def _seed(db: Path, uid: str = "u-1") -> None:
    triage_store.record_digest_run(db, "2026-10-15T23:00:00Z", [{
        "item_no": 1, "uid": uid, "subject": "합성 제목", "sender_masked": "h",
        "category": "important", "flags": "", "summary": "", "note": "", "recv_date": "",
        "reply_key": "1016-0800-1", "message_id": CARD, "channel_id": "thread-1",
    }])


def _discord(
    monkeypatch: pytest.MonkeyPatch, users: dict[str, list[dict]],
) -> list[tuple[str, str]]:
    """Fake Discord: card reactions from ``users`` (emoji → reactors incl. the bot)."""
    def api(method: str, path: str, payload: object = None) -> object:
        card = {"id": CARD, "reactions": [
            {"emoji": {"name": emoji}, "count": len(who), "me": BOT in who} for emoji, who in users.items()]}
        if (method, path) == ("GET", f"/channels/thread-1/messages/{CARD}"):  # the gateway's one press
            return card
        if (method, path) == ("GET", f"/channels/thread-1/messages?after={int(CARD) - 1}&limit=100"):  # the scan
            return [card]
        if (method, path) == ("GET", "/channels/thread-1"):  # the digest thread
            return {"id": "thread-1", "type": 11, "parent_id": "chan-1", "guild_id": GUILD}
        if (method, path) == ("POST", "/channels/chan-1/threads"):  # a full-text thread
            OPENED.append(dict(payload))  # type: ignore[arg-type]
            return {"id": BODY_THREAD}
        # Only the new thread's big title goes through ``_api``; every other post is ``post_in``.
        assert (method, path) == ("POST", f"/channels/{BODY_THREAD}/messages"), (method, path)
        OPENED[-1]["title"] = str(payload["content"])  # type: ignore[index]
        return {"id": "title-1"}

    posted: list[tuple[str, str]] = []
    OPENED.clear()
    monkeypatch.setattr(triage_confirm, "_api", api)
    monkeypatch.setattr(triage_confirm, "bot_token", lambda: "made-up-token")
    monkeypatch.setattr(
        triage_confirm, "_reaction_users", lambda _c, _m, emoji: users[emoji],
    )
    monkeypatch.setattr(triage_confirm, "owner_id", lambda: OWNER_ID)
    monkeypatch.setattr(
        triage_confirm, "post_in",
        lambda channel, body, reply_to="": posted.append((channel, body)) or f"m-{len(posted)}",
    )
    return posted


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("TRIAGE_DB", str(tmp_path / "triage.db"))
    monkeypatch.setenv("TRIAGE_GATE_DIR", str(tmp_path / "gate"))
    path = tmp_path / "triage.db"
    _seed(path)
    return path


def test_a_reaction_from_anyone_but_the_owner_does_nothing(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = _discord(monkeypatch, {
        actions.BODY_EMOJI: [BOT, STRANGER], actions.DRAFT_EMOJI: [BOT, {**OWNER, "bot": True}],
    })
    monkeypatch.setattr(triage_transport, "_get_mail", lambda _uid: pytest.fail("read mail"))

    assert scan.run(now=_NOW) == 0
    assert posted == []


def test_the_same_owner_reaction_seen_on_every_tick_posts_the_body_once(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = _discord(monkeypatch, {actions.BODY_EMOJI: [BOT, OWNER], actions.DRAFT_EMOJI: [BOT]})
    monkeypatch.setattr(triage_transport, "_get_mail", _mail)

    first = scan.run(now=_NOW)
    after_first = list(posted)
    second = scan.run(now=_NOW)

    assert (first, second) == (1, 0)
    assert posted == after_first
    # 2026-11-16: the mail's own thread holds the text; the card gets one link line.
    assert [(thread["name"], thread["title"]) for thread in OPENED] == [
        ("🔄 ✉️ 합성 제목", "## ✉️ 메일 · 합성 제목")]
    under_card = [body for channel, body in posted if channel == "thread-1"]
    assert len(under_card) == 1 and under_card[0].startswith("🧵 전문·회신 초안은 ")
    in_thread = [body for channel, body in posted if channel == BODY_THREAD]
    assert len(in_thread) == 2
    assert in_thread[0].startswith("📄 **전문** · 합성 제목") and "합성 본문입니다" in in_thread[0]
    assert in_thread[1] == "📎 첨부 2건 (이름만)\n- 계획서.pdf\n- 예산 표.xlsx"


def test_a_failed_read_is_retried_later_and_capped(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = _discord(monkeypatch, {actions.BODY_EMOJI: [BOT, OWNER]})
    calls: list[str] = []

    def flaky(uid: str) -> dict:
        calls.append(uid)
        raise OSError("wrapper down")

    monkeypatch.setattr(triage_transport, "_get_mail", flaky)

    runs = [scan.run(now=_NOW) for _ in range(actions.MAX_ATTEMPTS + 2)]

    assert runs == [0] * (actions.MAX_ATTEMPTS + 2)
    assert len(calls) == actions.MAX_ATTEMPTS
    assert len(posted) == 1 and posted[0][1].startswith("⚠️ 📄 전문을 3번 시도했지만")


def test_cards_of_an_old_digest_are_not_read(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(triage_confirm, "_api", lambda *_a: pytest.fail("read an old card"))

    assert scan.run(now=datetime(2026, 10, 30, tzinfo=UTC)) == 0


def test_a_long_body_is_split_under_the_message_limit_without_losing_text() -> None:
    paragraphs = [f"{n}번째 문단. " + "가나다라마바사 " * 40 for n in range(30)]

    parts = actions.body_parts(_mail("u-1", "\n\n".join(paragraphs)), "합성 제목")

    assert len(parts) > 3
    assert all(len(part) <= 2000 for part in parts)
    joined = "".join(parts)
    assert all(f"{n}번째 문단." in joined for n in range(30))
    assert parts[-1].startswith("📎 첨부 2건")


def test_mail_text_cannot_ping_the_channel() -> None:
    parts = actions.body_parts(_mail("u-1", "@everyone 확인 바랍니다"), "@here 제목")

    assert "@everyone" not in parts[0] and "@here" not in parts[0]


def test_the_draft_reaction_writes_a_draft_that_the_watch_tick_does_not_send(
    tmp_path: Path, db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = _discord(monkeypatch, {actions.DRAFT_EMOJI: [BOT, OWNER]})
    monkeypatch.setenv("TRIAGE_MAIL_HOME", str(tmp_path / "mail"))
    monkeypatch.setenv("TRIAGE_LLM_LOG", str(tmp_path / "llm-calls.jsonl"))
    monkeypatch.setenv("MAILON_ID", "owner@example.invalid")
    hermes = tmp_path / "hermes-stub"
    hermes.write_text(
        "#!/usr/bin/env python3\n"
        "print('{\"subject\": \"Re: 합성 제목\", \"body\": \"확인했습니다.\"}')\n",
        encoding="utf-8",
    )
    hermes.chmod(0o755)
    monkeypatch.setenv("AUTOPHAGY_HERMES_BIN", str(hermes))
    monkeypatch.setattr(triage_mode, "effective_mode", lambda: "full-go")
    monkeypatch.setattr(triage_cli, "_get_mail", _mail)
    monkeypatch.setattr(triage_llm, "classify", lambda **_k: (triage_core.Classification(
        category="important", reply_needed=True, schedule_needed=False, budget=False,
        schedule_text="", reason="synthetic"), "stub"))
    cards: list[str] = []
    monkeypatch.setattr(
        triage_pipeline, "_post_draft_for_approval",
        lambda draft, **_k: cards.append(draft["id"]) or "approval-card-1",
    )
    monkeypatch.setattr(triage_approval, "expire_retired_approval", lambda _d: False)
    monkeypatch.setattr(triage_cli, "_remind_pending", lambda *_a: None)
    monkeypatch.setattr(triage_confirm, "resolve_reaction", lambda _d: None)
    monkeypatch.setattr(
        mail_preflight, "execute_cli_draft", lambda *_a: pytest.fail("a draft was sent"),
    )

    assert scan.run(now=_NOW) == 1
    assert triage_cli.cmd_watch(argparse.Namespace()) == 0
    assert scan.run(now=_NOW) == 0

    records = [json.loads(p.read_text(encoding="utf-8"))
               for p in (tmp_path / "gate" / "drafts").glob("*.json")]
    assert [(r["uid"], r["status"]) for r in records] == [("u-1", "pending")]
    assert cards[0] == records[0]["id"]
    replies = [body for channel, body in posted if channel == "thread-1"]
    assert len(replies) == 1 and replies[0].startswith("🧵 ")  # the link line under the card
    replies = [body for channel, body in posted if channel == BODY_THREAD]
    assert replies[0] == actions.DRAFT_ACK  # said once before the model call
    previews = replies[1:]
    assert len(previews) == 1
    assert previews[0].startswith(f"✍️ **회신 초안을 썼습니다** · draft `{records[0]['id']}`")
    assert "> 확인했습니다." in previews[0] and "아직 보내지 않았습니다" in previews[0]


def test_a_draft_reaction_that_needs_the_owner_asks_under_the_card_without_a_card(
    tmp_path: Path, db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = _discord(monkeypatch, {actions.DRAFT_EMOJI: [BOT, OWNER]})
    monkeypatch.setenv("TRIAGE_MAIL_HOME", str(tmp_path / "mail"))
    monkeypatch.setenv("TRIAGE_LLM_LOG", str(tmp_path / "llm-calls.jsonl"))
    hermes = tmp_path / "hermes-stub"
    hermes.write_text(
        "#!/usr/bin/env python3\n"
        "print('{\"subject\": \"Re: x\", \"body\": \"\", \"questions\": [\"참석하시나요?\"]}')\n",
        encoding="utf-8",
    )
    hermes.chmod(0o755)
    monkeypatch.setenv("AUTOPHAGY_HERMES_BIN", str(hermes))
    monkeypatch.setattr(triage_mode, "effective_mode", lambda: "full-go")
    monkeypatch.setattr(triage_cli, "_get_mail", _mail)
    monkeypatch.setattr(triage_llm, "classify", lambda **_k: (triage_core.Classification(
        category="important", reply_needed=True, schedule_needed=False, budget=False,
        schedule_text="", reason="synthetic"), "stub"))
    monkeypatch.setattr(triage_pipeline, "_post_draft_for_approval",
                        lambda *_a, **_k: pytest.fail("an approval card was posted"))

    assert scan.run(now=_NOW) == 1
    assert scan.run(now=_NOW) == 0  # once per card and action

    assert list((tmp_path / "gate" / "drafts").glob("*.json")) == []
    assert [body[:2] for channel, body in posted if channel == "thread-1"] == ["🧵 "]
    replies = [body for channel, body in posted if channel == BODY_THREAD]
    assert replies[0] == actions.DRAFT_ACK
    assert len(replies) == 2 and replies[1].startswith(actions.QUESTION_HEAD)
    assert "- 참석하시나요?" in replies[1] and "`1016-0800-1`" in replies[1]
    assert "이미 처리됐습니다" not in "".join(replies)


def test_the_digest_attaches_both_emoji_to_each_card_and_records_its_channel(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    db = tmp_path / "digest.db"
    monkeypatch.setenv("TRIAGE_DB", str(db))
    monkeypatch.setenv("MAILON_ID", "owner@example.invalid")
    monkeypatch.setattr(triage_llm, "classify", lambda **_k: (triage_core.Classification(
        category="normal", reply_needed=False, schedule_needed=False, budget=False,
        schedule_text="", reason="synthetic"), "stub"))
    monkeypatch.setattr(triage_llm, "summarize", lambda **_k: "요약")
    monkeypatch.setattr(triage_transport, "_list_mails", lambda _l, _s: [
        {"uid": "u-1", "date": "1"}, {"uid": "u-2", "date": "2"}])
    monkeypatch.setattr(triage_transport, "_get_mail", _mail)
    monkeypatch.setattr(triage_confirm, "dm_owner", lambda _body: "head")
    monkeypatch.setattr(triage_confirm, "digest_thread", lambda _a, _n: "thread-9")
    monkeypatch.setattr(triage_confirm, "post_in", lambda _t, _b: f"card-{_b[4]}")
    reacted: list[tuple[str, str, str]] = []
    monkeypatch.setattr(
        triage_confirm, "add_reaction",
        lambda message, emoji, channel: reacted.append((channel, message, emoji)),
    )

    assert triage_digest.run_digest(limit=10, sync=False, dry_run=False) == 0

    assert reacted == [
        ("thread-9", "card-1", actions.BODY_EMOJI), ("thread-9", "card-1", actions.DRAFT_EMOJI),
        ("thread-9", "card-2", actions.BODY_EMOJI), ("thread-9", "card-2", actions.DRAFT_EMOJI),
    ]
    cards = triage_store.recent_digest_cards(db, since="2000-01-01T00:00:00Z")
    assert [(c["message_id"], c["channel_id"]) for c in cards] == [
        ("card-1", "thread-9"), ("card-2", "thread-9")]


def test_a_failed_emoji_attach_never_fails_the_delivered_digest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("TRIAGE_DB", str(tmp_path / "digest.db"))
    monkeypatch.setenv("MAILON_ID", "owner@example.invalid")
    monkeypatch.setattr(triage_llm, "classify", lambda **_k: (triage_core.Classification(
        category="normal", reply_needed=False, schedule_needed=False, budget=False,
        schedule_text="", reason="synthetic"), "stub"))
    monkeypatch.setattr(triage_llm, "summarize", lambda **_k: "요약")
    monkeypatch.setattr(triage_transport, "_list_mails", lambda _l, _s: [{"uid": "u-1", "date": "1"}])
    monkeypatch.setattr(triage_transport, "_get_mail", _mail)
    monkeypatch.setattr(triage_confirm, "dm_owner", lambda _body: "head")
    monkeypatch.setattr(triage_confirm, "digest_thread", lambda _a, _n: "thread-9")
    monkeypatch.setattr(triage_confirm, "post_in", lambda _t, _b: "card-1")

    def refuse(*_a: object) -> None:
        raise OSError("rate limited")

    monkeypatch.setattr(triage_confirm, "add_reaction", refuse)

    assert triage_digest.run_digest(limit=10, sync=False, dry_run=False) == 0
    assert "DIGEST-REACTION-ATTACH-FAIL msg=card-1 err=OSError" in capsys.readouterr().err


def test_a_press_heard_by_the_gateway_runs_that_card_once_and_the_tick_does_not_repeat_it(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = _discord(monkeypatch, {actions.BODY_EMOJI: [BOT, OWNER], actions.DRAFT_EMOJI: [BOT]})
    monkeypatch.setattr(triage_transport, "_get_mail", _mail)

    assert actions.run_card(CARD, now=_NOW) == 1
    assert actions.run_card(CARD, now=_NOW) == 0
    assert scan.run(now=_NOW) == 0
    assert len(OPENED) == 1 and len(posted) == 3  # link line, text + attachments, once


@pytest.mark.parametrize("pressed_during_the_rest", [True, False])
def test_a_draft_outlives_every_limit_and_the_thread_hears_of_it_once(
    db: Path, monkeypatch: pytest.MonkeyPatch, pressed_during_the_rest: bool,
) -> None:
    from automation import model_rest

    posted = _discord(monkeypatch, {actions.BODY_EMOJI: [BOT], actions.DRAFT_EMOJI: [BOT, OWNER]})
    limited, calls, drafts = [True], [], []

    def draft(_args: argparse.Namespace) -> int:  # the real _write_draft runs; only the model's part is made up
        calls.append(1)
        if limited[0]:
            model_rest.note(db.parent, "limit")
            raise triage_llm.LlmUnavailableError("limit")
        drafts.append({"id": "d-1", "to": "a@example.invalid", "subject": "Re", "body": "네"})
        return 0

    monkeypatch.setattr(triage_cli, "cmd_draft", draft)
    monkeypatch.setattr(triage_gate, "has_draft_for", lambda _uid: bool(drafts))
    monkeypatch.setattr(actions, "_pending_draft", lambda _uid: drafts[0])
    monkeypatch.setattr(actions, "_gave_up", lambda *_a: pytest.fail("gave up over a limit"))
    monkeypatch.setattr(triage_llm.Path, "home", lambda: db.parent)
    if pressed_during_the_rest:
        model_rest.note(db.parent, "limit")
    for hour in range(6):
        for second in (0, 20, 40):
            assert scan.run(now=_NOW + timedelta(hours=hour, seconds=second)) == 0
        model_rest.clear(db.parent)  # the rest is over, the limit is not
    limited[0] = False

    assert scan.run(now=_NOW + timedelta(hours=7)) == 1
    assert scan.run(now=_NOW + timedelta(hours=8)) == 0
    said = [body for _channel, body in posted if body in (actions.DRAFT_ACK, actions.DRAFT_WAIT)]
    assert said == ([] if pressed_during_the_rest else [actions.DRAFT_ACK]) + [actions.DRAFT_WAIT]
    assert len(calls) == (6 if pressed_during_the_rest else 7) and len(drafts) == 1


def test_a_limit_after_a_busy_relay_is_told_too(db: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from automation import model_rest

    posted = _discord(monkeypatch, {actions.BODY_EMOJI: [BOT], actions.DRAFT_EMOJI: [BOT, OWNER]})
    causes = iter(["busy", "limit", "limit"])

    def draft(_args: argparse.Namespace) -> int:
        if next(causes) == "limit":
            model_rest.note(db.parent, "limit")
        raise triage_llm.LlmUnavailableError("no answer")

    monkeypatch.setattr(triage_cli, "cmd_draft", draft)
    monkeypatch.setattr(triage_gate, "has_draft_for", lambda _uid: False)
    monkeypatch.setattr(triage_llm.Path, "home", lambda: db.parent)
    for minutes in range(3):
        scan.run(now=_NOW + timedelta(minutes=minutes))
        model_rest.clear(db.parent)
    said = [body for _channel, body in posted if body in (actions.DRAFT_ACK, actions.DRAFT_WAIT)]
    assert said == [actions.DRAFT_ACK, actions.DRAFT_WAIT]
    assert triage_store.digest_action_status(db, CARD, "draft") == "waiting"


def test_the_gateway_and_the_scan_defer_the_same_press_once(db: Path) -> None:
    assert triage_store.defer_digest_action(db, CARD, "draft", "t1")
    assert not triage_store.defer_digest_action(db, CARD, "draft", "t2")
    assert triage_store.claim_digest_action(db, CARD, "draft", "t3", max_attempts=3) == 1
    assert triage_store.claim_digest_action(db, CARD, "draft", "t4", max_attempts=3) == 0
    assert not triage_store.defer_digest_action(db, CARD, "draft", "t5")  # it runs
    assert triage_store.digest_action_status(db, CARD, "draft") == "resumed"
    triage_store.finish_digest_action(db, CARD, "draft", "done", "t6")
    assert not triage_store.defer_digest_action(db, CARD, "draft", "t7")


def test_a_draft_that_exists_is_shown_at_once_also_while_the_model_rests(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    from automation import model_rest

    posted = _discord(monkeypatch, {actions.BODY_EMOJI: [BOT], actions.DRAFT_EMOJI: [BOT, OWNER]})
    draft = {"id": "d-1", "to": "a@example.invalid", "subject": "Re", "body": "네"}
    monkeypatch.setattr(triage_cli, "cmd_draft", lambda _args: pytest.fail("asked the model"))
    monkeypatch.setattr(triage_gate, "has_draft_for", lambda _uid: True)
    monkeypatch.setattr(actions, "_pending_draft", lambda _uid: draft)
    monkeypatch.setattr(triage_llm.Path, "home", lambda: db.parent)
    model_rest.note(db.parent, "limit")

    assert actions.run_card(CARD, now=_NOW, pressed="draft") == 1
    assert any("회신 초안이 이미 있습니다" in body for _channel, body in posted)
    relinked: list[str] = []
    monkeypatch.setattr(actions, "_relink", lambda _card, action: relinked.append(action) or True)
    actions.run_card(CARD, now=_NOW, pressed="draft")  # pressed again: the link once more, as without a rest
    assert relinked == ["draft"]
    assert actions.DRAFT_WAIT not in [body for _channel, body in posted]


def test_a_press_on_a_message_that_is_not_a_digest_card_reads_nothing(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(triage_confirm, "_api", lambda *_a: pytest.fail("read Discord"))

    assert actions.run_card("not-a-card", now=_NOW) == 0


@pytest.mark.parametrize(("mode", "ran"), [("full-go", ["card-7"]), ("no-go", [])])
def test_digest_react_stops_when_mail_is_no_go(
    monkeypatch: pytest.MonkeyPatch, mode: str, ran: list[str],
) -> None:
    calls: list[str] = []
    monkeypatch.setattr(triage_mode, "effective_mode", lambda: mode)
    monkeypatch.setattr(actions, "run_card",
                        lambda message_id, pressed="": calls.append(message_id) or 1)

    args = triage_cli.build_parser().parse_args(["digest-react", "--message-id", "card-7"])

    assert args.func(args) == 0
    assert calls == ran


def test_the_watch_wrapper_runs_one_card_without_touching_the_failure_streak(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    import subprocess

    import mail_triage_watch as wrapper

    seen: list[list[str]] = []
    monkeypatch.setattr(wrapper, "CLI", tmp_path / "triage_cli.py")
    (tmp_path / "triage_cli.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(wrapper, "_announce", lambda **_k: pytest.fail("streak touched"))
    monkeypatch.setattr(subprocess, "run", lambda argv, **_k: seen.append(argv)
                        or subprocess.CompletedProcess(argv, 0, "", ""))
    monkeypatch.setattr(sys, "argv", ["mail_triage_watch.py", "--digest-card", "card-7"])

    assert wrapper.main() == 0
    assert seen[0][1:] == [str(tmp_path / "triage_cli.py"), "digest-react", "--message-id", "card-7"]


def test_pressing_body_again_points_at_the_same_thread_without_opening_another(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = _discord(monkeypatch, {actions.BODY_EMOJI: [BOT, OWNER]})
    monkeypatch.setattr(triage_transport, "_get_mail", _mail)
    assert actions.run_card(CARD, now=_NOW, pressed="body") == 1
    before = list(posted)

    assert actions.run_card(CARD, now=_NOW, pressed="body") == 0
    assert scan.run(now=_NOW) == 0  # the tick never re-posts the link

    assert len(OPENED) == 1  # the same mail's thread, not a second one
    assert len(posted[len(before):]) == 1  # a pointer, not another copy of the text
    assert posted[-1][0] == "thread-1" and posted[-1][1].startswith("🧵 ")
    assert triage_store.digest_body_thread(db, CARD)["thread_id"] == BODY_THREAD


def test_a_failure_after_the_thread_opened_resumes_in_that_thread(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = _discord(monkeypatch, {actions.BODY_EMOJI: [BOT, OWNER]})
    monkeypatch.setattr(triage_transport, "_get_mail", _mail)
    real_post = triage_confirm.post_in
    calls = {"n": 0}

    def flaky(channel: str, body: str, reply_to: str = "") -> str:
        calls["n"] += 1
        if calls["n"] == 1:  # the link line under the card fails once
            raise OSError("discord down")
        return real_post(channel, body, reply_to=reply_to)

    monkeypatch.setattr(triage_confirm, "post_in", flaky)

    assert scan.run(now=_NOW) == 0
    assert scan.run(now=_NOW) == 1

    assert len(OPENED) == 1  # the retry reused the thread it opened
    assert [c for c, _ in posted].count("thread-1") == 1  # the link line, once
    assert [c for c, _ in posted].count(BODY_THREAD) == 2


def test_a_long_body_goes_to_its_thread_in_parts_under_the_limit(
    db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    posted = _discord(monkeypatch, {actions.BODY_EMOJI: [BOT, OWNER]})
    long_text = "\n\n".join(f"{n}번째 문단. " + "가나다라마바사 " * 40 for n in range(30))
    monkeypatch.setattr(triage_transport, "_get_mail", lambda uid: _mail(uid, long_text))

    assert scan.run(now=_NOW) == 1

    in_thread = [body for channel, body in posted if channel == BODY_THREAD]
    assert len(in_thread) > 4 and all(len(body) <= 2000 for body in in_thread)
    assert [channel for channel, _ in posted].count("thread-1") == 1
