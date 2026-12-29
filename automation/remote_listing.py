"""One look at a remote per reconciler tick: a git runner that answers a repeated ``ls-remote`` from the first one.

The two-minute tick asked GitHub for the same refs up to five times, about 3,000 a day (2026-12-29 audit B4): once for
the signed release, once for the stale-key check, once for the tip of main and once or twice for the mirror. Only a
listing that succeeded is kept, only for this object's life, and only refs the first question covered are answered
from it. Fetching and verifying a tag always goes to the remote, and so does the root helper, which resolves the
target again by itself before anything is installed.
"""
from __future__ import annotations

import subprocess
from fnmatch import fnmatchcase
from typing import Any

from automation.git_tag_signature import HEAD_REF, GitRunner


class RemoteListing:
    def __init__(self, runner: GitRunner | None = None) -> None:
        self._runner = runner or (lambda args, **options: subprocess.run(args, check=False, **options))
        self._seen: dict[tuple[str, ...], tuple[tuple[str, ...], str]] = {}

    def forget(self) -> None:
        """A new tick looks again."""
        self._seen.clear()

    def __call__(self, args: list[str], **options: Any) -> subprocess.CompletedProcess[str]:
        if "ls-remote" not in args:
            return self._runner(args, **options)
        end = args.index("ls-remote") + 2  # git -C <mirror> ls-remote <remote> | <refs…>
        where, refs = tuple(args[:end]), tuple(args[end:])
        covered, listing = self._seen.get(where, ((), ""))
        if refs and set(refs) <= set(covered):
            lines = [line for line in listing.splitlines(keepends=True)
                     if any(fnmatchcase(line.split("\t", 1)[-1].strip(), ref) for ref in refs)]
            return subprocess.CompletedProcess(args, 0, "".join(lines), "")
        answer = self._runner(args, **options)
        if answer.returncode == 0:
            self._seen[where] = (refs, answer.stdout)
        return answer

    def main_sha(self) -> str:
        """The tip of main this tick already saw, or ``""``."""
        for _covered, listing in self._seen.values():
            for line in listing.splitlines():
                sha, _, ref = line.partition("\t")
                if ref.strip() == HEAD_REF:
                    return sha
        return ""
