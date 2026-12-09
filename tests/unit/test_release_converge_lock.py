"""The privileged and ops convergers serialize on one pre-provisioned inode."""
from __future__ import annotations

import re
import select
import subprocess
from pathlib import Path

import pytest

from automation.node_config import default_node_config

_REPO = Path(__file__).resolve().parents[2]
_ROOT_SIDE = _REPO / "automation" / "converge_origin_main.sh"
_OPS_SIDE = _REPO / "automation" / "converge-release-runtime.sh"
_PROVISION = _REPO / "automation" / "provision-deploy-converge.sh"
_TRUSTED_DIR = "/var/lib/autophagy-release"

#: sticky + world-writable 이라 fs.protected_regular 가 교차 소유자 열기를 막는 곳
_STICKY_DIRS = ("/tmp/", "/var/tmp/", "/run/lock/", "/dev/shm/")


def _default(body: str, name: str) -> str:
    """`NAME=...` 의 기본값 — `${VAR:-default}` 형태면 default 를 돌려준다."""
    match = re.search(rf'^(?:readonly )?{name}=("?)(.+?)\1$', body, re.MULTILINE)
    assert match is not None, f"{name}= 을 읽지 못했다"
    value = match.group(2)
    fallback = re.fullmatch(r"\$\{[A-Z_]+:-(.+)\}", value)
    return fallback.group(1) if fallback else value


def _lock_path(script: Path) -> str:
    body = script.read_text(encoding="utf-8")
    lock_dir = _default(body, "LOCK_DIR").replace(
        "$NODE_PRIVATE_ROOT", str(default_node_config().private_root)
    )
    return _default(body, "LOCK").replace("$LOCK_DIR", lock_dir)


def test_both_convergers_name_the_same_lock() -> None:
    # 서로 다른 파일을 잡으면 그것은 락이 아니다 — 릴리스가 되감길 수 있다.
    assert _lock_path(_ROOT_SIDE) == _lock_path(_OPS_SIDE)


def test_the_lock_is_not_in_a_sticky_world_writable_directory() -> None:
    """`/tmp` 계열은 fs.protected_regular 때문에 교차 소유자 공유 락을 담을 수 없다."""
    for script in (_ROOT_SIDE, _OPS_SIDE):
        path = _lock_path(script)
        assert path.startswith("/"), f"{script.name}: 절대경로여야 한다"
        for sticky in _STICKY_DIRS:
            assert not path.startswith(sticky), f"{script.name}: {path} 는 {sticky} 안이다"


def _lock_block(script: Path, *, stop: str) -> str:
    tail = script.read_text(encoding="utf-8").split("# --- Serialize", 1)[1]
    return tail.partition("\n")[2].split(stop, 1)[0]


def _lock_command(
    script: Path, lock_dir: Path, *, probe: str = "", expected_group: str = "",
) -> tuple[str, ...]:
    block = _lock_block(
        script, stop='log "converging' if script == _ROOT_SIDE else "# Inside the pinned snapshot",
    )
    assert 'exec 9<"$LOCK"' in block
    setup = r'''
set -eu
LOCK_DIR="$1"
LOCK="$1/release-converge.lock"
OPS_USER="$(id -un)"
expected_group="$2"
id() { if [[ -n "$expected_group" ]]; then printf '%s\n' "$expected_group"; else command id -gn; fi; }
die() { printf '%s\n' "$1" >&2; exit "${2:-1}"; }
log() { printf '%s\n' "$*" >&2; }
flock() { command flock -x -n "${@: -1}"; }
'''
    # Model NSS resolving the ops group without needing a second account.
    return ("bash", "-c", setup + block + probe, "lock-test", str(lock_dir), expected_group)


def test_root_lock_rejects_wrong_group(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)
    _regular_lock(tmp_path / "release-converge.lock")
    result = subprocess.run(
        _lock_command(_ROOT_SIDE, tmp_path, expected_group="wrong-test-group"),
        capture_output=True, text=True, check=False, timeout=5,
    )
    assert result.returncode == 4
    assert "unexpected release lock group" in result.stderr


def test_root_lock_rejects_a_symlink(tmp_path: Path) -> None:
    # Check the actual default before exercising only the lock stanza off-node.
    # Never execute a privileged helper, nor a write-open from an unfixed stanza.
    assert _lock_path(_ROOT_SIDE) == f"{_TRUSTED_DIR}/release-converge.lock"
    lock_dir = tmp_path / "lockdir"
    lock_dir.mkdir()
    lock_dir.chmod(0o755)
    marker = tmp_path / "marker"
    marker.write_text("fixture\n", encoding="utf-8")
    (lock_dir / "release-converge.lock").symlink_to(marker)
    result = subprocess.run(
        _lock_command(_ROOT_SIDE, lock_dir), capture_output=True, text=True, check=False, timeout=5,
    )
    assert result.returncode == 4
    assert "unsafe release lock" in result.stderr
    assert marker.read_text(encoding="utf-8") == "fixture\n"


def _regular_lock(path: Path, mode: int = 0o640) -> None:
    path.touch()
    path.chmod(mode)


@pytest.mark.parametrize("mode", [None, 0o775, 0o757], ids=["symlink", "group-writable", "world-writable"])
def test_root_lock_refuses_unsafe_parent(tmp_path: Path, mode: int | None) -> None:
    real_dir = tmp_path / "real"
    real_dir.mkdir()
    real_dir.chmod(0o755 if mode is None else mode)
    _regular_lock(real_dir / "release-converge.lock")
    lock_dir = real_dir
    if mode is None:
        lock_dir = tmp_path / "alias"
        lock_dir.symlink_to(real_dir, target_is_directory=True)

    result = subprocess.run(
        _lock_command(_ROOT_SIDE, lock_dir), capture_output=True, text=True, check=False, timeout=5,
    )
    assert result.returncode == 4
    assert "unsafe release lock directory" in result.stderr


def test_root_lock_refuses_wrong_file_mode(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)
    _regular_lock(tmp_path / "release-converge.lock", 0o660)
    result = subprocess.run(
        _lock_command(_ROOT_SIDE, tmp_path), capture_output=True, text=True, check=False, timeout=5,
    )
    assert result.returncode == 4
    assert "missing or unsafe release lock" in result.stderr


@pytest.mark.parametrize("symlink", [False, True], ids=["missing", "symlink"])
def test_ops_requires_the_provisioned_lock(tmp_path: Path, symlink: bool) -> None:
    lock = tmp_path / "release-converge.lock"
    if symlink:
        regular_file = tmp_path / "regular"
        _regular_lock(regular_file)
        lock.symlink_to(regular_file)

    result = subprocess.run(
        _lock_command(_OPS_SIDE, tmp_path), capture_output=True, text=True, check=False, timeout=5,
    )
    assert result.returncode == 4
    assert "missing or unsafe release lock" in result.stderr
    assert lock.is_symlink() is symlink
    assert lock.exists() is symlink


def test_read_only_lock_serializes_both_convergers(tmp_path: Path) -> None:
    tmp_path.chmod(0o755)
    lock = tmp_path / "release-converge.lock"
    _regular_lock(lock)
    holder = _lock_command(_ROOT_SIDE, tmp_path, probe="printf 'locked\\n'; read -r release\n")
    contender = _lock_command(_OPS_SIDE, tmp_path)
    with subprocess.Popen(holder, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as proc:
        assert proc.stdout is not None
        assert proc.stdin is not None
        try:
            assert select.select([proc.stdout], [], [], 5)[0], "holder did not acquire lock"
            assert proc.stdout.readline().strip() == "locked"
            blocked = subprocess.run(contender, capture_output=True, check=False, timeout=5)
            assert blocked.returncode == 5
        finally:
            proc.communicate("release\n", timeout=5)
    assert proc.returncode == 0
    assert subprocess.run(contender, check=False, timeout=5).returncode == 0


def test_the_provisioner_creates_the_lock_directory() -> None:
    """첫 수렴 전에 디렉터리가 결정적으로 존재해야 스크립트 폴백에 기대지 않는다."""
    body = _PROVISION.read_text(encoding="utf-8")
    assert _lock_path(_ROOT_SIDE).rsplit("/", 1)[0] in body
    assert "0755" in body


def test_ops_default_is_independent_of_environment() -> None:
    assert _lock_path(_OPS_SIDE) == f"{_TRUSTED_DIR}/release-converge.lock"
