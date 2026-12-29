"""A Plaud that fails or refuses is asked less often, and one that works as before (2026-12-29 audit P1)."""
from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from automation.plaud_sync import fetch, mcp_client
from automation.plaud_sync.cron import plaud_sync_watch as watch
from automation.plaud_sync.lifelog_extract import LifelogExtractError
from automation.plaud_sync.lifelog_model import ExtractionSkipped
from automation.plaud_sync.mcp_transport import PlaudMcpError
from automation.plaud_sync.model import canonical_recording_id, empty_state
from automation.plaud_sync.note import LifelogRecording
from automation.plaud_sync.pace import LOGIN_REFUSED, Notice, Pace, unsorted

NOW = datetime(2026, 12, 29, tzinfo=UTC)


class Plaud:
    """A fake account: ``fails`` is what a list read raises, ``unsorted`` the recordings the model fails on."""

    def __init__(self) -> None:
        self.fails: Exception | None = None
        self.recordings: list[str] = []
        self.unsorted: set[str] = set()
        self.reads: list[float] = []
        self.sorted: list[str] = []
        self.told: list[Notice] = []
        self.state = empty_state()
        self.now = NOW

    def __enter__(self) -> Plaud:
        return self

    def __exit__(self, *_error: object) -> None:
        return None

    def fetch(self, _client: object, *, known: frozenset[str], **_rest: object) -> tuple[LifelogRecording, ...]:
        self.reads.append((self.now - NOW) / timedelta(minutes=1))
        if self.fails is not None:
            raise self.fails
        return tuple(_recording(key) for key in self.recordings if canonical_recording_id(key) not in known)

    def sort(self, recording: LifelogRecording) -> ExtractionSkipped:
        self.sorted.append(recording.id)
        if recording.id in self.unsorted:
            raise LifelogExtractError("the model said no")
        return ExtractionSkipped("made up")

    def run(self, hours: float) -> None:
        """The timer's 10-minute ticks."""
        for _ in range(int(hours * 6)):
            self.state = watch._discover(self.state, self.now)
            self.now += timedelta(minutes=10)


def _recording(key: str) -> LifelogRecording:
    return LifelogRecording(id=key, name=f"made up {key}", created_at="2026-12-28T00:00:00+00:00",
                            start_at="2026-12-28T00:00:00+00:00", duration_ms=600_000,
                            summary_markdown="text", transcript_text="text")


@pytest.fixture
def plaud(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Plaud:
    account = Plaud()
    monkeypatch.setattr(watch, "STATE_DIR", tmp_path)
    monkeypatch.setattr(mcp_client, "PlaudMcpClient", lambda: account)
    monkeypatch.setattr(fetch, "fetch_recordings", account.fetch)
    monkeypatch.setattr(watch, "build_extractor", lambda *_a, **_k: account.sort)
    monkeypatch.setattr(watch.transcribe_live, "enabled", lambda _env: False)
    monkeypatch.setattr(watch, "_tell", lambda notice: account.told.append(notice) or True)
    return account


def test_a_plaud_that_works_is_read_every_thirty_minutes(plaud: Plaud) -> None:
    plaud.run(hours=3)
    assert plaud.reads == [0, 30, 60, 90, 120, 150]


def test_a_failing_read_is_put_off_longer_each_time_and_one_that_works_brings_the_pace_back(plaud: Plaud) -> None:
    plaud.fails = PlaudMcpError("timed out waiting for MCP response")
    plaud.run(hours=12)
    assert plaud.reads == [0, 30, 90, 210, 450, 690]  # it was every 10 minutes

    plaud.fails = None
    plaud.run(hours=5)
    assert plaud.reads[6:] == [930, 960, 990]
    assert plaud.told == []


def test_a_403_from_the_programs_own_log_is_no_refused_login(plaud: Plaud) -> None:
    plaud.fails = PlaudMcpError("MCP server closed stdout before responding; stderr: npm error 403 Forbidden")
    plaud.run(hours=2)
    assert plaud.reads == [0, 30, 90] and plaud.told == []


def test_transcription_does_not_ask_plaud_while_the_login_is_refused(plaud: Plaud, monkeypatch) -> None:
    steps: list[int] = []
    monkeypatch.setattr(watch.transcribe_live, "run_transcribe_step", lambda **_k: steps.append(1))
    plaud.now = datetime.now(UTC)
    plaud.fails = PlaudMcpError("Not authenticated")
    plaud.run(hours=0.2)
    watch._transcribe(plaud.now)
    assert steps == []

    plaud.fails, plaud.now = None, plaud.now + timedelta(hours=1)
    plaud.run(hours=0.2)
    watch._transcribe(plaud.now)
    assert steps == [1]


def test_an_error_of_our_own_keeps_the_usual_pace(plaud: Plaud, monkeypatch) -> None:
    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(watch, "plan_new_records", broken)
    plaud.run(hours=6)
    assert plaud.reads == [30 * n for n in range(12)] and plaud.told == []


def test_a_login_refused_again_after_an_error_of_our_own_is_told_again(plaud: Plaud, monkeypatch) -> None:
    def broken(*_args, **_kwargs):
        raise OSError("disk full")

    plaud.fails = PlaudMcpError("Not authenticated")
    plaud.run(hours=2)
    plaud.fails = None  # logged in again, and the next read only stumbles over our own disk
    with monkeypatch.context() as disk:
        disk.setattr(watch, "plan_new_records", broken)
        plaud.run(hours=1)
    plaud.fails = PlaudMcpError("Not authenticated")
    plaud.run(hours=3)
    assert plaud.told == [LOGIN_REFUSED] * 2


def test_a_pace_file_that_cannot_be_written_does_not_stop_the_tick(plaud: Plaud, monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(watch, "STATE_DIR", tmp_path / "file" / "below")
    (tmp_path / "file").touch()
    plaud.fails = PlaudMcpError("502")
    plaud.run(hours=0.2)
    assert plaud.reads == [0]


def test_a_recording_whose_text_could_not_be_fetched_keeps_its_count(plaud: Plaud) -> None:
    plaud.recordings, plaud.unsorted = ["bad"], {"bad"}
    plaud.run(hours=24)
    plaud.recordings = []  # what a read looks like when only this one's note could not be fetched
    plaud.run(hours=24)
    plaud.recordings = ["bad"]
    plaud.run(hours=24)
    assert plaud.told == [unsorted(1)]


def test_one_refusal_that_a_broken_network_can_cause_is_not_told(plaud: Plaud) -> None:
    plaud.fails = PlaudMcpError("Not authenticated. Please login first.")
    plaud.run(hours=0.5)
    plaud.fails = None
    plaud.run(hours=2)
    assert plaud.reads == [0, 30, 60, 90, 120] and plaud.told == []


@pytest.mark.parametrize("answer", ["Not authenticated. Please login first.", "API error: 401 Unauthorized", "token expired"])
def test_a_refused_login_is_tried_hourly_told_once_and_picked_up_after_a_new_login(plaud: Plaud, answer: str) -> None:
    plaud.fails, plaud.recordings = PlaudMcpError(answer), ["rec-1"]
    plaud.run(hours=6)
    assert plaud.reads == [0, 30, 90, 150, 210, 270, 330]
    assert plaud.told == [LOGIN_REFUSED]

    plaud.fails = None
    plaud.run(hours=1)
    assert set(plaud.state.records) == {"rec-1"}


def test_only_plauds_own_refusal_counts_as_one(plaud: Plaud) -> None:
    plaud.fails = OSError("401")
    plaud.run(hours=2)
    assert plaud.reads == [0, 30, 90] and plaud.told == []


def test_a_recording_that_cannot_be_sorted_waits_by_itself(plaud: Plaud) -> None:
    plaud.recordings, plaud.unsorted = ["of_bad"], {"of_bad"}
    plaud.run(hours=24)
    assert len(plaud.reads) == 48  # the others are still looked for as before
    assert plaud.sorted == ["of_bad"] * 5  # it was 48
    assert plaud.told == [unsorted(1)]

    plaud.unsorted.clear()
    plaud.run(hours=24)
    assert set(plaud.state.records) == {"of_bad"}


def test_a_long_outage_of_the_model_is_told_once_and_not_once_per_recording(plaud: Plaud) -> None:
    plaud.recordings, plaud.unsorted = ["one"], {"one", "two", "three"}
    plaud.run(hours=24)
    plaud.recordings = ["one", "two", "three"]
    plaud.run(hours=48)
    assert plaud.told == [unsorted(1)]

    plaud.unsorted.clear()
    plaud.run(hours=25)
    plaud.recordings.append("four")  # a new trouble after the first one ended
    plaud.unsorted.add("four")
    plaud.run(hours=24)
    assert plaud.told == [unsorted(1)] * 2


def test_a_recording_that_is_gone_does_not_silence_the_next_one(plaud: Plaud) -> None:
    plaud.recordings, plaud.unsorted = ["one"], {"one", "two"}
    plaud.run(hours=24)
    for day in range(5):  # "one" was deleted in Plaud after the notice, and others are sorted every day
        plaud.recordings = [f"good-{day}"]
        plaud.run(hours=24)
    plaud.recordings = ["two"]
    plaud.run(hours=24)
    assert plaud.told == [unsorted(1)] * 2


def test_a_recording_that_never_sorts_does_not_silence_a_later_trouble(plaud: Plaud) -> None:
    plaud.recordings, plaud.unsorted = ["bad"], {"bad"}
    plaud.run(hours=24)
    plaud.recordings = ["bad", "good"]
    plaud.run(hours=72)  # "bad" fails every day and stays; "good" shows that the model works
    assert plaud.told == [unsorted(1)]

    plaud.recordings, plaud.unsorted = ["bad", "new"], {"bad", "new"}
    plaud.run(hours=24)
    assert plaud.told == [unsorted(1)] * 2


def test_a_stopped_recording_does_not_take_a_turn_after_every_good_one(plaud: Plaud) -> None:
    plaud.recordings, plaud.unsorted = ["bad"], {"bad"}
    plaud.run(hours=24)
    before = plaud.sorted.count("bad")
    for n in range(20):
        plaud.recordings.append(f"good-{n}")
        plaud.run(hours=1)
    assert plaud.sorted.count("bad") - before <= 3  # once when released, and the daily try


def test_a_recording_asked_for_again_is_due_at_once(plaud: Plaud, monkeypatch, tmp_path: Path) -> None:
    plaud.recordings, plaud.unsorted = ["of_bad"], {"of_bad"}
    plaud.run(hours=24)
    monkeypatch.setattr("automation.plaud_sync.repost.reprocess", lambda _store, _id: True)
    assert watch._reprocess("of_bad")
    assert Pace.load(tmp_path / "pace.json").held_recordings(plaud.now) == frozenset()


def test_a_recording_that_is_sorted_makes_the_waiting_ones_due(plaud: Plaud) -> None:
    plaud.recordings, plaud.unsorted = ["bad"], {"bad"}
    plaud.run(hours=20)
    plaud.recordings, plaud.unsorted = ["bad", "new"], set()
    plaud.run(hours=1.5)
    assert set(plaud.state.records) == {"bad", "new"}


def test_a_notice_that_did_not_go_out_is_tried_again(plaud: Plaud, monkeypatch: pytest.MonkeyPatch) -> None:
    plaud.fails = PlaudMcpError("Not authenticated")
    monkeypatch.setattr(watch, "_tell", lambda notice: plaud.told.append(notice) or len(plaud.told) > 2)
    plaud.run(hours=6)
    assert len(plaud.told) == 3


@pytest.mark.parametrize("notice", [LOGIN_REFUSED, unsorted(2)])
def test_the_notice_says_what_happened_and_what_goes_on(notice: Notice, monkeypatch: pytest.MonkeyPatch) -> None:
    from automation import fault_inbox, owner_notice

    sent: list[str] = []
    with monkeypatch.context() as plain:  # a node without a fault destination: the owner reads the rendered notice
        plain.setattr(owner_notice, "fault_channel", lambda: None)
        plain.setattr(owner_notice, "resolve_token", lambda: "made-up")
        plain.setattr(owner_notice, "owner_notice_channel", lambda: "1")
        plain.setattr(owner_notice, "resolve_notice_target", lambda _token: "1")
        plain.setattr(owner_notice, "send_notice", lambda _token, _channel, body: sent.append(body))
        assert watch._tell(notice)
    assert notice.fact in sent[0] and notice.owner in sent[0]
    kept: list[str] = []
    monkeypatch.setattr(owner_notice, "fault_channel", lambda: "1")  # a node whose faults go to the lead's inbox
    monkeypatch.setattr(fault_inbox, "notice", lambda _home, _source, text, _now: kept.append(text))
    assert watch._tell(notice)
    text, = kept
    assert notice.fact in text and ("다시 로그인하면" in text or "하루에 한 번" in text)


@pytest.mark.parametrize("content", ["", "[]", '{"failures": 1}', 
    '{"failures":1,"until":"x","why":"","login_told":false,"recordings":{}}',
    '{"failures":1,"until":"2026-12-29T00:00:00","why":"","login_told":false,"recordings":{}}',
    '{"failures":0,"until":"","why":"","login_told":false,"recordings":{"r":{"count":1}}}',
    '{"failures":0,"until":"","why":"","login_told":false,"recordings":{"r":{"count":"x","until":"2026-12-30T00:00:00+00:00","failed":"2026-12-30T00:00:00+00:00"}}}'])
def test_an_unreadable_file_never_stops_the_reads(tmp_path: Path, content: str) -> None:
    (tmp_path / "pace.json").write_text(content, encoding="utf-8")
    pace = Pace.load(tmp_path / "pace.json")
    assert not pace.waiting(NOW) and pace.held_recordings(NOW) == frozenset()
