"""The channel post a request thread hangs on follows the thread's end mark (owner Q1114, 2026-12-26).

Five mails sent or cancelled between 12-20 and 12-24 still read "🔔 승인 대기" in the channel, because only
the thread's name changed when their card ended.
"""
from __future__ import annotations

from email.message import Message
from pathlib import Path
from urllib.error import HTTPError

import pytest

from automation.interop import origin_notice
from automation.interop.approval_surface import (
    ApprovalKind, RequestThread, WaitingCard, request_thread_notice,
)
from tests.unit.test_approval_thread_reuse import AGENT_CHAT_CHANNEL, NAME, THREAD, _compose, _compose_api

import triage_approval_gate
from tests.unit.test_mail_compose_gate import triage_gate

PARENT = "300000000000000009"
WAITING = request_thread_notice(ApprovalKind.MAIL_COMPOSE, RequestThread("sample meeting"))
TITLE = WAITING.partition("\n")[0]


class _Discord:
    """One request thread and the message it hangs on."""

    def __init__(self, text: str, refuse: dict[tuple[str, str], int] | None = None) -> None:
        self.text, self.name, self.refuse = text, "🔔 ✉️ sample meeting", refuse or {}

    def __call__(self, method: str, path: str, payload: dict | None = None) -> object:
        kind = "message" if "/messages/" in path else "thread"
        if code := self.refuse.get((method, kind)):
            raise HTTPError("https://discord.test", code, "refused", Message(), None)
        if kind == "message":
            assert path == f"/channels/{PARENT}/messages/{THREAD}"
            self.text = payload["content"] if payload else self.text
            return {"content": self.text}
        self.name = (payload or {}).get("name", self.name)
        return {"name": self.name, "parent_id": PARENT}


@pytest.mark.parametrize("outcome", list(origin_notice.ThreadOutcome))
@pytest.mark.parametrize("base_name", ["", "🔔 ✉️ sample meeting"])
def test_every_end_changes_the_post_and_the_name_together(outcome, base_name) -> None:
    discord = _Discord(WAITING)
    assert origin_notice.close_thread(discord, THREAD, outcome, base_name=base_name)
    title, _, state = discord.text.partition("\n")
    assert title == TITLE and state.startswith(f"**{outcome.value} ")
    assert discord.name == f"{outcome.value} ✉️ sample meeting"
    assert origin_notice.resume_thread(discord, THREAD)  # a new card in the thread waits again
    assert (discord.text, discord.name) == (WAITING, "🔔 ✉️ sample meeting")


def test_a_refused_rename_still_corrects_the_post() -> None:
    discord = _Discord(WAITING, {("PATCH", "thread"): 429})
    assert not origin_notice.close_thread(discord, THREAD, origin_notice.ThreadOutcome.DONE)
    assert discord.text.startswith(f"{TITLE}\n**✅ ")


@pytest.mark.parametrize("text", [
    "the owner's own words",
    "## a title the owner wrote\n🔔 승인 대기",
    request_thread_notice(ApprovalKind.MAIL_REPLY, RequestThread(
        "digest", waiting=(WaitingCard("sample", THREAD, "300000000000000003"),))),
])
def test_any_other_message_is_left_as_it_is(text: str) -> None:
    discord = _Discord(text)
    assert origin_notice.close_thread(discord, THREAD, origin_notice.ThreadOutcome.DONE)
    assert discord.text == text


@pytest.mark.parametrize("code,kept", [(404, False), (403, False), (500, True)])
def test_mail_mark_is_kept_for_the_next_tick_only_when_the_post_can_still_change(
    code: int, kept: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    post = ("PATCH", f"/channels/{AGENT_CHAT_CHANNEL}/messages/{THREAD}")
    api = _compose_api(tmp_path, monkeypatch, "🔔 " + NAME)
    api.responses[("GET", post[1])] = {"content": WAITING}
    api.responses[post] = {}
    assert _compose() == 0
    draft, = triage_gate.list_drafts()
    triage_gate.write_json(triage_gate._draft_path(str(draft["id"])), {**draft, "status": "executed"})
    api.responses[post] = HTTPError("https://discord.test", code, "refused", Message(), None)
    assert triage_approval_gate.mark_thread(THREAD, "✅", card=str(draft["message_id"])) is not kept
    api.responses[post] = {}
    calls = len(api.calls)
    triage_approval_gate.retry_thread_marks()
    edits = [call for call in api.calls[calls:] if call[:2] == post]
    assert edits == ([(*post, {"content": f"{TITLE}\n**✅ 완료**"})] if kept else [])
