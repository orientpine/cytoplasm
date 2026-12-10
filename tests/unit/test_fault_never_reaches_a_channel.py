"""고장 통지는 어떤 호출로도 채널에 가지 않는다 — 고장 목적지가 있는 설치에서는 모두 짱돌 받은편지함 원장으로.

형 2026-12-10 #dori-pair "이거 여기 왜떠?": #291 뒤에도 `notify_owner(fault=True)` 를 부르는 곳(헬스체크 등)과
경고 코드가 든 통지의 페어 이동이 `fault_channel_id`(#dori-pair)로 직접 글을 올렸다. 막는 곳은
`owner_notice.notify_owner` 한 곳이고, 이 파일은 실제 발신자들을 그 한 곳에 대고 돌린다.
"""
from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

import pytest

from automation import fault_inbox, healthcheck_notify, notice_bot, owner_notice
from automation.doctor import alarm
from automation.interop.owner_message import Action, OwnerMessage, Ref, Result

OWNER = "444444444444444444"
PAIR = "555555555555555555"
TOKEN = "synthetic fault notice credential"


@pytest.fixture
def sent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[tuple[object, ...]]:
    monkeypatch.setenv("HOME", str(tmp_path))
    path = tmp_path / notice_bot.OVERRIDE
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"token": TOKEN, "channel_id": OWNER, "fault_channel_id": PAIR}))
    path.chmod(0o600)
    posts: list[tuple[object, ...]] = []
    monkeypatch.setattr(owner_notice, "send_notice", lambda *args: posts.append(args))
    monkeypatch.setattr(owner_notice, "send_notice_files", lambda *args: posts.append(args))
    monkeypatch.setenv("HEALTHCHECK_NOTIFY_STATE", str(tmp_path / "health/state.json"))
    monkeypatch.setattr(healthcheck_notify, "SUSTAIN_SECONDS", 0.0)
    return posts


def _message(fact: str) -> OwnerMessage:
    return OwnerMessage(
        subject_key="sample", subject="정기 점검", fact=fact,
        location=Ref(scope="resource", search=("릴리스", "v9.9.9")), owner=Action("none"),
        agent_next="다음 틱에서 다시 확인", recovery="not_applicable", detail=Result("executed"),
        render_version="owner-ko-v2",
    )


def _direct() -> None:
    assert owner_notice.notify_owner("synthetic fault body", fault=True)


def _with_message() -> None:
    assert owner_notice.notify_owner("", message=_message("배포 수렴이 멈췄습니다"), fault=True)


def _with_attachment() -> None:
    file = Path.home() / "draft.txt"
    file.write_text("draft", encoding="utf-8")
    assert owner_notice.notify_owner("synthetic fault with a file", fault=True, attachments=(file,))


def _warning_code_moved_off_the_owner_channel() -> None:
    assert owner_notice.notify_owner("", message=_message("DEPLOY-BLOCK: 배포가 멈췄습니다"))


def _healthcheck() -> None:
    assert healthcheck_notify.main(["node release fully deployed|local|node|account|target"]) == 0


def _doctor() -> None:
    from datetime import UTC, datetime

    body = "[doctor] agent — 연결·동작 점검 결과가 바뀌었다\n새로 확인된 문제 1건:\n- 실패 · 모델: 응답 없음"
    now = datetime(2026, 10, 20, tzinfo=UTC)
    assert alarm._send(body, alarm.envelope("agent", body, now, now))


def _meeting() -> None:
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "skills/meeting/scripts"))
    import meeting_deploy_notice

    assert meeting_deploy_notice.notify_restart("a" * 64, "b" * 64)


def _stale_key() -> None:
    from automation.deploy_reconcile_trust import StaleTrustKey, notify_stale_key

    fields = StaleTrustKey.__dataclass_fields__
    values = {name: "v9.9.9" if "tag" in name else "SHA256:synthetic" for name in fields}
    assert notify_stale_key(StaleTrustKey(**values), "신뢰 키 경고")


def _attachment_retry() -> None:
    from tests.unit.test_mail_attachment_retry import syncer

    assert syncer.retry.notify_exhausted("synthetic-fault")


PRODUCERS: dict[str, Callable[[], None]] = {
    "direct": _direct, "message": _with_message, "attachment": _with_attachment,
    "warning-code": _warning_code_moved_off_the_owner_channel, "healthcheck": _healthcheck,
    "doctor": _doctor, "meeting": _meeting, "trust-key": _stale_key, "attachment-retry": _attachment_retry,
}


@pytest.mark.parametrize("producer", PRODUCERS.values(), ids=PRODUCERS.keys())
def test_a_fault_reaches_no_channel_and_lands_in_the_lead_inbox(
    sent: list[tuple[object, ...]], tmp_path: Path, producer: Callable[[], None],
) -> None:
    # Given: an install whose fault destination is set. When: a fault producer reports.
    producer()
    # Then: nothing is posted anywhere, and the lead's ledger holds the fault.
    assert sent == []
    rows = [json.loads(line) for line in fault_inbox.ledger_path(tmp_path).read_text().splitlines()]
    assert [row["kind"] for row in rows] in (["fault-notice"], ["fault-open"])


def test_a_fault_notice_row_carries_its_text_and_sender(sent: list[tuple[object, ...]], tmp_path: Path) -> None:
    _with_message()
    (row,) = [json.loads(line) for line in fault_inbox.ledger_path(tmp_path).read_text().splitlines()]
    assert "배포 수렴이 멈췄습니다" in str(row["text"])
    assert row["source"] and str(row["id"]).endswith(":fault-notice")
    assert sent == []


def test_a_warning_code_reaches_the_inbox_even_without_an_owner_token(
    sent: list[tuple[object, ...]], tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(owner_notice, "resolve_token", lambda *a, **k: None)
    _warning_code_moved_off_the_owner_channel()
    assert sent == []
    assert '"kind": "fault-notice"' in fault_inbox.ledger_path(tmp_path).read_text()


def test_without_a_fault_destination_the_owner_still_gets_it(sent: list[tuple[object, ...]], tmp_path: Path) -> None:
    (tmp_path / notice_bot.OVERRIDE).write_text(json.dumps({"token": TOKEN, "channel_id": OWNER}))
    _direct()
    assert [post[1] for post in sent] == [OWNER]
    assert not fault_inbox.ledger_path(tmp_path).exists()


def test_the_ops_ledger_lives_where_the_sandboxed_reconciler_can_write(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The reconcile unit runs as ops with ProtectHome=tmpfs and writes only under the private deploy-reconcile dir.
    node = SimpleNamespace(ops_home=tmp_path / "ops", private_root=tmp_path / "private")
    peer = tmp_path / "peer"
    monkeypatch.setattr("automation.notice_bot.node_config", lambda: node)
    assert fault_inbox.ledger_path(node.ops_home) == node.private_root / "deploy-reconcile/zz-alerts/faults.jsonl"
    assert fault_inbox.ledger_path(tmp_path / "agent") == tmp_path / "agent/.hermes/state/zz-alerts/faults.jsonl"
    # A peer sender keeps its own home ledger; the bridge must list it as a source wherever peer is not retired.
    assert fault_inbox.ledger_path(peer) == peer / ".hermes/state/zz-alerts/faults.jsonl"
