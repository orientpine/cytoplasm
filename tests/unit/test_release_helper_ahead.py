"""도우미가 라이브 릴리스보다 앞서 있고 그 바이트가 origin/main 의 커밋(리뷰된 머지)이면 드리프트가 아니다.

2026-12-10: root 프로비저닝이 main 1d73c812 의 release_store.py 를 깔았는데 라이브 릴리스는 아직
v2.7.64 라, 5분 헬스체크가 「privileged release helpers match release」를 실패로 올렸다. 다음 릴리스가
깔리면 저절로 맞는 앞섬이다. 미러는 읽기 전용이라(fetch 금지) 프로브는 비공개 캐시에서만 origin 을 받는다.
`test_healthcheck_helper_drift.py` 는 기존 판정을 고정하므로 이 경우는 새 파일에 둔다.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from tests.unit.test_healthcheck_helper_drift import _matching_files, _run_probe


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ("git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@example.invalid", *args),
        capture_output=True, text=True, check=True,
    ).stdout.strip()


def _commit(work: Path, payload: str) -> str:
    (work / "automation").mkdir(exist_ok=True)
    (work / "automation" / "release_store.py").write_text(payload, encoding="utf-8")
    _git(work, "add", "-A")
    _git(work, "commit", "-q", "-m", payload.strip())
    return _git(work, "rev-parse", "HEAD")


@pytest.fixture
def node(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path, Path, Path]:
    """(installed helper, provenance, live release root named by its commit, origin work tree)."""
    helper, provenance, release = _matching_files(tmp_path)
    origin, work, mirror = tmp_path / "origin.git", tmp_path / "work", tmp_path / "mirror"
    _git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    _git(tmp_path, "init", "-q", "-b", "main", str(work))
    live = _commit(work, "helper-v1\n")
    _git(work, "push", "-q", str(origin), "main")
    _git(tmp_path, "clone", "-q", str(origin), str(mirror))
    named = release.rename(tmp_path / live)
    monkeypatch.setenv("HEALTHCHECK_RELEASE_AHEAD_MIRROR", str(mirror))
    monkeypatch.setenv("HEALTHCHECK_RELEASE_AHEAD_CACHE", str(tmp_path / "ahead-cache"))
    return helper, provenance, named, work


def test_a_helper_from_a_newer_main_commit_passes_with_an_ahead_note(node: tuple[Path, Path, Path, Path]) -> None:
    helper, provenance, release, work = node
    newer = _commit(work, "helper-v2\n")
    _git(work, "push", "-q", str(work.parent / "origin.git"), "main")
    helper.write_text("helper-v2\n", encoding="utf-8")

    result = _run_probe(helper, provenance, release)

    assert result.returncode == 0, result.stderr
    assert f"HELPER-AHEAD: autophagy-install-release matches origin/main {newer[:12]}" in result.stderr
    assert "HELPER-DRIFT-PASS" in result.stderr
    assert "HELPER-DRIFT:" not in result.stderr


def test_bytes_that_main_never_had_are_still_drift(node: tuple[Path, Path, Path, Path]) -> None:
    helper, provenance, release, work = node
    _commit(work, "helper-v2\n")
    _git(work, "push", "-q", str(work.parent / "origin.git"), "main")
    helper.write_text("hand-edited\n", encoding="utf-8")

    result = _run_probe(helper, provenance, release)

    assert result.returncode != 0
    assert "HELPER-DRIFT: autophagy-install-release differs from release source" in result.stderr


def test_a_version_main_has_since_replaced_is_still_drift(node: tuple[Path, Path, Path, Path]) -> None:
    helper, provenance, release, work = node
    _commit(work, "helper-v2\n")
    _commit(work, "helper-v3\n")
    _git(work, "push", "-q", str(work.parent / "origin.git"), "main")
    helper.write_text("helper-v2\n", encoding="utf-8")

    result = _run_probe(helper, provenance, release)

    assert result.returncode != 0
    assert "HELPER-AHEAD" not in result.stderr


def test_a_commit_only_on_a_side_branch_is_not_reviewed_and_stays_drift(node: tuple[Path, Path, Path, Path]) -> None:
    helper, provenance, release, work = node
    _git(work, "checkout", "-q", "-b", "side")
    _commit(work, "helper-v2\n")
    _git(work, "push", "-q", str(work.parent / "origin.git"), "side")
    helper.write_text("helper-v2\n", encoding="utf-8")

    result = _run_probe(helper, provenance, release)

    assert result.returncode != 0
    assert "HELPER-AHEAD" not in result.stderr


def test_an_unreachable_origin_keeps_the_drift(node: tuple[Path, Path, Path, Path], tmp_path: Path) -> None:
    helper, provenance, release, work = node
    _commit(work, "helper-v2\n")
    _git(work, "push", "-q", str(tmp_path / "origin.git"), "main")
    _git(tmp_path / "mirror", "remote", "set-url", "origin", str(tmp_path / "missing.git"))
    helper.write_text("helper-v2\n", encoding="utf-8")

    result = _run_probe(helper, provenance, release)

    assert result.returncode != 0
    assert "HELPER-DRIFT:" in result.stderr


def test_the_mirror_is_never_written(node: tuple[Path, Path, Path, Path], tmp_path: Path) -> None:
    helper, provenance, release, work = node
    _commit(work, "helper-v2\n")
    _git(work, "push", "-q", str(tmp_path / "origin.git"), "main")
    helper.write_text("helper-v2\n", encoding="utf-8")
    mirror = tmp_path / "mirror"
    before = _git(mirror, "for-each-ref"), sorted(p.name for p in (mirror / ".git").iterdir())

    _ = _run_probe(helper, provenance, release)

    assert (_git(mirror, "for-each-ref"), sorted(p.name for p in (mirror / ".git").iterdir())) == before
