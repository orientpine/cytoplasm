"""One reconciler tick lists the remote once (2026-12-29 audit B4). Real git against a remote on this disk."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
from functools import partial
from pathlib import Path

import pytest

from automation import deploy_reconcile_cli as cli
from automation.git_tag_signature import HEAD_REF
from automation.remote_listing import RemoteListing
from automation.update_trust import resolve_signed_update
from automation.update_trust_stale import find_stale_trust_key
from tests.unit.test_update_trust import (  # noqa: F401 — the fixtures of a signed release channel
    UpdateRepository,
    _commit,
    _run,
    _sign_tag,
    floor,
    update_repository,
)


@pytest.fixture
def asked(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A ``git`` on PATH that notes every call which goes to a remote."""
    log, tools = tmp_path / "asked", tmp_path / "bin"
    tools.mkdir()
    log.touch()
    git = tools / "git"
    git.write_text(f'#!/bin/bash\nfor a in "$@"; do case "$a" in ls-remote|fetch|pull) echo "$a" >> {log};; esac; done\n'
                   f'exec {shutil.which("git")} "$@"\n', encoding="utf-8")
    git.chmod(git.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    return log


@pytest.fixture
def tick(update_repository: UpdateRepository, floor: Path, tmp_path: Path,  # noqa: F811
         monkeypatch: pytest.MonkeyPatch):
    """The timer's whole main() on a node that runs the newest release; returns what it handed to the converger."""
    channel, wanted = update_repository, []
    _sign_tag(channel, "v1.0.0", channel.old_key)
    _run("git", "push", "origin", "v1.0.0", cwd=channel.publisher)
    release = _run("git", "rev-parse", "HEAD", cwd=channel.publisher)
    monkeypatch.setattr(cli, "_REMOTE", RemoteListing())
    monkeypatch.setattr(cli, "MIRROR", channel.mirror)
    monkeypatch.setattr(cli, "RELEASE_FLOOR", floor)
    monkeypatch.setattr(cli, "UPDATE_CHANNEL_STATE", tmp_path / "channel.json")
    monkeypatch.setattr(cli, "DEFAULT_STATE_PATH", tmp_path / "state.json")
    monkeypatch.setattr(cli, "unconfigured_reason", lambda _config: None)
    monkeypatch.setattr(cli, "roster_update_channel", lambda: None)
    monkeypatch.setattr(cli, "current_release_sha", lambda *_a: release)
    monkeypatch.setattr(cli, "notify_owner", lambda *_a, **_k: True)
    monkeypatch.setattr(cli, "observe_stale_trust_key", lambda _stale: None)
    monkeypatch.setattr(cli, "run_release_update", lambda target, _now: wanted.append(target) or 0)
    monkeypatch.setattr(cli, "resolve_signed_update", partial(resolve_signed_update, allowed_signers=channel.allowed_signers))
    monkeypatch.setattr(cli, "find_stale_trust_key", partial(find_stale_trust_key, allowed_signers=channel.allowed_signers))
    return lambda: (cli.main(), wanted)[1]


def test_a_quiet_tick_lists_the_remote_once_and_fetches_the_tag_it_verifies(tick, asked: Path) -> None:
    tick()
    assert asked.read_text().split() == ["ls-remote", "fetch"]


def test_a_tick_with_unreleased_commits_lists_the_remote_once_too(
        tick, asked: Path, update_repository: UpdateRepository) -> None:  # noqa: F811
    _commit(update_repository, "not released yet")
    _run("git", "push", "origin", "main", cwd=update_repository.publisher)
    asked.write_text("")

    tick()
    assert asked.read_text().split().count("ls-remote") == 1


def test_the_next_tick_looks_again_and_takes_a_new_release(
        tick, asked: Path, update_repository: UpdateRepository) -> None:  # noqa: F811
    assert tick() == []
    release = _commit(update_repository, "next")
    _sign_tag(update_repository, "v1.1.0", update_repository.old_key)
    _run("git", "push", "origin", "main", "v1.1.0", cwd=update_repository.publisher)

    assert tick() == [release]


def _answers(*outputs: tuple[int, str]):
    left, seen = list(outputs), []

    def run(args: list[str], **_options: object) -> subprocess.CompletedProcess[str]:
        seen.append(args)
        code, text = left.pop(0)
        return subprocess.CompletedProcess(args, code, text, "")
    return run, seen


LIST = ["git", "-C", "m", "ls-remote", "origin"]
REFS = f"{'a' * 40}\t{HEAD_REF}\n{'b' * 40}\trefs/tags/v1.0.0\n{'c' * 40}\trefs/tags/v1.0.0^{{}}\n"


def test_a_repeated_question_is_answered_from_the_first_listing() -> None:
    run, seen = _answers((0, REFS))
    remote = RemoteListing(run)

    assert remote([*LIST, HEAD_REF, "refs/tags/*"]).stdout == REFS
    assert remote([*LIST, HEAD_REF]).stdout == REFS.splitlines(keepends=True)[0]
    assert remote([*LIST, "refs/tags/*"]).stdout == "".join(REFS.splitlines(keepends=True)[1:])
    assert remote.main_sha() == "a" * 40 and len(seen) == 1


def test_a_failure_another_remote_and_a_wider_question_go_to_the_remote() -> None:
    run, seen = _answers((128, ""), (0, f"{'a' * 40}\t{HEAD_REF}\n"), (0, REFS), (0, ""), (0, ""))
    remote = RemoteListing(run)

    assert remote([*LIST, HEAD_REF]).returncode == 128 and remote.main_sha() == ""
    remote([*LIST, HEAD_REF])
    remote([*LIST, HEAD_REF, "refs/tags/*"])
    remote(["git", "-C", "m", "ls-remote", "https://example.invalid/x.git", HEAD_REF])
    remote(["git", "-C", "m", "fetch", "origin"])
    assert len(seen) == 5
