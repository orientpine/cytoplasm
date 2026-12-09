"""Q850 coordinate-less writes reach each owner-command producer and are written (review of #294, 2026-12-09).

A new file so the owner-create and write-now pins keep their recorded cases: the gate sends the producer the
owner-policy pair (the ledger keeps NO_ORIGIN), and calendar and todo accept exactly that pair besides numeric ids.
"""
from __future__ import annotations

import json
import sys
from types import ModuleType

import pytest

from automation.yoodori_gate import yoodori_read_gate as gate
from tests.unit.test_calendar_owner_create import _fake_gws, calendar_cli, calendar_gate
from tests.unit.test_calendar_owner_create import owner_command as owner_command
from tests.unit.test_todo_write_now import FakeGws
from tests.unit.test_todo_write_now import todo as todo


def test_a_calendar_request_without_coordinates_is_written_through_owner_create(
    owner_command, tmp_path, monkeypatch, capsys,
) -> None:
    calls = _fake_gws(monkeypatch)
    name, argv, _cwd = gate.build(["calendar-request", "--text", "내일 오후 3시 실험 미팅", "--summary", "소유자 일정"])
    job = gate.cardless_job(name, argv)
    assert (job.channel_id, job.message_id) == gate.NO_ORIGIN
    monkeypatch.setattr(sys, "argv", ["calendar_cli.py", *job.argv[2:]])

    assert calendar_cli.main() == 0

    assert [call[3] for call in calls if call[2] == "events"] == ["list", "insert", "get"]
    record, = calendar_gate.list_drafts()
    assert record["status"] == "executed"
    audit = [json.loads(line) for line in (tmp_path / "approvals.jsonl").read_text().splitlines()]
    assert audit[-1]["approval"]["method"] == "owner_command"
    assert audit[-1]["approval"]["ref"] == "owner-command:zzangdori:Q850-owner-account-write"
    assert "OWNER-COMMAND-WRITTEN calendar" in capsys.readouterr().out


@pytest.mark.parametrize("origin", [gate.NO_ORIGIN, ("owner-policy", "Q241-daily-memory-copy"), ("abc", "123")],
                         ids=["ledger pair", "another policy", "non-numeric channel"])
def test_calendar_owner_create_takes_no_other_non_numeric_origin(owner_command, monkeypatch, origin) -> None:
    calls = _fake_gws(monkeypatch)
    argv = list(owner_command)
    argv[argv.index("--origin-channel-id") + 1], argv[argv.index("--origin-message-id") + 1] = origin
    monkeypatch.setattr(sys, "argv", argv)

    assert calendar_cli.main() != 0

    assert not [call for call in calls if call[2:4] == ["events", "insert"]]


def _todo_argv(channel: str, message: str) -> list[str]:
    return ["write-now", "--title", "합성 할 일", "--tasklist", "list-fixture",
            "--origin-channel-id", channel, "--origin-message-id", message]


def test_a_todo_request_without_coordinates_is_written(todo: ModuleType, monkeypatch) -> None:
    gws = FakeGws()
    monkeypatch.setattr(todo, "run_gws", gws)
    name, argv, _cwd = gate.build(["todo-request", "--title", "합성 할 일"])
    tail = gate.cardless_job(name, argv).argv[-4:]

    assert todo.main(_todo_argv(tail[1], tail[3])) == 0

    assert [call[3] for call in gws.calls] == ["insert", "get"]


def test_todo_write_now_takes_no_other_non_numeric_origin(todo: ModuleType, monkeypatch) -> None:
    monkeypatch.setattr(todo, "run_gws", FakeGws())
    assert todo.main(_todo_argv(*gate.NO_ORIGIN)) != 0
