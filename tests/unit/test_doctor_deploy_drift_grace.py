"""배포 중의 순서 차이는 doctor 고장이 아니고, 유예가 지나도 남은 드리프트는 고장이다.

2026-12-16 v2.7.80: 릴리스 트리는 10:15:23Z 에 바뀌고 기관메일 런타임은 10:17:11Z 에 새 판이
됐는데, 그 사이 10:17:00Z doctor 가 mailon-runtime-drift 를 고장으로 열었다. 새 파일로 둔 이유는
기존 드리프트 시험 파일에 케이스를 더하지 않기 위해서다(tests/AGENTS.md 「FS3 정산 레코드」).
"""
from __future__ import annotations

import os
from datetime import UTC, datetime
from pathlib import Path

from automation.doctor.scheduled import DEPLOY_GRACE_SECONDS, observe
from automation.install.checks import Status

_LANDED = datetime(2026, 12, 16, 10, 15, 23, tzinfo=UTC)


def _node(tmp_path: Path) -> tuple[Path, Path]:
    home = tmp_path / "home"
    (home / ".hermes/mailon-runtime").mkdir(parents=True)
    release = tmp_path / "release"
    release.mkdir()
    os.utime(release, (_LANDED.timestamp(), _LANDED.timestamp()))
    return home, release


def _drift(code: int):
    return lambda _argv, _env: (code, "DRIFT mailon-runtime-drift")


def _at(seconds: float) -> datetime:
    return datetime.fromtimestamp(_LANDED.timestamp() + seconds, tz=UTC)


def test_drift_right_after_release_swap_is_not_a_fault(tmp_path: Path) -> None:
    home, release = _node(tmp_path)
    # 10:17:00Z — 97 seconds after the tree swap, before the runtime rebuild finished.
    assert observe(home, release, _drift(1), _at(97)) == ()


def test_drift_that_outlives_the_grace_window_still_fails(tmp_path: Path) -> None:
    home, release = _node(tmp_path)
    checks = observe(home, release, _drift(1), _at(DEPLOY_GRACE_SECONDS))
    assert [(c.name, c.status) for c in checks] == [("mailon-runtime-drift", Status.FAIL)]


def test_unknown_runtime_is_still_reported_during_a_deploy(tmp_path: Path) -> None:
    home, release = _node(tmp_path)
    checks = observe(home, release, _drift(2), _at(97))
    assert [(c.name, c.status) for c in checks] == [("mailon-runtime-drift", Status.WARN)]


def test_release_tree_newer_than_now_is_not_a_grace(tmp_path: Path) -> None:
    home, release = _node(tmp_path)
    checks = observe(home, release, _drift(1), _at(-60))
    assert [(c.name, c.status) for c in checks] == [("mailon-runtime-drift", Status.FAIL)]
