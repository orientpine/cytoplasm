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
    path = tmp_path / "drafts"
    path.mkdir()
    _draft(path, "aaaaa1", "pending", "2026-12-01T00:00:00Z")
    _draft(path, "aaaaa2", "executed", "2026-12-02T00:00:00Z")
    _draft(path, "aaaaa3", "cancelled", "2026-12-03T00:00:00Z", failed_attempts=None)
    return path


def _cards(drafts: Path, which: str) -> list[dict]:
    return gate.mail_cards(drafts, drafts.parent / "legacy", which)["cards"]


def test_recorded_states_come_out_without_body_or_address(drafts: Path, monkeypatch, capsys) -> None:
    # Given: the forced command as the wrapper calls it.
    monkeypatch.setattr(gate, "MAIL_DRAFTS", drafts)
    monkeypatch.setattr(gate, "LEGACY_MAIL_DRAFTS", drafts.parent / "legacy")
    monkeypatch.setattr(gate, "_log", lambda *a: None)
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", shlex.join(["mail-cards", "aaaaa2"]))
    # When / Then: the one card, as recorded, and nothing of the mail but its subject.
    assert gate.main() == 0
    assert json.loads(capsys.readouterr().out) == {"status": "ok", "cards": [
        {"id": "aaaaa2", "status": "executed", "created": "2026-12-02T00:00:00Z", "subject": "제목 aaaaa2",
         "channel_id": "11", "message_id": "22", "failed_attempts": 0, "next_attempt_at": ""}]}


def test_a_waiting_card_older_than_the_asked_count_is_still_listed(drafts: Path) -> None:
    assert [(card["id"], card["status"]) for card in _cards(drafts, "1")] == [("aaaaa1", "pending"), ("aaaaa3", "cancelled")]


def test_an_approved_card_waiting_for_its_next_send_is_not_waiting_for_the_owner(drafts: Path) -> None:
    # Given: what mail_send_retry.after_failure stores after a retryable failure, and the same card once it went out.
    _draft(drafts, "aaaaa5", "pending", "2026-11-30T00:00:00Z", failed_attempts=2, next_attempt_at="2026-12-04T01:00:00Z",
           approval_seen_at="2026-12-04T00:40:00Z")
    _draft(drafts, "aaaaa6", "executed", "2026-11-30T00:00:00Z", failed_attempts=1, next_attempt_at="2026-12-04T01:00:00Z")
    # When / Then: only the unsent one is retrying, listed however old, with its next attempt.
    listed = {card["id"]: card for card in _cards(drafts, "1")}
    assert (listed["aaaaa5"]["status"], listed["aaaaa5"]["failed_attempts"], listed["aaaaa5"]["next_attempt_at"]) == (
        "retrying", 2, "2026-12-04T01:00:00Z")
    assert listed["aaaaa1"]["status"] == "pending"
    assert _cards(drafts, "aaaaa6")[0]["status"] == "executed"


def test_a_gmail_reply_shows_the_subject_it_inherits(drafts: Path) -> None:
    _draft(drafts, "aaaaa7", "pending", "2026-12-04T00:00:00Z", subject="", reply_inherit={"subject": "Re: 문의", "to": "x"})
    assert _cards(drafts, "aaaaa7")[0]["subject"] == "Re: 문의"


def test_older_records_count_and_a_missing_drafts_directory_is_an_error(drafts: Path) -> None:
    legacy = drafts.parent / "legacy"
    legacy.mkdir()
    _draft(legacy, "bbbbb1", "pending", "2026-10-01T00:00:00Z")
    assert "bbbbb1" in [card["id"] for card in _cards(drafts, "1")]
    assert [card["id"] for card in _cards(drafts, "bbbbb1")] == ["bbbbb1"]
    with pytest.raises(OSError):
        gate.mail_cards(drafts.parent / "nowhere", legacy, "1")


@pytest.mark.parametrize("count", ["1", "500"])
def test_a_count_goes_through_the_forced_command(drafts: Path, monkeypatch, capsys, count: str) -> None:
    monkeypatch.setattr(gate, "MAIL_DRAFTS", drafts)
    monkeypatch.setattr(gate, "LEGACY_MAIL_DRAFTS", drafts.parent / "legacy")
    monkeypatch.setattr(gate, "_log", lambda *a: None)
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", shlex.join(["mail-cards", count]))
    assert gate.main() == 0
    ids = [card["id"] for card in json.loads(capsys.readouterr().out)["cards"]]
    assert ids == (["aaaaa1", "aaaaa3"] if count == "1" else ["aaaaa1", "aaaaa2", "aaaaa3"])


@pytest.mark.parametrize("broken", [
    "{", "[]", '{"status": null, "created": "2026-12-01T00:00:00Z"}', '{"status": "pending"}',
    '{"status": "pending", "created": "2026-12-01T00:00:00Z", "failed_attempts": "two"}',
])
def test_a_broken_record_is_named_and_a_missing_one_is_absent(drafts: Path, broken: str) -> None:
    (drafts / "aaaaa4.json").write_text(broken, encoding="utf-8")
    assert _cards(drafts, "aaaaa4") == [{"id": "aaaaa4", "status": "unreadable", "created": ""}]
    assert "aaaaa4" in [card["id"] for card in _cards(drafts, "1")]
    assert _cards(drafts, "bbbbbb") == []


@pytest.mark.parametrize("words", [["mail-cards"], ["mail-cards", "0"], ["mail-cards", "501"], ["mail-cards", "../aaaaa1"],
                                   ["mail-cards", "aaaaa1", "x"]])
def test_only_one_count_or_draft_id_is_taken(words: list[str]) -> None:
    with pytest.raises(gate.Refused):
        gate.build(words)
