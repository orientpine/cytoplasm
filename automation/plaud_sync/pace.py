"""When to ask Plaud again after something failed; kept beside the sync state in ``pace.json``.

A list read that fails is tried after 30 minutes, then 1, 2 and 4 hours (it used to leave no time behind, so the
10-minute tick asked again at once: more often than when all was well). A login Plaud refuses twice in a row is
told once and tried once an hour. A recording whose text could not be sorted into fields waits by itself in the same steps, and after
five failures once a day; any recording that is sorted makes the waiting ones due at once, since what failed may have
been the model. Everything here ends by itself: the next read that works clears it (2026-12-29 audit P1).
"""
from __future__ import annotations

import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

from .mcp_transport import PlaudMcpError
from .model import canonical_recording_id

STEPS: Final = (timedelta(minutes=30), timedelta(hours=1), timedelta(hours=2), timedelta(hours=4))
REFUSED_WAIT: Final = timedelta(hours=1)
RECORDING_STOP_AFTER: Final = 5
RECORDING_STOPPED_WAIT: Final = timedelta(days=1)
#: A stopped recording is tried daily, so one that has not failed for this long is gone (deleted, too old, given up).
RECORDING_GONE_AFTER: Final = timedelta(days=3)
#: What the pinned Plaud MCP server and an HTTP refusal say when the login is gone.
_REFUSED: Final = re.compile(r"not authenticated|unauthori[sz]ed|forbidden|invalid token|token expired|\b40[13]\b", re.IGNORECASE)



@dataclass(frozen=True, slots=True)
class Notice:
    """What the owner is told once: what happened and goes on by itself, and what he can do (``""``: nothing)."""

    subject: str
    fact: str
    owner: str = ""


LOGIN_REFUSED: Final = Notice(
    "Plaud 로그인 거절", "Plaud가 로그인을 거절해 새 녹음을 가져오지 못하고 있어요. "
    "Plaud에 다시 로그인하면 한 시간 안에 밀린 녹음까지 이어서 가져와요.", "Plaud에 다시 로그인해 주세요.")
Notify = Callable[[Notice], bool]


def unsorted(recordings: int) -> Notice:
    return Notice(
        "Plaud 녹음 정리 멈춤",
        f"Plaud 녹음 {recordings}개의 내용 정리가 {RECORDING_STOP_AFTER}번 이어서 실패해 자주 다시 하는 것을 멈췄어요. "
        "다른 녹음이 정리되면 바로, 아니면 하루에 한 번 다시 해요.")


@dataclass
class Pace:
    """Not frozen on purpose: one tick loads it, notes what happened and saves it."""

    path: Path
    failures: int = 0
    until: str = ""
    why: str = ""  # "login", "plaud" (no answer) or "local" (our own error after a good read)
    login_told: bool = False
    sort_told: bool = False  # the present trouble with sorting was told; the next recording that is sorted ends it
    recordings: dict[str, dict[str, object]] = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> Pace:
        """A missing or unreadable file means nothing failed: the usual poll decides."""
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            pace = cls(path, int(raw["failures"]), str(raw["until"]), str(raw["why"]),
                       bool(raw["login_told"]), bool(raw.get("sort_told")), dict(raw["recordings"]))
            for until in (*filter(None, [pace.until]), *(str(entry[at]) for entry in pace.recordings.values() for at in ("until", "failed"))):
                if datetime.fromisoformat(until).tzinfo is None:
                    raise ValueError(until)
            if any(type(entry["count"]) is not int for entry in pace.recordings.values()):
                raise ValueError("count")
            return pace
        except (OSError, ValueError, KeyError, TypeError):
            return cls(path)

    def save(self) -> None:
        """Best effort: a file that cannot be written must not keep the tick from its approvals."""
        try:
            self._write()
        except OSError as error:
            print(f"plaud-sync: pace.json not saved: {type(error).__name__}", file=sys.stderr)

    def _write(self) -> None:
        body = {key: value for key, value in asdict(self).items() if key != "path"}
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=self.path.parent, delete=False) as handle:
            staged = Path(handle.name)  # 0600
            try:
                json.dump(body, handle, ensure_ascii=False)
                handle.flush()
                os.replace(staged, self.path)
            except OSError:
                staged.unlink(missing_ok=True)
                raise

    def waiting(self, now: datetime) -> bool:
        return bool(self.until) and now < datetime.fromisoformat(self.until)

    def plaud_waiting(self, now: datetime) -> bool:
        """Plaud refused or did not answer and the next try is not due: nothing else should ask it either."""
        return self.why in ("login", "plaud") and self.waiting(now)

    def local_failed(self, now: datetime) -> None:
        """Our own error after Plaud answered: the usual pace, and no more often."""
        self.read_worked()
        self.why, self.until = "local", (now + STEPS[0]).isoformat()

    def read_failed(self, error: Exception, now: datetime, notify: Notify) -> None:
        said = str(error).partition("; stderr:")[0]  # the rest is the program's own log: npm's "403" is not Plaud's
        again = self.why == "login"
        self.why = "login" if isinstance(error, PlaudMcpError) and _REFUSED.search(said) else "plaud"
        if self.why == "login":
            # The program also says "Not authenticated" when the network fails while it renews the token
            # (@plaud-ai/mcp 0.3.10, getAccessToken), so the owner is told only when the next try hears it again.
            self.until = (now + (REFUSED_WAIT if again else STEPS[0])).isoformat()
            self.login_told = self.login_told or again and notify(LOGIN_REFUSED)
        else:
            self.failures += 1
            self.until = (now + STEPS[min(self.failures, len(STEPS)) - 1]).isoformat()
        print(f"plaud-sync: next read not before {self.until}", file=sys.stderr)

    def read_worked(self) -> None:
        self.failures, self.until, self.why, self.login_told = 0, "", "", False

    def forget(self, recording_id: str) -> None:
        """Somebody asked for this recording again: it is due now, with a clean count."""
        if self.recordings.pop(canonical_recording_id(recording_id), None) is not None:
            self.save()

    def held_recordings(self, now: datetime) -> frozenset[str]:
        """Recordings to leave out of this read, so neither Plaud nor the model is asked about them."""
        return frozenset(key for key, entry in self.recordings.items()
                         if now < datetime.fromisoformat(str(entry["until"])))

    def sorted_out(
        self, *, sorted_: Iterable[str], failed: Iterable[str], now: datetime, notify: Notify,
    ) -> None:
        """Note which recordings failed in this read, and forget the ones that were sorted; one whose text could not
        be fetched is neither and keeps its count."""
        done = frozenset(map(canonical_recording_id, sorted_))
        kept = {key: _released(entry, now) if done else entry for key, entry in self.recordings.items()
                if key not in done and now - datetime.fromisoformat(str(entry["failed"])) < RECORDING_GONE_AFTER}
        self.sort_told = self.sort_told and not done
        untold: list[str] = []
        for key in dict.fromkeys(map(canonical_recording_id, failed)):
            if key in done:
                continue
            entry = self.recordings.get(key, {})
            count = int(str(entry.get("count", 0))) + 1
            stopped = count >= RECORDING_STOP_AFTER
            wait = RECORDING_STOPPED_WAIT if stopped else STEPS[count - 1]
            kept[key] = {"count": count, "failed": now.isoformat(), "until": (now + wait).isoformat(),
                         "told": bool(entry.get("told")), "released": bool(entry.get("released"))}
            if stopped and not entry.get("told"):
                untold.append(key)
        # One notice for one trouble: until a recording is sorted again, a further one that stops is part of it.
        if untold and (self.sort_told or notify(unsorted(len(untold)))):
            self.sort_told = True
            for key in untold:
                kept[key]["told"] = True
        self.sort_told = self.sort_told and any(entry.get("told") for entry in kept.values())
        self.recordings = kept


def _released(entry: dict[str, object], now: datetime) -> dict[str, object]:
    """The model just sorted another recording, so this one is due now; a stopped one only once, or it would take
    every second turn from the recordings behind it."""
    stopped = int(str(entry["count"])) >= RECORDING_STOP_AFTER
    if stopped and entry.get("released"):
        return entry
    return {**entry, "until": now.isoformat(), "released": stopped}
