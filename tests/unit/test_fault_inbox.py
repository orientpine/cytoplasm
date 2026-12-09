"""고장 원장(fault_inbox): 정기 작업·doctor 고장이 채널 글 대신 문제 하나에 사건 한 줄로 남는다."""
from __future__ import annotations

import json
import stat
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from automation import cron_timer, cron_timer_run, fault_inbox
from automation.doctor import alarm
from automation.doctor.capabilities import Finding
from automation.install.checks import Status

START = datetime(2026, 12, 9, 3, 0, tzinfo=UTC)
FAIL = "mail-triage-watch error: rc=7 error_code=timeout failure_signature=unclassified"


def _rows(home: Path) -> list[dict[str, object]]:
    path = fault_inbox.ledger_path(home)
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


Tick = Callable[..., None]


@pytest.fixture
def sent() -> list[tuple[str, str, str]]:
    return []


@pytest.fixture
def tick(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sent: list[tuple[str, str, str]]) -> Tick:
    (tmp_path / ".hermes").mkdir()
    (tmp_path / ".hermes" / ".env").write_text("DISCORD_HOME_CHANNEL_THREAD_ID=222\n", encoding="utf-8")
    (tmp_path / ".env.secrets").write_text("DISCORD_BOT_TOKEN=fixture-token\n", encoding="utf-8")
    monkeypatch.setattr("automation.notice_bot.fault_channel", lambda home=None: "333")
    monkeypatch.delenv("DISCORD_BOT_TOKEN", raising=False)
    job = cron_timer.Job("mail-triage-watch", "* * * * *", "d.py", (), "discord")

    def run(minutes: int, rc: int, text: str = "") -> None:
        _ = cron_timer_run.deliver(tmp_path, job, rc, text, send=lambda *a: sent.append(a),
                                   now=START + timedelta(minutes=minutes))

    return run


def test_a_single_failed_run_that_recovers_leaves_nothing_for_the_lead(
    tick: Tick, sent: list[tuple[str, str, str]], tmp_path: Path
) -> None:
    tick(0, 7, FAIL)
    tick(15, 0)

    assert _rows(tmp_path) == []
    assert sent == []


def test_a_lasting_failure_opens_once_goes_stale_once_and_closes_once(
    tick: Tick, sent: list[tuple[str, str, str]], tmp_path: Path
) -> None:
    for minutes in range(0, 26 * 60, 15):
        tick(minutes, 7, FAIL)
    tick(26 * 60, 0)
    tick(26 * 60 + 15, 0)

    rows = _rows(tmp_path)
    assert [row["kind"] for row in rows] == ["fault-open", "fault-stale", "fault-close"]
    opened = rows[0]
    assert (opened["source"], opened["name"], opened["count"]) == ("cron", "mail-triage-watch", 2)
    assert opened["first"] == START.isoformat(timespec="seconds")
    assert opened["summary"] == "정기 작업 실패: 시간 안에 끝나지 않았어요"
    assert "journalctl --user -u" in str(opened["action"]) and "mail-triage-watch" in str(opened["action"])
    assert "$(" not in str(opened["action"]) and "`" not in str(opened["action"]), "조치 줄은 셸 확장 없는 글자 그대로"
    assert len({row["id"] for row in rows}) == 3, "사건마다 다른 id — 다리가 한 번씩만 넘긴다"
    assert rows[1]["last"] == (START + timedelta(hours=24)).isoformat(timespec="seconds")
    assert all("error_code" not in str(row["text"]) and "FAIL" not in str(row["text"]) for row in rows)
    assert sent == [], "고장은 어느 채널에도 올리지 않는다"
    assert stat.S_IMODE(fault_inbox.ledger_path(tmp_path).stat().st_mode) == 0o600


def test_a_new_failure_after_closing_is_a_new_issue(tick: Tick, tmp_path: Path) -> None:
    for minutes in (0, 15, 30):
        tick(minutes, 7, FAIL)
    tick(45, 0)
    for minutes in (60, 75):
        tick(minutes, 7, FAIL)

    rows = _rows(tmp_path)
    assert [row["kind"] for row in rows] == ["fault-open", "fault-close", "fault-open"]
    assert rows[0]["id"] != rows[2]["id"]


def _finding(key: str, status: Status) -> Finding:
    return Finding(key, f"라벨-{key}", status, "detail", "affects", ("step",))


def test_doctor_problems_open_and_close_without_any_message(tmp_path: Path) -> None:
    alarm.state_path(tmp_path).parent.mkdir(parents=True)
    alarm.state_path(tmp_path).write_text('{"checked_at": "2026-12-08T09:00:00+09:00", "problems": {}}', encoding="utf-8")
    def never(*_: object) -> bool:
        raise AssertionError("inbox mode never posts")

    broken = (_finding("scheduled-jobs", Status.FAIL), _finding("primary-model", Status.PASS))
    first = alarm.run_alarm("agent", broken, home=tmp_path, now=START, send=never, inbox=True)
    again = alarm.run_alarm("agent", broken, home=tmp_path, now=START + timedelta(hours=1), send=never, inbox=True)
    healed = alarm.run_alarm("agent", (_finding("scheduled-jobs", Status.PASS),), home=tmp_path,
                             now=START + timedelta(hours=2), send=never, inbox=True)

    assert (first, again, healed) == ("DOCTOR-ALARM-INBOX events=fault-open", "DOCTOR-ALARM-INBOX events=none",
                                      "DOCTOR-ALARM-INBOX events=fault-close")
    rows = _rows(tmp_path)
    assert [(row["kind"], row["name"]) for row in rows] == [("fault-open", "scheduled-jobs"),
                                                            ("fault-close", "scheduled-jobs")]
    assert rows[0]["summary"] == "agent 고장 · 라벨-scheduled-jobs", "doctor 상세 문구는 원장에 싣지 않는다"
    assert "python3 -m automation.doctor" in str(rows[0]["action"])
    assert not alarm.state_path(tmp_path).exists(), "채널 알람 상태는 건드리지 않는다"


def test_doctor_and_cron_issues_of_one_account_do_not_close_each_other(tick: Tick, tmp_path: Path) -> None:
    for minutes in (0, 15):
        tick(minutes, 7, FAIL)
    _ = alarm.to_inbox("agent", (), home=tmp_path, now=START + timedelta(minutes=20))

    assert [row["kind"] for row in _rows(tmp_path)] == ["fault-open"]


def test_an_unreadable_open_state_is_reported_and_faults_keep_being_counted(
    tick: Tick, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = tmp_path / fault_inbox.DIR
    folder.mkdir(parents=True)
    (folder / fault_inbox.STATE).write_text("{not json", encoding="utf-8")
    tick(0, 7, FAIL)
    tick(15, 7, FAIL)

    assert "FAULT-INBOX-STATE-UNREADABLE" in capsys.readouterr().err
    assert [row["kind"] for row in _rows(tmp_path)] == ["fault-open"]


def test_inbox_mode_drops_the_old_channel_alert_state(tick: Tick, tmp_path: Path) -> None:
    old = tmp_path / ".hermes" / "cron-timers" / "alerts" / "mail-triage-watch.json"
    old.parent.mkdir(parents=True)
    old.write_text('{"kind": "fail:7", "sent_at": "2026-12-08T00:00:00+00:00"}', encoding="utf-8")
    tick(0, 0)

    assert not old.exists(), "되돌린 뒤 옛 상태로 엉뚱한 「다시 정상」 글이 나가지 않는다"


def test_an_unreadable_state_with_an_open_problem_rebuilds_it_from_the_ledger(
    tick: Tick, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    for minutes in (0, 15):
        tick(minutes, 7, FAIL)
    (tmp_path / fault_inbox.DIR / fault_inbox.STATE).write_text("{not json", encoding="utf-8")
    tick(30, 7, FAIL)
    tick(45, 0)

    assert "FAULT-INBOX-STATE-UNREADABLE" in capsys.readouterr().err
    rows = _rows(tmp_path)
    assert [row["kind"] for row in rows] == ["fault-open", "fault-close"], "열린 문제를 다시 열지 않고 제대로 닫는다"
    assert rows[0]["id"].removesuffix(":fault-open") == str(rows[1]["id"]).removesuffix(":fault-close")
