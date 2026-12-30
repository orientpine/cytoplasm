"""The watched Drive folder: what to pick up, and what was already handled.

Polling Drive is a **read**, so it needs no approval gate — but two fail-closed
rules keep it honest: an unconfigured folder does nothing at all (never a guess
at which folder the owner meant), and a recording is marked processed only
after the meeting chain succeeded (설계규약 (f)), so a failed tick retries
instead of silently dropping a meeting.

A recording that fails is tried again after 10, 20, 40 and 80 minutes; the fifth failure stops the
quick retries and leaves one try a day (2026-12-29 audit G4: one broken file was downloaded and
transcribed every 5 minutes). Any recording that works makes the waiting ones due at once, because
what kept failing may have been the engine and not the file.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final

import stt_audio

FOLDER_ENV: Final = "SPEECHTOTEXT_DRIVE_FOLDER"
STATE_ENV: Final = "SPEECHTOTEXT_STATE_FILE"
DEFAULT_STATE: Final = "~/.hermes/speechtotext/state.json"
DIR_MODE: Final = 0o700
FILE_MODE: Final = 0o600
#: Minutes to wait after the first, second, … failure of one recording, then once a day.
RETRY_MINUTES: Final = (10, 20, 40, 80)
STOP_AFTER: Final = len(RETRY_MINUTES) + 1
STOPPED_WAIT: Final = timedelta(days=1)
NOTICE_RETRY: Final = timedelta(hours=1)

NO_FOLDER_NOTICE: Final = (
    "감시할 Drive 폴더가 설정되지 않았습니다: SPEECHTOTEXT_DRIVE_FOLDER 에 폴더 경로를 "
    "지정해 주세요. 어떤 폴더인지 추측하지 않고 중단합니다."
)


class DriveScanRefused(Exception):
    """The watcher cannot know what to scan, so it does nothing (fail closed)."""

    def __init__(self, notice: str, exit_code: int) -> None:
        super().__init__(notice)
        self.notice = notice
        self.exit_code = exit_code


@dataclass(frozen=True, slots=True)
class DriveAudio:
    """A recording in the watched folder that has not been ingested yet."""

    file_id: str
    name: str
    #: Drive's own time of the last change: "replace existing file" keeps the id and moves only this.
    modified: str = ""

    @property
    def label(self) -> str:
        return Path(self.name).stem


def folder_parts(env: Mapping[str, str]) -> tuple[str, ...]:
    """Split the configured folder path; refuse when it is unset."""
    raw = (env.get(FOLDER_ENV) or "").strip().strip("/")
    if not raw:
        raise DriveScanRefused(NO_FOLDER_NOTICE, exit_code=4)
    return tuple(part for part in raw.split("/") if part)


def is_audio(name: str) -> bool:
    """True when the Drive file name carries a transcribable audio extension."""
    return Path(name).suffix.lower() in stt_audio.SUPPORTED_SUFFIXES


def state_path(env: Mapping[str, str]) -> Path:
    raw = env.get(STATE_ENV) or DEFAULT_STATE
    if raw.startswith("~"):
        home = env.get("HOME")
        return Path(raw.replace("~", home, 1)) if home else Path(raw).expanduser()
    return Path(raw)


def load_state(path: Path) -> dict[str, dict[str, str]]:
    return _section(path, "processed")


def _section(path: Path, name: str) -> dict:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    section = raw.get(name) if isinstance(raw, dict) else None
    return section if isinstance(section, dict) else {}


def save_state(
    path: Path, processed: Mapping[str, dict[str, str]], failures: Mapping[str, dict[str, object]] | None = None,
) -> None:
    """Write both sections; ``failures`` left out keeps the ones on file."""
    kept = _section(path, "failures") if failures is None else failures
    path.parent.mkdir(mode=DIR_MODE, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(
        "w", encoding="utf-8", dir=path.parent, delete=False
    ) as handle:
        body = {"processed": dict(processed), **({"failures": dict(kept)} if kept else {})}
        json.dump(body, handle, ensure_ascii=False, sort_keys=True)
        staged = Path(handle.name)
    staged.chmod(FILE_MODE)
    os.replace(staged, path)


def pending(
    children: Sequence[Mapping[str, object]], processed: Mapping[str, dict[str, str]]
) -> tuple[DriveAudio, ...]:
    """Audio files in the folder that no successful tick has claimed yet."""
    return tuple(
        DriveAudio(file_id=str(child.get("id", "")), name=str(child.get("name", "")),
                   modified=str(child.get("modifiedTime") or ""))
        for child in children
        if str(child.get("id", "")) and is_audio(str(child.get("name", "")))
        and str(child.get("id", "")) not in processed
    )


def mark_processed(
    path: Path, audio: DriveAudio, *, now: datetime, digest: str
) -> dict[str, dict[str, str]]:
    """Record success — called only after the meeting chain returned 0. The recordings still waiting are due now."""
    processed = load_state(path)
    failures = {key: {**entry, "next": now.isoformat()} for key, entry in _section(path, "failures").items()
                if key != audio.file_id}
    processed[audio.file_id] = {
        "name": audio.name,
        "sha256": digest,
        "at": now.isoformat(timespec="seconds"),
    }
    save_state(path, processed, failures)
    return processed


def waiting(path: Path, audio: DriveAudio, now: datetime) -> bool:
    """Whether this recording failed and its next try is not due yet; one replaced since then is due at once."""
    entry = _failure(path, audio)
    try:
        return bool(entry) and now < datetime.fromisoformat(str(entry["next"]))
    except (KeyError, ValueError):
        return False


def _failure(path: Path, audio: DriveAudio) -> dict[str, object]:
    entry = _section(path, "failures").get(audio.file_id)
    return entry if isinstance(entry, dict) and entry.get("modified") == audio.modified else {}


def attempts(path: Path, audio: DriveAudio) -> int:
    """How many tries of this recording did not end well."""
    return int(str(_failure(path, audio).get("count", 0)))


def begin(path: Path, audio: DriveAudio, *, now: datetime, windows: int = 0) -> None:
    """Count the try before it starts: the timer kills a run after an hour, and a killed run can note nothing.

    ``windows``: the finished pieces of transcription on disk now, so ``settle_cut`` can tell a slow run from a stuck one."""
    entry = _failure(path, audio)
    _write_failure(path, audio, attempts(path, audio) + 1, now, told=bool(entry.get("told")), running=windows)


def settle_cut(path: Path, audio: DriveAudio, *, now: datetime, windows: int) -> None:
    """A run that was cut off after it finished more pieces did not fail: a very long recording takes several runs."""
    entry = _failure(path, audio)
    before = entry.get("running")
    if type(before) is not int:
        return
    if windows <= before:
        mark_failed(path, audio, now=now)
        return
    failures = _section(path, "failures")
    if attempts(path, audio) > 1:
        failures[audio.file_id] = {"name": audio.name, "modified": audio.modified, "count": attempts(path, audio) - 1,
                                   "next": now.isoformat(), "told": bool(entry.get("told"))}
    else:
        del failures[audio.file_id]
    save_state(path, load_state(path), failures)


def mark_failed(path: Path, audio: DriveAudio, *, now: datetime) -> None:
    """The try that ``begin`` counted failed at ``now``: the wait runs from here."""
    _write_failure(path, audio, attempts(path, audio), now, told=bool(_failure(path, audio).get("told")))


def _write_failure(
    path: Path, audio: DriveAudio, count: int, now: datetime, *, told: bool, running: int | None = None,
) -> None:
    wait = STOPPED_WAIT if count >= STOP_AFTER else timedelta(minutes=RETRY_MINUTES[count - 1])
    entry = {"name": audio.name, "modified": audio.modified, "count": count, "next": (now + wait).isoformat(), "told": told,
             **({} if running is None else {"running": running})}
    save_state(path, load_state(path), {**_section(path, "failures"), audio.file_id: entry})


def untold(path: Path, audio: DriveAudio, now: datetime) -> bool:
    """Whether the owner still has to hear that this recording's quick tries ended, and may be told now."""
    entry = _failure(path, audio)
    if attempts(path, audio) < STOP_AFTER or entry.get("told"):
        return False
    try:
        return now >= datetime.fromisoformat(str(entry.get("notice_next") or now.isoformat()))
    except (TypeError, ValueError):
        return True


def mark_told(path: Path, audio: DriveAudio, *, now: datetime, sent: bool) -> None:
    """Remember the notice; one that did not go out is tried again in an hour, not at every tick."""
    failures = _section(path, "failures")
    said = {"told": True} if sent else {"notice_next": (now + NOTICE_RETRY).isoformat()}
    save_state(path, load_state(path), {**failures, audio.file_id: {**failures[audio.file_id], **said}})


def forget_removed(path: Path, listed: frozenset[str]) -> None:
    """Drop the failures of recordings that are no longer in the folder."""
    failures = _section(path, "failures")
    kept = {key: entry for key, entry in failures.items() if key in listed}
    if kept != failures:
        save_state(path, load_state(path), kept)
