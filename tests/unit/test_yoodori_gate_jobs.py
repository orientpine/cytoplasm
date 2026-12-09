"""YooDori gate GAP 1-6 (2026-10-18): mail forward/share cards and owner-command jobs.

New file rather than more cases in test_yoodori_gate.py: those cases pin the original
read/card argv byte for byte, and these cover the owner-command surface added later.
"""
from __future__ import annotations

import base64
import json
import os
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from automation import auto_write
from automation.yoodori_gate import yoodori_jobs as jobs
from automation.yoodori_gate import yoodori_read_gate as gate
from automation.yoodori_gate import yoodori_request_runtime as runtime

REPO = Path(__file__).resolve().parents[2]
PY = "/usr/bin/python3"
LIVE = "/srv/autophagy-skills/live"
ORIGIN = ["--origin-channel-id", "123456789", "--origin-message-id", "987654321"]
OWNER = "111111111111111111"


def b64(text: str) -> str:
    return base64.b64encode(text.encode()).decode()


@pytest.fixture
def staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(gate, "STAGING", tmp_path / "staging")
    monkeypatch.setattr(gate, "HOME", tmp_path / "home")
    gate.STAGING.mkdir()
    path = gate.STAGING / "report.pdf"
    path.write_bytes(b"%PDF-1.4 sample")
    return path


def _parses(folder: Path, module: str, argv: list[str]) -> None:
    script = ("import sys, importlib; sys.path.insert(0, sys.argv[1]); "
              "m=importlib.import_module(sys.argv[2]); m.build_parser().parse_args(sys.argv[3:])")
    parsed = subprocess.run([sys.executable, "-c", script, str(folder), module, *argv],
                            cwd=REPO, capture_output=True, text=True, check=False)
    assert parsed.returncode == 0, parsed.stderr


def test_forward_and_drive_share_reach_the_real_compose_parser(staged: Path) -> None:
    # Given: an institutional forward, a Gmail forward and a Drive share link mail.
    mail = REPO / "skills/mail/scripts"
    cases = [
        ["--to", "a@example.invalid", "--forward", "4321", "--body-b64", b64("참고 부탁드립니다")],
        ["--to", "a@example.invalid", "--forward-gmail", "18f0a1b2c3d4e5f6"],
        ["--to", "a@example.invalid", "--subject", "자료 공유", "--body-b64", b64("링크: <Drive 링크>"),
         "--drive-share", str(staged), "--share-with", "a@example.invalid",
         "--share-with", "b@example.invalid", "--drive-folder", "세미나"],
        ["--to", "a@example.invalid", "--subject", "첨부", "--body", "본문",
         "--attachment", str(staged), "--cc", "c@example.invalid", "--cc", "d@example.invalid"],
    ]
    for args in cases:
        # When
        name, argv, cwd = gate.build(["mail-compose", *args, *ORIGIN])
        # Then: every value arrives, repeats included, and compose's own parser accepts it.
        assert (name, cwd, argv[:3]) == ("mail-compose", gate.RELEASE,
                                         [PY, f"{LIVE}/mail/scripts/triage_cli.py", "compose"])
        assert argv.count("--share-with") == args.count("--share-with")
        assert argv.count("--cc") == args.count("--cc")
        _parses(mail, "triage_cli", argv[2:])


@pytest.mark.parametrize(("extra", "accepted"), [(0, True), (1, False)])
def test_drive_share_takes_a_staged_file_up_to_exactly_the_cap(
    staged: Path, extra: int, accepted: bool,
) -> None:
    # Given: a sparse staged build of exactly 256 MiB, or one byte more.
    build = staged.with_name("build.zip")
    with build.open("wb") as stream:
        stream.truncate(runtime.MAX_STAGE_BYTES + extra)
    args = ["mail-compose", "--to", "a@example.invalid", "--subject", "s", "--body", "b",
            "--drive-share", "build.zip", "--share-with", "a@example.invalid", *ORIGIN]
    # When / Then: the cap itself passes, one byte over is refused before any card producer runs.
    if accepted:
        assert str(build) in gate.build(args)[1]
    else:
        with pytest.raises(gate.Refused, match="at most 256 MiB"):
            gate.build(args)


@pytest.mark.parametrize("args", [
    ["--to", "a@example.invalid", "--forward", "1", "--in-reply-to", "2"],
    ["--to", "a@example.invalid", "--forward-gmail", "not-hex!"],
    ["--to", "a@example.invalid", "--drive-share", "/etc/passwd", "--share-with", "a@example.invalid"],
    ["--to", "a@example.invalid", "--forward", "1", "--forward", "2"],
])
def test_forward_and_share_misuse_is_refused(staged: Path, args: list[str]) -> None:
    with pytest.raises(gate.Refused):
        gate.build(["mail-compose", *args, *ORIGIN])


def test_doc_job_routes_outputs_and_marks_writes(staged: Path) -> None:
    # Given / When
    report = gate.build_job(["doc", "report", "report", "--query", "실험", "--title", "주간", *ORIGIN])
    draft = gate.build_job(["doc", "doctype", "draft", "--name", "출장보고", "--inputs-json",
                            str(staged), "--out-name", "draft.md", *ORIGIN])
    listing = gate.build_job(["doc", "prompt", "search", "실험", *ORIGIN])
    # Then: outputs land in the job directory, reads are not ledger writes.
    assert report.argv == [PY, f"{LIVE}/report/scripts/report_cli.py", "report", "--query", "실험",
                           "--title", "주간", "--outputs-root", "{OUT}"]
    assert report.write and report.timeout == 1800 and report.label == "report report 주간"
    assert draft.argv[-2:] == ["--out", "{OUT}/draft.md"] and str(staged) in draft.argv
    assert not listing.write and (listing.channel_id, listing.message_id) == ("123456789", "987654321")


def test_patent_stt_meeting_and_wiki_jobs(staged: Path) -> None:
    export = gate.build_job(["patent", "export", "--slug", "valve-seal", *ORIGIN])
    stt = gate.build_job(["stt", "ingest", "--file", str(staged), "--project", "과제", *ORIGIN])
    assert export.argv == [PY, f"{LIVE}/patent-prep/scripts/patent_cli.py", "export-now",
                           "--slug", "valve-seal", *ORIGIN] and export.write
    assert stt.argv[-4:] == ["--notify-channel", "123456789", "--notify-message-id", "987654321"]
    assert stt.timeout == 12 * 3600


@pytest.mark.parametrize("words", [
    ["doc", "report", "report", "--query", "x", *ORIGIN[:2]],
    ["doc", "report", "report", "--response-file", "/tmp/x", *ORIGIN],
    ["doc", "report", "report", "--outputs-root", "/tmp", *ORIGIN],
    ["doc", "doctype", "draft", "--inputs-json", "/etc/passwd", *ORIGIN],
    ["doc", "doctype", "draft", "--inputs-json", "~/.env.secrets", *ORIGIN],
    ["doc", "doctype", "draft", "--inputs-json", "../../.env.secrets", *ORIGIN],
    ["doc", "doctype", "draft", "--out-name", "../x", *ORIGIN],
    ["doc", "mail", "compose", *ORIGIN],
    ["doc", "patent", "create", "--slug", "x", *ORIGIN],
    ["doc", "report", "organize", *ORIGIN],
    ["patent", "export-execute", "--slug", "x", *ORIGIN],
    ["patent", "export", "--slug", "x", "--allow-plaintext", *ORIGIN],
    ["stt", "ingest", "--file", str(Path.home() / "x.m4a"), *ORIGIN],
    ["stt", "ingest", "--notify-channel", "1", *ORIGIN],
])
def test_job_misuse_is_refused(staged: Path, words: list[str]) -> None:
    with pytest.raises(gate.Refused):
        gate.build_job(words)


def _fetch(author: dict, *, guild: str | None = "222", kind: int = 0):
    def fetch(path: str, _token: str) -> dict:
        if path.endswith("/messages/987654321"):
            return {"id": "987654321", "author": author}
        return {"type": kind, **({"guild_id": guild} if guild else {})}
    return fetch


def _now() -> float:
    return ((987654321 >> 22) + jobs.DISCORD_EPOCH_MS) / 1000 + 60


def test_origin_must_be_the_owners_recent_message() -> None:
    owner = {"id": OWNER}
    origin = jobs.verify_owner_origin("123456789", "987654321", OWNER, "t", now=_now(), fetch=_fetch(owner))
    assert origin.link == "https://discord.com/channels/222/123456789/987654321"
    dm = jobs.verify_owner_origin("123456789", "987654321", OWNER, "t", now=_now(),
                                  fetch=_fetch(owner, guild=None, kind=1))
    assert dm.link.startswith("https://discord.com/channels/@me/")
    for author in ({"id": OWNER, "bot": True}, {"id": "333"}):
        with pytest.raises(jobs.JobRefused):
            jobs.verify_owner_origin("123456789", "987654321", OWNER, "t", now=_now(), fetch=_fetch(author))
    with pytest.raises(jobs.JobRefused, match="24 hours"):
        jobs.verify_owner_origin("123456789", "987654321", OWNER, "t", now=_now() + 2 * 86400,
                                 fetch=_fetch(owner))

    def broken(_path: str, _token: str) -> dict:
        raise OSError("down")
    with pytest.raises(jobs.JobRefused):
        jobs.verify_owner_origin("123456789", "987654321", OWNER, "t", now=_now(), fetch=broken)
    with pytest.raises(jobs.JobRefused):
        jobs.verify_owner_origin("123456789", "987654321", OWNER, "", now=_now(), fetch=_fetch(owner))


CARD_TEXT = "✅ **Q13** 착수회의가 두 개 있어. 하나 지울까?\n→ **오늘 생긴 메모 없는 걸 휴지통으로**\n-# 버튼 · 11. 7. 13:47"


def _iso(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).isoformat()


def _card_fetch(tapped: float, **fields: object):
    """YooDori's (444) tapped question card as Discord returns it (the shape of the real Q13 card, 2026-11-07)."""
    message = {"id": "987654321", "channel_id": "123456789", "author": {"id": "444", "bot": True}, "content": "",
               "flags": 32768, "edited_timestamp": _iso(tapped),
               "components": [{"type": 17, "components": [{"type": 10, "content": CARD_TEXT}]}], **fields}

    def fetch(path: str, _token: str) -> dict:
        if path == "/users/@me":
            return {"id": "444", "bot": True}
        if path.endswith("/messages/987654321"):
            return message
        return {"type": 0, "guild_id": "222"}
    return fetch


def test_the_owners_tap_on_a_question_card_is_a_job_origin() -> None:
    # Owner 2026-11-06 17:04 KST "카드 버튼 답을 노드가 근거로 받게 바꿔.".
    origin = jobs.verify_owner_origin("123456789", "987654321", OWNER, "t", now=_now(), fetch=_card_fetch(_now() - 30))
    assert origin.link == "https://discord.com/channels/222/123456789/987654321"


def test_a_card_answer_counts_24_hours_from_the_cards_posting_whatever_its_edits() -> None:
    # Egress gate review 3 (#370): a later edit of the bot's own card moves edited_timestamp; the message id's time
    # (the card's posting) does not, so a card posted more than 24 hours ago is no origin even when edited just now.
    later = _now() + 25 * 3600
    with pytest.raises(jobs.JobRefused, match="24 hours"):
        jobs.verify_owner_origin("123456789", "987654321", OWNER, "t", now=later, fetch=_card_fetch(later - 60))


def _container(*texts: str) -> list[dict]:
    return [{"type": 17, "components": [{"type": 10, "content": text} for text in texts]}]


@pytest.mark.parametrize("fields", [
    {"author": {"id": "333"}},
    {"author": {"id": "555", "bot": True}},
    {"author": {"id": "444"}},
    {"webhook_id": "444"},
    {"components": [{"type": 17, "components": [
        {"type": 10, "content": "<@111111111111111111> **Q13** 하나 지울까?"},
        {"type": 9, "components": [{"type": 10, "content": "**1.** 오늘 생긴 메모 없는 걸 휴지통으로"}],
         "accessory": {"type": 2, "style": 1, "label": "1번 (추천)", "custom_id": "q:Q13:0"}}]}]},
    {"components": _container(CARD_TEXT.replace("오늘 생긴 메모 없는 걸 휴지통으로", " "))},
    {"components": _container(CARD_TEXT.replace("버튼", "답글"))},
    {"components": _container(CARD_TEXT.replace("버튼", "직접 씀"))},
    {"components": _container(CARD_TEXT.replace("**Q13** ", ""))},
    {"components": _container(CARD_TEXT, "덧붙인 글")},
    {"components": _container(CARD_TEXT) * 2},
    {"flags": 0},
    {"components": [], "content": CARD_TEXT},
    {"edited_timestamp": None},
    {"id": "987654322"},
    {"channel_id": "123456780"},
], ids=["another person", "another bot", "the bot unmarked as a bot", "a webhook", "an open card",
        "an empty answer", "a reply", "a typed answer", "no question id", "a second text", "two containers",
        "outside components v2", "plain content", "never tapped", "other coordinates", "another channel"])
def test_a_forged_or_unanswered_question_card_is_no_origin(fields: dict) -> None:
    with pytest.raises(jobs.JobRefused):
        jobs.verify_owner_origin("123456789", "987654321", OWNER, "t", now=_now(), fetch=_card_fetch(_now() - 60, **fields))


def test_the_release_command_still_takes_only_the_owners_own_message() -> None:
    from automation.owner_origin import OriginRefused, verify_owner_origin

    with pytest.raises(OriginRefused):
        verify_owner_origin("123456789", "987654321", OWNER, "t", now=_now(), fetch=_card_fetch(_now() - 60))


def test_write_job_needs_the_release_switch(staged: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Given: the node never received auto-write-yoodori.
    monkeypatch.setattr(auto_write, "state_root", lambda home=None: Path(gate.HOME) / ".hermes/auto-write")
    with pytest.raises(gate.Refused):
        gate.build_job(["doc", "topics", "add", "로봇", *ORIGIN])
    job = gate.build_job(["doc", "prompt", "add", "로봇", *ORIGIN])
    # When / Then: nothing is created or run.
    with pytest.raises(gate.Refused, match="auto-write-yoodori"):
        gate.run_job(job)
    assert not jobs.jobs_root(gate.HOME).exists()


def test_job_runs_detached_collects_outputs_and_records_the_link(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Given: a write job whose command prints a file it created under the account home.
    home = tmp_path / "home"
    (home / "outputs").mkdir(parents=True)
    produced = home / "outputs" / "report-1.md"
    code = f"open({str(produced)!r}, 'w').write('# 보고서'); print('REPORT path={produced}')"
    path = jobs.new_job(home, {
        "name": "doc", "argv": [sys.executable, "-c", code], "write": True, "label": "report report 주간",
        "timeout": 60, "origin": {"channel_id": "1", "message_id": "2", "link": "https://discord.com/channels/9/1/2"},
    })
    ledger = tmp_path / "ledger"
    monkeypatch.setattr(auto_write, "state_root", lambda home=None: ledger)
    # When
    rc = jobs.run(path, home=home, release=REPO)
    # Then: the output is fetchable, the receipt carries the owner message link.
    assert rc == 0
    rc, text = jobs.report(path)
    assert "JOB-DONE" in text and "ledger=yes" in text and "report-1.md" in text
    assert jobs.output_file(path, "report-1.md").read_text() == "# 보고서"
    row = json.loads((ledger / "ledger.jsonl").read_text())
    assert (row["kind"], row["source_id"]) == ("yoodori", "discord:1/2")
    assert row["path"] == "report report 주간 · https://discord.com/channels/9/1/2"
    # Owner 21:38 KST: the link stays in the ledger only, the post shows the short title.
    post = auto_write.summary_text([row])
    assert "https://discord.com" not in post and "report report 주간" in post
    with pytest.raises(jobs.JobRefused):
        jobs.output_file(path, "../spec.json")


def test_q233_card_requests_turn_into_cardless_jobs(staged: Path) -> None:
    # Given: the same validated card requests YooDori sends today.
    cases = {
        "calendar-request": (["--text", "내일 3시 실험", "--summary", "실험"], "owner-create", "calendar"),
        "todo-request": (["--title", "정리"], "write-now", "todo"),
        "obsidian-request": (["--relpath", "000_PARA/Resource/n.md", "--body-file", str(staged)], "write-now", "obsidian"),
        "drive-save": (["--file", str(staged), "--summary", "보고서"], "save-now", "drive-save"),
    }
    for name, (args, sub, kind) in cases.items():
        _, argv, _ = gate.build([name, *args, *ORIGIN])
        # When
        job = gate.cardless_job(name, argv)
        # Then: same flags, the producer's owner-command subcommand, its own switch and marker.
        assert sub in job.argv and (job.kind, job.marker, job.write) == (kind, gate.WRITTEN, True)
        assert job.argv[-4:] == ORIGIN and (job.channel_id, job.message_id) == ("123456789", "987654321")
        assert not {"draft-create", "request"} & set(job.argv)
    assert gate.cardless_job("drive-save", gate.build(["drive-save", "--file", str(staged), "--summary", "s", *ORIGIN])[1]).argv[:4] == [
        PY, "-m", "automation.effect_request", "save-now"]


def test_card_path_stays_when_the_switch_is_off(staged: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    # Given: the node has no auto-write-todo; the card producer is stubbed.
    calls: list[list[str]] = []
    monkeypatch.setattr(gate, "_switched", lambda kind: False)
    monkeypatch.setattr(gate, "card_env", lambda *a: {})
    monkeypatch.setattr(gate.subprocess, "run", lambda argv, **k: calls.append(argv) or subprocess.CompletedProcess(argv, 0))
    monkeypatch.setattr(gate, "_log", lambda *a: None)
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", " ".join(["todo-request", "--title", "t", *ORIGIN]))
    # When / Then: the old card command runs.
    assert gate.main() == 0
    assert calls and calls[0][2] == "request"
    # And with the switch on the gate builds a write job instead (owner check stubbed).
    jobs_seen: list[gate.Job] = []
    monkeypatch.setattr(gate, "_switched", lambda kind: kind == "todo")
    monkeypatch.setattr(gate, "run_job", lambda job: jobs_seen.append(job) or 0)
    assert gate.main() == 0
    assert jobs_seen[0].argv[2] == "write-now" and jobs_seen[0].kind == "todo"


def test_calendar_card_flag_posts_the_card_even_with_the_switch_on(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given: auto-write-calendar is on, so the owner's own event would be written without a card.
    drafts: list[list[str]] = []
    jobs_seen: list[gate.Job] = []
    monkeypatch.setattr(gate, "_switched", lambda kind: kind == "calendar")
    monkeypatch.setattr(gate, "card_env", lambda *a: {})
    monkeypatch.setattr(gate, "calendar_card", lambda argv, *a: drafts.append(argv) or 0)
    monkeypatch.setattr(gate, "run_job", lambda job: jobs_seen.append(job) or 0)
    monkeypatch.setattr(gate, "_log", lambda *a: None)
    request = ["calendar-request", "--text", "'11/25(수) 오후 4시부터 5시까지 회의'", *ORIGIN]
    # When: the owner said "일정 추가는 카드 올려" and YooDori adds --card.
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", " ".join([request[0], "--card", *request[1:]]))
    assert gate.main() == 0
    # Then: the draft card path ran with the same flags and nothing was written.
    assert not jobs_seen and drafts[0][2] == "draft-create" and "--card" not in drafts[0]
    assert drafts[0][3:] == ["--text", "11/25(수) 오후 4시부터 5시까지 회의", *ORIGIN]
    # And without --card Q233 stays: the cardless owner-create job runs, no card.
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", " ".join(request))
    assert gate.main() == 0
    assert len(drafts) == 1 and jobs_seen[0].argv[2] == "owner-create"


@pytest.mark.parametrize("words", [
    ["calendar-request", "--card", "--card", "--text", "x", *ORIGIN],
    ["todo-request", "--card", "--title", "t", *ORIGIN],
])
def test_card_flag_is_calendar_only_and_single(words: list[str]) -> None:
    with pytest.raises(gate.Refused):
        gate.build(gate.card_choice(words)[0])


def test_marker_decides_whether_a_cardless_job_counts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = tmp_path / "ledger"
    monkeypatch.setattr(auto_write, "state_root", lambda home=None: ledger)
    origin = {"channel_id": "1", "message_id": "2", "link": "https://discord.com/channels/9/1/2"}
    for text, expected in (("CARD-POSTED draft=abc123", "no"), ("OWNER-COMMAND-WRITTEN todo t1", "yes")):
        path = jobs.new_job(tmp_path / "home", {"name": "todo-request", "argv": [sys.executable, "-c", f"print({text!r})"],
                                                "write": True, "label": "할 일 t", "timeout": 30, "kind": "todo",
                                                "marker": "OWNER-COMMAND-WRITTEN", "origin": origin})
        jobs.run(path, home=tmp_path / "home", release=REPO)
        assert f"ledger={expected}" in jobs.report(path)[1]
    rows = [json.loads(line) for line in (ledger / "ledger.jsonl").read_text().splitlines()]
    assert [row["kind"] for row in rows] == ["todo"]


def test_launch_detaches_and_finishes_without_the_caller(tmp_path: Path) -> None:
    home = tmp_path / "home"
    path = jobs.new_job(home, {"name": "doc", "argv": [sys.executable, "-c", "print('done')"],
                               "write": False, "label": "x", "timeout": 30,
                               "origin": {"channel_id": "1", "message_id": "2", "link": ""}})
    jobs.launch(path, {"PATH": os.environ["PATH"], "HOME": str(home)}, python=sys.executable)
    assert jobs.wait(path, 30, step=0.1)
    assert jobs.report(path)[0] == 0 and "done" in (path / "stdout").read_text()


def test_wiki_write_creates_and_edits_without_a_card(tmp_path: Path) -> None:
    env = {**os.environ, "HOME": str(tmp_path), "WIKI_ROOT": str(tmp_path / "wiki"),
           "WIKI_GATE_DIR": str(tmp_path / "gate"), "AUTOPHAGY_SKILL_LIVE_ROOT": str(tmp_path / "live")}
    cli = [sys.executable, str(REPO / "skills/wiki/scripts/wiki_cli.py")]

    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([*cli, *args], env=env, capture_output=True, text=True, check=False)

    first = run("write", "--title", "Lab Rule", "--slug", "lab-rule", "--body", "첫 본문", *ORIGIN)
    assert first.returncode == 0, first.stderr
    assert "method=owner_command ref=discord:123456789/987654321" in first.stdout
    assert run("write", "--title", "Lab Rule", "--slug", "lab-rule", "--body", "x", *ORIGIN).returncode == 2
    assert run("write", "--edit", "lab-rule", "--body", "고친 본문", *ORIGIN).returncode == 0
    shown = run("show", "lab-rule")
    assert shown.returncode == 0 and "고친 본문" in shown.stdout
    audit = [json.loads(line) for line in (tmp_path / "gate/audit.jsonl").read_text().splitlines()]
    assert [row["approval"]["method"] for row in audit] == ["owner_command", "owner_command"]
    assert not (tmp_path / "gate/drafts").exists() or not list((tmp_path / "gate/drafts").iterdir())


def test_patent_export_now_uploads_without_a_card(tmp_path: Path) -> None:
    # Given: a draft, a single-owner archive folder and a fake Drive client.
    gws = tmp_path / "gws"
    gws.write_text("#!/usr/bin/env bash\n"
                   "if [[ \"$2\" == permissions ]]; then echo '{\"permissions\":[{\"type\":\"user\",\"role\":\"owner\"}]}';\n"
                   "else echo '{\"id\":\"file-1\",\"webViewLink\":\"https://drive.example/file-1\"}'; fi\n")
    gws.chmod(0o755)
    (tmp_path / "interop.json").write_text(json.dumps({"owner_id": OWNER}))
    env = {**os.environ, "HOME": str(tmp_path), "PATENT_GWS_BIN": str(gws),
           "PATENT_ARCHIVE_FOLDER_ID": "folder-1", "INTEROP_CONFIG": str(tmp_path / "interop.json"),
           "PATENT_DRAFT_ROOT": str(tmp_path / "drafts"), "PATENT_STATUS_ROOT": str(tmp_path / "status"),
           "AUTOPHAGY_SKILL_LIVE_ROOT": str(tmp_path / "live")}
    cli = [sys.executable, str(REPO / "skills/patent-prep/scripts/patent_cli.py")]
    created = subprocess.run([*cli, "create", "--slug", "valve-seal"], env=env,
                             capture_output=True, text=True, check=False)
    assert created.returncode == 0, created.stderr
    draft = next((tmp_path / "drafts").rglob("valve-seal")) / "draft.md"
    draft.write_text("# 발명\n내용")
    # When
    done = subprocess.run([*cli, "export-now", "--slug", "valve-seal", "--mode", "plaintext", *ORIGIN],
                          env=env, capture_output=True, text=True, check=False)
    # Then: uploaded, and the audit names the owner message instead of a card.
    assert done.returncode == 0, done.stderr
    assert "PATENT-EXPORTED slug=valve-seal file=file-1" in done.stdout
    audit = next(tmp_path.rglob("audit.jsonl")).read_text().splitlines()
    record = json.loads(audit[-1])
    assert record["approval"] == {"channel": "123456789", "message_id": "987654321",
                                  "method": "owner_command", "owner_id": OWNER}
