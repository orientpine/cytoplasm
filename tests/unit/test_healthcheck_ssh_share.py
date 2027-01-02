"""한 sweep 은 대상마다 로그인 한 번만 하고, 공유 연결의 고장을 서비스 고장으로 옮기지 않는다.

진짜 `ssh` 와 임시 `sshd -i`(ProxyCommand, 포트 없음)로 돌리고 로그인 수는 sshd 로그에서 센다.
가짜 ssh 로는 연결 공유도, 강제명령이 세션마다 걸리는지도 볼 수 없다. 키는 프로덕션과 같은 꼴로
`command=` 에 묶는다. 노드도 네트워크도 실제 티켓도 없다.
"""

from __future__ import annotations

import os
import select
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final

import pytest

_HEALTHCHECK: Final = Path(__file__).resolve().parents[2] / "automation" / "healthcheck.sh"
_SSHD: Final = shutil.which("sshd", path="/usr/sbin:/usr/local/sbin:/sbin")
_SSH: Final = shutil.which("ssh")

pytestmark = [
    pytest.mark.skipif(_SSHD is None or _SSH is None, reason="openssh server/client not installed"),
    pytest.mark.skipif(os.geteuid() == 0, reason="a root sshd needs the host's privsep directory"),
]

#: 허용 목록 래퍼의 대역. `$PPID` 는 이 세션을 받은 sshd 이므로 죽이면 연결이 끊긴다.
_FORCED_COMMAND: Final = r"""#!/usr/bin/env bash
printf '%s\n' "$SSH_ORIGINAL_COMMAND" >> "$(dirname "$0")/commands.log"
case "$SSH_ORIGINAL_COMMAND" in
  healthy*) echo active ;;
  broken) echo inactive; exit 3 ;;
  cut-once) mkdir "$(dirname "$0")/cut" 2>/dev/null && kill -9 "$PPID"; echo active ;;
  hang) exec sleep 300 ;;
  *systemctl*is-active*)
    if [[ -p "$(dirname "$0")/reached" ]]; then echo > "$(dirname "$0")/reached"; exec sleep 300; fi
    echo inactive; exit 3 ;;
  *) echo denied >&2; exit 126 ;;
esac
"""


@dataclass(frozen=True, slots=True)
class Node:
    """임시 sshd 하나와 거기로 가는 `ssh`."""

    root: Path
    env: dict[str, str]

    def logins(self) -> int:
        log = self.root / "sshd.log"
        return log.read_text(encoding="utf-8").count("Accepted publickey") if log.exists() else 0

    def commands(self) -> list[str]:
        return (self.root / "commands.log").read_text(encoding="utf-8").splitlines()

    def shorten_timeouts(self) -> None:
        """`timeout` 의 대역: 제한 시간만 줄이고(45→3, 5→1) 나머지는 진짜 `timeout` 이 한다."""
        stub = self.root / "bin" / "timeout"
        _ = stub.write_text(
            '#!/usr/bin/env bash\ncase "$1" in 45) limit=3 ;; 5) limit=1 ;; *) limit="$1" ;; esac\n'
            f'shift\nexec {shutil.which("timeout")} "$limit" "$@"\n',
            encoding="utf-8",
        )
        stub.chmod(0o755)

    def probes(self, body: str) -> list[str]:
        """공유를 연 sweep 안에서 `body` 를 돌린다. `probe <명령>` 은 `<rc>:<응답>` 한 줄을 낸다."""
        script = "\n".join((
            f"source '{_HEALTHCHECK}'",
            "set +e",
            'probe() { local out rc; out="$(capture_on_node node "$1")"; rc=$?; echo "$rc:$out"; }',
            'masters() { pgrep -f "^ssh: $HEALTHCHECK_SSH_SHARE_DIR/"; }',
            "healthcheck_ssh_share_open",
            body,
            "healthcheck_ssh_share_close",
        ))
        result = subprocess.run(
            ("bash", "-c", script), capture_output=True, text=True, check=False, env=self.env, timeout=120
        )
        assert result.returncode == 0, result.stdout + result.stderr
        return result.stdout.splitlines()


@pytest.fixture
def node(tmp_path: Path) -> Iterator[Node]:
    for name in ("host", "client"):
        _ = subprocess.run(
            ("ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(tmp_path / name)), check=True
        )
    forced = tmp_path / "forced"
    _ = forced.write_text(_FORCED_COMMAND, encoding="utf-8")
    forced.chmod(0o755)
    public = (tmp_path / "client.pub").read_text(encoding="utf-8")
    _ = (tmp_path / "authorized_keys").write_text(f'command="{forced}",restrict {public}', encoding="utf-8")
    _ = (tmp_path / "known_hosts").write_text(
        f"node {(tmp_path / 'host.pub').read_text(encoding='utf-8')}", encoding="utf-8"
    )
    _ = (tmp_path / "sshd_config").write_text(
        f"HostKey {tmp_path}/host\nAuthorizedKeysFile {tmp_path}/authorized_keys\n"
        "StrictModes no\nUsePAM no\nPidFile none\nLogLevel VERBOSE\n",
        encoding="utf-8",
    )
    _ = (tmp_path / "ssh_config").write_text(
        f"Host *\n  HostKeyAlias node\n  UserKnownHostsFile {tmp_path}/known_hosts\n"
        f"  ProxyCommand {_SSHD} -i -f {tmp_path}/sshd_config -E {tmp_path}/sshd.log\n",
        encoding="utf-8",
    )
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    wrapper = fake_bin / "ssh"
    _ = wrapper.write_text(f'#!/usr/bin/env bash\nexec {_SSH} -F {tmp_path}/ssh_config "$@"\n', encoding="utf-8")
    wrapper.chmod(0o755)
    # tmp_path 는 unix 소켓 경로 한도(107자)를 넘으므로 짧은 전용 폴더를 쓴다.
    sockets = Path(tempfile.mkdtemp(prefix="hc-", dir="/tmp"))
    yield Node(tmp_path, {
        **os.environ,
        "HOME": str(tmp_path / "home"),
        "PATH": f"{fake_bin}{os.pathsep}{os.environ['PATH']}",
        "TMPDIR": str(sockets),
        "HEALTHCHECK_LOG_DIR": str(tmp_path / "logs"),
        "HEALTHCHECK_LOCK_FILE": str(tmp_path / "healthcheck.lock"),
        "HEALTHCHECK_NOTIFY_ENV": "/dev/null",
        "HEALTHCHECK_NO_REPAIR": "1",
        "HEALTHCHECK_SSH_IDENTITY": str(tmp_path / "client"),
        "HEALTHCHECK_SSH_USER": "",
    })
    shutil.rmtree(sockets)


def test_a_sweep_logs_in_once_and_leaves_no_connection_behind(node: Node) -> None:
    """main 배선: roster 조회 + 합성 체크가 로그인 하나를 나눠 쓰고, 끝나면 흔적이 없다."""
    sweep = subprocess.run(
        ("bash", str(_HEALTHCHECK), "--synthetic-failure"),
        capture_output=True, text=True, check=False, env=node.env, timeout=120,
    )

    assert sweep.returncode == 1, sweep.stdout + sweep.stderr
    assert "FAIL synthetic nonexistent ops unit" in sweep.stdout
    assert len(node.commands()) == 2
    assert node.logins() == 1
    assert list(Path(node.env["TMPDIR"]).iterdir()) == []


def test_a_terminated_sweep_closes_its_connection(node: Node) -> None:
    """확인 도중 SIGTERM 으로 끝나도 연결과 소켓 폴더를 남기지 않는다."""
    os.mkfifo(node.root / "reached")
    reached = os.open(node.root / "reached", os.O_RDWR)
    sweep = subprocess.Popen(
        ("bash", str(_HEALTHCHECK), "--synthetic-failure"),
        env=node.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
    )
    try:
        assert select.select([reached], [], [], 60)[0], "the sweep never reached its check"
        assert list(Path(node.env["TMPDIR"]).glob("healthcheck-ssh.*/*"))
        sweep.terminate()
        _ = sweep.wait(timeout=60)
    finally:
        sweep.kill()
        os.close(reached)

    assert list(Path(node.env["TMPDIR"]).iterdir()) == []


def test_each_shared_session_is_judged_on_its_own(node: Node) -> None:
    """강제명령은 연결이 아니라 세션마다 걸린다 — 거부·실패·정상이 서로 섞이지 않는다."""
    lines = node.probes("probe healthy-1; probe forbidden; probe broken; probe healthy-2")

    assert lines == ["0:active", "126:", "3:", "0:active"]
    assert node.commands() == ["healthy-1", "forbidden", "broken", "healthy-2"]
    assert node.logins() == 1


@pytest.mark.parametrize(
    ("cut", "logins"),
    # 쉬는 동안 죽으면 ssh 가 연결을 다시 열어 계속 나눠 쓰고, 명령 도중이면 그 뒤로 하나씩 로그인한다.
    (("kill -9 $(masters); probe healthy-2", 2), ("probe cut-once", 4)),
    ids=("idle", "mid-command"),
)
def test_a_connection_that_dies_is_not_reported_as_a_service_failure(node: Node, cut: str, logins: int) -> None:
    """앞 연결이 쉬는 동안이나 명령 도중에 죽어도 뒤 확인은 서비스의 실제 상태를 말한다."""
    lines = node.probes(f"probe healthy-1; {cut}; probe healthy-3; probe broken")

    assert lines == ["0:active", "0:active", "0:active", "3:"]
    assert node.logins() == logins


def test_a_slow_command_fails_alone(node: Node) -> None:
    """시간을 넘긴 명령은 실패로 남고, 다음 확인은 새 연결로 정상 판정된다."""
    node.shorten_timeouts()

    assert node.probes("probe healthy-1; probe hang; probe healthy-2; probe healthy-3") == [
        "0:active", "124:", "0:active", "0:active",
    ]
    assert node.commands().count("hang") == 1
    assert node.logins() == 2


def test_a_stuck_local_connection_is_not_reported_as_a_slow_service(node: Node) -> None:
    """이쪽의 공유 연결 프로세스가 멈추면 같은 확인을 따로 로그인해 판정한다."""
    node.shorten_timeouts()

    lines = node.probes("probe healthy-1; stuck=$(masters); kill -STOP $stuck; probe healthy-2; probe broken; kill -9 $stuck")

    assert lines == ["0:active", "0:active", "3:"]
    assert node.logins() == 3


def test_a_real_outage_still_fails_every_later_check(node: Node) -> None:
    """노드가 정말 사라지면 공유 연결이 그것을 가리지 않는다."""
    lines = node.probes(
        f"probe healthy-1; rm '{node.root}/authorized_keys'; kill -9 $(masters); probe healthy-2; probe healthy-3"
    )

    assert [line.split(":")[0] for line in lines] == ["0", "255", "255"]


def test_overlapping_runs_keep_separate_connections(node: Node) -> None:
    """한쪽이 끝나며 연결을 닫아도 다른 쪽의 공유 연결은 그대로 쓰인다."""
    lines = node.probes(
        "probe healthy-1\n"
        "( healthcheck_ssh_share_open; probe healthy-2; healthcheck_ssh_share_close )\n"
        "probe healthy-3"
    )

    assert lines == ["0:active"] * 3
    assert node.logins() == 2


@pytest.mark.parametrize("make", (False, True), ids=("missing", "path-too-long"))
def test_an_unusable_socket_directory_falls_back_to_one_login_per_check(node: Node, make: bool) -> None:
    """소켓을 둘 곳이 없으면 확인을 거르지 않고 예전처럼 하나씩 로그인한다."""
    folder = node.root / ("x" * 80)
    if make:
        folder.mkdir()
    node.env["TMPDIR"] = str(folder)

    assert node.probes("probe healthy-1; probe healthy-2") == ["0:active", "0:active"]
    assert node.logins() == 2
