"""Korean workdays: weekdays that are not a public holiday or its substitute (관공서의 공휴일에 관한 규정).

A watcher that reads silence as a fault needs this: on 2026-12-25, a Friday, no institutional
mail came and the quiet check called working collection broken.

Lunar holidays come from a table, so years outside it know only the fixed dates. An organisation's
own days off, and temporary holidays the government names at short notice, go to the node's
``~/.config/autophagy/days-off.txt`` without a release: one ISO date per line, ``#`` starts a comment.
"""
from __future__ import annotations

import sys
from collections import Counter
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from typing import Final

DAYS_OFF_FILE: Final = ".config/autophagy/days-off.txt"
_DAY: Final = timedelta(days=1)
#: Solar (month, day) of 설날, 부처님오신날 and 추석 per year.
_LUNAR: Final = {
    2026: ((2, 17), (5, 24), (9, 25)),
    2027: ((2, 7), (5, 13), (9, 15)),
    2028: ((1, 27), (5, 2), (10, 3)),
    2029: ((2, 13), (5, 20), (9, 22)),
    2030: ((2, 3), (5, 9), (9, 12)),
    2031: ((1, 23), (5, 28), (10, 1)),
    2032: ((2, 11), (5, 16), (9, 19)),
    2033: ((1, 31), (5, 6), (9, 8)),
    2034: ((2, 19), (5, 25), (9, 27)),
    2035: ((2, 8), (5, 15), (9, 16)),
}
#: 신정·현충일: no substitute day.
_PLAIN: Final = ((1, 1), (6, 6))
#: 삼일절·노동절·어린이날·제헌절·광복절·개천절·한글날·성탄절: a weekend moves them to a weekday.
_SUBSTITUTED: Final = ((3, 1), (5, 1), (5, 5), (7, 17), (8, 15), (10, 3), (10, 9), (12, 25))
#: Election days fixed by the term of office.
_ONE_OFF: Final = frozenset({
    date(2026, 6, 3), date(2028, 4, 12), date(2030, 3, 27), date(2030, 6, 12),
    date(2032, 4, 14), date(2034, 5, 31), date(2035, 3, 28),
})


@cache
def _holidays(year: int) -> frozenset[date]:
    singles = [date(year, *day) for day in _SUBSTITUTED]
    seasons: list[tuple[date, ...]] = []
    if year in _LUNAR:
        seollal, buddha, chuseok = (date(year, *day) for day in _LUNAR[year])
        singles.append(buddha)
        seasons = [(day - _DAY, day, day + _DAY) for day in (seollal, chuseok)]
    plain = [date(year, *day) for day in _PLAIN]
    named = Counter([*plain, *singles, *(day for season in seasons for day in season)])
    in_season = {day for season in seasons for day in season}
    # 설날·추석 move for a Sunday only, the others for either weekend day; two on one date move once.
    moved = [day for day in set(singles) - in_season if day.weekday() >= 5 or named[day] > 1]
    moved += [season[-1] for season in seasons if any(day.weekday() == 6 or named[day] > 1 for day in season)]
    taken = set(named)
    for day in sorted(moved):
        while day.weekday() >= 5 or day in taken:
            day += _DAY
        taken.add(day)
    return frozenset(taken)


def _own_days_off(home: Path) -> set[date]:
    try:
        lines = (home / DAYS_OFF_FILE).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return set()  # no list: at worst a quiet day off is reported, never a fault hidden
    days: set[date] = set()
    for entry in filter(None, (line.partition("#")[0].strip() for line in lines)):
        try:
            days.add(date.fromisoformat(entry))
        except ValueError:
            print(f"DAYS-OFF-INVALID: {DAYS_OFF_FILE} 의 날짜를 읽을 수 없어 넘깁니다: {entry!r}", file=sys.stderr)
    return days


def is_workday(day: date, home: Path) -> bool:
    return (day.weekday() < 5 and day not in _holidays(day.year) and day not in _ONE_OFF
            and day not in _own_days_off(home))
