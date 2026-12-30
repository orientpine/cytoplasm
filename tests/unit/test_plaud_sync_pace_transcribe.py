"""With local transcription (the default) the model sorts in the transcription step; it slows down there too (audit P1)."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from automation.plaud_sync import transcribe_live, transcribe_live_effects
from automation.plaud_sync.lifelog_extract import LifelogExtractError
from automation.plaud_sync.lifelog_model import ExtractionSkipped
from automation.plaud_sync.pace import unsorted
from automation.plaud_sync.store import load_state
from automation.plaud_sync.transcribe_model import LocalTranscript
from tests.unit.test_plaud_sync_transcribe_live import _RECORD, _SOURCE, _env, _state_dir

NOW = datetime(2026, 12, 29, tzinfo=UTC)


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Two recordings waiting for transcription, a made-up Plaud and engine, and a model that fails on ``bad``."""
    bad, calls, sorted_, told, clock = {"rec-001"}, [], [], [], [NOW]
    records = [replace(_RECORD, recording_id=key, transcribe_attempts=0) for key in ("rec-001", "rec-002")]
    state_dir = _state_dir(tmp_path, *records)

    class Effects(transcribe_live.LiveEffects):
        def draft_body(self, _recording_id):
            return "draft"

        def fetch_source(self, recording_id):
            calls.append(recording_id)
            return replace(_SOURCE, recording_id=recording_id)

        def fetch_summary(self, _recording_id):
            return "summary"

    def extractor(*_args, **_kwargs):
        def sort(recording):
            sorted_.append(recording.id)
            if recording.id in bad:
                raise LifelogExtractError("the model said no")
            return ExtractionSkipped("made up")
        return sort

    monkeypatch.setattr(transcribe_live, "LiveEffects", Effects)
    monkeypatch.setattr(transcribe_live_effects, "build_extractor", extractor)
    monkeypatch.setattr("automation.plaud_sync.transcribe._local_transcript", lambda source, _record, _effects: (
        LocalTranscript("[00:00:01] 화자1\n안녕하세요.", "", "[00:00:01] 화자1\n안녕하세요.", "local:made-up"),
        tmp_path / f"{source.recording_id}.mp3"))

    def run(hours: float) -> None:
        for _ in range(int(hours * 6)):
            transcribe_live.run_transcribe_step(
                state_dir=state_dir, lock_path=state_dir / "watch.lock", env=_env(tmp_path), now=lambda: clock[0],
                notify=lambda notice: told.append(notice) or True)
            clock[0] += timedelta(minutes=10)

    status = lambda: {key: record.status for key, record in load_state(state_dir / "state.json").records.items()}  # noqa: E731
    return run, bad, calls, sorted_, told, status


def test_a_transcript_the_model_cannot_sort_is_put_off_and_the_others_go_through(world) -> None:
    run, bad, calls, sorted_, told, status = world
    run(hours=24)

    assert status()["rec-002"] != "transcribing"
    assert sorted_.count("rec-001") <= 6 and calls.count("rec-001") <= 6  # it was every ten minutes, 144 a day
    assert told == [unsorted(1)]

    bad.clear()
    run(hours=25)
    assert status()["rec-001"] != "transcribing"
