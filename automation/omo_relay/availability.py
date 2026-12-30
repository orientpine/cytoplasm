"""One outage/recovery notice per episode; retries within one worker are one tick."""
from __future__ import annotations

import fcntl
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Final

from automation.credential_rotation.files import atomic_write


#: What the notice says, by ``model_rest.Kind`` ("": no connection): what happened, and what has to be done, if anything.
_WHY: Final = {
    "limit": "모델 사용 한도에 걸려 정기 작업(메일 다이제스트·보드·녹음 정리)이 쉬고 있어요. 할 일은 없어요. 한도가 풀리면 저절로 다시 돌아요.",
    "refused": "모델 회사가 로그인을 거절해 정기 작업(메일 다이제스트·보드·녹음 정리)이 멈췄어요. "
               "모델에 다시 로그인하면 한 시간 안에 이어서 해요.",
    "": "모델에 연결되지 않아 정기 작업(메일 다이제스트·보드·녹음 정리)이 쉬고 있어요. 할 일은 없어요. 연결되면 저절로 다시 돌아요.",
}
_BACK: Final = "모델에 다시 연결돼 정기 작업이 이어서 돌고 있어요."


def notify(recovered: bool, why: str = "") -> bool:
    """A fault notice: it goes to the lead's inbox where a fault destination is set, never to the owner's channel there."""
    from automation import owner_notice
    from automation.interop.owner_message import Action, OwnerMessage, Periodic, Ref

    here = Ref(scope="none")
    text = _BACK if recovered else _WHY[why]
    now = datetime.now(timezone(timedelta(hours=9)))
    return owner_notice.notify_owner(text, message=OwnerMessage(
        subject_key="omo-relay", subject="배치 모델 연결", fact=text, location=here,
        owner=Action("none"), agent_next=None, recovery="not_applicable",
        detail=Periodic(now, now), render_version="owner-ko-v6",
    ), fault=True)


def record_result(home: Path, success: bool, why: str = "") -> None:
    """Best effort only: notice/state errors cannot hide a model error or answer. ``why``: a key of ``_WHY``.

    One notice per outage, and one more when it turns into a refused login: only that one needs a person."""
    root = home / ".config/autophagy/omo-relay"
    try:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd = os.open(root / "availability.lock", os.O_CREAT | os.O_RDWR, 0o600)
        with os.fdopen(fd, "a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            path = root / "availability.json"
            state = json.loads(path.read_text()) if path.exists() else {}
            now = time.time()
            # Timer/cron workers are separate processes. Multiple calls in the same
            # worker and the client's transport retry must not count as extra ticks.
            start = Path("/proc/self/stat").read_text().rsplit(")", 1)[1].split()[19]
            tick = f"{os.getpid()}:{start}"
            if success:
                if state.get("notified") and not notify(True):
                    return
                state = {}
            else:
                first = state.setdefault("first", now)
                ticks = state.setdefault("ticks", [])
                if tick not in ticks and len(ticks) < 3:
                    ticks.append(tick)
                untold = not state.get("notified") or (why == "refused" and state.get("told") != "refused")
                sure = why == "refused" or len(ticks) >= 3 or now - first >= 1800  # waiting does not end a refusal
                if sure and untold and notify(False, why):
                    state.update(notified=True, told=why)
            atomic_write(path, json.dumps(state).encode())
    except (OSError, ValueError, TypeError, KeyError):
        print("OMO-RELAY-AVAILABILITY-FAIL", file=sys.stderr)
