"""The one reader of digest card reactions: a thread's messages by the hundred, not card by card.

Discord returns each message's reaction counts with the message, so one read covers up to 100 cards of a thread
(2026-12-29 audit D6: one read per card every 20 s, and every card again every 2 min, came to about 100,000 a day).
A refused token stops the reading instead of asking on, and every pass raises ``Stopped`` until a thread was read again,
so a check that proved nothing never passes for a recovery. The reading starts again by itself: at once when the token
changed, and otherwise when the one try an hour is answered.
"""
from __future__ import annotations

import fcntl
import hashlib
import json
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Final
from urllib.error import HTTPError

import digest_reaction_actions as actions
import triage_confirm
import triage_gate

#: Message reads per run, over all threads; a run that needs more goes on where it stopped.
READ_LIMIT: Final = 20
PAGE: Final = 100
#: How long a refused token, or one thread the bot may not read, is left alone.
REFUSED_WAIT: Final = 3600
#: Runs in a row in which no thread could be read before the next ones wait, and the longest such wait.
FAILURES_BEFORE_WAIT: Final = 3
LONGEST_WAIT: Final = 300


class Hidden(Exception):
    """A thread that holds cards came back empty: Discord's answer to a bot that may not read a channel's history."""


class Stopped(Exception):
    """Discord refuses this bot (401), or lets it read none of the digest threads (403).

    ``asked``: this pass asked and was refused, and the runner should hear it (it tells the same trouble once);
    otherwise the pass only waited or got no clear answer."""

    def __init__(self, code: int, *, asked: bool) -> None:
        super().__init__(f"discord refused the bot ({code})")
        self.code, self.asked = code, asked


def _token_mark() -> str:
    return hashlib.sha256(triage_confirm.bot_token().encode()).hexdigest()[:16]


def _load(path: Path) -> dict:
    try:
        state = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, ValueError):
        state = {}
    return {"cursor": 0, "after": 0, "failures": 0, "closed": {}, "refused": None, "resume": {}, **state}


def _read_thread(
    channel: str, cards: list[dict], owner: str, db: Path, budget: int, *, whole: bool,
) -> tuple[int, int, list[dict]]:
    """Act on one thread's cards, oldest first; returns (actions run, message reads used, cards not reached).

    ``whole``: ``cards`` are all of the thread's, not the rest of an earlier pass."""
    waiting = sorted(cards, key=lambda card: int(card["message_id"]))
    ran = reads = 0
    while waiting and reads < budget:
        reads += 1
        page = triage_confirm._api(  # noqa: SLF001 — shared rate-limited Discord client
            "GET", f"/channels/{channel}/messages?after={int(waiting[0]['message_id']) - 1}&limit={PAGE}")
        found = {str(message["id"]): message for message in page}
        if whole and reads == 1 and not found and not triage_confirm._api(  # noqa: SLF001
                "GET", f"/channels/{channel}/messages?limit=1"):  # not even the thread's newest message
            raise Hidden
        newest = max(map(int, found), default=0)
        seen = [card for card in waiting if len(found) < PAGE or int(card["message_id"]) <= newest]
        waiting = waiting[len(seen):]
        for card in seen:  # a card that is not there was deleted
            if (message := found.get(str(card["message_id"]))) is not None:
                ran += actions.act_on(card, message, owner, db)
    return ran, reads, waiting


def run(*, now: datetime | None = None) -> int:
    """One pass over the recent cards; returns actions run. A 429 or repeated failures make later passes wait."""
    current = now or datetime.now(UTC)
    db = triage_gate.db_path()
    db.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    state_path = db.with_suffix(".reaction-scan.json")
    with db.with_suffix(".reaction-scan.lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return 0
        state = _load(state_path)
        refused = state["refused"]
        if refused and refused["token"] != _token_mark():
            state.update(refused={**refused, "token": _token_mark(), "until": 0}, closed={}, after=0)
            triage_gate.write_json(state_path, state)
        ran = 0
        threads = actions.recent_threads(current)
        waiting = current.timestamp() < max(state["after"], (state["refused"] or {"until": 0})["until"])
        if threads and not waiting:
            try:
                ran = _pass(threads, state, db, current, now)
            finally:
                triage_gate.write_json(state_path, state)
        if state["refused"]:  # nothing was read since the refusal
            raise Stopped(state["refused"]["code"], asked=False)
        return ran


def _pass(threads: dict[str, list[dict]], state: dict, db: Path, current: datetime, now: datetime | None) -> int:
    names, owner = list(threads), triage_confirm.owner_id()
    clock = lambda: (now or datetime.now(UTC)).timestamp()  # noqa: E731 — a model call may take a minute
    closed = {name: entry for name, entry in state["closed"].items()
              if name in threads and entry["until"] > current.timestamp()}
    state["closed"] = closed
    start, ran, budget, read, failed = state["cursor"] % len(names), 0, READ_LIMIT, 0, 0
    for offset in range(len(names)):
        index = (start + offset) % len(names)
        name = names[index]
        if name in closed:
            continue
        state["cursor"] = index
        if budget <= 0:
            break
        reached = state["resume"].get(name, 0)  # the last pass ran out of reads inside this thread
        cards = [card for card in threads[name] if int(card["message_id"]) > reached] or threads[name]
        try:
            acted, used, left = _read_thread(name, cards, owner, db, budget, whole=cards == threads[name])
        except Hidden:
            budget -= 1
            closed[name] = {"code": 403, "until": clock() + REFUSED_WAIT}
            print(f"DIGEST-REACTION-READ-FAIL thread={name} err=no-history", file=sys.stderr)
            continue
        except HTTPError as error:
            if error.code == 429:
                state["after"] = clock() + max(20, triage_confirm._retry_after(error))  # noqa: SLF001
                break
            if error.code == 401:
                _refuse(state, 401, clock())
            budget -= 1
            if error.code in (403, 404):  # this thread only: no right to read it, or deleted
                closed[name] = {"code": error.code, "until": clock() + REFUSED_WAIT}
            else:
                failed += 1
            print(f"DIGEST-REACTION-READ-FAIL thread={name} err=HTTP {error.code}", file=sys.stderr)
            continue
        except (OSError, ValueError, KeyError, TypeError) as error:  # network, or an answer that is no message list
            budget -= 1
            failed += 1
            print(f"DIGEST-REACTION-READ-FAIL thread={name} err={type(error).__name__}", file=sys.stderr)
            continue
        ran, budget, read = ran + acted, budget - used, read + 1
        state["resume"] = {name: int(left[0]["message_id"]) - 1} if left else {}
        if left:
            break
        state["cursor"] = (index + 1) % len(names)
    if read:
        state.update(failures=0, refused=None)
    elif failed:
        state["failures"] += 1
        if state["failures"] >= FAILURES_BEFORE_WAIT:
            state["after"] = clock() + min(20 * 2 ** (state["failures"] - FAILURES_BEFORE_WAIT + 1), LONGEST_WAIT)
    elif any(entry["code"] == 403 for entry in closed.values()) and len(closed) == len(names):
        _refuse(state, 403, clock())
    return ran


def _refuse(state: dict, code: int, moment: float) -> None:
    state["refused"] = {"code": code, "token": _token_mark(), "until": moment + REFUSED_WAIT}
    raise Stopped(code, asked=True)
