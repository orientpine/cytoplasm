"""Korean workdays against the published 2027 calendar and the substitute-day edge cases."""
from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path

import pytest

from automation.kr_workday import DAYS_OFF_FILE, is_workday


def _weekdays_off(year: int, home: Path) -> list[str]:
    days = (date(year, 1, 1) + timedelta(days=n) for n in range(366))
    return [f"{day:%m-%d}" for day in days if day.year == year and day.weekday() < 5 and not is_workday(day, home)]


def test_2027_matches_the_published_calendar(tmp_path: Path) -> None:
    assert _weekdays_off(2027, tmp_path) == [
        "01-01", "02-08", "02-09", "03-01", "05-03", "05-05", "05-13", "07-19", "08-16",
        "09-14", "09-15", "09-16", "10-04", "10-11", "12-27",
    ]


@pytest.mark.parametrize("day,workday", [
    (date(2026, 12, 25), False),  # the false alarm
    (date(2026, 12, 24), True),
    (date(2026, 12, 26), False),  # a Saturday
    (date(2026, 9, 28), True),    # 추석 연휴 ending on a Saturday gets no substitute
    (date(2027, 6, 7), True),     # 현충일 on a Sunday gets no substitute
    (date(2028, 10, 5), False),   # 추석 on 개천절 moves once
    (date(2028, 10, 6), True),
    (date(2028, 4, 12), False),   # an election day
    (date(2036, 12, 25), False),  # past the lunar table the fixed dates still hold
])
def test_edge_days(day: date, workday: bool, tmp_path: Path) -> None:
    assert is_workday(day, tmp_path) is workday


def test_the_node_names_its_own_days_off(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / DAYS_OFF_FILE
    path.parent.mkdir(parents=True)
    path.write_text("# company\n\n2026.12.29\n2026-12-30\n2026-12-31  # year end\n", encoding="utf-8")
    assert not is_workday(date(2026, 12, 30), tmp_path) and not is_workday(date(2026, 12, 31), tmp_path)
    # A line that is not an ISO date is named, not silently dropped.
    capsys.readouterr()
    assert is_workday(date(2026, 12, 29), tmp_path)
    assert capsys.readouterr().err.count("DAYS-OFF-INVALID") == 1
