"""Is the event a digest mail names already on the owner's calendar (owner 2026-12-28)?

소유자 지적: "이 일정 이미 추가돼 있는 거 아니야". `calendar_dedupe` 는 승인된 쓰기를 막는
판정이라 엄격하다(시작·끝이 같고 제목 낱말이 포함). 그래서 "대회의실에서"/"대회의실",
"1회차"/"1회" 처럼 메일마다 다르게 적힌 같은 일정이 다시 승인 카드로 올라갔다.
다이제스트는 카드를 묻기 전에 여기서 더 너그럽게 본다. 아무것도 쓰거나 막지 않고, 카드 대신
메일 카드에 "이미 일정에 있음" 한 줄이 남으므로 잘못 짚어도 소유자가 바로 볼 수 있다.

- 기본 캘린더와 소유자가 보는(selected) 다른 캘린더에서, 같은 날(KST) 시작하고 시간이 겹치는 일정.
- 제목 핵심어(날짜·장소·모임 종류 낱말과 조사를 뺀 것)가 둘 이상 겹치고, 한쪽이 다른 쪽에 모두 들어
  있거나 셋 이상이면서 짧은 쪽의 2/3 이상 겹친다.
- 시작과 끝이 똑같으면 한쪽 제목이 다른 쪽에 모두 들어 있고 핵심어가 하나만 겹쳐도 같은 일정이다.
  기본 캘린더에서 실행 직전 검사가 막을 일정(`calendar_dedupe`)도 그렇다. 카드를 올려도 ✅ 가 아무것도 못 한다.
- 회차·번호·기호(1회/2회, 1호기/2호기, 과제 A/B)나 한 글자만 다른 낱말(A과제/B과제, 상반기/하반기), 직함 앞 이름이 서로 다르면 다른 일정이다.
- 읽지 못한 캘린더가 있고 나머지에도 없으면 GateError — 부르는 쪽이 예전처럼 카드를 올린다.
"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import time
import unicodedata
from collections.abc import Mapping, Sequence
from datetime import datetime
from pathlib import Path
from typing import Final

import calendar_dedupe
import calendar_gate
from calendar_dedupe import Bound, Existing

#: The mail digest gives this whole CLI 120 s; slow reads must leave time to post the card.
READ_TIMEOUT_S: Final = 15
READ_BUDGET_S: Final = 45  # no further calendar is opened after this
_READ_ERRORS: Final = (calendar_gate.GateError, subprocess.TimeoutExpired, OSError)

_PARTICLE = re.compile(r"(?<=[가-힣]{2}|[\da-z][가-힣])(?:님)?(?:에서|까지|부터|으로|에|와|과)?$")
_ORDINAL = re.compile(r"제?(\d+)(?:회차|회|차시|차|번째)")
_DATE_OR_TIME = re.compile(r"(?:19|20)\d{2}(?:년도?)?|\d+(?:월|일|시|분|시간)|[월화수목금토일]요일")
_PLACE = re.compile(r"본관동?|본원|[a-z]*\d*동|\d+(?:층|호실)|\d{3,}호|.*(?:회의실|세미나실|강의실)\d*")
_RANK = "초빙|석좌|명예|객원|겸임|특임|책임|선임|수석|연구|부|총"
#: The name in "홍길동 교수", "홍길동교수", "홍길동 초빙교수" or "홍길동 연구실장".
_PERSON = re.compile(
    rf"(?<![가-힣])([가-힣]{{2,4}}?)\s*(?:{_RANK})?(?:교수|박사|선생|원장|소장|본부장|실장|팀장|대표)"
)
_ROMAN = re.compile(r"i{1,3}|iv|vi{0,3}|ix|x")
_KIND = frozenset(
    "회의 미팅 세미나 교육 강의 강연 발표 행사 간담회 워크숍 워크샵 온라인 화상 원격 비대면 "
    "화상회의 원격회의 온라인회의 참석 예정 및 또는 관련 대상 안내 협의 논의".split()
)


def _key_words(title: str) -> tuple[frozenset[str], frozenset[str]]:
    """The words that say which event this is, and the marks (1회, 2호기, A) that tell its siblings apart."""
    words: set[str] = set()
    marks: set[str] = set()
    for raw in re.findall(r"[^\W_]+", unicodedata.normalize("NFKC", title).casefold()):
        word = _PARTICLE.sub("", raw)
        ordinal = _ORDINAL.fullmatch(word)
        if ordinal:
            marks.add(f"#{int(ordinal[1])}")  # a round never equals a bare number or a date
        elif _DATE_OR_TIME.fullmatch(word) or _PLACE.fullmatch(word) or word in _KIND:
            continue
        elif re.search(r"\d", word) or re.fullmatch(r"[a-z]", word) or _ROMAN.fullmatch(word):
            marks.add(word)
        elif len(word) > 1:
            words.add(word)
    return frozenset(words), frozenset(marks)


def _people(title: str) -> set[str]:
    names = _PERSON.findall(unicodedata.normalize("NFKC", title))
    return {name for name in names if name not in _RANK.split("|") and name not in _KIND and not _PLACE.fullmatch(name)}


def _siblings(first: frozenset[str], second: frozenset[str]) -> bool:
    """Each title has a word of its own one letter from the other's: A과제/B과제, 상반기/하반기."""
    return any(
        len(left) == len(right) and sum(a != b for a, b in zip(left, right, strict=True)) == 1
        for left in first - second for right in second - first
    )


def similar_title(first: str, second: str) -> bool:
    (left, left_marks), (right, right_marks) = _key_words(first), _key_words(second)
    if left_marks and right_marks and not (left_marks <= right_marks or right_marks <= left_marks):
        return False
    if _siblings(left, right):
        return False
    people, others = _people(first), _people(second)
    if people and others and not people & others:
        return False
    shared = len(left & right)
    if shared < 2:
        return False
    return left <= right or right <= left or (shared > 2 and shared * 3 >= min(len(left), len(right)) * 2)


def _contained_title(first: str, second: str) -> bool:
    """One title inside the other, sharing a word that names the event ("회의" alone names none)."""
    return calendar_dedupe.same_title(first, second) and bool(_key_words(first)[0] & _key_words(second)[0])


def _overlaps(first: tuple[Bound, Bound], second: tuple[Bound, Bound]) -> bool:
    """Same kind (timed or all-day), same KST start day, and some shared time."""
    if type(first[0]) is not type(second[0]):
        return False
    days = [bound.date() if isinstance(bound, datetime) else bound for bound in (first[0], second[0])]
    return days[0] == days[1] and (first == second or (first[0] < second[1] and second[0] < first[1]))


def _declined(event: Mapping[str, object]) -> bool:
    people = event.get("attendees")
    return isinstance(people, list) and any(
        isinstance(person, Mapping) and person.get("self") is True
        and person.get("responseStatus") == "declined" for person in people
    )


def match(
    draft: Mapping[str, object], events: Sequence[Mapping[str, object]], *, own: bool,
) -> Existing | None:
    """The live event this digest draft repeats; one with the very same hours is preferred.

    On the draft's ``own`` calendar, whatever the check before an approved insert would refuse
    (``calendar_dedupe.duplicates``) counts too: a card for it could not add anything on ✅.
    """
    start, end = calendar_dedupe._frozen_bounds(draft)
    if start is None or end is None:
        return None
    near: Existing | None = None
    for event in events:
        event_id, title = event.get("id"), event.get("summary")
        begin, finish = calendar_dedupe._bound(event.get("start")), calendar_dedupe._bound(event.get("end"))
        if not (isinstance(event_id, str) and event_id and isinstance(title, str) and begin and finish):
            continue
        if event.get("status") == "cancelled" or not _overlaps((start, end), (begin, finish)):
            continue
        same_hours = (begin, finish) == (start, end)
        summary = str(draft["summary"])
        alike = similar_title(summary, title) or (same_hours and _contained_title(summary, title))
        if not (alike and not _declined(event)) and not (own and calendar_dedupe.duplicates(draft, [event])):
            continue
        found = Existing(event_id=event_id, summary=title, start=begin.isoformat(), end=finish.isoformat())
        if same_hours:
            return found
        near = near or found
    return near


def _other_calendars() -> list[str]:
    """The calendars the owner has ticked to view, besides the primary one."""
    result = subprocess.run(  # noqa: S603 -- read-only list with fixed argv
        [calendar_gate.gws_bin(), "calendar", "calendarList", "list", "--params", '{"maxResults":250}'],
        capture_output=True, text=True, timeout=READ_TIMEOUT_S, check=False, cwd=str(Path.home()),
    )
    if result.returncode != 0:
        raise calendar_gate.GateError("캘린더 목록 조회 실패", 6)
    try:
        items = json.loads(result.stdout or "{}").get("items", [])
    except (json.JSONDecodeError, AttributeError) as error:
        raise calendar_gate.GateError("캘린더 목록 조회 결과를 읽을 수 없습니다", 6) from error
    if not isinstance(items, list):
        raise calendar_gate.GateError("캘린더 목록 조회 결과를 읽을 수 없습니다", 6)
    return [
        item["id"] for item in items if isinstance(item, Mapping) and isinstance(item.get("id"), str)
        and item.get("selected") is True and item.get("primary") is not True
        and item.get("accessRole") in {"owner", "writer", "reader"}
    ]


def find(draft: Mapping[str, object]) -> Existing | None:
    """The event already on the calendar, or None when every calendar was read and holds none.

    A match counts even if another calendar could not be read; without one that raises
    ``GateError`` and the caller posts the card.
    """
    deadline = time.monotonic() + READ_BUDGET_S
    own, start = str(draft["calendar_id"]), str(draft["start"])
    unread: BaseException | None = None
    calendars = [own]
    try:
        calendars += [calendar_id for calendar_id in _other_calendars() if calendar_id != own]
    except _READ_ERRORS as error:
        unread = error
    for calendar_id in calendars:
        if time.monotonic() > deadline:
            unread = unread or TimeoutError("calendar read budget spent")
            break
        try:
            events = calendar_dedupe.list_day_events(calendar_id, start, timeout=READ_TIMEOUT_S)
        except _READ_ERRORS as error:
            unread = error
            continue
        found = match(draft, events, own=calendar_id == own)
        if found is not None:
            return found
    if unread is not None:
        print(f"DIGEST-KNOWN-CHECK-UNAVAILABLE error={type(unread).__name__}", file=sys.stderr)
        raise calendar_gate.GateError("이미 있는 일정인지 확인하지 못함", 6) from unread
    return None


def known_line(existing: Existing) -> str:
    """``DIGEST-KNOWN`` — the mail digest shows this event instead of an approval card."""
    title = " ".join(existing.summary.split())
    return f"DIGEST-KNOWN event={existing.event_id} start={existing.start} end={existing.end} summary={title}"
