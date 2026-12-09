"""공개 릴리스 노트에 디스코드 id 꼴 숫자가 실리지 않는다.

v2.7.63·v2.7.64 의 GitHub Release 본문 「배포 묶음 전체」에 스위치 표면 이름이 값째로
(`fault-channel:<채널 id>` 등) 실렸다. 공개 노트는 스위치 이름만 싣고, 그래도 17~20자리 숫자가
남으면 게시 전에 멈춘다. FS3 가 고정한 `test_release_sh.py`·`test_release_card_v7.py` 에
케이스를 더하지 않으려고 새 파일에 둔다.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

import test_release_sh as shell
from automation import release_notes

_ID = "111111111111111111"
_LIB = Path(__file__).resolve().parents[2] / "automation/release_tag_lib.sh"


def _id_free(path: Path) -> subprocess.CompletedProcess[str]:
    script = f'set -euo pipefail; source "{_LIB}"; release_note_id_free "$1"; echo PASSED'
    return subprocess.run(
        ("bash", "-c", script, "bash", str(path)), capture_output=True, text=True, check=False,
    )


@pytest.mark.parametrize(("text", "passed"), [("- `fault-channel`\n", True), (f"- {_ID}\n", False)])
def test_the_id_check_runs_under_errexit(tmp_path: Path, text: str, passed: bool) -> None:
    note = tmp_path / "note.md"
    _ = note.write_text(text)

    result = _id_free(note)

    assert ("PASSED" in result.stdout) is passed, result.stderr
    assert _ID not in result.stderr


def test_an_unreadable_note_fails_the_id_check_closed(tmp_path: Path) -> None:
    result = _id_free(tmp_path / "missing.md")

    assert result.returncode != 0
    assert "PASSED" not in result.stdout
    assert "RELEASE-NOTE-DISCORD-ID" in result.stderr


def test_the_saved_detail_names_switches_without_their_values(tmp_path: Path) -> None:
    # Given: bundles plus switch surfaces whose values are channel ids and plain words.
    surfaces = (
        ("auto-write:calendar", "a" * 64), ("auto-write:todo", "a" * 64),
        ("fault-channel:" + _ID, "b" * 64), ("home:skills/mail", "c" * 64),
        ("notice-bot:yoodori", "d" * 64), ("runtime", "e" * 64), ("skill:mail", "f" * 64),
    )
    # When
    text = release_notes.save_detail(tmp_path, "a" * 40, surfaces, "### runtime\n- x").read_text()
    # Then: names stay, values go, and each switch appears once.
    assert _ID not in text
    bundles = text.split("### 배포 묶음 전체\n", 1)[1].split("\n### ", 1)[0].splitlines()
    assert bundles == [
        "- `auto-write`", "- `fault-channel`", "- `home:skills/mail`", "- `notice-bot`",
        "- `runtime`", "- `skill:mail`",
    ]


def test_a_published_note_carries_no_channel_id_from_the_plan(tmp_path: Path) -> None:
    # Given: the sidecar the host plan saves for a release bound to a fault channel.
    _origin, work = shell._origin_with_commits(tmp_path)
    head = shell._git(work, "rev-parse", "HEAD")
    release_notes.save_detail(
        tmp_path / "release-notes", head, (("fault-channel:" + _ID, "b" * 64),), "- x",
    )
    # When
    result = shell._run(tmp_path, work, decisions="0")
    # Then
    assert result.returncode == 0, result.stderr
    published = str(json.loads((tmp_path / "gh-state/v1.0.0.json").read_text())["body"])
    assert "- `fault-channel`" in published
    assert _ID not in published


def test_a_note_draft_with_an_id_is_refused_before_any_approval_traffic(tmp_path: Path) -> None:
    _origin, work = shell._origin_with_commits(tmp_path)

    note = f"# 알림 채널 옮김\n\n- 고장 알림을 {_ID} 채널로 옮겼다.\n"
    result = shell._run(tmp_path, work, decisions="0", note=note)

    assert result.returncode == 4, result.stdout + result.stderr
    assert "RELEASE-NOTE-DISCORD-ID" in result.stderr
    assert _ID not in result.stderr
    assert "command" not in shell._calls(tmp_path)
    assert "refs/tags/v" not in shell._origin_tags(work)


def test_a_composed_note_with_an_id_is_not_published(tmp_path: Path) -> None:
    # Given: a sidecar from an older plan that still wrote the switch value.
    _origin, work = shell._origin_with_commits(tmp_path)
    head = shell._git(work, "rev-parse", "HEAD")
    sidecar = tmp_path / "release-notes" / f"{head}.details.md"
    sidecar.parent.mkdir(parents=True)
    _ = sidecar.write_text(f"## 변경 상세\n### 배포 묶음 전체\n- `fault-channel:{_ID}`\n")
    # When
    result = shell._run(tmp_path, work, decisions="0")
    # Then: the tag stands, the note is held back and the rerun path (exit 11) stays open.
    assert result.returncode == 11, result.stdout + result.stderr
    assert "RELEASE-NOTE-DISCORD-ID" in result.stderr
    assert _ID not in result.stderr
    assert not (tmp_path / "gh-state/v1.0.0.json").exists()
