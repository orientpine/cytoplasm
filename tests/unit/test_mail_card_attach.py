"""`triage_cli attach`: files added to a pending mail card become a new card; nothing is sent (2026-12-09).

Owner "불필요한 제약 걸지마": a pending card could not take another attachment. The old card closes under the approval
lease first, so a ✅ on it can never send the mail without the files; the new card needs its own ✅.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from automation.yoodori_gate import yoodori_read_gate as gate
from tests.unit import test_mail_single_live_request as mail
from tests.unit.test_mail_card_v4_supersede import THREAD
from tests.unit.test_mail_card_withdraw import card as card
from tests.unit.test_mail_single_live_request import mail_env as mail_env


def _attach(draft_id: str, *paths: Path) -> int:
    return mail.triage_cli.cmd_attach(argparse.Namespace(draft=draft_id, attachment=[str(p) for p in paths]))


def _file(tmp_path: Path, name: str = "견적서.pdf", data: bytes = b"%PDF-1.4 sample") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def _drafts(drafts: Path) -> dict[str, dict]:
    return {path.stem: mail._stored(drafts, path.stem) for path in drafts.glob("*.json")}


def test_files_go_on_a_new_card_and_the_old_card_closes_without_sending(card, tmp_path: Path, capsys) -> None:
    fake, old, writes, drafts = card
    # When: a file is added to the pending card.
    assert _attach(old["id"], _file(tmp_path)) == 0
    new_id = capsys.readouterr().out.split("draft=", 1)[1].split()[0]
    records = _drafts(drafts)
    old_now, new = records[old["id"]], records[new_id]
    # Then: the old card is closed as replaced by the new one, and shows it.
    assert (old_now["status"], old_now["expired_reason"], old_now["superseded_by"]) == (
        "expired", "amended-with-attachments", new_id)
    assert fake.contents[old["message_id"]].startswith("📎")
    # Then: the new card is the same mail with the file, posted for its own ✅ in the same thread.
    assert new["status"] == "pending" and new["message_id"] and new["channel_id"] == THREAD
    assert (new["to"], new["subject"], new["body"]) == (old["to"], old["subject"], old["body"])
    assert [item["display_name"] for item in new["attachments"]] == ["견적서.pdf"]
    assert "견적서.pdf" in fake.contents[new["message_id"]]
    notices = [p for m, path, p in writes if m == "POST" and path == f"/channels/{THREAD}/messages"]
    assert any("첨부를 더한 새 카드" in str(p["content"]) for p in notices)
    # Then: a later ✅ on the old card finds nothing to send.
    with pytest.raises(mail.triage_gate.GateError):
        mail.triage_gate.load_draft(old["id"])


def test_a_second_addition_keeps_the_files_already_on_the_card(card, tmp_path: Path, capsys) -> None:
    _fake, old, _writes, drafts = card
    assert _attach(old["id"], _file(tmp_path, "a.pdf")) == 0
    first = capsys.readouterr().out.split("draft=", 1)[1].split()[0]
    assert _attach(first, _file(tmp_path, "b.xlsx", b"PK sheet")) == 0
    second = capsys.readouterr().out.split("draft=", 1)[1].split()[0]
    assert [i["display_name"] for i in mail._stored(drafts, second)["attachments"]] == ["a.pdf", "b.xlsx"]
    assert mail._stored(drafts, first)["superseded_by"] == second


def test_a_card_the_owner_already_decided_is_left_alone(card, tmp_path: Path) -> None:
    fake, old, writes, drafts = card
    fake.approved.add(old["message_id"])
    before = set(_drafts(drafts))
    with pytest.raises(mail.triage_gate.GateError) as refused:
        _attach(old["id"], _file(tmp_path))
    assert refused.value.exit_code == 1
    assert set(_drafts(drafts)) == before and mail._stored(drafts, old["id"])["status"] == "pending"
    assert writes == []


def test_a_bad_file_leaves_the_card_as_it_was(card, tmp_path: Path) -> None:
    _fake, old, writes, drafts = card
    before = set(_drafts(drafts))
    with pytest.raises(mail.triage_gate.triage_core.AttachmentPolicyError):
        _attach(old["id"], tmp_path / "missing.pdf")
    with pytest.raises(mail.triage_gate.triage_core.AttachmentPolicyError):
        _attach(old["id"], _file(tmp_path, "run.exe", b"MZ"))
    assert set(_drafts(drafts)) == before and mail._stored(drafts, old["id"])["status"] == "pending"
    assert writes == []


@pytest.mark.parametrize("change", [{"status": "executed"}, {"status": "expired"}, {"reply_inherit": {"id": "x"}}],
                         ids=["sent", "closed", "gmail reply"])
def test_sent_closed_or_gmail_cards_are_refused(card, tmp_path: Path, change: dict) -> None:
    _fake, old, writes, drafts = card
    mail.triage_gate.write_json(drafts / f"{old['id']}.json", {**mail._stored(drafts, old["id"]), **change})
    with pytest.raises(mail.triage_gate.GateError):
        _attach(old["id"], _file(tmp_path))
    assert set(_drafts(drafts)) == {old["id"]} and writes == []


def test_the_cli_parses_attach_with_repeated_files() -> None:
    args = mail.triage_cli.build_parser().parse_args(
        ["attach", "--draft", "28fe93", "--attachment", "/s/a.pdf", "--attachment", "/s/b.pdf"])
    assert (args.func, args.draft, args.attachment) == (mail.triage_cli.cmd_attach, "28fe93", ["/s/a.pdf", "/s/b.pdf"])


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    staging = tmp_path / "staging"
    staging.mkdir()
    monkeypatch.setattr(gate, "STAGING", staging)
    path = staging / "quote.pdf"
    path.write_bytes(b"%PDF")
    return path


def test_the_gate_turns_mail_draft_attach_into_the_cli_call(staged: Path) -> None:
    name, argv, cwd = gate.build(["mail-draft-attach", "28fe93", "--attachment", str(staged)])
    assert (name, cwd) == ("mail-draft-attach", gate.RELEASE)
    assert argv == ["/usr/bin/python3", str(gate.LIVE / "mail/scripts/triage_cli.py"), "attach",
                    "--draft", "28fe93", "--attachment", str(staged)]


@pytest.mark.parametrize("args", [
    ["28fe93"], ["28FE93", "--attachment", "x"], ["../x", "--attachment", "x"],
    ["28fe93", "--file", "x"], ["28fe93", "--attachment"], ["28fe93", "--attachment", "/etc/passwd"],
])
def test_the_gate_refuses_other_shapes(staged: Path, args: list[str]) -> None:
    with pytest.raises(gate.Refused):
        gate.build(["mail-draft-attach", *[str(staged) if a == "x" else a for a in args]])
