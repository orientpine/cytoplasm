"""Close an undecided mail card: a newer draft, its requester, a moved share, or the owner's ⛔.

Owner 2026-10-19 00:00 KST: revising one mail three times in one thread must not leave three
live cards. Only compose drafts written from that same thread qualify (a digest thread holds
cards of different mails). A card the owner already decided is left to the watcher.

Owner Q367 (2026-10-26 18:59 KST, "유돌이 자기 카드를 취소만 할 수 있게"): ``withdraw`` lets the
requester take back its own pending card under the same lease and probe. It only ever makes a
card terminal; whose card it is, the YooDori gate decides before calling it.
"""
from __future__ import annotations

import json
import re
import sys
from datetime import UTC, datetime
from email.utils import getaddresses
from importlib import import_module
from urllib.error import HTTPError

import triage_core
import triage_gate

REASON = "superseded-by-newer-draft"
NOTICE = "🔁 새 판으로 대체됨 — 이 카드는 실행되지 않습니다. 아래 새 카드에서 승인해 주세요."
WITHDRAWN = "withdrawn-by-requester"
SHARE_MOVED = "drive-share-folder-moved"
SHARE_MOVED_NOTICE = "⛔ 드라이브 공유 폴더가 바뀌어 닫은 카드 — 이 메일은 나가지 않습니다. 짱돌에게 새 카드를 요청해 주세요."
AMENDED = "amended-with-attachments"
AMENDED_NOTICE = "📎 첨부를 더한 새 판으로 대체됨 — 이 카드는 실행되지 않습니다. 아래 새 카드에서 승인해 주세요."
CANCELLED_NOTICE = "⛔ 취소됨 — ⛔로 취소한 카드라 이 메일은 나가지 않습니다."
#: Why a finished card can no longer be withdrawn, in the words the requester reads (2026-11-27:
#: 4803bb, already replaced by 877274, was refused with only "상태=expired").
_FINISHED = {
    REASON: "같은 스레드의 새 판으로 대체되어 닫힘",
    WITHDRAWN: "요청한 쪽이 이미 거둠",
    SHARE_MOVED: "드라이브 공유 폴더가 바뀌어 닫힘",
    AMENDED: "첨부를 더한 새 판으로 대체되어 닫힘",
    "approval-surface-retired": "승인 방식이 바뀌어 만료됨",
}
#: Reply/forward markers a revision may add or drop; only these leave the subject (not "[기관명]").
_SUBJECT_MARKS = re.compile(r"^(?:\s*(?:(?:re|fw|fwd)\s*:|\[(?:re|fw|fwd)\]))+", re.IGNORECASE)
#: Discord refuses to edit a message inside an archived thread with HTTP 400 and this code.
ARCHIVED_THREAD = 50083


def _composed(record: dict) -> bool:
    """A card someone wrote on request: a new mail or a Gmail reply (kind ``reply``, no digest)."""
    return record.get("kind") == "compose" or isinstance(record.get("reply_inherit"), dict)


def _mail_key(record: dict) -> tuple[frozenset[str], str]:
    """Which mail a card sends: its recipients and its subject without reply/forward markers."""
    recipients = frozenset(
        address.lower() for _, address in getaddresses([triage_core.shown(record, "to")]) if address)
    return recipients, _SUBJECT_MARKS.sub("", triage_core.shown(record, "subject")).strip().casefold()


def _same_request(old: dict, new: dict) -> bool:
    # A thread's first draft comes from the parent-channel message that opened the thread, and a
    # Discord thread's id is that message's id (2026-10-19: af9375 was never closed for this).
    # Only a revision of the same mail replaces it: one thread can hold cards of different mails
    # (2026-11-27: b9d71c, a reply to one person, was closed by 17f40e, a notice to someone else,
    # and was never sent). A changed recipient or subject keeps both cards waiting for the owner.
    thread = new.get("approval_thread_id")
    return (
        old.get("id") != new.get("id") and _composed(old) and old.get("status") == "pending"
        and bool(thread) and old.get("approval_thread_id") == thread
        and thread in (old.get("origin_channel_id"), old.get("origin_message_id"))
        and _mail_key(old) == _mail_key(new)
    )


def supersede_older(draft: dict) -> list[str]:
    thread = draft.get("approval_thread_id")
    if not _composed(draft) or not thread or draft.get("origin_channel_id") != thread:
        return []
    closed = []
    for record in triage_gate.list_drafts():
        if not _same_request(record, draft):
            continue
        try:
            if not _close(record, extra={"superseded_by": str(draft["id"])}):
                continue
        except Exception as error:  # noqa: BLE001 — the new card is already live; the old one stays as it was
            print(f"MAIL-SUPERSEDE-FAIL draft={record.get('id')} err={type(error).__name__}", file=sys.stderr)
            continue
        closed.append(str(record["id"]))
        _notify_replaced(record)
    return closed


def _notify_replaced(record: dict) -> None:
    """One line in the thread for the replaced card; not an end, so the thread keeps 🔔 for the new card."""
    try:
        import_module("triage_confirm").notify_result(
            record, f"🔁 앞 카드 대체: {triage_core.shown(record, 'subject')} → {triage_core.shown(record, 'to')}\n"
                    "같은 메일을 고친 새 카드가 이 스레드에 올라와 앞 카드는 나가지 않습니다. 아래 새 카드에서 승인해 주세요.")
    except Exception as error:  # noqa: BLE001 — the replacement is already committed
        print(f"NOTIFY-FAIL draft={record.get('id')} err={type(error).__name__}", file=sys.stderr)


def close_for_amend(record: dict, new_id: str) -> None:
    """Close an undecided card that a new draft with more files replaces (``triage_amend``); refuse a decided one."""
    if not _close(record, AMENDED, AMENDED_NOTICE, {"superseded_by": new_id}):
        raise triage_gate.GateError(
            f"카드 {record['id']} 는 형이 이미 결정했거나 지금 처리(발송) 중이라 고치지 않습니다", 1)


def notify_amended(record: dict) -> None:
    """One line in the old card's thread once the card with the files added is up."""
    try:
        import_module("triage_confirm").notify_result(
            record, f"📎 앞 카드 대체: {triage_core.shown(record, 'subject')} → {triage_core.shown(record, 'to')}\n"
                    "첨부를 더한 새 카드가 올라와 앞 카드는 나가지 않습니다. 새 카드에서 승인해 주세요.")
    except Exception as error:  # noqa: BLE001 — the replacement is already committed
        print(f"NOTIFY-FAIL draft={record.get('id')} err={type(error).__name__}", file=sys.stderr)


def close_moved_share(record: dict) -> bool:
    """Close an undecided card whose Drive folder the send step would refuse (2026-10-31, ec6197).

    A card the owner already decided stays with the watcher, like every other close here.
    """
    try:
        closed = _close(record, SHARE_MOVED, SHARE_MOVED_NOTICE)
    except Exception as error:  # noqa: BLE001 — the send step still refuses this folder
        print(f"MAIL-SHARE-MOVED-FAIL draft={record.get('id')} err={type(error).__name__}", file=sys.stderr)
        return False
    if closed:
        try:
            import_module("triage_confirm").notify_result(
                record, f"⛔ 발송 취소: {record['subject']} → {record['to']}\n{SHARE_MOVED_NOTICE}")
        except Exception as error:  # noqa: BLE001 — the close is already committed
            print(f"NOTIFY-FAIL draft={record.get('id')} err={type(error).__name__}", file=sys.stderr)
    return closed


def _close(record: dict, reason: str = REASON, notice: str = NOTICE, extra: dict | None = None) -> bool:
    """Expire only the old card, never the thread holding the newer pending card."""
    approval = import_module("triage_approval")
    gate_module = import_module("triage_approval_gate")
    key = approval.approval_key(record)
    with approval.confirm_lease().hold(key) as owned:
        if not owned:
            return False
        message_id = approval._bound_message_id(record)
        if not message_id:
            triage_gate.expire_draft(str(record["id"]), "", reason, extra)
            return True
        request = approval.request_of(record)
        state = approval.lifecycle().Probe
        probe = gate_module.MailApprovalGate(record).probe(request)
        if probe in (state.APPROVED, state.CANCELLED):
            return False
        triage_gate.expire_draft(str(record["id"]), message_id, reason, extra)
        if probe is state.BOUND_PENDING:
            _mark(request.channel_id, message_id, notice)
        return True


def cancel_by_owner(record: dict, by: str) -> dict | None:
    """Record the owner's ⛔ and mark the card cancelled, like a withdrawn or replaced card (2026-12-11).

    Under the same lease as ``withdraw`` and ``_close``; None when another holder has the card this tick.
    """
    approval = import_module("triage_approval")
    with approval.confirm_lease().hold(approval.approval_key(record)) as owned:
        if not owned:
            return None
        message_id = str(record.get("message_id") or "")
        cancelled = triage_gate.cancel_draft(str(record["id"]), message_id, by)
        if message_id and record.get("channel_id"):
            _mark(str(record["channel_id"]), message_id, CANCELLED_NOTICE)
    return cancelled


def withdraw(draft_id: str, reason: str, by: str) -> dict:
    """Expire one pending card its requester no longer wants; refuse anything the owner decided."""
    path = triage_gate._draft_path(draft_id)
    if path is None:
        raise triage_gate.GateError(f"카드 없음: {draft_id}", 3)
    record = json.loads(path.read_text(encoding="utf-8"))
    if record.get("status") != "pending":
        raise triage_gate.GateError(_not_pending(draft_id, record), 1)
    approval = import_module("triage_approval")
    gate_module = import_module("triage_approval_gate")
    with approval.confirm_lease().hold(approval.approval_key(record)) as owned:
        if not owned:
            raise triage_gate.GateError(f"카드 {draft_id} 는 지금 처리(발송) 중입니다", 1)
        record = json.loads(path.read_text(encoding="utf-8"))
        if record.get("status") != "pending":
            raise triage_gate.GateError(_not_pending(draft_id, record), 1)
        message_id = approval._bound_message_id(record)
        state = approval.lifecycle().Probe
        probe = None
        if message_id:
            probe = gate_module.MailApprovalGate(record).probe(approval.request_of(record))
            if probe in (state.APPROVED, state.CANCELLED, state.UNVERIFIABLE):
                raise triage_gate.GateError(
                    f"카드 {draft_id} 는 형이 이미 결정했거나 확인할 수 없어 거두지 않습니다", 1)
        stamp = {"withdrawn_by": by, "withdraw_reason": reason,
                 "withdrawn_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")}
        triage_gate.expire_draft(draft_id, message_id, WITHDRAWN, stamp)
        if probe is state.BOUND_PENDING:
            _mark(record["channel_id"], message_id,
                  f"⛔ 발송 취소 ({by} 거둠) — 이 카드의 메일은 나가지 않습니다. 사유: {reason}")
    _notify_withdrawn({**record, **stamp}, by, reason)
    return {**record, **stamp, "status": "expired", "expired_reason": WITHDRAWN}


def _not_pending(draft_id: str, record: dict) -> str:
    """The refusal for a card that is no longer waiting: its state, why, and the card that replaced it."""
    status = str(record.get("status"))
    reason = str(record.get("expired_reason") or "")
    if status == "expired":
        why = _FINISHED.get(reason, reason or "사유 기록 없음")
    else:
        why = {"executed": "이미 발송됨", "blocked": "발송이 막혀 멈춤",
               "cancelled": "형이 ⛔로 이미 취소한 카드, 거둘 것 없음"}.get(status, status)
    newer = record.get("superseded_by")
    tail = f" 새 카드는 {newer} 입니다(거두려면 그 id로)." if newer else ""
    return f"카드 {draft_id} 상태={status} ({why}) — 대기 중인 카드만 거둘 수 있습니다.{tail}"


def _notify_withdrawn(record: dict, by: str, reason: str) -> None:
    """Post the withdrawal result, marking its thread dormant rather than cancelled."""
    confirm = import_module("triage_confirm")
    try:
        confirm.notify_result(
            record,
            f"⛔ 발송 취소: {record['subject']} → {record['to']} (draft {record['id']})\n"
            f"요청한 {by} 거둠(사유: {reason}). 메일은 발송되지 않았습니다.",
            outcome=confirm.EXPIRED_OUTCOME,
        )
    except Exception as error:  # noqa: BLE001 — the withdrawal is already committed
        print(f"NOTIFY-FAIL draft={record.get('id')} err={type(error).__name__}", file=sys.stderr)


def _mark(channel_id: str, message_id: str, notice: str = NOTICE) -> None:
    """Edit the card; a card in a closed (archived) thread is edited after reopening the thread.

    2026-10-26: 28fe93 sat in a thread its release result had already archived, and the edit was
    refused (400, code 50083), so the withdrawn card kept its live look.
    """
    confirm = import_module("triage_confirm")
    path = f"/channels/{channel_id}/messages/{message_id}"
    try:
        try:
            confirm._api("PATCH", path, {"content": notice})
        except HTTPError as error:
            code = _discord_code(error)
            if error.code != 400 or code != ARCHIVED_THREAD:
                _mark_failed(message_id, f"HTTPError status={error.code} code={code}")
                return
            confirm._api("PATCH", f"/channels/{channel_id}", {"archived": False})
            confirm._api("PATCH", path, {"content": notice})
    except Exception as error:  # noqa: BLE001 — the record is already terminal; the mark is cosmetic
        detail = f" status={error.code} code={_discord_code(error)}" if isinstance(error, HTTPError) else ""
        _mark_failed(message_id, f"{type(error).__name__}{detail}")


def _mark_failed(message_id: str, err: str) -> None:
    print(f"MAIL-SUPERSEDE-MARK-FAIL message={message_id} err={err}", file=sys.stderr)


def _discord_code(error: HTTPError) -> int | None:
    try:
        code = json.loads(error.read() or b"{}").get("code")
    except (OSError, ValueError, AttributeError):
        return None
    return code if isinstance(code, int) else None
