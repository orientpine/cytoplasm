"""release.sh 의 전제 ④는 노드의 현재 릴리스가 아니라 자르려는 후보와 도우미를 비교한다.

2026-10-16: v1.40.1 이 root 도우미에 복사되는 update_trust.py 를 바꿨고, 그 바이트를
되돌린 v1.40.2 는 전제 ④가 노드의 현재 트리(v1.40.1)와 비교하는 바람에 카드조차 올리지
못했다. 후보가 도우미와 같으면 통과하고, 후보가 다르면 예전처럼 막혀야 한다.

FS3 정산 레코드가 tests/unit/test_healthcheck_helper_drift.py 의 출력을 고정하므로
그 파일에 케이스를 더하지 않고 여기 둔다(tests/AGENTS.md). 가짜 노드는 그 파일의
픽스처를 그대로 쓴다.
"""
from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tests.unit.test_healthcheck_helper_drift import _matching_files

_REPO = Path(__file__).resolve().parents[2]
_PROBE = _REPO / "automation" / "release_helper_probe.sh"


def _git(*args: str, cwd: Path) -> str:
    done = subprocess.run(("git", *args), cwd=cwd, capture_output=True, text=True, check=True)
    return done.stdout.strip()


def _candidate_repo(tmp_path: Path, release_root: Path) -> tuple[Path, str]:
    repo = tmp_path / "candidate-repo"
    _ = shutil.copytree(release_root, repo)
    _ = _git("init", "-q", cwd=repo)
    _ = _git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "add", "-A", cwd=repo)
    _ = _git("-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "candidate", cwd=repo)
    return repo, _git("rev-parse", "HEAD", cwd=repo)


def _run_candidate_check(helper: Path, provenance: Path, current: Path, repo: Path, commit: str, *, setup: str = "") -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env.update(
        {
            "HEALTHCHECK_RELEASE_HELPER": str(helper),
            "HEALTHCHECK_RELEASE_PROVENANCE": str(provenance),
            "HEALTHCHECK_RELEASE_SOURCE_ROOT": str(current),
            "HEALTHCHECK_LIBEXEC_DIR": str(helper.parent),
            "HEALTHCHECK_UNIT_DIR": str(helper.parent.parent / "units"),
            "HEALTHCHECK_CONVERGE_LOCK_DIR": str(helper.parent.parent / "release-lock"),
        }
    )
    script = subprocess.run(
        ("bash", "-c", f'source "{_PROBE}"; release_helper_probe_candidate_script "{repo}" "{commit}"'),
        capture_output=True, text=True, check=True, env=env,
    ).stdout
    # release.sh sends this script to the node as `bash -s`; run it the same way here.
    return subprocess.run(("bash", "-s"), input=setup + script, capture_output=True, text=True, check=False, env=env)


def _lock_candidate(helper: Path, release_root: Path, *, installed: bool) -> None:
    source = release_root / "automation"
    new_converger = "readonly LOCK_DIR=/var/lib/autophagy-release\n"
    (source / "converge_origin_main.sh").write_text(new_converger, encoding="utf-8")
    if installed:
        (helper.parent / "autophagy-converge-origin-main").write_text(new_converger, encoding="utf-8")
    config = 'from types import SimpleNamespace\n\ndef load_node_config():\n    return SimpleNamespace(ops_account="configured-ops")\n'
    (source / "node_config.py").write_text(config, encoding="utf-8")
    (source / "__init__.py").write_text("", encoding="utf-8")
    package = helper.parent / "autophagy-converge.d/automation"
    (package / "node_config.py").write_text(config, encoding="utf-8")
    (package / "__init__.py").write_text("", encoding="utf-8")


def test_candidate_matching_the_helper_passes_even_when_the_node_release_differs(tmp_path: Path) -> None:
    helper, provenance, release_root = _matching_files(tmp_path)
    repo, commit = _candidate_repo(tmp_path, release_root)
    # The node's current release changed a helper-copied file; the candidate restores it.
    _ = (release_root / "automation" / "update_trust.py").write_text("changed-in-current\n", encoding="utf-8")

    result = _run_candidate_check(helper, provenance, release_root, repo, commit)

    assert result.returncode == 0, result.stderr
    assert "HELPER-DRIFT-PASS" in result.stderr


def test_candidate_differing_from_the_helper_still_blocks_even_when_the_node_release_matches(tmp_path: Path) -> None:
    helper, provenance, release_root = _matching_files(tmp_path)
    candidate_root = tmp_path / "candidate-tree"
    _ = shutil.copytree(release_root, candidate_root)
    _ = (candidate_root / "automation" / "update_trust.py").write_text("changed-in-candidate\n", encoding="utf-8")
    repo, commit = _candidate_repo(tmp_path, candidate_root)

    result = _run_candidate_check(helper, provenance, release_root, repo, commit)

    assert result.returncode != 0
    assert "HELPER-DRIFT: update_trust.py differs from the rendered release source" in result.stderr


def test_lock_transition_blocks_mixed_helper_and_then_missing_shared_lock(tmp_path: Path) -> None:
    helper, provenance, release_root = _matching_files(tmp_path)
    _lock_candidate(helper, release_root, installed=False)
    repo, commit = _candidate_repo(tmp_path, release_root)

    old_helper = _run_candidate_check(helper, provenance, release_root, repo, commit)
    assert old_helper.returncode != 0
    assert "HELPER-DRIFT: autophagy-converge-origin-main differs" in old_helper.stderr

    _lock_candidate(helper, release_root, installed=True)
    missing_lock = _run_candidate_check(
        helper, provenance, release_root, repo, commit,
        setup='id() { if [[ "$*" == "-gn configured-ops" ]]; then echo ops-group; else echo configured-ops; fi; }\n',
    )
    assert missing_lock.returncode != 0
    assert "HELPER-DRIFT: missing or unsafe shared release lock" in missing_lock.stderr


@pytest.mark.parametrize(("caller", "metadata", "symlink", "status"), [
    ("configured-ops", "0:640:ops-group", False, 0),
    ("another-account", "0:640:ops-group", False, 0),
    ("another-account", "0:644:ops-group", False, 1),
    ("another-account", "0:640:root", False, 1),
    ("another-account", "0:640:ops-group", True, 1),
])
def test_lock_probe_checks_configured_group_not_caller_group(
    tmp_path: Path, caller: str, metadata: str, symlink: bool, status: int,
) -> None:
    helper, provenance, release_root = _matching_files(tmp_path)
    _lock_candidate(helper, release_root, installed=True)
    repo, commit = _candidate_repo(tmp_path, release_root)
    lock_dir = tmp_path / "release-lock"
    lock_dir.mkdir()
    lock_dir.chmod(0o755)
    lock = lock_dir / "release-converge.lock"
    if symlink:
        target = lock_dir / "regular"
        target.touch()
        lock.symlink_to(target)
    else:
        lock.touch()
        lock.chmod(0o640 if caller == "configured-ops" else 0o000)
    setup = f'''
id() {{
  case "$*" in
    "-gn configured-ops") echo ops-group ;;
    "-un") echo {caller} ;;
    *) return 2 ;;
  esac
}}
stat() {{
  case "$2" in
    '%u:%a') echo 0:755 ;;
    '%u:%a:%G') echo {metadata} ;;
    *) return 2 ;;
  esac
}}
'''
    checked = _run_candidate_check(helper, provenance, release_root, repo, commit, setup=setup)
    assert checked.returncode == status, checked.stderr
    marker = "HELPER-DRIFT-PASS" if status == 0 else "HELPER-DRIFT: missing or unsafe shared release lock"
    assert marker in checked.stderr
