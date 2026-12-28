"""Same-event check for calendar creates (owner 2026-10-21, Q62).

소유자 지적: "해당 날짜 동일 시간에 유사한 일정이 있으면 검사해서 중복 생성하지 않아야지."
다이제스트의 `event_key` 는 제목 낱말 묶음이 정확히 같아야 같은 일정으로 보았기에, 낱말
하나("회의실")만 더해진 후속 메일이 두 번째 카드를 올리고 ✅ 하면 같은 시각에 일정이 둘
생겼다. 여기서는 실제 캘린더를 읽어 아래가 모두 맞을 때만 같은 일정으로 본다.

- 같은 캘린더, 시작과 끝이 같은 순간(종일 일정은 같은 날짜). 겹치기만 하면 다른 일정이다.
- 기존 일정에 소유자 말고 참석자가 없다. 생성 초안은 참석자를 싣지 않으므로, 참석자가
  있는 일정은 언제나 다른 일정이다.
- 제목 낱말(NFKC·casefold 뒤 글자·숫자 묶음)이 같거나, 한쪽 낱말이 다른 쪽에 모두 들어 있다.
  낱말이 바뀐 제목(팀 회의/팀 회식, 1차/2차)은 다른 일정이다.

이 기준은 PR #163(Byeongjin-K)의 제목 유사도 0.6·4글자 포함·시간 겹침 판정을 2026-11-02
리뷰 ③대로 좁힌 것이다. 중복이면 먼저 있던 일정을 남기고 새 것은 만들지 않는다.
이 모듈은 판정·조회와 "만들지 않았다"는 기록만 맡고, 캘린더에는 쓰지 않는다.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import unicodedata
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import calendar_core
import calendar_gate

Bound = date | datetime


class AlreadyExists(RuntimeError):
    """The approved create was not executed because the same event already exists."""

    def __init__(self, existing: Existing) -> None:
        super().__init__(existing.label())
        self.existing = existing


@dataclass(frozen=True, slots=True)
class Existing:
    """An event already on the calendar that a new create would duplicate."""

    event_id: str
    summary: str
    start: str
    end: str

    def record(self) -> dict[str, str]:
        return {"event_id": self.event_id, "summary": self.summary, "start": self.start, "end": self.end}

    def label(self) -> str:
        begin, finish = _parse(self.start), _parse(self.end)
        if isinstance(begin, datetime) and isinstance(finish, datetime):
            return f"{self.summary} · {begin:%Y-%m-%d %H:%M}~{finish:%H:%M}"
        last = finish - timedelta(days=1)
        days = begin.isoformat() if last == begin else f"{begin.isoformat()}~{last.isoformat()}"
        return f"{self.summary} · {days} (종일)"


def _parse(value: str) -> Bound:
    return datetime.fromisoformat(value).astimezone(calendar_core.KST) if "T" in value else date.fromisoformat(value)


def _words(title: str) -> frozenset[str]:
    return frozenset(re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", title).casefold()))


def same_title(first: str, second: str) -> bool:
    left, right = _words(first), _words(second)
    return bool(left) and bool(right) and (left <= right or right <= left)


def _bound(value: object) -> Bound | None:
    """A Calendar start/end as a KST instant or an all-day date; malformed values are None."""
    if not isinstance(value, Mapping):
        return None
    try:
        if isinstance(value.get("date"), str):
            return date.fromisoformat(value["date"])
        if not isinstance(value.get("dateTime"), str):
            return None
        parsed = datetime.fromisoformat(value["dateTime"])
        if parsed.tzinfo is None:
            zone = value.get("timeZone")
            if not isinstance(zone, str):
                return None
            parsed = parsed.replace(tzinfo=ZoneInfo(zone))
    except (ValueError, ZoneInfoNotFoundError):
        return None
    return parsed.astimezone(calendar_core.KST)


def _same(first: Bound | None, second: Bound | None) -> bool:
    return first is not None and second is not None and type(first) is type(second) and first == second


def _frozen_bounds(draft: Mapping[str, object]) -> tuple[Bound | None, Bound | None]:
    """The start and end the approved insert will write, read from the frozen argv."""
    argv = draft.get("argv")
    if not isinstance(argv, list | tuple) or "--json" not in argv:
        return None, None
    body = json.loads(str(argv[list(argv).index("--json") + 1]))
    return _bound(body.get("start")), _bound(body.get("end"))


def _guests(event: Mapping[str, object]) -> bool:
    attendees = event.get("attendees")
    if not isinstance(attendees, list):
        return False
    return any(not (isinstance(person, Mapping) and person.get("self") is True) for person in attendees)


def duplicates(draft: Mapping[str, object], events: Sequence[Mapping[str, object]]) -> list[Existing]:
    """Every live event that is the same event as this create draft."""
    start, end = _frozen_bounds(draft)
    if start is None or end is None:
        return []
    found: list[Existing] = []
    for event in events:
        event_id, title = event.get("id"), event.get("summary")
        if not isinstance(event_id, str) or not event_id or not isinstance(title, str):
            continue
        if event.get("status") == "cancelled" or _guests(event):
            continue
        begin, finish = _bound(event.get("start")), _bound(event.get("end"))
        if not (_same(begin, start) and _same(finish, end)) or not same_title(str(draft["summary"]), title):
            continue
        found.append(Existing(event_id=event_id, summary=title, start=begin.isoformat(), end=finish.isoformat()))
    return found


def list_day_events(
    calendar_id: str, start: str, *, timeout: int = calendar_gate.GWS_TIMEOUT_S,
) -> list[Mapping[str, object]]:
    """Read the draft's first KST day from Google Calendar; a failed read refuses (fail-closed)."""
    day = datetime.fromisoformat(start).astimezone(calendar_core.KST).date()
    begin = datetime.combine(day, time.min, calendar_core.KST)
    params = {
        "calendarId": calendar_id, "maxResults": 250, "orderBy": "startTime", "singleEvents": True,
        "timeMin": begin.isoformat(), "timeMax": (begin + timedelta(days=1)).isoformat(),
    }
    result = subprocess.run(  # noqa: S603 -- read-only list with fixed argv
        [calendar_gate.gws_bin(), "calendar", "events", "list", "--params",
         json.dumps(params, ensure_ascii=False, separators=(",", ":"), sort_keys=True)],
        capture_output=True, text=True, timeout=timeout, check=False,
        cwd=str(Path.home()),
    )
    if result.returncode != 0:
        raise calendar_gate.GateError("같은 날 일정 조회 실패 — 중복 확인 전에는 만들지 않습니다", 6)
    try:
        items = json.loads(result.stdout or "{}").get("items", [])
    except (json.JSONDecodeError, AttributeError) as error:
        raise calendar_gate.GateError("같은 날 일정 조회 결과를 읽을 수 없습니다", 6) from error
    if not isinstance(items, list):
        raise calendar_gate.GateError("같은 날 일정 조회 결과를 읽을 수 없습니다", 6)
    return [item for item in items if isinstance(item, Mapping)]


def _checked(draft: Mapping[str, object]) -> bool:
    return draft.get("action") == "create" and bool(draft.get("start")) and bool(draft.get("end"))


def find(draft: Mapping[str, object]) -> Existing | None:
    """The first existing event this create draft would duplicate, read live."""
    found = duplicates(draft, list_day_events(str(draft["calendar_id"]), str(draft["start"])))
    return found[0] if found else None


def flagged(draft: Mapping[str, object]) -> Existing | None:
    """The duplicate the approval card already showed (outside the content hash)."""
    value = draft.get("duplicate_of")
    if not isinstance(value, Mapping):
        return None
    fields = {key: value.get(key) for key in ("event_id", "summary", "start", "end")}
    if not all(isinstance(item, str) and item for item in fields.values()):
        return None
    return Existing(**{key: str(item) for key, item in fields.items()})


def annotate(draft: dict) -> dict:
    """Draft time: mark the card '이미 있음' when the event exists; never block a card on a failed read.

    The mark is outside ``draft_sha256`` and only narrows what ✅ does: a marked draft is
    never inserted. A failed read leaves the draft unmarked, and the execution-time check
    (which does refuse on a failed read) still guards the insert.
    """
    if not _checked(draft):
        return draft
    try:
        existing = find(draft)
    except calendar_gate.GateError as error:
        print(f"DUPLICATE-CHECK-UNAVAILABLE draft={draft.get('id')} reason={error}", file=sys.stderr)
        return draft
    if existing is None:
        return draft
    print(f"DUPLICATE-FOUND draft={draft.get('id')} existing={existing.event_id}")
    return {**draft, "duplicate_of": existing.record()}


def before_insert(draft: Mapping[str, object]) -> Existing | None:
    """Execution time: the card's mark wins; otherwise read live (a failed read refuses).

    A digest card whose event a later digest found on the calendar (``known_event``) is looked
    up again by the digest's own rule, so it adds the event only if that one is gone.
    """
    if not _checked(draft):
        return None
    marked = flagged(draft)
    if marked is None and draft.get("known_event"):
        import calendar_digest_known

        marked = calendar_digest_known.find(draft)
    return marked or find(draft)


def record_skip(draft: Mapping[str, object], approval: calendar_gate.Approval, existing: Existing) -> None:
    """Seal the draft as not created, with an audit line, so the watcher answers '이미 있음'."""
    calendar_gate._append_record(
        calendar_gate._audit_record(dict(draft), approval, event_id=existing.event_id, status="skipped-duplicate"),
    )
    calendar_gate.write_json(calendar_gate._draft_path(str(draft["id"])), {
        **draft, "status": "duplicate", "duplicate_of": existing.record(),
        "approval_ref": approval.ref, "method": approval.method,
    })
