"""The owner's ⛔ on a mail card keeps the draft as a cancelled record and marks the card (2026-12-11).

The watch tick used to delete the draft file on ⛔. The card text stayed as it was, so the card still
looked live, and a later withdraw or lookup could not tell "cancelled" from "never existed" (cards
ab9e73 and aa8e84). Now the draft stays with ``status=cancelled`` and who pressed ⛔ and when, and the
card text changes to the cancelled mark, like a withdrawn or replaced card.
"""
from __future__ import annotations

import argparse
from urllib.parse import unquote

import pytest

from tests.unit import test_mail_single_live_request as mail
from tests.unit.test_mail_card_v4_supersede import THREAD
from tests.unit.test_mail_card_withdraw import card as card
from tests.unit.test_mail_single_live_request import mail_env as mail_env


@pytest.fixture
def cancelled(card, monkeypatch: pytest.MonkeyPatch):
    fake, stored, writes, drafts = card
    api = mail.triage_confirm._api

    def owner_cancel(method, path, payload=None):
        parts = path.strip("/").split("/")
        if method == "GET" and len(parts) > 5 and parts[3] == stored["message_id"]:
            emoji = unquote(parts[5].split("?", 1)[0])
            if emoji == mail.triage_confirm.CANCEL_EMOJI:
                return [{"id": mail.OWNER, "bot": False}]
        return api(method, path, payload)

    monkeypatch.setattr(mail.triage_confirm, "_api", owner_cancel)
    monkeypatch.setattr(mail.triage_mode, "effective_mode", lambda: "full-go")
    assert mail.triage_cli.cmd_watch(argparse.Namespace()) == 0
    return fake, stored, writes, drafts


def test_owner_cancel_keeps_the_draft_as_cancelled_with_who_and_when(cancelled) -> None:
    _fake, stored, _writes, drafts = cancelled
    record = mail._stored(drafts, stored["id"])
    assert record["status"] == "cancelled"
    assert record["cancelled_by"] == mail.OWNER
    assert record["cancelled_at"].endswith("Z")
    assert record["sha256"] == stored["sha256"]
    with pytest.raises(mail.triage_gate.GateError):
        mail.triage_gate.load_draft(stored["id"])


def test_owner_cancel_marks_the_card_and_tells_the_thread_once(cancelled) -> None:
    fake, stored, writes, _drafts = cancelled
    assert fake.contents[stored["message_id"]].startswith("⛔ 취소됨")
    notices = [p for m, path, p in writes if m == "POST" and path == f"/channels/{THREAD}/messages"]
    assert len(notices) == 1 and "⛔ 발송 취소" in str(notices[0]["content"])
    writes.clear()
    assert mail.triage_cli.cmd_watch(argparse.Namespace()) == 0
    assert writes == []


def test_withdrawing_a_cancelled_card_says_it_is_already_cancelled(cancelled) -> None:
    _fake, stored, _writes, drafts = cancelled
    with pytest.raises(mail.triage_gate.GateError) as refused:
        mail.triage_cli.cmd_withdraw(argparse.Namespace(draft=stored["id"], reason="필요 없음", by="짱돌"))
    assert refused.value.exit_code == 1
    assert "취소" in str(refused.value) and "거둘 것 없음" in str(refused.value)
    assert mail._stored(drafts, stored["id"])["status"] == "cancelled"


def test_a_cancelled_draft_leaves_its_mail_open_for_a_new_draft(mail_env) -> None:
    # Before, ⛔ deleted the file, so the same mail could be drafted again; a kept record must not block that.
    drafts = mail_env[2]
    draft = mail._draft(uid="u-cancel")
    assert mail.triage_gate.has_draft_for("u-cancel")
    path = drafts / f"{draft['id']}.json"
    mail.triage_gate.write_json(path, {**mail._stored(drafts, draft["id"]), "status": "cancelled"})
    assert not mail.triage_gate.has_draft_for("u-cancel")
