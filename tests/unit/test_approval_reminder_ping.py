"""An unanswered card calls the owner a few times instead of an unseen line every hour.

Owner 2026-12-12 "알람이 안보였어": a mail card waited over a day while its thread got a
`⏰ 승인 대기 N시간` line every hour that mentioned nobody, so no phone notification came.
All cards and channels here are fakes; nothing reaches Discord.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from automation.interop.approval_lease import FileKeyLease, ReminderJournal
from automation.interop.approval_reminder import (
    ReminderCall, ReminderContext, dispatch_owner_approval_reminder,
    dispatch_owner_approval_reminders,
)
from automation.interop.approval_reminder_config import ApprovalReminderConfig
from automation.interop.approval_surface import ApprovalKind
from automation.interop.approval_types import ApprovalRequest, Probe

POSTED = datetime(2026, 12, 11, 4, 55, tzinfo=UTC)
OWNER = "100000000000000001"
THREAD = "100000000000000002"
OWNER_CHANNEL = "100000000000000003"
CARD = "100000000000000004"
GUILD = "100000000000000005"
LINK = f"[승인 카드](<https://discord.com/channels/{GUILD}/{THREAD}/{CARD}>)"


class Pending:
    def probe(self, request: ApprovalRequest) -> Probe:
        return Probe.BOUND_PENDING


def _context(tmp_path: Path, posts: list[tuple[str, str]], now: list[datetime], **owner: str):
    return ReminderContext(
        config=ApprovalReminderConfig(), journal=ReminderJournal(tmp_path / "journal"),
        request_type=ApprovalKind.MAIL_COMPOSE, deliver=lambda channel, body: posts.append((channel, body)),
        clock=lambda: now[0], guild_id=GUILD, **owner,
    )


def _tick(tmp_path: Path, context: ReminderContext) -> None:
    request = ApprovalRequest("mail:compose:fake", "sha256:bound", CARD, THREAD, POSTED.isoformat())
    dispatch_owner_approval_reminders([ReminderCall(request, Pending(), FileKeyLease(tmp_path / "leases"), context)])


def _hourly(tmp_path: Path, context: ReminderContext, now: list[datetime], hours: int) -> None:
    for hour in range(1, hours + 1):
        now[0] = POSTED + timedelta(hours=hour, minutes=2)
        _tick(tmp_path, context)


def test_a_day_long_wait_pings_three_times_not_every_hour(tmp_path: Path) -> None:
    # Given: a fake mail card nobody answers, watched by a tick every hour for 30 hours.
    posts: list[tuple[str, str]] = []
    now = [POSTED]
    # When: the watcher ticks hourly with the default schedule.
    _hourly(tmp_path, _context(tmp_path, posts, now), now, 30)
    # Then: the thread gets one message at 1h, 6h and 24h, and nothing in between or after.
    assert [body for _, body in posts] == [
        f"⏰ 승인 대기 1시간 · {LINK}", f"⏰ 승인 대기 6시간 · {LINK}", f"⏰ 승인 대기 24시간 · {LINK}",
    ]


def test_each_ping_mentions_the_owner_and_the_first_also_reaches_the_owner_channel(tmp_path: Path) -> None:
    # Given: the watcher knows the owner and their notice channel.
    posts: list[tuple[str, str]] = []
    now = [POSTED]
    context = _context(tmp_path, posts, now, owner_id=OWNER, owner_channel_id=OWNER_CHANNEL)
    # When: the card waits a whole day.
    _hourly(tmp_path, context, now, 25)
    # Then: every thread message calls the owner once; only the first ping adds one plain
    # link line in the owner channel (no second mention, so the phone rings once per ping).
    assert posts == [
        (THREAD, f"<@{OWNER}> ⏰ 승인 대기 1시간 · {LINK}"),
        (OWNER_CHANNEL, f"⏰ 승인 대기 1시간 · {LINK}"),
        (THREAD, f"<@{OWNER}> ⏰ 승인 대기 6시간 · {LINK}"),
        (THREAD, f"<@{OWNER}> ⏰ 승인 대기 24시간 · {LINK}"),
    ]


def test_a_card_already_reminded_hourly_still_gets_its_first_ping_after_the_upgrade(tmp_path: Path) -> None:
    # Given: the stuck card of 2026-12-11, whose journal holds 24 hourly slots (0..23) sent
    # by the retired schedule, none of which mentioned the owner.
    journal = ReminderJournal(tmp_path / "journal")
    for slot in range(24):
        due = (POSTED + timedelta(hours=slot + 1)).isoformat()
        journal.claim("mail:compose:fake", CARD, slot, due, None, due)
        journal.mark_sent("mail:compose:fake", CARD, slot, due, None)
    posts: list[tuple[str, str]] = []
    now = [POSTED + timedelta(hours=25, minutes=7)]
    context = _context(tmp_path, posts, now, owner_id=OWNER, owner_channel_id=OWNER_CHANNEL)
    # When: the upgraded watcher ticks once.
    _tick(tmp_path, context)
    # Then: the latest due ping (24h) goes out once, with the owner-channel line.
    assert posts == [
        (THREAD, f"<@{OWNER}> ⏰ 승인 대기 25시간 · {LINK}"),
        (OWNER_CHANNEL, f"⏰ 승인 대기 25시간 · {LINK}"),
    ]


def test_a_card_that_waited_past_sixty_one_hours_hourly_still_gets_the_owner_channel_line(tmp_path: Path) -> None:
    # Given: an hourly journal so long (slots 0..65) that it holds a slot numbered like the
    # 1h ping (60), but due 61 hours after the post instead of one.
    journal = ReminderJournal(tmp_path / "journal")
    for slot in range(66):
        due = (POSTED + timedelta(hours=slot + 1)).isoformat().replace("+00:00", "Z")
        journal.claim("mail:compose:fake", CARD, slot, due, None, due)
        journal.mark_sent("mail:compose:fake", CARD, slot, due, None)
    posts: list[tuple[str, str]] = []
    now = [POSTED + timedelta(hours=67)]
    context = _context(tmp_path, posts, now, owner_id=OWNER, owner_channel_id=OWNER_CHANNEL)
    # When: the upgraded watcher ticks.
    _tick(tmp_path, context)
    # Then: the 24h ping goes out and is still recognized as the card's first ping.
    assert [channel for channel, _ in posts] == [THREAD, OWNER_CHANNEL]


def test_an_owner_channel_failure_never_unrecords_the_ping_already_sent(
    tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    # Given: the owner channel refuses the post while the card's thread accepts it.
    posts: list[tuple[str, str]] = []

    def deliver(channel: str, body: str) -> None:
        if channel == OWNER_CHANNEL:
            raise OSError("owner channel refused")
        posts.append((channel, body))

    now = [POSTED + timedelta(hours=1)]
    context = replace(_context(tmp_path, posts, now, owner_id=OWNER, owner_channel_id=OWNER_CHANNEL),
                      deliver=deliver)
    request = ApprovalRequest("mail:compose:fake", "sha256:bound", CARD, THREAD, POSTED.isoformat())
    # When: a one-card caller reminds; the owner-channel failure is only logged.
    dispatch_owner_approval_reminder(request, Pending(), FileKeyLease(tmp_path / "leases"), context)
    assert "REMINDER-OWNER-CHANNEL-FAIL cards=1 err=OSError" in capsys.readouterr().err
    # Then: the delivered ping is recorded as sent, so the next tick never repeats it.
    history = context.journal.history("mail:compose:fake", CARD)
    assert [(item.slot, item.state) for item in history] == [(60, "sent")]
    dispatch_owner_approval_reminder(request, Pending(), FileKeyLease(tmp_path / "leases"), context)
    assert posts == [(THREAD, f"<@{OWNER}> ⏰ 승인 대기 1시간 · {LINK}")]


def test_a_first_ping_lost_in_the_thread_still_brings_the_owner_channel_line_next_time(tmp_path: Path) -> None:
    # Given: the card's thread refuses the 1h ping (its claim stays, at most once).
    posts: list[tuple[str, str]] = []
    refuse = [True]

    def deliver(channel: str, body: str) -> None:
        if channel == THREAD and refuse[0]:
            raise OSError("thread refused")
        posts.append((channel, body))

    now = [POSTED + timedelta(hours=1)]
    context = replace(_context(tmp_path, posts, now, owner_id=OWNER, owner_channel_id=OWNER_CHANNEL),
                      deliver=deliver)
    request = ApprovalRequest("mail:compose:fake", "sha256:bound", CARD, THREAD, POSTED.isoformat())
    with pytest.raises(OSError, match="thread refused"):
        dispatch_owner_approval_reminder(request, Pending(), FileKeyLease(tmp_path / "leases"), context)
    # When: the 6h ping goes through.
    refuse[0], now[0] = False, POSTED + timedelta(hours=6)
    dispatch_owner_approval_reminder(request, Pending(), FileKeyLease(tmp_path / "leases"), context)
    # Then: it is the first ping the owner actually got, so the owner channel line comes too.
    assert [channel for channel, _ in posts] == [THREAD, OWNER_CHANNEL]


def test_a_ping_whose_sent_marker_failed_never_names_the_card_in_the_owner_channel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    # Given: the thread accepts the first ping but its sent marker cannot be written.
    posts: list[tuple[str, str]] = []
    errors: list[Exception] = []
    now = [POSTED + timedelta(hours=1)]
    context = _context(tmp_path, posts, now, owner_id=OWNER, owner_channel_id=OWNER_CHANNEL)

    def no_marker(*_args: object) -> None:
        raise OSError("journal full")

    monkeypatch.setattr(ReminderJournal, "mark_sent", no_marker)
    request = ApprovalRequest("mail:compose:fake", "sha256:bound", CARD, THREAD, POSTED.isoformat())
    # When: a watcher that isolates errors dispatches it.
    dispatch_owner_approval_reminders(
        [ReminderCall(request, Pending(), FileKeyLease(tmp_path / "leases"), context)],
        on_error=lambda _request, error: errors.append(error),
    )
    # Then: the failure is reported and the unrecorded ping leaves no owner-channel line.
    assert [str(error) for error in errors] == ["journal full"]
    assert [channel for channel, _ in posts] == [THREAD]


def test_a_card_without_a_link_leaves_no_line_in_the_owner_channel(tmp_path: Path) -> None:
    # Given: a card whose server coordinates are unknown, so its reminder carries no link.
    posts: list[tuple[str, str]] = []
    now = [POSTED + timedelta(hours=1)]
    context = replace(_context(tmp_path, posts, now, owner_id=OWNER, owner_channel_id=OWNER_CHANNEL),
                      guild_id=None)
    # When: its first ping is due.
    _tick(tmp_path, context)
    # Then: the thread is still called, but the owner channel gets no pointer-less line.
    assert posts == [(THREAD, f"<@{OWNER}> ⏰ 승인 대기 1시간")]


@pytest.mark.parametrize("runtime_takes_owner", [True, False])
def test_the_mail_watch_tick_hands_the_owner_channel_to_every_reminder(
    monkeypatch: pytest.MonkeyPatch, runtime_takes_owner: bool,
) -> None:
    # Given: a real mail watch tick over one pending fake card; the owner notice channel is
    # configured, and the runtime either takes the owner fields or is an older release.
    from types import SimpleNamespace

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "skills" / "mail" / "scripts"))
    import triage_cli

    monkeypatch.setenv("OWNER_NOTICE_CHANNEL_ID", OWNER_CHANNEL)
    monkeypatch.setattr(triage_cli.triage_mode, "effective_mode", lambda: "full-go")
    monkeypatch.setattr(triage_cli, "_digest_reactions", lambda: None)
    monkeypatch.setattr(triage_cli.triage_confirm, "owner_id", lambda: OWNER)
    monkeypatch.setattr(triage_cli.triage_gate, "list_drafts",
                        lambda: [{"id": "d-1", "status": "pending", "message_id": CARD}])
    monkeypatch.setattr(triage_cli.triage_approval, "expire_retired_approval", lambda _d: False)
    seen: list[str | None] = []
    monkeypatch.setattr(triage_cli, "_remind_pending",
                        lambda _draft, _config: seen.append(triage_cli._OWNER_CHANNEL.get()))
    runtime = SimpleNamespace(dispatch_owner_approval_reminders=lambda calls, on_error: None)
    if runtime_takes_owner:
        runtime.ACCEPTS_OWNER_PING = True
    monkeypatch.setattr(triage_cli.triage_approval, "_repo_module", lambda _name: runtime)

    def no_decision(_draft: dict) -> str:
        raise triage_cli.triage_gate.GateError("no decision", 1)

    monkeypatch.setattr(triage_cli.triage_confirm, "resolve_reaction", no_decision)
    # When: the tick runs with reminders configured, as the production entry point does.
    triage_cli.cmd_watch(SimpleNamespace(reminder_config=object()))
    # Then: the card's reminder sees the owner channel only when the runtime takes it,
    # and the tick leaves no per-tick value behind.
    assert seen == [OWNER_CHANNEL if runtime_takes_owner else None]
    assert triage_cli._OWNER_CHANNEL.get() is None


@pytest.mark.parametrize(("earlier", "joins"), [
    (f"<@{OWNER}> \u23f0 \uc2b9\uc778 \ub300\uae30 1\uc2dc\uac04 \u00b7 a", True),
    ("\u23f0 \uc2b9\uc778 \ub300\uae30 5\uc2dc\uac04 \u00b7 a", False),
])
def test_a_digest_thread_ping_joins_only_a_message_that_already_called_the_owner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, earlier: str, joins: bool,
) -> None:
    # Given: a digest thread whose last reminder message, a minute old, did or did not call the owner.
    import json
    import time

    from automation.interop import digest_thread

    monkeypatch.setenv(digest_thread.STATE_ENV, str(tmp_path))
    monkeypatch.setattr(digest_thread, "find", lambda _channel: object())
    now = time.time()
    (tmp_path / f"reminder-{THREAD}.json").write_text(
        json.dumps({"message_id": "900", "at": now - 60, "body": earlier}), encoding="utf-8")
    posted: list[str] = []
    edited: list[str] = []
    ping = f"<@{OWNER}> \u23f0 \uc2b9\uc778 \ub300\uae30 1\uc2dc\uac04 \u00b7 b"
    # When: another card's ping arrives for the same thread.
    digest_thread.post_reminder(
        THREAD, ping, post=lambda _channel, body: posted.append(body) or "901",
        edit=lambda _channel, _message, body: edited.append(body), now=now,
    )
    # Then: an edit (which never notifies) only joins a message that already rang the phone,
    # and the joined line does not repeat the mention; otherwise the ping is a new message.
    if joins:
        assert (posted, edited) == ([], [f"{earlier}\n\u23f0 \uc2b9\uc778 \ub300\uae30 1\uc2dc\uac04 \u00b7 b"])
    else:
        assert (posted, edited) == ([ping], [])


@pytest.mark.parametrize("watcher", ["calendar", "todo"])
def test_calendar_and_todo_watchers_call_the_owner(
    watcher: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
) -> None:
    # Given: the real calendar or todo watcher over a pending fake card (owner id 555).
    from tests.unit.approval_reminder_callers import ROOT, Case, Setup

    monkeypatch.setenv("AUTOPHAGY_REPO_ROOT", str(ROOT))
    prepared = getattr(Setup(tmp_path, monkeypatch, Case(guild_id="111")), watcher)()
    # When: its tick finds the reminder due.
    prepared.tick()
    # Then: the one reminder message mentions the owner.
    [(_, body)] = prepared.delivery.posts
    assert body.startswith("<@555> ⏰ 승인 대기 ")


@pytest.mark.parametrize("runtime_takes_owner", [True, False])
def test_the_mail_watcher_calls_the_owner_and_names_the_owner_channel(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, runtime_takes_owner: bool,
) -> None:
    # Given: a fake pending mail card an hour old, the owner id in the interop config and
    # the owner notice channel configured; Discord is a recording fake. Without the
    # runtime's ACCEPTS_OWNER_PING the mounted skill is newer than the release runtime.
    from automation.interop import approval_reminder

    if not runtime_takes_owner:
        monkeypatch.delattr(approval_reminder, "ACCEPTS_OWNER_PING")
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "skills" / "mail" / "scripts"))
    import triage_cli
    import triage_confirm
    import triage_gate

    monkeypatch.setenv("TRIAGE_GATE_DIR", str(tmp_path / "gate"))
    monkeypatch.setenv("TRIAGE_MAIL_HOME", str(tmp_path / "mail"))
    monkeypatch.setenv("TRIAGE_MAILON_PYTHON", "python3")
    interop = tmp_path / "interop-config.json"
    interop.write_text(f'{{"owner_id": "{OWNER}"}}', encoding="utf-8")
    monkeypatch.setenv("INTEROP_CONFIG", str(interop))
    draft = triage_gate.create_draft(
        uid="compose:fake", sender="sender@example.test", mail_subject="subject",
        to="recipient@example.test", subject="subject", body="body", category="compose",
        flags=(), kind="compose", channel_id=THREAD,
    )
    posted_at = (datetime.now(UTC) - timedelta(hours=1, minutes=1)).isoformat().replace("+00:00", "Z")
    draft = triage_gate.set_message_id(draft, CARD, THREAD, approval_created_at=posted_at)
    posts: list[tuple[str, str]] = []

    def post_approval_request(content: str, channel_id: str) -> str:
        posts.append((channel_id, content))
        return "100000000000000077"

    monkeypatch.setattr(triage_confirm, "fetch_channel", lambda _id: {"id": THREAD, "type": 11, "guild_id": GUILD})
    monkeypatch.setattr(triage_confirm, "post_approval_request", post_approval_request)
    monkeypatch.setattr(triage_confirm, "_api", lambda method, path, payload=None: (
        {"content": draft["sha256"]} if path.endswith(f"/messages/{CARD}")
        else {"id": THREAD, "type": 1, "recipients": [{"id": OWNER}]}))
    monkeypatch.setattr(triage_confirm, "_reaction_users", lambda *args: [])
    # When: the real mail reminder entry point handles the card.
    channel = triage_cli._OWNER_CHANNEL.set(OWNER_CHANNEL)
    try:
        triage_cli._remind_pending(draft, ApprovalReminderConfig())
    finally:
        triage_cli._OWNER_CHANNEL.reset(channel)
    # Then: the card's thread calls the owner, and the owner channel gets the link line;
    # an older runtime still gets its plain reminder instead of a failing tick.
    if runtime_takes_owner:
        assert posts == [
            (THREAD, f"<@{OWNER}> ⏰ 승인 대기 1시간 · {LINK}"),
            (OWNER_CHANNEL, f"⏰ 승인 대기 1시간 · {LINK}"),
        ]
    else:
        assert posts == [(THREAD, f"⏰ 승인 대기 1시간 · {LINK}")]


def test_the_single_card_path_calls_the_owner_the_same_way(tmp_path: Path) -> None:
    # Given: a caller that reminds one card at a time (repair, lifecycle facade).
    posts: list[tuple[str, str]] = []
    now = [POSTED + timedelta(hours=1)]
    context = _context(tmp_path, posts, now, owner_id=OWNER, owner_channel_id=OWNER_CHANNEL)
    request = ApprovalRequest("mail:compose:fake", "sha256:bound", CARD, THREAD, POSTED.isoformat())
    # When: its tick finds the first ping due.
    dispatch_owner_approval_reminder(request, Pending(), FileKeyLease(tmp_path / "leases"), context)
    # Then: the same mention and owner-channel line go out.
    assert posts == [
        (THREAD, f"<@{OWNER}> ⏰ 승인 대기 1시간 · {LINK}"),
        (OWNER_CHANNEL, f"⏰ 승인 대기 1시간 · {LINK}"),
    ]
