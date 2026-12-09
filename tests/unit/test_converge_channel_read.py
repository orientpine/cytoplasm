"""Exercise only the channel reader, with no sudo, Git, or live paths."""
from __future__ import annotations

import os
import pwd
import subprocess
import sys
from pathlib import Path

import pytest

_SCRIPT = Path(__file__).resolve().parents[2] / "automation" / "converge_origin_main.sh"
_PAYLOAD = '{"version": 1, "update_channel": "https://example.invalid/release"}'

# Fail before any unsafe I/O, even when this test runs against the old reader.
_GUARD = """
import builtins
import os
import sys

original_open = builtins.open
original_os_open = os.open
def guarded_open(path, *args, **kwargs):
    if path == sys.argv[1]:
        raise AssertionError("unchecked state open was attempted")
    return original_open(path, *args, **kwargs)
def guarded_os_open(path, flags, *args, **kwargs):
    if os.fspath(path) == os.path.basename(sys.argv[1]):
        assert flags & os.O_NOFOLLOW and flags & os.O_NONBLOCK
    return original_os_open(path, flags, *args, **kwargs)
builtins.open = guarded_open
os.open = guarded_os_open
"""


def _reader(path: Path, *, guard: bool = False) -> subprocess.CompletedProcess[str]:
    source = _SCRIPT.read_text(encoding="utf-8").split("<<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    owner = pwd.getpwuid(os.getuid()).pw_name
    return subprocess.run(
        (sys.executable, "-I", "-c", (_GUARD if guard else "") + source, str(path), owner),
        capture_output=True, text=True, check=False, timeout=5,
    )


@pytest.mark.parametrize("kind", ["symlink", "fifo"])
def test_channel_reader_refuses_unsafe_file_without_reading(kind: str, tmp_path: Path) -> None:
    state = tmp_path / "update-channel.json"
    if kind == "symlink":
        target = tmp_path / "regular"
        target.write_text(_PAYLOAD, encoding="utf-8")
        state.symlink_to(target)
    else:
        os.mkfifo(state)

    result = _reader(state, guard=True)

    assert result.returncode == 4, result.stderr
    assert result.stdout == ""
    assert "SYNC-BLOCK:" in result.stderr and state.name in result.stderr
    assert _PAYLOAD not in result.stderr


def test_channel_reader_accepts_normal_state(tmp_path: Path) -> None:
    state = tmp_path / "update-channel.json"
    state.write_text(_PAYLOAD, encoding="utf-8")

    result = _reader(state)

    assert result.returncode == 0, result.stderr
    assert result.stdout == "https://example.invalid/release"


def test_channel_reader_refuses_symlinked_parent(tmp_path: Path) -> None:
    real = tmp_path / "parent"
    real.mkdir()
    (real / "update-channel.json").write_text(_PAYLOAD, encoding="utf-8")
    alias = tmp_path / "alias"
    alias.symlink_to(real, target_is_directory=True)

    result = _reader(alias / "update-channel.json")

    assert result.returncode == 4
    assert result.stdout == ""


def test_channel_reader_refuses_oversized_file(tmp_path: Path) -> None:
    state = tmp_path / "update-channel.json"
    state.write_text(_PAYLOAD + " " * (16 * 1024), encoding="utf-8")

    result = _reader(state)

    assert result.returncode == 4
    assert state.name in result.stderr
    assert _PAYLOAD not in result.stderr


def test_missing_channel_state_still_selects_default(tmp_path: Path) -> None:
    result = _reader(tmp_path / "update-channel.json")

    assert result.returncode == 0, result.stderr
    assert result.stdout == ""
