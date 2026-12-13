"""An update from the fork era: units still on ~/.dori/src are named, and a layer that would refuse to move stops
everything before either layer is touched (no core and extras on different releases).

Apart from test_install_dori.py: these drive fork_units and _layer_state on their own.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

from automation.dori_pin import DoriPin
from automation.install import dori


def _git(path: Path, *argv: str) -> str:
    return subprocess.run(("git", "-C", str(path), *argv), check=True, capture_output=True, text=True).stdout.strip()


def _checkout(path: Path) -> str:
    path.mkdir()
    _git(path, "init", "-q")
    (path / "f").write_text("x\n", encoding="utf-8")
    _git(path, "add", "f")
    _git(path, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "commit", "-qm", "x")
    return _git(path, "rev-parse", "HEAD")


def test_units_that_run_the_former_fork_are_named_and_others_and_backups_are_not(tmp_path: Path) -> None:
    units = tmp_path / ".config" / "systemd" / "user"
    units.mkdir(parents=True)
    (units / "dori-lanes.service").write_text("ExecStart=/bin/bash %h/.dori/src/skills/dori-mode/setups/discord-aoe/dori-lanes.sh\n", encoding="utf-8")
    (units / "dori-lanes.service.bak-e3").write_text("ExecStart=%h/.dori/src/x\n", encoding="utf-8")
    (units / "dori-herdr.service").write_text("ExecStart=/bin/sh -c 'exec herdr server'\n", encoding="utf-8")
    fork_file = tmp_path / ".dori" / "src" / "skills" / "dori-mode" / "setups" / "doriterm" / "doriterm-bridges.timer"
    fork_file.parent.mkdir(parents=True)
    fork_file.write_text("[Timer]\n", encoding="utf-8")
    os.symlink(fork_file, units / "doriterm-bridges.timer")

    assert dori.fork_units(tmp_path) == ["dori-lanes.service", "doriterm-bridges.timer"]


def test_an_update_stops_before_moving_when_a_layer_is_on_a_branch_or_has_edits(tmp_path: Path) -> None:
    pin = DoriPin("https://example.invalid/x.git", "f" * 40)
    on_branch = tmp_path / "branch"
    _checkout(on_branch)
    edited = tmp_path / "edited"
    _checkout(edited)
    _git(edited, "checkout", "-q", "--detach")
    (edited / "f").write_text("changed\n", encoding="utf-8")
    clean = tmp_path / "clean"
    _checkout(clean)
    _git(clean, "checkout", "-q", "--detach")

    states = [dori._layer_state(pin, path, update=True) for path in (on_branch, edited, clean)]

    assert [s[0] for s in states] == ["block", "block", "move"]
    assert "is on branch" in states[0][1] and "has local changes" in states[1][1]
