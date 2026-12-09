"""Add files to a pending mail card without sending it (owner "불필요한 제약 걸지마", 2026-12-09).

The same mail with the files added becomes a new draft; the old card is closed under the approval lease and probe the
newer-draft replacement uses (``triage_supersede``) before the new card is posted, so a ✅ on the old card can never
send the mail without the files. Sending still needs the owner's ✅ on the new card, as for every outbound mail.
"""
from __future__ import annotations

import shutil

import mail_quote
import triage_approval
import triage_gate
import triage_supersede


def add_attachments(draft_id: str, paths: tuple[str, ...]) -> dict:
    """The new pending draft (posted) carrying the old card's files and ``paths``; the old card is closed."""
    if not paths:
        raise triage_gate.GateError("--attachment 가 하나 이상 필요합니다", 2)
    record = triage_gate.load_draft(draft_id)
    if isinstance(record.get("reply_inherit"), dict) or record.get("kind") not in ("compose", "reply"):
        raise triage_gate.GateError("Gmail 답장 카드에는 첨부를 더할 수 없습니다 — 첨부를 넣어 새 카드로 요청해 주세요", 2)
    kept = tuple(str(item["source_path_private"]) for item in record.get("attachments") or ())
    quote_html = (mail_quote.QuoteHtml(str(record["quote_html"]), record.get("quote_format") == "original")
                  if record.get("quote_html") else None)
    draft = triage_gate.create_draft(
        uid=str(record["uid"]), sender=str(record["sender"]), mail_subject=str(record["mail_subject"]),
        to=str(record["to"]), subject=str(record["subject"]), body=str(record["body"]),
        category=str(record["category"]), flags=tuple(record.get("flags") or ()), kind=str(record["kind"]),
        attachment_paths=(*kept, *paths), cc=str(record.get("cc") or ""),
        origin_channel_id=str(record.get("origin_channel_id") or ""),
        origin_message_id=str(record.get("origin_message_id") or ""),
        quote=str(record.get("quote") or ""), forward=record.get("forward"), drive_share=record.get("drive_share"),
        bcc=tuple(record.get("bcc") or ()), quote_html=quote_html,
        format_test="html" if record.get("reply_format") == "html-test" else "",
    )
    try:
        triage_supersede.close_for_amend(record, str(draft["id"]))
    except BaseException:
        triage_gate.discard_draft(str(draft["id"]))
        raise
    evidence = triage_gate.gate_dir() / "evidence"
    if (evidence / f"{draft_id}.evidence.json").is_file():
        shutil.copy2(evidence / f"{draft_id}.evidence.json", evidence / f"{draft['id']}.evidence.json")
    triage_approval.post_for_approval(draft)
    triage_supersede.notify_amended(record)
    return triage_gate.load_draft(str(draft["id"]))
