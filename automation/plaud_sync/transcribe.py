"""Local transcription stage — ``transcribing`` → ``planned`` with the node's own transcript.

Discovery freezes a recording with Plaud's cloud draft but marks it ``transcribing``
(2026-09-04, owner request): the approval card must quote the transcript the NODE
produced — whisper.cpp + sherpa speaker diarization through the governed speechtotext
CLI — not Plaud's. This module is the pure step: which records to work on, how a CLI
result becomes note text, and what a failure means. Every effect (MCP, S3,
subprocess, locks, state writes) is injected; ``transcribe_live`` binds them.

Two failure classes, on purpose. An *environment* failure (no toolchain, governed
refusal, MCP or network error) retries every tick without counting, or, once the list read
has failed too, when ``pace`` lets Plaud be asked again — the owner fixes the node and the recording waits visibly in ``plaud 상태``. A *recording* failure (the
CLI refused or timed out on this audio, the download broke the cap) counts toward
``max_attempts``; at the cap the record is promoted with the cloud transcript and the
note's source line says so, because a lifelog note stuck forever helps nobody.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from .duration import DEFAULT_MIN_DURATION_MS, abandon_short
from .lifelog_model import LifelogExtractError
from .model import PlaudSyncRecord, PlaudSyncState, canonical_recording_id
from .note import split_lifelog_body
from .transcribe_policy import DEFAULT_GIVE_UP, RetryPolicy, utc_now
from .transcribe_promote import (
    REASON_LIMIT,
    NO_SUMMARY as _NO_SUMMARY,
    NO_TRANSCRIPT as _NO_TRANSCRIPT,
    abandon as abandon,
    block as _block,
    fallback as _fallback,
    local_transcript as _local_transcript,
    promote as _promote,
)
from .transcribe_queue import DEFAULT_LONG_RECORDING_MS, candidates as candidates
from .transcribe_text import (
    SPEAKER_LEGEND_PREFIX as SPEAKER_LEGEND_PREFIX,
    recording_from_source as _recording,
    split_transcript as split_transcript,
    transcript_stem as transcript_stem,
)
from .transcribe_model import (
    DEFAULT_MAX_ATTEMPTS as DEFAULT_MAX_ATTEMPTS,
    CliResult as CliResult,
    Outcome,
    TranscribeEffects as TranscribeEffects,
    TranscribeError as TranscribeError,
)


def recheck(
    record: PlaudSyncRecord, effects: TranscribeEffects, policy: RetryPolicy
) -> tuple[Outcome | None, PlaudSyncRecord]:
    """Cloud-only pass; None means a local slot may be assigned to the returned record, never an attempt."""
    try:
        summary = effects.fetch_summary(record.recording_id)
        cloud = effects.fetch_transcript(record.recording_id)
        source = effects.fetch_source(record.recording_id)
    except TranscribeError as error:
        if error.counted:
            return _block(record, effects, error.reason), record
        reason = error.reason[:REASON_LIMIT]
        if policy.waiting(record):
            after = replace(record, last_recheck_error=reason)
            return ("retry" if effects.commit(record, after, None) else "stale"), after
        # Due and the cloud cannot be read. Keeping next_transcribe_at retried this on every tick with a
        # time five days past (2026-11-21..26); move it by the backoff, and let the local slot try it,
        # since a cloud outage says nothing about the audio. Past the failure cap only the backoff.
        after = replace(record, last_recheck_error=reason,
                        next_transcribe_at=policy.next_at(record.transcribe_attempts))
        if not effects.commit(record, after, None):
            return "stale", record
        return ("retry" if record.transcribe_attempts >= policy.give_up else None), after
    if source.duration_ms < policy.min_duration_ms:
        return abandon_short(record, effects, source.duration_ms), record
    if (summary.strip() and summary.strip() != _NO_SUMMARY) or (cloud.text.strip() and cloud.text.strip() != _NO_TRANSCRIPT):
        draft = effects.draft_body(record.recording_id)
        if draft is None:
            return _block(record, effects, "동결 본문이 없다 — notes/<id>.md 를 확인한다"), record
        return _fallback(record, source, draft, effects, attempts=record.transcribe_attempts,
                         reason=record.last_block_reason or "", policy=policy), record
    if record.transcribe_attempts >= policy.give_up:
        return abandon(record, effects, record.transcribe_attempts), record
    return ("waiting" if policy.waiting(record) else None), record


def _needs_recheck(record: PlaudSyncRecord, policy: RetryPolicy) -> bool:
    return record.next_transcribe_at is not None or record.transcribe_attempts >= policy.give_up


def process(
    record: PlaudSyncRecord, *, effects: TranscribeEffects, max_attempts: int,
    give_up: int = DEFAULT_GIVE_UP, now: Callable[[], datetime] = utc_now,
    min_duration_ms: int = DEFAULT_MIN_DURATION_MS,
) -> Outcome:
    """Keep the existing max_attempts API; clock and total cap are independent test/runtime knobs."""
    policy = RetryPolicy(max_attempts, give_up, now, min_duration_ms)
    if _needs_recheck(record, policy):
        outcome, record = recheck(record, effects, policy)
        if outcome is not None:
            return outcome
    return _transcribe_locally(record, effects, policy)


def _summary(record: PlaudSyncRecord, draft: str, effects: TranscribeEffects) -> str:
    """Plaud's summary for the note; a cloud the API cannot serve now must not throw away a finished
    local transcript (2026-11-21: get_note kept failing for a day-long piece), so the frozen draft's
    summary stands in and the extractor writes its own from the transcript."""
    try:
        return effects.fetch_summary(record.recording_id)
    except TranscribeError:
        draft_summary, _ = split_lifelog_body(draft)
        return "" if draft_summary == _NO_SUMMARY else draft_summary


def _transcribe_locally(record: PlaudSyncRecord, effects: TranscribeEffects, policy: RetryPolicy) -> Outcome:
    max_attempts, give_up, min_duration_ms = policy.max_attempts, policy.give_up, policy.min_duration_ms
    draft = effects.draft_body(record.recording_id)
    if draft is None:
        return _block(record, effects, "동결 본문이 없다 — notes/<id>.md 를 확인한다")
    try:
        source = effects.fetch_source(record.recording_id)
    except TranscribeError as error:
        return _block(record, effects, error.reason)
    if source.duration_ms < min_duration_ms:
        return abandon_short(record, effects, source.duration_ms)
    try:
        transcript, audio = _local_transcript(source, record, effects)
    except TranscribeError as error:
        if not error.counted:
            return _block(record, effects, error.reason)
        attempts = record.transcribe_attempts + 1
        if attempts < min(max_attempts, give_up):
            return _block(record, effects, error.reason, attempts=attempts)
        return _fallback(record, source, draft, effects, attempts=attempts, reason=error.reason, policy=policy)
    recording = _recording(
        source,
        draft,
        summary=_summary(record, draft, effects),
        transcript_text=transcript.note_text,
        transcript_source=transcript.source_label,
    )
    try:
        promoted, body = _promote(record, recording, effects, transcript=transcript)
    except LifelogExtractError as error:
        return _block(record, effects, f"추출: {error}")
    _ = effects.store_transcript(transcript_stem(promoted), transcript.markdown)
    if not effects.commit(record, promoted, body):
        return "stale"
    effects.discard_audio(audio)
    return "planned"


def run_step(
    state: PlaudSyncState, *, effects: TranscribeEffects, limit: int,
    max_attempts: int = DEFAULT_MAX_ATTEMPTS, give_up: int = DEFAULT_GIVE_UP,
    now: Callable[[], datetime] = utc_now,
    min_duration_ms: int = DEFAULT_MIN_DURATION_MS,
    long_recording_ms: int = DEFAULT_LONG_RECORDING_MS,
    held: frozenset[str] = frozenset(),
) -> tuple[tuple[str, Outcome], ...]:
    """Preserve the public tick knobs; all cloud checks finish before any local work, each once. ``held`` (canonical
    ids) wait after their text could not be sorted: no slot and no call for them."""
    policy = RetryPolicy(max_attempts, give_up, now, min_duration_ms)
    outcomes: list[tuple[str, Outcome]] = []
    eligible: list[PlaudSyncRecord] = []
    moved: set[str] = set()
    for record in candidates(state, limit=len(state.records), long_ms=long_recording_ms):
        if canonical_recording_id(record.recording_id) in held:
            continue
        if _needs_recheck(record, policy):
            outcome, current = recheck(record, effects, policy)
            if outcome is not None:
                outcomes.append((record.recording_id, outcome))
                continue
            if current != record:
                moved.add(record.recording_id)
            record = current
        eligible.append(record)
    slots = max(limit, 0)
    for record in eligible[:slots]:
        outcomes.append((record.recording_id, _transcribe_locally(record, effects, policy)))
    # A record whose schedule moved but got no slot still shows in this tick's journal.
    outcomes.extend((record.recording_id, "retry") for record in eligible[slots:] if record.recording_id in moved)
    return tuple(outcomes)
