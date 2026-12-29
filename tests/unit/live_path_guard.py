"""Stop a unit test at the spot where it would change the developer's own host.

2026-12-29: a new test called an installer step whose paths had real defaults, on a host that runs the same service.
It tried to delete a file under /etc and, had there been one, would have deleted another under /opt. Nothing was lost,
by luck. The suite runs on such hosts by design, so a write there now fails the test before it happens.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Final

LIVE_ROOTS: Final = ("/etc", "/opt", "/var/lib")
_WRITE_FLAGS: Final = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND
#: Where the running Python lives, for a runner that keeps it under /opt: it writes its own bytecode there.
_PYTHON: Final = tuple({os.path.realpath(prefix) for prefix in (sys.prefix, sys.base_prefix)} - {"/", "/usr"})
#: Audit events that change a path: (argument with the path, argument with its folder descriptor, follows a last link).
_CHANGES: Final[dict[str, tuple[tuple[int, int | None, bool], ...]]] = {
    "os.remove": ((0, 1, False),), "os.rmdir": ((0, 1, False),), "os.mkdir": ((0, 2, False),),
    "os.chmod": ((0, 2, True),), "os.chown": ((0, 3, True),), "os.truncate": ((0, None, True),),
    "os.utime": ((0, 3, True),), "os.rename": ((0, 2, False), (1, 3, False)), "os.link": ((1, 3, False),),
    "os.symlink": ((1, 2, False),), "shutil.rmtree": ((0, 1, False),), "shutil.move": ((0, None, False), (1, None, True)),
}
_FILE_TOOLS: Final = {"install", "rm", "mv", "cp", "ln", "chmod", "chown", "tee", "mkdir", "rmdir", "touch", "truncate"}
_ACCOUNT_TOOLS: Final = {"useradd", "userdel", "usermod", "groupadd", "groupdel", "loginctl"}
_SERVICE_VERBS: Final = {"start", "stop", "restart", "reload", "enable", "disable", "mask", "unmask", "daemon-reload"}


class LivePathWrite(AssertionError):
    """A unit test reached for the host itself. Give the code under test a folder of the test's own."""


def is_live(path: object, folder: object = None, follow: bool = True) -> bool:
    """Whether a change to `path` lands in a live folder, whatever links or folder descriptor lead there."""
    if isinstance(path, int):
        path = f"/proc/self/fd/{path}"
    if isinstance(path, bytes):
        path = os.fsdecode(path)
    if not isinstance(path, (str, os.PathLike)):
        return False
    full = os.fspath(path)
    if isinstance(folder, int) and folder >= 0 and not os.path.isabs(full):
        full = os.path.join(os.readlink(f"/proc/self/fd/{folder}"), full)
    # Links first, ".." after: that is the order the kernel walks a path in, and abspath() would do it the other way.
    folder_name, name = os.path.split(full.rstrip("/") or "/")
    if follow or name in {"", ".", ".."}:
        real = os.path.realpath(full)
    else:
        real = os.path.join(os.path.realpath(folder_name), name)

    def under(roots: tuple[str, ...]) -> bool:
        return any(real == root or real.startswith(root + "/") for root in roots)

    return under((*LIVE_ROOTS, *map(os.path.realpath, LIVE_ROOTS))) and not under(_PYTHON)


def _nft_only_reads(words: list[str]) -> bool:
    """A dry run, or a plain listing: judged by the command's own verb, since "list" may also be a file's name."""
    if words[:1] in (["-c"], ["--check"]):
        return True
    while words and words[0] in {"-n", "-nn", "-a", "-j", "-s"}:
        words = words[1:]
    return words[:1] == ["list"] and not any(";" in word or "\n" in word for word in words)


def changes_host(argv: object, env: object) -> bool:
    """Whether this child program is a system tool about to change the host; a test's own fake on PATH is not one."""
    if not isinstance(argv, (list, tuple)) or not argv:
        return False
    words = [os.fsdecode(word) for word in argv if isinstance(word, (str, bytes, os.PathLike))]
    name = Path(words[0]).name
    tool = shutil.which(words[0], path=(env or os.environ).get("PATH") if isinstance(env, dict) or env is None else None)
    if tool is None or not tool.startswith(("/usr/", "/bin/", "/sbin/")):
        return False
    return (name in _FILE_TOOLS and any(is_live(word) for word in words[1:] if word.startswith("/"))
            or name in _ACCOUNT_TOOLS
            or name == "nft" and not _nft_only_reads(words[1:])
            or name == "systemctl" and "--user" not in words and bool(_SERVICE_VERBS & set(words[1:])))


def _watch(event: str, arguments: tuple[object, ...]) -> None:
    if event == "open":
        path, _mode, flags = arguments
        hit = isinstance(flags, int) and flags & _WRITE_FLAGS and is_live(path)
    elif event in _CHANGES:
        hit = any(is_live(arguments[path], None if folder is None or folder >= len(arguments) else arguments[folder], follow)
                  for path, folder, follow in _CHANGES[event])
    elif event == "subprocess.Popen":
        hit = changes_host(arguments[1], arguments[3])
    else:
        return
    if hit:
        raise LivePathWrite(f"UNIT-TEST-LIVE-PATH-BLOCKED {event} {arguments[:2]!r}")


def install() -> None:
    sys.addaudithook(_watch)
    real_open = os.open

    def guarded_open(path: object, flags: int, mode: int = 0o777, *, dir_fd: int | None = None) -> int:
        # The audit event of an open does not carry the folder descriptor, so this one is judged here.
        if dir_fd is not None and flags & _WRITE_FLAGS and is_live(path, dir_fd):
            raise LivePathWrite(f"UNIT-TEST-LIVE-PATH-BLOCKED open {path!r}")
        return real_open(path, flags, mode, dir_fd=dir_fd)

    os.open = guarded_open
