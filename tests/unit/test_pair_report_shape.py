"""The owner channel keeps its own rendering (owner 2026-10-20).

Pair-channel report-shape cases moved out: since 2026-12-10 (owner "이거 여기 왜떠?") no notice reaches the
pair channel at all — faults land in the lead's fault inbox (`test_fault_never_reaches_a_channel.py`).
"""
from __future__ import annotations

import json

import pytest

from automation import notice_bot, owner_notice

OWNER = "444444444444444444"
PAIR = "555555555555555555"
TOKEN = "synthetic pair report credential"


@pytest.fixture
def sent(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / notice_bot.OVERRIDE
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"token": TOKEN, "channel_id": OWNER, "fault_channel_id": PAIR}))
    path.chmod(0o600)
    posts: list[tuple[str, str, str]] = []
    monkeypatch.setattr(owner_notice, "send_notice", lambda *args: posts.append(args))
    return posts


def test_owner_channel_keeps_its_rendering(sent) -> None:
    from automation.interop.owner_message import Action, OwnerMessage, Ref, Result, render

    message = OwnerMessage(
        subject_key="sample", subject="정기 점검", fact="오늘 점검을 마쳤습니다",
        location=Ref(scope="none"), owner=Action("none"), agent_next=None,
        recovery="not_applicable", detail=Result("executed"), render_version="owner-ko-v2",
    )
    assert owner_notice.notify_owner("", message=message)
    assert sent[0][1] == OWNER
    assert sent[0][2] == render(message, destination=Ref(scope="channel", space="unknown", channel_id=OWNER))
