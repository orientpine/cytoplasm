"""Q245 relay boundary regressions; legacy client tests remain unchanged."""
from __future__ import annotations

import fcntl
import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from automation import codex_llm
from automation.omo_relay.config import RelayConfig


def relay_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> codex_llm.CodexClient:
    from automation.omo_relay import client

    root = tmp_path / ".config/autophagy/omo-relay"
    root.mkdir(parents=True)
    (root / "mode").write_bytes(b"on")
    config = RelayConfig("relay-account@relay.invalid", tmp_path / ".ssh/omo_relay")
    monkeypatch.setattr(client, "load_relay", lambda *_args: config)
    monkeypatch.setattr(client, "record_result", lambda *_args: None)
    return codex_llm.CodexClient.from_environment({"HOME": str(tmp_path)})


def test_enabled_client_uses_stdin_and_actual_served_route(tmp_path, monkeypatch):
    # Given: enabled relay and a provider-reported answer.
    client = relay_client(tmp_path, monkeypatch)
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, '{"text":"5","provider":"actual","model":"answerer"}', "")

    monkeypatch.setattr(subprocess, "run", run)
    # When: public API completes.
    answer = client.complete_served("private prompt")
    # Then: only stdin carries the prompt; no model selection is passed.
    assert answer == codex_llm.Served("5", "actual", "answerer")
    argv, kwargs = calls[0]
    assert argv == ["ssh", "-T", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=yes",
                    "-o", f"UserKnownHostsFile={tmp_path / '.config/autophagy/omo-relay/known_hosts'}",
                    "-o", "GlobalKnownHostsFile=/dev/null",
                    "-i", str(tmp_path / ".ssh/omo_relay"), "relay-account@relay.invalid"]
    assert kwargs["input"] == "private prompt"
    assert not {"--model", "-m", "--provider", "--usage-file"} & set(argv)


@pytest.mark.parametrize("outcome", [
    subprocess.CompletedProcess([], 255, "", "connect failed"),
    subprocess.CompletedProcess([], 76, "", ""),
    subprocess.TimeoutExpired([], 1),
    OSError("connect failed"),
])
def test_unavailable_retries_once_then_raises(tmp_path, monkeypatch, outcome):
    from automation.omo_relay import client as relay

    client = relay_client(tmp_path, monkeypatch)
    calls, delays = [], []

    def run(*args, **kwargs):
        calls.append(args)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(subprocess, "run", run)
    monkeypatch.setattr(relay.time, "sleep", delays.append)
    with pytest.raises(codex_llm.CodexUnavailableError):
        client.complete("prompt")
    assert len(calls) == 2
    assert delays == [30]


def test_empty_answer_is_not_unavailable_and_missing_route_is_unknown(tmp_path, monkeypatch):
    client = relay_client(tmp_path, monkeypatch)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k:
                        subprocess.CompletedProcess([], 0, '{"text":""}', ""))
    with pytest.raises(codex_llm.CodexError) as error:
        client.complete("prompt")
    assert not isinstance(error.value, codex_llm.CodexUnavailableError)


def test_missing_served_fields_are_unknown(tmp_path, monkeypatch):
    client = relay_client(tmp_path, monkeypatch)
    monkeypatch.setattr(subprocess, "run", lambda *a, **k:
                        subprocess.CompletedProcess([], 0, '{"text":"ok"}', ""))
    assert client.complete_served("prompt") == codex_llm.Served("ok", "unknown", "unknown")


BUSY = subprocess.CompletedProcess([], 75, "", "")
ANSWER = subprocess.CompletedProcess([], 0, '{"text":"ok"}', "")


class Busy:
    """A relay whose slots free up after ``free_at`` seconds of a clock only sleeping moves."""

    def __init__(self, monkeypatch, free_at: float, then=ANSWER) -> None:
        from automation.omo_relay import client as relay

        self.now, self.free_at, self.then = 0.0, free_at, then
        self.limits: list[float] = []
        self.noted: list[tuple[bool, str]] = []
        monkeypatch.setattr(subprocess, "run", self.run)
        monkeypatch.setattr(relay.time, "monotonic", lambda: self.now)
        monkeypatch.setattr(relay.time, "sleep", lambda seconds: setattr(self, "now", self.now + seconds))
        monkeypatch.setattr(relay, "record_result", lambda _home, ok, why="": self.noted.append((ok, why)))

    def run(self, *_args, timeout: float, **_kwargs):
        self.limits.append(self.now + timeout)
        return BUSY if self.now < self.free_at else self.then


def test_a_busy_call_waits_for_a_slot_and_still_ends_within_its_own_limit(tmp_path, monkeypatch):
    client = relay_client(tmp_path, monkeypatch)
    relay = Busy(monkeypatch, free_at=40)

    assert client.complete("prompt", timeout=100) == "ok"
    assert 40 <= relay.now < 45  # soon after the slot came free, not at the next 30 s
    assert set(relay.limits) == {100}  # every try, the wait included, ends by the caller's limit
    assert relay.noted == [(True, "")]


def test_slots_that_never_come_free_are_no_sign_of_an_outage(tmp_path, monkeypatch):
    client = relay_client(tmp_path, monkeypatch)
    relay = Busy(monkeypatch, free_at=10_000)

    with pytest.raises(codex_llm.CodexUnavailableError, match="busy"):
        client.complete("prompt", timeout=100)
    assert relay.now <= 50  # half the limit: a caller with its own fallback still has time for it
    assert relay.noted == []


def test_a_line_that_breaks_after_a_busy_wait_is_still_an_outage(tmp_path, monkeypatch):
    client = relay_client(tmp_path, monkeypatch)
    relay = Busy(monkeypatch, free_at=10, then=subprocess.CompletedProcess([], 255, "", "connect failed"))

    with pytest.raises(codex_llm.CodexUnavailableError, match="after one retry"):
        client.complete("prompt", timeout=100)
    assert relay.noted == [(False, "")]


@pytest.mark.parametrize("outcome,expected", [
    (subprocess.TimeoutExpired([], 300), 124),
    (subprocess.CompletedProcess([], 1, "", "HTTP 429"), 76),
    (subprocess.CompletedProcess([], 1, "", "401 Unauthorized"), 77),
    (subprocess.CompletedProcess([], 0, json.dumps({"type": "message_end", "message": {
        "role": "assistant", "stopReason": "error", "errorMessage": "429"}}), ""), 76),
])
def test_runner_timeout_and_overload_return_bounded_error_codes(tmp_path, monkeypatch, outcome, expected):
    from automation.omo_relay import runner

    def run(*args, **kwargs):
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(runner, "complete", run)
    assert runner.run(io.BytesIO(b"prompt"), io.StringIO(), tmp_path) == expected


def test_relay_refuses_oversize_and_busy_without_running_omo(tmp_path, monkeypatch):
    from automation.omo_relay import runner

    monkeypatch.setattr(runner, "complete", lambda *a, **k: pytest.fail("must not run"))
    assert runner.run(io.BytesIO(b"x" * (256 * 1024 + 1)), io.StringIO(), tmp_path) == 2
    root = tmp_path / ".dori/omo-relay"
    with (root / "slot-0.lock").open("a") as first, (root / "slot-1.lock").open("a") as second:
        fcntl.flock(first, fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(second, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert runner.run(io.BytesIO(b"private prompt"), io.StringIO(), tmp_path) == 75


def test_relay_logs_only_metadata_and_uses_empty_private_cwd(tmp_path, monkeypatch):
    from automation.omo_relay import runner

    def run(argv, **kwargs):
        cwd = Path(kwargs["cwd"])
        assert cwd.stat().st_mode & 0o777 == 0o700
        assert list(cwd.iterdir()) == []
        assert kwargs["timeout"] == 300
        assert kwargs["text"] == "private prompt"
        assert not {"--model", "-m"} & set(argv)
        assert {"--no-tools", "--no-extensions", "--no-context-files",
                "--no-skills", "--no-session", "--offline"} <= set(argv)
        return subprocess.CompletedProcess(argv, 0, json.dumps({
            "type": "agent_end", "messages": [{"role": "assistant", "provider": "actual",
                "model": "answerer", "content": [{"type": "text", "text": "private answer"}]}]
        }) + "\n", "")

    monkeypatch.setattr(runner, "complete", run)
    output = io.StringIO()
    assert runner.run(io.BytesIO(b"private prompt"), output, tmp_path) == 0
    assert json.loads(output.getvalue())["text"] == "private answer"
    log = tmp_path / ".dori/omo-relay/calls.jsonl"
    raw = log.read_text()
    assert "private prompt" not in raw and "private answer" not in raw
    assert set(json.loads(raw)) == {"at", "caller", "rc", "seconds", "model", "in_bytes", "out_bytes"}
    assert log.stat().st_mode & 0o777 == 0o600


def test_runner_turns_the_omo_plugin_off_without_an_option_omo_can_refuse(tmp_path, monkeypatch):
    # 2026-12-23: omo 5.1.183 no longer loads its plugin under --no-extensions, so the plugin's own
    # --omo-senpi-memory-disabled became "Unknown option" and every relay call ended rc=1.
    from automation.omo_relay import runner

    omo = tmp_path / "bin/omo"
    omo.parent.mkdir()
    omo.write_text(f"""#!{sys.executable}
import json, os, sys
if any(arg.startswith("--omo-") for arg in sys.argv[1:]):
    sys.exit("Error: Unknown option")
sys.stdin.read()
print(json.dumps({{"type": "message_end", "message": {{"role": "assistant", "content": [
    {{"type": "text", "text": "plugin off=" + os.environ.get("OMO_SENPI_DISABLED", "")}}]}}}}))
""")
    omo.chmod(0o755)
    monkeypatch.setenv("PATH", str(omo.parent))
    monkeypatch.delenv("OMO_SENPI_DISABLED", raising=False)
    output = io.StringIO()

    assert runner.run(io.BytesIO(b"prompt"), output, tmp_path) == 0
    assert json.loads(output.getvalue())["text"] == "plugin off=1"


def test_runner_delivers_a_prompt_larger_than_the_pipe_buffer_after_the_first_poll(tmp_path):
    # 2026-11-20: a 120 KB Plaud extraction prompt never got an answer (rc 130 after 120 s and 280 s)
    # while 60 KB answered in 6 s. After the first 0.5 s poll timed out, complete() retried with
    # input=None, and CPython only keeps writing stdin when input is passed again, so omo got the
    # first 64 KB, never saw EOF and waited until the deadline.
    from automation.omo_relay import runner

    reader = ("import sys, time; time.sleep(1); data = sys.stdin.read(); print(len(data))",)
    text = "가" * 100_000

    result = runner.complete(
        (sys.executable, "-c", *reader), text=text, cwd=str(tmp_path), timeout=15, output=io.StringIO(),
    )

    assert result.returncode == 0
    assert result.stdout.strip() == str(len(text))
