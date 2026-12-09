"""Owner "불필요한 제약 걸지마" (2026-12-09) and Q850 pick 2 on the node gate.

Answered cards of the ZzangDori bot and the dori-gate bot count as the owner's basis, a lead Dori's post may link the
owner's request, reads and in-account writes need no origin (a write without one runs on the fixed ZzangDori basis
and leaves its ledger row), and the read caps are raised. A new file so the older gate cases keep their pins.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from automation import auto_write
from automation.yoodori_gate import yoodori_read_gate as gate

jobs = gate.yoodori_jobs

OWNER = "111111111111111111"
NODE_BOT, FORK_BOT, GATE_BOT, LEAD_BOT = "444", "555", "666", "555"
GUILD = "1200000000000000002"
CHANNEL, CARD, OWNER_MSG, LEAD_POST = ("1300000000000000001", "1450000000000000000", "1449999999999999000",
                                       "1450000000000000999")
ORIGIN = ["--origin-channel-id", CHANNEL, "--origin-message-id", CARD]
FORK_FOLD = "✅ **Q13** 착수회의가 두 개 있어. 하나 지울까?\n→ **오늘 생긴 메모 없는 걸 휴지통으로**\n-# 버튼 · 11. 7. 13:47"
GATE_FOLD = "✅ **Q851** 기관메일 첨부를 초안에 붙일까?\n→ **1. 붙여**"


def _now() -> float:
    return ((int(CARD) >> 22) + jobs.DISCORD_EPOCH_MS) / 1000 + 60


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def _card(author: str, text: str, **fields: object) -> dict:
    return {"id": CARD, "channel_id": CHANNEL, "author": {"id": author, "bot": True}, "content": "", "flags": 32768,
            "edited_timestamp": _iso(_now() - 30),
            "components": [{"type": 17, "components": [{"type": 10, "content": text}]}], **fields}


def _fetch(*messages: dict):
    by_id = {message["id"]: message for message in messages}

    def fetch(path: str, _token: str) -> dict:
        if path == "/users/@me":
            return {"id": NODE_BOT, "bot": True}
        if "/messages/" in path:
            return by_id[path.rsplit("/", 1)[1]]
        return {"type": 0, "guild_id": GUILD}
    return fetch


def _config(home: Path, **values: object) -> Path:
    config = home / ".hermes/interop/config.json"
    config.parent.mkdir(parents=True, exist_ok=True)
    config.write_text(json.dumps({"owner_id": OWNER, **values}))
    return home


@pytest.fixture
def trusting(tmp_path: Path) -> Path:
    return _config(tmp_path, card_bot_ids=[FORK_BOT, GATE_BOT], lead_bot_ids=[LEAD_BOT])


@pytest.mark.parametrize("message", [_card(FORK_BOT, FORK_FOLD), _card(GATE_BOT, GATE_FOLD)],
                         ids=["zzangdori fork card", "dori-gate card"])
def test_a_listed_bots_answered_card_is_the_owners_basis(trusting: Path, message: dict) -> None:
    origin = jobs.verify_owner_origin(CHANNEL, CARD, OWNER, "t", now=_now(), fetch=_fetch(message), home=trusting)
    assert origin.link == f"https://discord.com/channels/{GUILD}/{CHANNEL}/{CARD}"


@pytest.mark.parametrize("message", [
    _card(GATE_BOT, GATE_FOLD, edited_timestamp=None),
    _card(GATE_BOT, "<@111111111111111111> **Q851** 기관메일 첨부를 초안에 붙일까?"),
    _card(GATE_BOT, GATE_FOLD.replace("1. 붙여", "붙여")),
    _card(GATE_BOT, GATE_FOLD, webhook_id="666"),
    _card(FORK_BOT, FORK_FOLD.replace("버튼", "typed")),
    _card("777", GATE_FOLD),
    _card(NODE_BOT, GATE_FOLD),
], ids=["never tapped", "open card", "no option number", "webhook", "typed answer", "unlisted bot",
        "by-line-less fold from the node bot"])
def test_an_unanswered_forged_or_unlisted_card_is_no_basis(trusting: Path, message: dict) -> None:
    with pytest.raises(jobs.JobRefused):
        jobs.verify_owner_origin(CHANNEL, CARD, OWNER, "t", now=_now(), fetch=_fetch(message), home=trusting)


def test_without_the_config_lists_other_bots_cards_still_refuse(tmp_path: Path) -> None:
    home = _config(tmp_path)
    for message in (_card(FORK_BOT, FORK_FOLD), _card(GATE_BOT, GATE_FOLD)):
        with pytest.raises(jobs.JobRefused):
            jobs.verify_owner_origin(CHANNEL, CARD, OWNER, "t", now=_now(), fetch=_fetch(message), home=home)


@pytest.mark.parametrize("value", [None, "555", [555], ["5x5"], {"a": "555"}])
def test_malformed_bot_lists_are_empty(tmp_path: Path, value: object) -> None:
    home = _config(tmp_path, card_bot_ids=value)
    from automation.owner_origin import bot_ids

    assert bot_ids(home / ".hermes/interop/config.json", "card_bot_ids") == frozenset()


def _lead_post(content: str, **fields: object) -> dict:
    return {"id": LEAD_POST, "channel_id": CHANNEL, "author": {"id": LEAD_BOT, "bot": True}, "content": content,
            **fields}


def _owner_message(author: dict | None = None) -> dict:
    return {"id": OWNER_MSG, "channel_id": CHANNEL, "author": author or {"id": OWNER}}


def test_a_lead_post_linking_the_owners_request_is_checked_as_that_request(trusting: Path) -> None:
    link = f"https://discord.com/channels/{GUILD}/{CHANNEL}/{OWNER_MSG}"
    lead = _lead_post(f"[LEAD] 형 원문 {link} 대로 초안에 첨부 붙여")
    origin = jobs.verify_owner_origin(CHANNEL, LEAD_POST, OWNER, "t", now=_now(),
                                      fetch=_fetch(lead, _owner_message()), home=trusting)
    assert (origin.message_id, origin.link) == (OWNER_MSG, link)


@pytest.mark.parametrize("lead,target", [
    (_lead_post("링크 없음"), _owner_message()),
    (_lead_post(f"https://discord.com/channels/{GUILD}/{CHANNEL}/{OWNER_MSG} https://discord.com/channels/{GUILD}/{CHANNEL}/1450000000000001234"),
     _owner_message()),
    (_lead_post(f"https://discord.com/channels/{GUILD}/{CHANNEL}/{OWNER_MSG}"), _owner_message({"id": "333"})),
    (_lead_post(f"https://discord.com/channels/{GUILD}/{CHANNEL}/{OWNER_MSG}", webhook_id="9"), _owner_message()),
    (_lead_post(f"https://discord.com/channels/{GUILD}/{CHANNEL}/{OWNER_MSG}"),
     _lead_post(f"https://discord.com/channels/{GUILD}/{CHANNEL}/{OWNER_MSG}") | {"id": OWNER_MSG}),
], ids=["no link", "two links", "linked message is not the owner's", "webhook post", "second hop"])
def test_a_lead_link_to_anything_but_one_owner_request_is_refused(trusting: Path, lead: dict, target: dict) -> None:
    with pytest.raises(jobs.JobRefused):
        jobs.verify_owner_origin(CHANNEL, LEAD_POST, OWNER, "t", now=_now(), fetch=_fetch(lead, target),
                                 home=trusting)


def test_an_unlisted_lead_bot_is_no_basis(tmp_path: Path) -> None:
    home = _config(tmp_path, card_bot_ids=[GATE_BOT])
    lead = _lead_post(f"https://discord.com/channels/{GUILD}/{CHANNEL}/{OWNER_MSG}")
    with pytest.raises(jobs.JobRefused):
        jobs.verify_owner_origin(CHANNEL, LEAD_POST, OWNER, "t", now=_now(), fetch=_fetch(lead, _owner_message()),
                                 home=home)


@pytest.fixture
def node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(gate, "HOME", tmp_path / "home")
    monkeypatch.setattr(gate, "_owner_id", lambda: OWNER)
    monkeypatch.setattr(gate, "_release_modules", lambda: (
        SimpleNamespace(enabled=lambda kind: True), SimpleNamespace(resolve_token=lambda environ=None: "t")))
    monkeypatch.setattr(jobs, "launch", lambda path, env: None)
    monkeypatch.setattr(jobs, "wait", lambda path, seconds: False)
    return gate.HOME


def _specs(home: Path) -> list[dict]:
    return [json.loads(path.read_text()) for path in jobs.jobs_root(home).rglob("spec.json")]


def test_a_write_without_an_origin_runs_on_the_zzangdori_basis_and_checks_nothing(
        node: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Q850 pick 2: writes inside the owner's accounts need no owner message.
    monkeypatch.setattr(jobs, "verify_owner_origin", lambda *_a, **_k: pytest.fail("an origin was checked"))
    job = gate.build_job(["glossary-add", "주간기관", "주관기관"])
    assert (job.write, job.channel_id, job.message_id) == (True, *gate.NO_ORIGIN)
    assert gate.run_job(job) == 0
    [spec] = _specs(node)
    assert spec["origin"] == {"channel_id": gate.NO_ORIGIN[0], "message_id": gate.NO_ORIGIN[1], "link": ""}


def test_a_given_write_origin_is_still_checked(node: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def refuse(*_a, **_k):
        raise jobs.JobRefused("origin message is not the owner's own message")

    monkeypatch.setattr(jobs, "verify_owner_origin", refuse)
    with pytest.raises(jobs.JobRefused):
        gate.run_job(gate.build_job(["glossary-add", "주간기관", "주관기관", *ORIGIN]))
    assert not jobs.jobs_root(node).exists()


def test_the_ledger_row_of_an_originless_write_names_zzangdori_and_no_content(tmp_path: Path,
                                                                            monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = tmp_path / "ledger"
    monkeypatch.setattr(auto_write, "state_root", lambda home=None: ledger)
    path = jobs.new_job(tmp_path, {"name": "glossary-add", "argv": ["/usr/bin/true"], "write": True,
                                   "label": "용어집 주간기관 → 주관기관", "timeout": 30,
                                   "origin": {"channel_id": gate.NO_ORIGIN[0], "message_id": gate.NO_ORIGIN[1],
                                              "link": ""}})
    assert jobs.run(path, home=tmp_path, release=Path(__file__).resolve().parents[2]) == 0
    row = json.loads((ledger / "ledger.jsonl").read_text())
    assert row["source_id"] == f"discord:{gate.NO_ORIGIN[0]}/{gate.NO_ORIGIN[1]}"
    assert row["path"] == "용어집 주간기관 → 주관기관" and row["written_at"]


def test_a_cardless_request_without_an_origin_carries_the_zzangdori_basis() -> None:
    name, argv, _cwd = gate.build(["todo-request", "--title", "보고서 쓰기"])
    job = gate.cardless_job(name, argv)
    assert (job.channel_id, job.message_id) == gate.NO_ORIGIN and job.write
    # Only the ledger keeps NO_ORIGIN; the producer gets the owner-policy pair it accepts, never a made-up Discord id.
    assert job.argv[-4:] == ["--origin-channel-id", gate.OWNER_POLICY[0], "--origin-message-id", gate.OWNER_POLICY[1]]


@pytest.mark.parametrize("tail", ["/1450000000000000000123456", "/145000000000000000abc", "/14500"],
                         ids=["25-digit id", "id followed by letters", "too short"])
def test_a_lead_link_with_a_malformed_message_id_links_nothing(tail: str) -> None:
    from automation.owner_origin import MESSAGE_LINK

    assert MESSAGE_LINK.search(f"https://discord.com/channels/{GUILD}/{CHANNEL}{tail}") is None
    assert MESSAGE_LINK.search(f"https://discord.com/channels/{GUILD}/{CHANNEL}/{OWNER_MSG}.")["message"] == OWNER_MSG


def test_a_kakao_relay_post_is_never_read_as_a_lead_link() -> None:
    from automation.owner_kakao import KakaoRelay
    from automation.owner_origin import OriginRefused, verify_owner_origin

    relay = KakaoRelay(LEAD_BOT, (OWNER,), "watcher", "/nonexistent/socket", "relay")
    lead = _lead_post(f"https://discord.com/channels/{GUILD}/{CHANNEL}/{OWNER_MSG}")
    with pytest.raises(OriginRefused, match="kakao"):
        verify_owner_origin(CHANNEL, LEAD_POST, OWNER, "t", now=_now(), fetch=_fetch(lead, _owner_message()),
                            lead_bots=frozenset({LEAD_BOT}), kakao_relay=relay)


def test_stt_without_an_origin_sends_no_notice_coordinates() -> None:
    job = gate.build_job(["stt", "transcribe", "--language", "ko"])
    assert "--notify-channel" not in job.argv and job.timeout == gate.LONG_TIMEOUT


@pytest.mark.parametrize("words", [
    ["mail-list", "500"], ["mail-search", "착수", "--limit", "500"], ["gmail-list", "500"],
    ["plaud-written", "500"], ["calendar", "366"],
])
def test_read_caps_are_raised(words: list[str]) -> None:
    gate.build(words)


def test_attachment_note_and_day_caps_are_raised() -> None:
    assert gate.MAX_ALL_ATTACHMENTS == 200 and gate.MAIL_SYNC_MAX_DAYS == 180
    assert gate.MAX_NOTE == 8 * 1024 * 1024 and gate.LONG_TIMEOUT == 12 * 3600
    gate.build(["todo-done", "pb-9e9899a8a04b-1", "--note", "가" * 2000])
    assert gate.build_job(["mail-sync", "--all-folders", "--since-days", "180"]).argv[-1] == "180"
