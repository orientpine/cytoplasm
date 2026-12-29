"""The guard conftest installs for every unit test: a write to the host fails, a read and a test's own folder do not."""
from __future__ import annotations

import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest

import live_path_guard
from live_path_guard import LivePathWrite

MISSING = Path("/etc/autophagy-unit-test-never-exists/x")


@pytest.mark.parametrize("change", [
    lambda: MISSING.write_text("x"),
    lambda: MISSING.unlink(missing_ok=True),
    lambda: MISSING.mkdir(),
    lambda: MISSING.chmod(0o600),
    lambda: os.rename("/opt/autophagy-unit-test-never-exists", "/var/lib/autophagy-unit-test-never-exists"),
    lambda: shutil.rmtree("/var/lib/autophagy-unit-test-never-exists", ignore_errors=True),
    lambda: subprocess.run(["rm", "-f", str(MISSING)], check=False),
    lambda: subprocess.run(["systemctl", "restart", "autophagy-unit-test-never-exists"], check=False),
])
def test_a_change_to_the_host_stops_the_test(change: Callable[[], object]) -> None:
    with pytest.raises(LivePathWrite):
        change()


def test_reads_and_the_tests_own_folder_and_fakes_are_free(tmp_path: Path) -> None:
    assert Path("/etc/passwd").read_text()
    (tmp_path / "x").write_text("x")
    fake = tmp_path / "systemctl"
    fake.write_text("#!/bin/sh\necho fake\n")
    fake.chmod(0o755)
    answer = subprocess.run(["systemctl", "restart", "x"], env={"PATH": f"{tmp_path}:/usr/bin:/bin"},
                            capture_output=True, text=True, check=True)
    assert answer.stdout == "fake\n"


def test_a_firewall_change_counts_and_a_listing_does_not(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(live_path_guard.shutil, "which", lambda *_args, **_options: "/usr/sbin/nft")
    assert live_path_guard.changes_host(["nft", "delete table inet x"], None)
    assert live_path_guard.changes_host(["nft", "-f", "rules.nft"], None)
    assert live_path_guard.changes_host(["nft", "-f", "list"], None)
    assert live_path_guard.changes_host(["nft", "-f", "-c"], None)
    assert live_path_guard.changes_host(["nft", "list", "ruleset;", "flush", "ruleset"], None)
    assert not live_path_guard.changes_host(["nft", "-c", "-f", "rules.nft"], None)
    assert not live_path_guard.changes_host(["nft", "-n", "list", "chain", "inet", "t", "out"], None)
    assert not live_path_guard.changes_host(["nft", "list", "ruleset"], None)


@pytest.fixture
def protected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A folder of the test's own that the guard treats as a live one."""
    folder = tmp_path / "live"
    folder.mkdir()
    (folder / "x").write_text("before")
    (folder / "sub").mkdir()
    monkeypatch.setattr(live_path_guard, "LIVE_ROOTS", (str(folder),))
    return folder


def test_a_link_or_a_folder_descriptor_does_not_get_around_the_guard(protected: Path, tmp_path: Path) -> None:
    (tmp_path / "way").symlink_to(protected)
    (tmp_path / "file").symlink_to(protected / "x")
    (tmp_path / "deep").symlink_to(protected / "sub")
    folder = os.open(protected, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for change in (
            lambda: (tmp_path / "way/new").write_text("x"),
            lambda: (tmp_path / "file").write_text("x"),
            lambda: (tmp_path / "way/x").unlink(),
            lambda: (tmp_path / "deep/../x").write_text("x"),
            lambda: (tmp_path / "deep/../x").unlink(),
            lambda: os.open("new", os.O_WRONLY | os.O_CREAT, dir_fd=folder),
            lambda: os.mkdir("new", dir_fd=folder),
            lambda: os.unlink("x", dir_fd=folder),
            lambda: os.rename("x", "y", src_dir_fd=folder, dst_dir_fd=folder),
            lambda: os.chmod(folder, 0o700),
        ):
            with pytest.raises(LivePathWrite):
                change()
    finally:
        os.close(folder)
    (tmp_path / "file").unlink()  # the link itself is the test's own
    assert sorted(path.name for path in protected.iterdir()) == ["sub", "x"] and (protected / "x").read_text() == "before"


def test_a_python_kept_under_a_live_folder_may_write_its_own_bytecode(protected: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # GitHub's runner keeps Python in /opt/hostedtoolcache (its first run with the guard failed there, 2026-12-29).
    python = protected / "python"
    monkeypatch.setattr(live_path_guard, "_PYTHON", (str(python),))
    python.mkdir()
    (python / "x.pyc").write_text("")
    with pytest.raises(LivePathWrite):
        (protected / "python-other").write_text("")
