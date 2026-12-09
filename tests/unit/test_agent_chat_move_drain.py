"""A release routing switch moves the agent chat; cards posted before it still drain in their own threads.

2026-12-09: after the move every mail-triage-watch tick failed with "channel … does not match surface
agent-chat-thread" because one undecided card's thread still hung off the old agent chat, and that one
refusal ended the whole tick.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from automation.interop import approval_directory, channel_move
from automation.interop.approval_surface import (
    POLICY_VERSION, ApprovalBinding, ApprovalKind, ApprovalSurface, ApprovalSurfaceError, ChannelFacts,
    validate_stored_binding,
)
from tests.unit.test_approval_surface import AGENT_CHAT_THREAD_ID, OWNER_ID, FakeDirectory

OLD_CHAT = "1601000000000000009"
STRANGER = "1601000000000000008"


class MovedDirectory(FakeDirectory):
    def former_agent_chats(self) -> frozenset[str]:
        return frozenset({OLD_CHAT})


def _thread_under(directory: FakeDirectory, parent: str) -> ApprovalBinding:
    directory.facts[AGENT_CHAT_THREAD_ID] = ChannelFacts(11, "🔔 ✉️ 회신", (), parent)
    return ApprovalBinding(ApprovalKind.MAIL_REPLY, ApprovalSurface.AGENT_CHAT_THREAD, AGENT_CHAT_THREAD_ID,
                           POLICY_VERSION)


def test_a_thread_under_the_agent_chat_this_install_left_still_binds() -> None:
    directory = MovedDirectory()
    binding = _thread_under(directory, OLD_CHAT)

    assert validate_stored_binding(binding, directory, OWNER_ID).channel_id == AGENT_CHAT_THREAD_ID


@pytest.mark.parametrize("directory", [MovedDirectory(), FakeDirectory()])
def test_a_thread_under_any_other_channel_is_still_refused(directory: FakeDirectory) -> None:
    binding = _thread_under(directory, STRANGER if isinstance(directory, MovedDirectory) else OLD_CHAT)

    with pytest.raises(ApprovalSurfaceError, match="does not match surface"):
        validate_stored_binding(binding, directory, OWNER_ID)


def test_former_agent_chats_are_the_configured_ones_other_than_the_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = tmp_path / "config.json"
    config.write_text(json.dumps({"agent_chat_channel_id": OLD_CHAT,
                                  "agent_chat_channel_id_before_release": STRANGER}), encoding="utf-8")
    monkeypatch.setenv("INTEROP_CONFIG", str(config))
    monkeypatch.setattr("automation.notice_bot.notice_channel", lambda home=None: "1601000000000000007")
    monkeypatch.setattr(approval_directory, "channel_override", lambda home=None: None)

    assert approval_directory.former_agent_chat_channels() == frozenset({OLD_CHAT, STRANGER})


def test_the_channel_move_inventory_sees_the_owners_reaction_without_a_bot_field(tmp_path: Path) -> None:
    store = tmp_path / ".hermes" / "mail-triage" / "drafts" / "d.json"
    store.parent.mkdir(parents=True)
    store.write_text(json.dumps({"id": "d", "status": "pending", "channel_id": "321", "message_id": "654"}))

    def api(endpoint: str) -> object:
        if endpoint == "/channels/321":
            return {"parent_id": OLD_CHAT}
        return [{"id": "owner", "username": "cha"}] if "%E2%9C%85" in endpoint else []

    assert channel_move.pending(tmp_path, frozenset({OLD_CHAT}), api, "owner") == ()


def test_one_card_whose_binding_is_refused_does_not_stop_the_other_cards(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills" / "mail" / "scripts"))
    import triage_cli

    drafts = [{"id": f"d-{n}", "status": "pending", "message_id": f"m-{n}"} for n in (1, 2)]
    refused = triage_cli.triage_approval.triage_binding.BindingUnverified(
        "승인 바인딩을 확인할 수 없음 — channel 1 does not match surface agent-chat-thread", 3)
    monkeypatch.setattr(triage_cli.triage_mode, "effective_mode", lambda: "full-go")
    monkeypatch.setattr(triage_cli, "_digest_reactions", lambda: None)
    monkeypatch.setattr(triage_cli.triage_confirm, "owner_id", lambda: "100000000000000001")
    monkeypatch.setattr(triage_cli.triage_gate, "list_drafts", lambda: drafts)

    def expire(draft: dict) -> bool:
        if draft["id"] == "d-1":
            raise refused
        return False

    monkeypatch.setattr(triage_cli.triage_approval, "expire_retired_approval", expire)
    monkeypatch.setattr(triage_cli, "_remind_pending", lambda _draft, _config: None)
    monkeypatch.setattr(triage_cli.triage_approval.triage_approval_gate, "retry_thread_marks", lambda _d: None)
    monkeypatch.setattr(triage_cli.triage_approval.triage_approval_gate, "fill_missing_reactions", lambda _d: False)
    resolved: list[str] = []

    def resolve(draft: dict) -> str:
        resolved.append(draft["id"])
        raise triage_cli.triage_gate.GateError("승인 없음", 1)

    monkeypatch.setattr(triage_cli.triage_confirm, "resolve_reaction", resolve)

    assert triage_cli.cmd_watch(SimpleNamespace()) == 3, "the refusal still fails the tick so it is seen"
    assert resolved == ["d-2"]
    assert "BINDING-REFUSED draft=d-1" in capsys.readouterr().err
