"""Keep the node's private read allow-list separate from the existing gate fixtures."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
import unit_node

from automation.yoodori_gate import yoodori_read_gate as gate

CAL = "sample@example.invalid"
READ = ["calendar", "07", "--cal", "blue"]


@pytest.fixture
def config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(gate, "HOME", tmp_path)
    monkeypatch.setattr(gate, "LOG", tmp_path / "audit")
    path = tmp_path / ".hermes/calendar-aliases.json"
    path.parent.mkdir()
    path.write_text(json.dumps({"blue": CAL, "amber": "other@example.invalid"}))
    path.chmod(0o600)
    return path


@pytest.mark.parametrize("query", [[], ["two", "words"], ["calendar", "-", "call"]])
def test_read_only_selection(config, query):
    argv = ["/usr/bin/python3", str(gate.LIVE / "calendar/scripts/calendar_cli.py"), "list", "--days", "7"]
    tail = ["--query", " ".join(query)] if query else []
    assert gate.build(READ + query) == ("calendar", argv + ["--calendar", CAL] + tail, gate.HOME)
    config.unlink()
    assert gate.build(READ[:2] + query) == ("calendar", argv + tail, gate.HOME)


@pytest.mark.parametrize(("problem", "reason"), [
    ("missing", "missing"), ("link", "unsafe or unreadable"), ("parent-link", "unsafe or unreadable"),
    ("fifo", "unsafe"), ("directory", "unsafe or unreadable"), ("mode", "unsafe"), ("owner", "unsafe"),
    ("broken", "invalid"), ("duplicate", "invalid"), ("invalid-key", "invalid"), ("invalid-value", "invalid"),
    ("invalid-id", "invalid"), ("array", "invalid"),
    ("empty", "invalid"), ("alias-is-id", "invalid"), ("oversized", "invalid")])
def test_untrusted_file_discloses_nothing(config, monkeypatch, problem, reason):
    if problem == "missing":
        config.unlink()
    elif problem == "link":
        config.symlink_to(config.rename(config.with_suffix(".real")))
    elif problem == "parent-link":
        config.parent.symlink_to(config.parent.rename(config.parent.with_suffix(".real")))
    elif problem in {"fifo", "directory"}:
        config.unlink()
        os.mkfifo(config) if problem == "fifo" else config.mkdir()
        config.chmod(0o600)  # Only the file type is wrong.
    elif problem == "mode":
        config.chmod(0o640)
    elif problem == "owner":
        monkeypatch.setattr(os, "geteuid", lambda: config.stat().st_uid + 1)
    else:
        config.write_text({"broken": CAL, "duplicate": '{"blue":"a","blue":"b"}',
                           "invalid-key": json.dumps({"blue": CAL, CAL: "x"}),
                           "invalid-value": json.dumps({"blue": CAL, "other": None}),
                           "invalid-id": json.dumps({"blue": CAL, "other": "--calendar"}),
                           "array": "[]",
                           "empty": "{}",
                           "alias-is-id": json.dumps({"blue": CAL, "amber": "blue"}),
                           # Valid apart from its size: one byte over the 64 KiB limit.
                           "oversized": json.dumps({"blue": CAL}).ljust(65537)}[problem])
    with pytest.raises(gate.Refused) as exc:
        gate.build(READ)
    assert str(exc.value) == f"{reason} calendar config; available: none"
    assert CAL not in str(exc.value) and "blue" not in str(exc.value)


def test_file_at_the_size_limit_is_read(config):
    config.write_text(json.dumps({"blue": CAL}).ljust(65536))
    assert gate.build(READ)[1][-1] == CAL


def test_unknown_alias_is_not_echoed(config, monkeypatch, capsys):
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "calendar 7 --cal unknown@example.invalid")
    assert gate.main() == 2
    error = capsys.readouterr().err
    assert "available: amber, blue" in error
    assert "@" not in error + gate.LOG.read_text()


@pytest.mark.parametrize("tail", [["--cal"], ["--cal", "blue", "--cal", "amber"], ["q", "--cal", "blue"],
                                  ["--cal=blue"], ["q", "--cal=blue"], ["q --cal=blue"], ["--calendar", "blue"],
                                  ["--cal", "blue", "--cal=amber"], ["q", "--CAL=blue"], ["--Cal", "blue"],
                                  ["q", "-cal", "blue"], ["q", "--ca=blue"]])
def test_invalid_selector_never_falls_back(config, tail):
    with pytest.raises(gate.Refused):
        gate.build(READ[:2] + tail)


@pytest.mark.parametrize("command", ["calendar-request", "draft-create", "owner-create", "draft-update", "draft-delete"])
def test_write_cannot_select_calendar(config, command):
    with pytest.raises(gate.Refused):
        gate.build([command, "--text", "event", "--cal", "blue"])
    _, argv, _ = gate.build(["calendar-request", "--text", "event"])
    for write in (argv, gate.cardless_job("calendar-request", argv).argv):
        assert "--calendar" not in write and CAL not in write


@pytest.mark.parametrize("rc", [0, 6])
def test_gate_masks_skill_footer_and_diagnostics(config, monkeypatch, capsys, rc):
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "calendar 7 --cal blue")
    monkeypatch.setattr(gate, "LIVE", gate.HOME)
    script = gate.HOME / "calendar/scripts/calendar_cli.py"
    script.parent.mkdir(parents=True)
    script.write_text("import sys\ncal = sys.argv[sys.argv.index('--calendar') + 1]\n"
                      "print('EVENT id=abc summary=example')\nprint('LISTED n=1 calendar='+cal+' days=7')\n"
                      f"print(cal, file=sys.stderr)\nsys.exit({rc})\n")
    assert gate.main() == rc
    out, err = capsys.readouterr()
    assert CAL not in out + err + gate.LOG.read_text()
    if rc:
        assert not out and err
    else:
        assert "EVENT id=abc" in out and "calendar=blue" in out


def test_only_the_footer_field_is_renamed(config, monkeypatch, capsys):
    """The real skill over a synthetic gws, so a change of its footer format fails here."""
    config.write_text(json.dumps({"blue": "primary"}))
    gws = gate.HOME / "gws"
    title = "primary review calendar=primary days=7"
    items = {"items": [{"id": "primary1", "summary": title, "start": {"date": "2030-01-02"}}]}
    gws.write_text(f"#!/bin/sh\ncat <<'EOF'\n{json.dumps(items)}\nEOF\n")
    gws.chmod(0o700)
    monkeypatch.setattr(gate, "LIVE", Path(__file__).resolve().parents[2] / "skills")
    monkeypatch.setattr(gate, "ENV", {**unit_node.env(), **gate.ENV, "HOME": str(gate.HOME),
                                      "CALENDAR_GWS_BIN": str(gws)})
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "calendar 7 --cal blue")
    assert gate.main() == 0
    assert capsys.readouterr().out == (
        f"EVENT id=primary1 start=2030-01-02 summary={title}\nLISTED n=1 calendar=blue days=7\n")


@pytest.mark.parametrize("output", [
    f"LISTED calendar={CAL}", f"LISTED n=0 calendar={CAL} days=7\n{CAL}", f"LISTED calendar={CAL} days=7",
    f"LISTED n=0 raw={CAL} calendar={CAL} days=7", f"EVENT id=a summary=LISTED n=0 calendar={CAL} days=7"])
def test_unexpected_footer_is_not_printed(config, monkeypatch, capsys, output):
    monkeypatch.setattr(gate, "LIVE", gate.HOME)
    script = gate.HOME / "calendar/scripts/calendar_cli.py"
    script.parent.mkdir(parents=True)
    script.write_text(f"print({output!r})\n")
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "calendar 7 --cal blue")
    assert gate.main() == 1
    out, err = capsys.readouterr()
    assert not out and err == "calendar read failed\n"
