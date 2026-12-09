"""The institutional drafts box (임시보관함) is collected and read, never triaged (2026-12-09).

Owner "불필요한 제약 걸지마": drafts could not be read at all. They are collected on request as folder 'drafts' and read
with `mail-list <n> --drafts`; the all-folder list triage uses, the digest's sent-mail lookup and the Drive attachment
archive never see them. A new file so the user-folder cases keep their pins.
"""
from __future__ import annotations

import argparse
import importlib
import json
import sqlite3
from pathlib import Path
from types import SimpleNamespace

import pytest

from automation.yoodori_gate import yoodori_read_gate as gate
from tests.unit.test_mailon_user_folders import (
    DRAFTS, INBOX, PROJECT, SENT, _LIVE_TREE, FakeMailOn, _messages, _parser as _parser, _row,
)
from tests.unit.test_mailon_user_folders import InboxScraper, StateDB, mailon_main

from mailon import folders  # noqa: E402

import mail_sync_watch  # noqa: E402
import mail_wrapper  # noqa: E402


def test_the_drafts_folder_comes_from_the_tree_by_its_system_type() -> None:
    assert folders.select_drafts_folder(FakeMailOn({})) == DRAFTS


@pytest.mark.parametrize("tree", [
    None,
    [node for node in _LIVE_TREE if node["nodeId"] != DRAFTS],
    [*_LIVE_TREE, {"nodeId": "909", "text": "Drafts 2", "actionType": 5, "folderType": 0}],
    [{**node, "nodeId": "drafts"} if node["nodeId"] == DRAFTS else node for node in _LIVE_TREE],
], ids=["unreadable", "none", "two", "non-numeric"])
def test_no_single_drafts_folder_collects_nothing(tree: list[dict] | None) -> None:
    assert folders.select_drafts_folder(FakeMailOn({}, tree=tree)) is None


def _cmd_sync(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mailon: FakeMailOn, folders_arg: str) -> int:
    mailon.close = lambda: None  # type: ignore[attr-defined]
    monkeypatch.setattr(mailon_main, "load_config", lambda: SimpleNamespace(
        logs_dir=tmp_path / "logs", state_db_path=tmp_path / "state.db", attachments_dir=tmp_path / "att",
        mails_dir=tmp_path / "data" / "mails", max_mails_per_run=50, mailon_id="owner@example.invalid"))
    monkeypatch.setattr(mailon_main, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(mailon_main, "_setup_logging", lambda *_a, **_k: None)
    monkeypatch.setattr(mailon_main, "_make_browser", lambda _cfg: mailon)
    monkeypatch.setattr(mailon_main, "login", lambda *_a: None)
    monkeypatch.setattr(mailon_main, "resolve_folder_uid", lambda *_a, **_k: SENT)
    monkeypatch.setattr(InboxScraper, "resolve_inbox_folder_uid", lambda self: setattr(self, "folder_uid", INBOX))
    for name in ("prune_buttons", "backfill_large_links", "backfill_bcc"):
        monkeypatch.setattr(mailon_main, name, lambda *_a, **_k: None)
    return mailon_main.cmd_sync(SimpleNamespace(folders=folders_arg, limit=50, full_scan=False, since_days=None))


def test_a_drafts_sync_stores_the_drafts_box_alone_as_folder_drafts(tmp_path: Path, monkeypatch) -> None:
    mailon = FakeMailOn({INBOX: [[_row("i1", INBOX, 0.1)]], DRAFTS: [[_row("d1", DRAFTS, 0.1)]],
                         PROJECT: [[_row("p1", PROJECT, 0.1)]]})

    assert _cmd_sync(tmp_path, monkeypatch, mailon, "drafts") == 0

    assert _messages(tmp_path / "state.db") == {"d1": "drafts"}
    assert {uid for uid, _page in mailon.folder_pages} == {DRAFTS} and mailon.all_pages == []


def test_without_a_drafts_folder_the_sync_collects_nothing_and_still_succeeds(tmp_path: Path, monkeypatch) -> None:
    mailon = FakeMailOn({DRAFTS: [[_row("d1", DRAFTS, 0.1)]]}, tree=None)

    assert _cmd_sync(tmp_path, monkeypatch, mailon, "drafts") == 0

    assert _messages(tmp_path / "state.db") == {} and mailon.folder_pages == []


def _store(tmp_path: Path) -> Path:
    db = StateDB(tmp_path / "state.db")
    for uid, folder, day in (("i1", "inbox", "01"), ("s1", "sent", "02"), ("d1", "drafts", "03")):
        db.record_message(uid, folder=folder, subject=uid, sender="x", recv_date=f"2026-12-{day}",
                          markdown_path=f"{uid}.md")
    return db.path


def _list(monkeypatch, capsys, db_path: Path, **flags: bool) -> dict:
    monkeypatch.setattr(mail_wrapper, "_cfg", lambda: {"db": db_path, "mask_salt": ""})
    values = {"limit": 10, "sync": False, "masked": False, "all_folders": False, "user_folders": False,
              "since_days": None, "drafts": False}
    args = argparse.Namespace(**(values | flags))
    mail_wrapper.cmd_list(args)
    return json.loads(capsys.readouterr().out)


def test_the_wrapper_reads_drafts_only_with_drafts_and_never_in_all_folders(tmp_path: Path, monkeypatch, capsys) -> None:
    path = _store(tmp_path)
    drafts = _list(monkeypatch, capsys, path, drafts=True)
    assert [m["uid"] for m in drafts["mails"]] == ["d1"] and drafts["scope"] == "drafts"
    assert [m["uid"] for m in _list(monkeypatch, capsys, path, all_folders=True)["mails"]] == ["s1", "i1"]
    assert [m["uid"] for m in _list(monkeypatch, capsys, path)["mails"]] == ["i1"]
    assert _list(monkeypatch, capsys, path, drafts=True, all_folders=True)["error_code"] == "usage_error"


def test_a_drafts_list_sync_asks_mailon_for_the_drafts_scope(tmp_path: Path, monkeypatch, capsys) -> None:
    from contextlib import nullcontext

    asked: list[list[str]] = []
    monkeypatch.setattr(mail_wrapper, "collection_lock", lambda _seconds: nullcontext())
    monkeypatch.setattr(mail_wrapper, "run_mailon", lambda _cfg, argv: asked.append(argv) or (0, "", ""))
    _list(monkeypatch, capsys, _store(tmp_path), drafts=True, sync=True)
    assert asked == [["sync", "--limit", "10", "--folders", "drafts"]]


def test_the_on_request_collection_takes_the_drafts_scope() -> None:
    assert mail_sync_watch._now_scope(["--drafts"]) == ["--drafts"]
    assert mail_sync_watch._now_scope(["--drafts", "--user-folders"]) is None


def test_the_attachment_archive_never_takes_a_drafts_attachment(tmp_path: Path, monkeypatch) -> None:
    archive = importlib.import_module("mail_attachment_archive")
    path = _store(tmp_path)
    with sqlite3.connect(path) as conn:
        conn.executemany("INSERT INTO attachments (uid, filename, href, status, local_path, first_seen) VALUES (?, ?, '', 'ok', ?, 0)",
                         [("i1", "a.pdf", str(tmp_path / "a.pdf")), ("d1", "b.pdf", str(tmp_path / "b.pdf"))])
    for name in ("a.pdf", "b.pdf"):
        (tmp_path / name).write_bytes(b"%PDF")
    monkeypatch.setattr(archive, "SOURCE_DB", path)
    monkeypatch.setattr(archive, "resolve_local", lambda uid, filename, local: tmp_path / filename)
    found, _bogus, _missing = archive.discover()
    assert [item.uid for item in found] == ["i1"]


def test_the_gate_reads_and_collects_the_drafts_box() -> None:
    _name, argv, _cwd = gate.build(["mail-list", "20", "--drafts"])
    assert argv[-4:] == ["list", "--limit", "20", "--drafts"]
    assert gate.build_job(["mail-sync", "--drafts"]).argv[-2:] == ["--now", "--drafts"]
    for words in (["mail-list", "20", "--all"], ["mail-list", "20", "--drafts", "x"]):
        with pytest.raises(gate.Refused):
            gate.build(words)
    with pytest.raises(gate.Refused):
        gate.build_job(["mail-sync", "--drafts", "--all-folders"])
