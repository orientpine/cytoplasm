"""Node transport; the release-installed marker selects this route, never the host flag."""
from __future__ import annotations

import ctypes
import json
import signal
import subprocess
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from automation import model_rest
from automation.omo_relay.config import RelayConfigError, load as load_relay
from automation.omo_relay.availability import record_result
from automation.omo_relay_policy import (
    CARD_LINE,  # noqa: F401 - public relay metadata re-export
    MODE,  # noqa: F401 - public relay metadata re-export
    SURFACE,  # noqa: F401 - public relay metadata re-export
    enabled,  # noqa: F401 - public route selector re-export
)

if TYPE_CHECKING:
    from automation.codex_llm import Served

def argv(home: Path) -> list[str]:
    config = load_relay(home / ".config/autophagy/omo-relay/node.toml")
    known = home / ".config/autophagy/omo-relay/known_hosts"
    return ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
            "-o", f"UserKnownHostsFile={known}", "-o", "GlobalKnownHostsFile=/dev/null",
            "-i", str(config.omo_relay_key), config.omo_relay_target]


_PR_SET_PDEATHSIG = 1


def _die_with_parent() -> None:
    """Runs in the forked ssh child: a killed or cancelled caller takes its relay call down too."""
    ctypes.CDLL(None, use_errno=True).prctl(_PR_SET_PDEATHSIG, signal.SIGTERM)


def complete(home: str, prompt: str, timeout: float) -> Served:
    """Retry transport/overload once, preserving the public error and Served types.

    A limit or a refused login that is still there after the retry sets the rest every job shares (``model_rest``)."""
    from automation.codex_llm import CodexError, CodexUnavailableError, Served

    from automation.omo_relay.runner import LIMIT, LIMITED, REFUSED

    size = len(prompt.encode("utf-8"))
    if size > LIMIT:
        # The workstation refuses it unread with rc=2; say why here (live QA 4, 2026-10-19).
        raise CodexUnavailableError(f"omo relay input too large ({size} bytes > {LIMIT})")
    try:
        command = argv(Path(home))
    except (OSError, RelayConfigError):
        raise CodexUnavailableError("omo relay node configuration unavailable") from None
    said: model_rest.Kind | None = None
    for attempt in range(2):
        # Also before the retry: another job may have heard a no meanwhile. No call, so no new sign of an outage either.
        if rest := model_rest.resting(Path(home)):
            raise CodexUnavailableError(rest)
        said = None
        try:
            result = subprocess.run(
                command, input=prompt, text=True, capture_output=True, check=False,
                timeout=timeout, cwd=tempfile.gettempdir(), preexec_fn=_die_with_parent,
                env={"HOME": home, "PATH": f"{home}/.local/bin:/usr/bin:/bin"},
            )
        except (OSError, subprocess.TimeoutExpired):
            retry = True
        else:
            # From the exit code alone: stderr here is ssh's, and a login banner may say "Unauthorized".
            said = {LIMITED: "limit", REFUSED: "refused"}.get(result.returncode)
            if said == "refused":
                break
            retry = said == "limit" or result.returncode in (75, 124, 255)
            if not retry:
                if result.returncode:
                    record_result(Path(home), False)
                    raise CodexUnavailableError(f"omo relay failed (rc={result.returncode})")
                try:
                    raw = json.loads(result.stdout)
                except ValueError:
                    record_result(Path(home), False)
                    raise CodexError("omo relay returned invalid JSON") from None
                if not isinstance(raw, dict) or not isinstance(raw.get("text"), str):
                    record_result(Path(home), False)
                    raise CodexError("omo relay returned invalid answer")
                text = raw["text"].strip()
                if not text:
                    record_result(Path(home), False)
                    raise CodexError("omo relay returned an empty completion")
                record_result(Path(home), True)
                model_rest.clear(Path(home))
                return Served(text, str(raw.get("provider") or "unknown"),
                              str(raw.get("model") or "unknown"))
        if attempt == 0:
            time.sleep(30)
    if said is not None:
        model_rest.note(Path(home), said)
    record_result(Path(home), False, said or "")
    if said is not None:
        raise CodexUnavailableError(f"omo relay: {model_rest.resting(Path(home)) or f'the model company said no ({said})'}")
    raise CodexUnavailableError("omo relay unavailable after one retry")
