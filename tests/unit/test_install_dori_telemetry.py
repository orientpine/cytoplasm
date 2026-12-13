"""The dori installer turns the upstream core's usage counts off for the whole account (owner Q19, 2026-12-13).

Apart from test_install_dori.py: these drive telemetry_off on its own, with a recording capture, on each platform.
"""
from __future__ import annotations

from pathlib import Path

from automation.install import dori


class _Capture:
    def __init__(self, code: int = 0) -> None:
        self.code = code
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv: tuple[str, ...]) -> tuple[int, str]:
        self.calls.append(argv)
        return self.code, ""


def test_linux_writes_environment_d_and_tells_the_running_user_manager(tmp_path: Path) -> None:
    capture = _Capture()

    line = dori.telemetry_off(tmp_path, False, capture)

    conf = tmp_path / ".config" / "environment.d" / "90-dori-telemetry-off.conf"
    lines = conf.read_text(encoding="utf-8").splitlines()
    assert [x for x in lines if not x.startswith("#")] == ["DORI_TELEMETRY=0", "DO_NOT_TRACK=1"]
    assert capture.calls == [("systemctl", "--user", "set-environment", "DORI_TELEMETRY=0", "DO_NOT_TRACK=1")]
    assert line == f"DORI-TELEMETRY-OFF {conf} new, user manager DORI_TELEMETRY=0 DO_NOT_TRACK=1"


def test_an_existing_file_keeps_its_bytes(tmp_path: Path) -> None:
    conf = tmp_path / ".config" / "environment.d" / "90-dori-telemetry-off.conf"
    conf.parent.mkdir(parents=True)
    _ = conf.write_text("DORI_TELEMETRY=0\n# mine\n", encoding="utf-8")

    line = dori.telemetry_off(tmp_path, False, _Capture())

    assert conf.read_text(encoding="utf-8") == "DORI_TELEMETRY=0\n# mine\n"
    assert f"{conf} kept" in line


def test_without_a_user_manager_the_shell_profile_is_named(tmp_path: Path) -> None:
    line = dori.telemetry_off(tmp_path, False, _Capture(code=1))

    assert "no user manager: add `export DORI_TELEMETRY=0 DO_NOT_TRACK=1` to your shell profile" in line


def test_windows_sets_the_user_environment_and_writes_no_file(tmp_path: Path) -> None:
    capture = _Capture()

    line = dori.telemetry_off(tmp_path, True, capture)

    assert capture.calls == [("setx", "DORI_TELEMETRY", "0"), ("setx", "DO_NOT_TRACK", "1")]
    assert not (tmp_path / ".config").exists()
    assert line == "DORI-TELEMETRY-OFF user environment DORI_TELEMETRY=0 DO_NOT_TRACK=1"
