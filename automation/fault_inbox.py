"""고장은 사람 채널 글 대신 짱돌 받은편지함으로 — 문제 하나에 구조화된 한 줄.

형 지시(2026-12-09 #dori-pair): 정기 작업 실패 알림·doctor 점검 결과 알림을 "이거 없애고 개선 기능으로
대체해". 도리가 짱돌 하나로 합쳐져 페어 채널에서 다른 도리가 받아 고치던 흐름이 없어졌다. 그래서
고장 목적지(`notice_bot.fault_channel`)가 정해진 설치에서는 정기 작업(`cron_timer_run`)과 doctor 알람
(`doctor.alarm`), 헬스체크(`healthcheck_notify`, ops 계정)가 페어 채널에 글을 올리지 않고 이 원장에 사건만 적는다. 짱돌 쪽 다리(dori-tools bridge)가
이 파일을 읽어 리드 받은편지함에 넣고, 고침 레인을 연다.

원장 `~/.hermes/state/zz-alerts/faults.jsonl`(0600, 덧붙이기만)의 한 줄은 사건 하나다:

- `fault-open`  — 문제가 처음 확인됐다(정기 작업은 연속 두 번째 실패부터, 한 번 깜빡임은 적지 않는다).
- `fault-stale` — 같은 문제가 하루 넘게 풀리지 않았다(문제당 한 번).
- `fault-close` — 문제가 풀렸다(열린 문제에만).

줄에는 종류·이름·원인 요약·처음/마지막 시각·횟수·조치 절차 명령만 싣는다. 비밀·작업 출력 본문은 싣지
않는다. 같은 문제(같은 `source`·`name`)는 열려 있는 동안 한 건이고, 원인 요약이 바뀌어도 새 건을 열지
않는다. 열린 문제의 상태는 옆 `open.json`(0600)에 두며, 원장 쓰기가 성공한 뒤에만 상태를 옮긴다.
"""
from __future__ import annotations

import fcntl
import json
import os
import sys
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from typing import Final, Literal

Event = Literal["fault-open", "fault-stale", "fault-close"]
DIR: Final = Path(".hermes") / "state" / "zz-alerts"
LEDGER: Final = "faults.jsonl"
STATE: Final = "open.json"
#: 이만큼 풀리지 않은 문제는 한 번 더 알린다(형에게 보이는 줄).
STALE: Final = timedelta(days=1)
SUMMARY_LIMIT: Final = 160


@dataclass(frozen=True, slots=True)
class Issue:
    """지금 확인된 문제 하나. `source`·`name` 이 같은 문제의 열쇠다."""

    source: str
    name: str
    summary: str
    action: str


def ledger_path(home: Path) -> Path:
    return home / DIR / LEDGER


def _key(source: str, name: str) -> str:
    return f"{source}:{name}"


@contextmanager
def _locked(home: Path) -> Iterator[Path]:
    folder = home / DIR
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (folder / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield folder


def _load(folder: Path) -> dict[str, dict[str, object]]:
    try:
        raw = json.loads((folder / STATE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as failure:
        print(f"FAULT-INBOX-STATE-UNREADABLE reason={type(failure).__name__} — 열린 문제를 원장에서 다시 세운다",
              file=sys.stderr, flush=True)
        return _from_ledger(folder)
    return {str(k): v for k, v in raw.items() if isinstance(v, dict)} if isinstance(raw, dict) else {}


def _from_ledger(folder: Path) -> dict[str, dict[str, object]]:
    """열린 문제를 덧붙이기만 하는 원장에서 다시 만든다: 닫힘이 없는 마지막 열림·하루 넘김이 열린 문제다."""
    state: dict[str, dict[str, object]] = {}
    try:
        lines = (folder / LEDGER).read_text(encoding="utf-8").splitlines()
    except FileNotFoundError:
        return state
    for line in lines:
        try:
            row = json.loads(line)
            key = _key(str(row["source"]), str(row["name"]))
            if row["kind"] == "fault-close":
                state.pop(key, None)
                continue
            state[key] = {name: row[name] for name in ("source", "name", "summary", "action", "first", "last", "count")}
            state[key] |= {"opened": True, "stale": row["kind"] == "fault-stale"}
        except (ValueError, KeyError, TypeError):
            continue
    return state


def _save(folder: Path, state: dict[str, dict[str, object]]) -> None:
    tmp = folder / f".{STATE}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_CREAT | os.O_WRONLY | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(json.dumps(state, ensure_ascii=False, sort_keys=True) + "\n")
    os.replace(tmp, folder / STATE)


def _one_line(text: str) -> str:
    return " ".join(text.split())[:SUMMARY_LIMIT]


def _append(folder: Path, event: Event, key: str, entry: dict[str, object], now: datetime) -> None:
    row = {"kind": event, "id": f"{key}@{entry['first']}:{event}", "ts": now.isoformat(timespec="seconds"),
           "source": entry["source"], "name": entry["name"], "summary": entry["summary"],
           "first": entry["first"], "last": entry["last"], "count": entry["count"], "action": entry["action"]}
    row["text"] = (f"{event} {key} 처음 {entry['first']} 마지막 {entry['last']} {entry['count']}번"
                   f" — {entry['summary']} | 조치: {entry['action']}")
    fd = os.open(folder / LEDGER, os.O_CREAT | os.O_WRONLY | os.O_APPEND, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as handle:
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def _observe(folder: Path, state: dict[str, dict[str, object]], issue: Issue, now: datetime,
             open_after: int) -> Event | None:
    key = _key(issue.source, issue.name)
    stamp = now.isoformat(timespec="seconds")
    before = state.get(key, {})
    entry: dict[str, object] = {
        "source": issue.source, "name": issue.name, "summary": _one_line(issue.summary), "action": issue.action,
        "first": before.get("first", stamp), "last": stamp, "count": int(str(before.get("count", 0))) + 1,
        "opened": bool(before.get("opened")), "stale": bool(before.get("stale")),
    }
    event: Event | None = None
    if not entry["opened"] and int(str(entry["count"])) >= open_after:
        event, entry["opened"] = "fault-open", True
    elif entry["opened"] and not entry["stale"] and now - datetime.fromisoformat(str(entry["first"])) >= STALE:
        event, entry["stale"] = "fault-stale", True
    if event is not None:
        _append(folder, event, key, entry, now)
    state[key] = entry
    return event


def _clear(folder: Path, state: dict[str, dict[str, object]], key: str, now: datetime) -> Event | None:
    entry = state.pop(key, None)
    if entry is None or not entry.get("opened"):
        return None
    _append(folder, "fault-close", key, entry, now)
    return "fault-close"


def observe(home: Path, issue: Issue, now: datetime, *, open_after: int = 1) -> Event | None:
    """문제가 지금도 있다. 원장에 새로 적은 사건(없으면 None)을 돌려준다."""
    with _locked(home) as folder:
        state = _load(folder)
        event = _observe(folder, state, issue, now, open_after)
        _save(folder, state)
        return event


def clear(home: Path, source: str, name: str, now: datetime) -> Event | None:
    """문제가 풀렸다. 열려 있던 문제면 `fault-close` 를 적는다."""
    with _locked(home) as folder:
        state = _load(folder)
        if _key(source, name) not in state:
            return None
        event = _clear(folder, state, _key(source, name), now)
        _save(folder, state)
        return event


def sync(home: Path, source: str, issues: Iterable[Issue], now: datetime) -> tuple[Event, ...]:
    """`source` 의 문제 전체를 이번 점검 결과로 맞춘다: 있는 것은 관측, 없어진 것은 닫는다."""
    with _locked(home) as folder:
        state = _load(folder)
        current = {_key(issue.source, issue.name): issue for issue in issues if issue.source == source}
        events = [event for issue in current.values() if (event := _observe(folder, state, issue, now, 1))]
        prefix = f"{source}:"
        gone = [key for key in state if key.startswith(prefix) and key not in current]
        events += [event for key in gone if (event := _clear(folder, state, key, now))]
        _save(folder, state)
        return tuple(events)
