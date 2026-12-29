"""Act as the Dori account without giving it a hold on the answer, and see which account holds a port."""
from __future__ import annotations

import ctypes
import json
import os
import pwd
import select
import signal
import socket
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Final

from automation.google_gate.token_client import GateError

PR_SET_DUMPABLE: Final = 4
LISTEN: Final = "0A"


def as_user(entry: pwd.struct_passwd, act: Callable[[], object], seconds: float = 90) -> object:
    """Run `act` in a child under that account and return its JSON answer.

    The child is a fork and never starts another program: a program started under the Dori's UID could be traced by the
    Dori, which would then write the answer itself. Killing or stopping the child is a failed check, not an answer."""
    prctl = ctypes.CDLL(None).prctl  # found before the fork, so that it runs right after the change of account
    reader, writer = os.pipe()
    child = os.fork()
    if child == 0:
        code = 1
        try:
            os.close(reader)
            os.setgroups(os.getgrouplist(entry.pw_name, entry.pw_gid))
            os.setgid(entry.pw_gid)
            os.setuid(entry.pw_uid)
            if prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) == 0:
                os.chdir("/")
                with os.fdopen(writer, "wb") as stream:
                    stream.write(json.dumps(act()).encode())
                code = 0
        finally:
            os._exit(code)
    os.close(writer)
    answer, deadline = b"", time.monotonic() + seconds
    try:
        while select.select([reader], [], [], max(0, deadline - time.monotonic()))[0]:
            piece = os.read(reader, 65536)
            if not piece:
                break
            answer += piece
    finally:
        os.close(reader)
        ended, status = os.waitpid(child, os.WNOHANG)
        while not ended and time.monotonic() < deadline:
            time.sleep(0.01)
            ended, status = os.waitpid(child, os.WNOHANG)
        if not ended:  # stopped, or still busy: no answer of it counts
            os.kill(child, signal.SIGKILL)
            _, status = os.waitpid(child, 0)
    if status:
        raise GateError("probe-failed")
    return json.loads(answer)


def readable(entry: pwd.struct_passwd, paths: Sequence[Path]) -> list[Path]:
    """Those of `paths` the account can open. Only a refused permission is a no; any other error fails the probe."""

    def attempt() -> list[str]:
        found = []
        for path in paths:
            try:
                os.close(os.open(path, os.O_RDONLY | os.O_NONBLOCK))
            except PermissionError:
                continue
            found.append(str(path))
        return found

    answer = as_user(entry, attempt)
    assert isinstance(answer, list)
    return [Path(name) for name in answer]


def listener_uid(port: int, table: Path = Path("/proc/net/tcp")) -> int | None:
    for line in table.read_text(encoding="ascii").splitlines():
        cells = line.split()
        if len(cells) > 7 and cells[1] == f"0100007F:{port:04X}" and cells[3] == LISTEN:
            return int(cells[7])
    return None


def peer_uid(connection: socket.socket, seconds: float = 5) -> int | None:
    """The account at the other end of this very connection, as the kernel has it once that side took the connection."""
    server, client = (f"0100007F:{end[1]:04X}" for end in (connection.getpeername(), connection.getsockname()))
    deadline = time.monotonic() + seconds
    while True:
        for cells in map(str.split, Path("/proc/net/tcp").read_text(encoding="ascii").splitlines()):
            if len(cells) > 9 and cells[1] == server and cells[2] == client and cells[9] != "0":
                return int(cells[7])
        if time.monotonic() >= deadline:
            return None
        time.sleep(0.02)


def gate_listens(gate_user: str, ports: Sequence[int], seconds: float = 0) -> bool:
    """Whether the gate's own account holds every port. Any account could take one while the gate is down."""
    uid, deadline = pwd.getpwnam(gate_user).pw_uid, time.monotonic() + seconds
    while not all(listener_uid(port) == uid for port in ports):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.2)
    return True
