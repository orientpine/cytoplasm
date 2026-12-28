"""The digest asks for no card when the event is already on the calendar (owner 2026-12-28).

A newsletter named a seminar that the calendar already held under a differently worded title,
and the digest posted an approval card for it again. Titles, ids and dates here are invented.
"""
from __future__ import annotations

import json
import subprocess
from importlib import import_module
from urllib.error import URLError

import pytest

from tests.unit.test_calendar_digest_daily_thread import calendar_env as calendar_env
from tests.unit.test_calendar_digest_daily_thread import digest, pending, tick, triage_digest
from tests.unit.test_calendar_digest_daily_thread import flow as flow
from tests.unit.test_calendar_single_live_request import calendar_confirm, calendar_gate

known = import_module("calendar_digest_known")
calendar_approval = import_module("calendar_approval")

MAIL = "2026-10-01 09:00~12:00 본관 대회의실에서 예시연구원 신입직원(AI 도우미) 채용 세미나 1회차"
SHORT = "신입직원 채용 세미나 1회 (본관 대회의실)"
LONG = "2026년 예시교육 신입직원(AI 도우미) 채용 세미나 1회차 (본관 대회의실)"


def _event(title: str, start: str = "09:00", end: str = "12:00", **extra: object) -> dict[str, object]:
    return {"id": "old-1", "summary": title, "status": "confirmed",
            "start": {"dateTime": f"2026-10-01T{start}:00+09:00"},
            "end": {"dateTime": f"2026-10-01T{end}:00+09:00"}, **extra}


class Calendar:
    """Answers the read-only calendar lists; every other command goes to the shared fixture."""

    def __init__(self, inner, days: dict[str, list[dict[str, object]]]) -> None:
        self.inner, self.days = inner, days
        self.fail: BaseException | int = 0
        self.during_read = lambda: None

    def __call__(self, argv, **kwargs):
        if argv[0] != "fixture-gws" or argv[3] != "list":
            return self.inner(argv, **kwargs)
        if isinstance(self.fail, BaseException):
            raise self.fail
        if self.fail:
            return subprocess.CompletedProcess(argv, self.fail, "", "synthetic read failure")
        self.during_read()
        if argv[2] == "calendarList":
            items = self.calendar_list()
        else:
            items = self.days.get(json.loads(argv[argv.index("--params") + 1])["calendarId"], [])
        return subprocess.CompletedProcess(argv, 0, json.dumps({"items": items}), "")

    def calendar_list(self) -> list[dict[str, object]] | None:
        return [
            {"id": name, "selected": name != "hidden", "accessRole": "reader"}
            for name in self.days if name != "primary"
        ] + [{"id": "owner@example.invalid", "selected": True, "primary": True, "accessRole": "owner"}]


@pytest.fixture
def run_digest(flow, monkeypatch: pytest.MonkeyPatch):
    """Run the real digest -> calendar CLI over the given calendars; return the 🗓️ lines."""
    edits: list[str] = []
    monkeypatch.setattr(triage_digest.triage_confirm, "dm_owner", lambda _body: "m-1")
    monkeypatch.setattr(triage_digest.triage_confirm, "edit_message",
                        lambda _channel, _message, content: edits.append(content))
    monkeypatch.setattr(triage_digest, "_flat_channel", lambda: "owner-channel")
    monkeypatch.setattr(triage_digest, "_open_thread", lambda _now: "")

    def run(days: dict[str, list[dict[str, object]]], *, fail: BaseException | int = 0,
            during_read=lambda: None) -> list[str]:
        calendar = Calendar(subprocess.run, days)
        calendar.fail, calendar.during_read = fail, during_read
        monkeypatch.setattr(subprocess, "run", calendar)
        digest(flow, (MAIL,))
        return [line for line in edits[-1].splitlines() if line.startswith("🗓️")]

    return run


@pytest.mark.parametrize(("days", "line"), [
    ({"primary": [_event(SHORT)]}, f"{SHORT} · 10/1(목) 09:00–12:00"),
    # The other entry of the same case: same start, shorter hours, more words.
    ({"primary": [_event(LONG, end="10:00")]}, f"{LONG} · 10/1(목) 09:00–10:00"),
    # Both there: the one with the very same hours is named.
    ({"primary": [_event(LONG, end="10:00"), _event(SHORT)]}, f"{SHORT} · 10/1(목) 09:00–12:00"),
    # The check before an insert would refuse this one, so a card could add nothing on ✅.
    ({"primary": [_event("세미나")]}, "세미나 · 10/1(목) 09:00–12:00"),
    ({"primary": [], "shared": [_event(SHORT)]}, f"{SHORT} · 10/1(목) 09:00–12:00"),
])
def test_an_event_already_there_gets_a_line_and_no_card(flow, run_digest, days, line) -> None:
    lines = run_digest(days)

    assert lines == [f"🗓️ 이미 일정에 있음: {line}"]
    assert pending() == () and flow[1] == {}
    # Nothing is stored either, so the watcher has no draft to post on its next tick.
    assert calendar_gate.list_drafts() == []


@pytest.mark.parametrize("days", [
    {"primary": [_event("장비 시연 준비")]},
    {"primary": [_event("신입직원 안전교육 (본관 대회의실)")]},
    {"primary": [_event(SHORT.replace("1회", "2회"))]},
    {"primary": [_event(SHORT, "13:00", "15:00")]},
    {"primary": [_event(SHORT, status="cancelled")]},
    {"primary": [_event(LONG, attendees=[{"self": True, "responseStatus": "declined"}])]},
    {"primary": [], "hidden": [_event(SHORT)]},
    # A bare meeting word at the very same hours names no event on a shared calendar.
    {"primary": [], "shared": [_event("세미나")]},
])
def test_another_matter_at_that_hour_still_gets_its_card(run_digest, days) -> None:
    lines = run_digest(days)

    assert len(pending()) == 1
    assert lines[0].startswith("🗓️ 일정 초안")


@pytest.mark.parametrize("fail", [1, subprocess.TimeoutExpired("fixture-gws", 15), OSError("synthetic")])
def test_an_unreadable_calendar_still_gets_the_card(run_digest, fail) -> None:
    lines = run_digest({"primary": [_event(SHORT)]}, fail=fail)

    assert len(pending()) == 1
    assert lines[0].startswith("🗓️ 일정 초안")


def test_an_older_waiting_card_no_longer_adds_the_event(flow, run_digest) -> None:
    # Given a card that waits, and the owner then added the event by hand in other words.
    run_digest({"primary": []})
    [entry] = pending()

    lines = run_digest({"primary": [_event(SHORT)]})
    flow[4][entry.dm_message_id] = "✅"
    tick(flow)

    # Then no second card appears, and ✅ on the old one adds nothing and says why.
    assert lines[0].startswith("🗓️ 이미 일정에 있음")
    assert flow[6] == [] and pending() == ()
    assert flow[2][-1]["message_reference"]["message_id"] == entry.dm_message_id
    assert "이미 있음" in flow[2][-1]["content"]


@pytest.mark.parametrize("status", ["executed", "cancelled"])
@pytest.mark.parametrize("day", [[], [_event(SHORT)]])
def test_a_decision_made_during_the_read_is_kept(flow, run_digest, status, day) -> None:
    # Given a waiting card whose ✅ or ⛔ the watcher seals while the digest reads the calendar.
    run_digest({"primary": []})
    [draft] = calendar_gate.list_drafts()
    posts = flow[0].posts

    def seal() -> None:
        calendar_gate.write_json(calendar_gate._draft_path(draft["id"]), {**draft, "status": status})

    run_digest({"primary": day}, during_read=seal)

    # Then the decision stands and nothing is asked again.
    assert [row["status"] for row in calendar_gate.list_drafts()] == [status]
    assert flow[0].posts == posts and flow[3] == []


def test_a_draft_whose_card_never_went_out_is_dropped(flow, run_digest) -> None:
    # Given a first publication that failed, so the watcher would post the card on its next tick.
    flow[5].append("before")
    run_digest({"primary": []})
    assert pending() == () and len(calendar_gate.list_drafts()) == 1
    calendar_approval.posting_journal().clear(calendar_approval.approval_key(calendar_gate.list_drafts()[0]))

    lines = run_digest({"primary": [_event(SHORT)]})
    tick(flow)

    assert lines[0].startswith("🗓️ 이미 일정에 있음")
    assert calendar_gate.list_drafts() == [] and pending() == () and flow[1] == {}


@pytest.mark.parametrize(("failure", "cards"), [("before", 0), ("after", 1)])
def test_an_unfinished_post_is_adopted_but_never_repeated(flow, run_digest, failure, cards) -> None:
    # Given a post cut off with its reservation left: the card never arrived, or arrived unrecorded.
    flow[5].append(failure)
    run_digest({"primary": []})
    [draft] = calendar_gate.list_drafts()
    calendar_approval.posting_journal().reserve(calendar_approval.approval_key(draft), draft["sha256"], draft["created"])
    run_digest({"primary": [_event(SHORT)]})

    tick(flow)

    assert len(flow[1]) == len(pending()) == len(calendar_gate.list_drafts()) == cards


def test_a_replacement_cut_off_halfway_is_still_finished(flow, run_digest, monkeypatch) -> None:
    # Given a corrected mail whose old card could not be deleted, and then the event found there.
    run_digest({"primary": []})
    [old] = pending()
    api = calendar_confirm._api

    def undeletable(method, path, payload=None):
        if method == "DELETE":
            raise URLError("offline delete failed")
        return api(method, path, payload)

    with monkeypatch.context() as broken:
        broken.setattr(calendar_confirm, "_api", undeletable)
        digest(flow, (MAIL.replace("12:00", "11:00"),))
    [draft] = calendar_gate.list_drafts()
    assert draft["sha256"] != pending()[0].sha256 == old.sha256
    run_digest({"primary": [_event(SHORT)]})

    tick(flow)

    # Then one card is left, it matches the draft, and its ✅ adds nothing.
    [card] = pending()
    assert card.sha256 == draft["sha256"]
    flow[4][card.dm_message_id] = "✅"
    tick(flow)
    assert flow[6] == [] and pending() == ()


def test_a_retry_from_an_older_listing_posts_nothing(flow, run_digest) -> None:
    # Given a cut-off post, listed by the watcher just before the digest finds its event.
    flow[5].append("before")
    run_digest({"primary": []})
    [listed] = calendar_gate.list_drafts()
    calendar_approval.posting_journal().reserve(
        calendar_approval.approval_key(listed), listed["sha256"], listed["created"])
    run_digest({"primary": [_event(SHORT)]})

    import_module("calendar_digest").retry(listed)

    assert flow[1] == {} and pending() == () and calendar_gate.list_drafts() == []


@pytest.mark.parametrize("later", [False, True])
def test_a_waiting_card_adds_the_event_once_that_one_is_gone(flow, run_digest, monkeypatch, later) -> None:
    # Given a waiting card, the event found on the calendar, and then removed (mailed again or not).
    run_digest({"primary": []})
    [entry] = pending()
    days = {"primary": [_event(SHORT)]}
    run_digest(days)
    days["primary"].clear()
    if later:
        run_digest(days)

    flow[4][entry.dm_message_id] = "✅"
    tick(flow)

    assert len(flow[6]) == 1 and pending() == ()


def test_a_correction_during_an_unreadable_calendar_still_adds_nothing_twice(flow, run_digest, monkeypatch) -> None:
    # Given a waiting card for an event found there, then a corrected mail while reads fail.
    run_digest({"primary": []})
    run_digest({"primary": [_event(SHORT)]})
    monkeypatch.setattr(subprocess, "run", (failing := Calendar(subprocess.run, {"primary": []})))
    failing.fail = 1
    digest(flow, (MAIL.replace("12:00", "11:00"),))
    failing.fail, failing.days = 0, {"primary": [_event(SHORT)]}

    [entry] = pending()
    flow[4][entry.dm_message_id] = "✅"
    tick(flow)

    assert flow[6] == [] and pending() == ()


@pytest.mark.parametrize(("title", "start", "end", "event", "found"), [
    # All day: Calendar's date form with an exclusive end.
    ("예시사업 결과보고서 제출 마감", {"date": "2026-10-01"}, {"date": "2026-10-02"},
     {"summary": "예시사업 결과보고서 제출", "start": {"date": "2026-10-01"}, "end": {"date": "2026-10-02"}}, True),
    ("예시사업 결과보고서 제출 마감", {"date": "2026-10-01"}, {"date": "2026-10-02"},
     _event("예시사업 결과보고서 제출"), False),
    # A shared calendar may answer in UTC; one word is enough only at the very same hours.
    ("하모니데이", {"dateTime": "2026-10-01T08:30:00+09:00"}, {"dateTime": "2026-10-01T10:00:00+09:00"},
     {"summary": "본부 하모니데이", "start": {"dateTime": "2026-09-30T23:30:00Z"},
      "end": {"dateTime": "2026-10-01T01:00:00Z"}}, True),
    ("하모니데이", {"dateTime": "2026-10-01T08:30:00+09:00"}, {"dateTime": "2026-10-01T10:00:00+09:00"},
     _event("본부 하모니데이"), False),
])
def test_all_day_utc_and_one_word_events(title, start, end, event, found) -> None:
    draft = {"summary": title, "argv": ["--json", json.dumps({"start": start, "end": end})]}

    assert bool(known.match(draft, [{"id": "old-1", **event}], own=True)) is found


@pytest.mark.parametrize(("title", "own", "found"), [
    ("팀 회의", True, True),
    ("팀 회의", False, False),  # someone else's calendar: the same general words name no event of his
    ("회의", True, True),
    ("회의", False, False),
])
def test_a_general_title_counts_only_where_the_insert_check_refuses_it(title, own, found) -> None:
    event = _event(title)
    draft = {"summary": "팀 회의", "argv": ["--json", json.dumps({"start": event["start"], "end": event["end"]})]}

    assert bool(known.match(draft, [event], own=own)) is found
    # Declined by him or not, the check before an insert decides on his own calendar.
    refused = {**event, "attendees": [{"self": True, "responseStatus": "declined"}]}
    assert bool(known.match(draft, [refused], own=own)) is (own and found)
    # With a guest it is another event for that check, so the card goes out and ✅ adds it.
    assert known.match(draft, [{**event, "attendees": [{"email": "guest@example.invalid"}]}], own=own) is None


def test_one_unreadable_calendar_does_not_hide_a_match_on_another(run_digest, monkeypatch) -> None:
    listed = known.calendar_dedupe.list_day_events

    def broken_first(calendar_id, start, **options):
        if calendar_id == "broken":
            raise calendar_gate.GateError("synthetic read failure", 6)
        return listed(calendar_id, start, **options)

    monkeypatch.setattr(known.calendar_dedupe, "list_day_events", broken_first)

    lines = run_digest({"primary": [], "broken": [], "shared": [_event(SHORT)]})

    assert lines[0].startswith("🗓️ 이미 일정에 있음") and pending() == ()


def test_a_malformed_calendar_list_still_gets_the_card(run_digest, monkeypatch) -> None:
    monkeypatch.setattr(Calendar, "calendar_list", lambda _self: None)

    lines = run_digest({"primary": []})

    assert len(pending()) == 1
    assert lines[0].startswith("🗓️ 일정 초안")


def test_slow_calendars_stop_the_check_and_get_the_card(run_digest, monkeypatch) -> None:
    # Given reads that use up the time the digest leaves for this check.
    monkeypatch.setattr(known, "READ_BUDGET_S", -1)

    lines = run_digest({"primary": [], "shared": [_event(SHORT)]})

    assert len(pending()) == 1
    assert lines[0].startswith("🗓️ 일정 초안")


@pytest.mark.parametrize(("first", "second", "same"), [
    ("홍길동 교수님과 화상회의", "홍길동 교수와 화상회의", True),
    ("(수) 홍길동 교수 세미나", "예시대 홍길동 교수 세미나", True),
    ("팀 회의", "팀 회식", False),
    ("A과제 회의", "B과제 회의", False),
    ("예시로봇 기술교류회 1차", "예시로봇 기술교류회 2차", False),
    ("탁구 레슨 (2/8)", "탁구 레슨 (3/8)", False),
    ("예시가속기 1호기 정기점검", "예시가속기 2호기 정기점검", False),
    ("예시위성 1호 점검 준비", "예시위성 2호 점검 준비", False),
    ("예시사업 보고 준비 (A동 301호)", "A동에서 예시사업 보고 준비", True),
    ("A1 장비 정기점검", "B2 장비 정기점검", False),
    ("예시과제 A 착수 준비", "예시과제 B 착수 준비", False),
    ("A과제 착수 준비 점검", "B과제 착수 준비 점검", False),
    ("예시과제 Ⅰ 착수 준비", "예시과제 Ⅱ 착수 준비", False),
    ("예시사업 상반기 실적 점검", "예시사업 하반기 실적 점검", False),
    ("홍길동 교수 면담", "김철수 교수 면담", False),
    ("홍길동 초빙교수 연구실 방문 면담", "김철수 초빙교수 연구실 방문 면담", False),
    ("홍길동 연구실장 연구실 방문 면담", "김철수 연구실장 연구실 방문 면담", False),
    ("홍길동 부원장 연구실 방문 면담", "김철수 부원장 연구실 방문 면담", False),
    ("홍길동 초빙교수 연구실 방문 면담", "홍길동 교수 연구실 방문 면담", True),
    ("예시대 홍길동교수 연구실 방문 면담", "예시대 김철수교수 연구실 방문 면담", False),
    # Written together the words differ too much to be sure, so he is asked.
    ("예시대 홍길동교수 연구실 방문 면담", "홍길동 교수 연구실 방문 면담", False),
    ("본관 대회의실 원장 예시사업 점검", "2층 회의실 원장 예시사업 점검", True),
    ("예시대 홍길동 교수 연구실 방문", "홍길동 교수 연구실 방문", True),
    ("예시로봇 기술교류회 1회", "예시로봇 기술교류회 2회 (10/1)", False),
    ("홍길동 교수 연구실 방문 면담", "김철수 교수 연구실 방문 면담", False),
    ("S1동 201호에서 예시사업 착수 보고", "예시사업 착수 보고 (S1동 201호)", True),
    ("S1동 201호 참여연구원 보안교육", "S1동 201호 예시사업 착수회의", False),
])
def test_similar_title_needs_shared_key_words_and_no_other_number(first, second, same) -> None:
    assert known.similar_title(first, second) is same
    assert known.similar_title(second, first) is same
