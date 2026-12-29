"""One rest every scheduled job shares when the model company says "limit" or refuses the login.

The digest, the project board and the recordings each asked again at their own next run (2026-12-29 audit N1). Now the
first answer of that kind sets a time in ``~/.config/autophagy/model-rest.json``; until then no job calls. The time
passes by itself, and one answer that works clears the count. A slow or broken connection sets no rest.
Standard library only: every model call imports this, also in a runtime that holds no node configuration.
"""
from __future__ import annotations

import fcntl
import json
import math
import os
import tempfile
import time
from pathlib import Path
from typing import Final

from automation.omo_relay.runner import Kind, kind_of  # noqa: F401 — kind_of: callers use it from here

#: Minutes to rest after the first, second, … limit in a row; a refused login is tried once an hour.
LIMIT_MINUTES: Final = (10, 20, 40, 60)
REFUSED_MINUTES: Final = 60

def _path(home: Path) -> Path:
    return home / ".config/autophagy/model-rest.json"


def _load(home: Path) -> dict[str, object]:
    try:
        state = json.loads(_path(home).read_text(encoding="utf-8"))
        left = state["until"] - time.time()
        # Never longer than the longest rest (a minute for a clock set back): the clock may have been wrong at the time.
        good = (type(state["until"]) in (int, float) and math.isfinite(left) and left <= 60 * REFUSED_MINUTES + 60 and state["kind"] in ("limit", "refused")
                and type(state["count"]) is int and state["count"] > 0)
        return state if good else {}
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return {}


def resting(home: Path) -> str:
    """Why no call may go out now, or ``""``."""
    state = _load(home)
    left = float(str(state.get("until", 0))) - time.time()
    if left <= 0:
        return ""
    why = "refused the login" if state.get("kind") == "refused" else "reported a limit"
    return f"the model company {why}; next call in {int(left // 60) + 1} min (sooner: remove {_path(home)})"


def note(home: Path, kind: Kind) -> None:
    """Best effort: an unwritable file leaves the jobs as they were before this module.

    Jobs that were already under way when the first one heard the same answer do not lengthen the rest."""
    path = _path(home)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = os.open(path.with_suffix(".lock"), os.O_CREAT | os.O_WRONLY, 0o600)
    except OSError:
        return
    try:
        fcntl.flock(lock, fcntl.LOCK_EX)
        state = _load(home)
        same = state.get("kind") == kind
        if resting(home) and (same or state["kind"] == "refused"):  # a limit does not shorten a refusal's rest
            return
        count = (int(str(state["count"])) if same else 0) + 1
        minutes = REFUSED_MINUTES if kind == "refused" else LIMIT_MINUTES[min(count, len(LIMIT_MINUTES)) - 1]
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as handle:  # 0600
            staged = Path(handle.name)
            try:
                json.dump({"kind": kind, "count": count, "until": time.time() + 60 * minutes}, handle)
                handle.flush()
                os.replace(staged, path)
            except OSError:
                staged.unlink(missing_ok=True)
                raise
    except OSError:
        return
    finally:
        os.close(lock)


def clear(home: Path) -> None:
    try:
        _path(home).unlink(missing_ok=True)
    except OSError:
        return
