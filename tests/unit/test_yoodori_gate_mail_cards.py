"""The gate answers a mail card's state from its draft record (owner 2026-12-26 Q1114).

Cards already sent or cancelled had been reported to the owner as waiting, from memory.
"""
from __future__ import annotations

import json
import shlex
from pathlib import Path

import pytest

from automation.yoodori_gate import yoodori_read_gate as gate


def _draft(drafts: Path, draft_id: str, status: str, created: str, **more: object) -> None:
    (drafts / f"{draft_id}.json").write_text(json.dumps(
        {"id": draft_id, "status": status, "created": created, "subject": f"제목 {draft_id}", "body": "본문 비밀",
         "to": "someone@example.com", "channel_id": "11", "message_id": "22", **more}, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def drafts(tmp_path: Path) -> Path:
    _draft(tmp_path, "aaaaa1", "pending", "2026-12-01T00:00:00Z", failed_attempts=2)
    _draft(tmp_path, "aaaaa2", "executed", "2026-12-02T00:00:00Z")
    _draft(tmp_path, "aaaaa3", "cancelled", "2026-12-03T00:00:00Z", failed_attempts=None)
    return tmp_path


def test_recorded_states_come_out_without_body_or_address(drafts: Path, monkeypatch, capsys) -> None:
    # Given: the forced command as the wrapper calls it.
    monkeypatch.setattr(gate, "MAIL_DRAFTS", drafts)
    monkeypatch.setattr(gate, "_log", lambda *a: None)
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", shlex.join(["mail-cards", "aaaaa2"]))
    # When / Then: the one card, as recorded, and nothing of the mail but its subject.
    assert gate.main() == 0
    assert json.loads(capsys.readouterr().out) == {"status": "ok", "cards": [
        {"id": "aaaaa2", "status": "executed", "created": "2026-12-02T00:00:00Z", "subject": "제목 aaaaa2",
         "channel_id": "11", "message_id": "22", "failed_attempts": 0}]}


def test_a_waiting_card_older_than_the_asked_count_is_still_listed(drafts: Path) -> None:
    cards = gate.mail_cards(drafts, "1")["cards"]
    assert [(card["id"], card["status"], card["failed_attempts"]) for card in cards] == [
        ("aaaaa1", "pending", 2), ("aaaaa3", "cancelled", 0)]


def test_a_broken_record_is_named_and_a_missing_one_is_absent(drafts: Path) -> None:
    (drafts / "aaaaa4.json").write_text("{", encoding="utf-8")
    assert gate.mail_cards(drafts, "aaaaa4")["cards"] == [{"id": "aaaaa4", "status": "unreadable", "created": ""}]
    assert "aaaaa4" in [card["id"] for card in gate.mail_cards(drafts, "1")["cards"]]
    assert gate.mail_cards(drafts, "bbbbbb")["cards"] == []


@pytest.mark.parametrize("words", [["mail-cards"], ["mail-cards", "0"], ["mail-cards", "501"], ["mail-cards", "../aaaaa1"],
                                   ["mail-cards", "aaaaa1", "x"]])
def test_only_one_count_or_draft_id_is_taken(words: list[str]) -> None:
    with pytest.raises(gate.Refused):
        gate.build(words)
