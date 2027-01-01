"""Jobs share one rest after the model company says "limit" or refuses the login (2026-12-29 audit N1)."""
from __future__ import annotations

import io
import json
import subprocess
import time
from pathlib import Path

import pytest

from automation import codex_llm, model_rest
from automation.omo_relay import client as relay
from automation.omo_relay import runner
from tests.unit import unit_node
from tests.unit.test_omo_relay import relay_client

GOOD = subprocess.CompletedProcess([], 0, '{"text":"ok"}', "")


class World:
    """A clock, a model company whose answer can be set, and the calls it got."""

    def __init__(self) -> None:
        self.now = 1_800_000_000.0
        self.answer = GOOD
        self.calls: list[float] = []

    def run(self, *_args: object, **_kwargs: object) -> subprocess.CompletedProcess[str]:
        self.calls.append(self.now)
        return self.answer

    def sleep(self, seconds: float) -> None:
        self.now += seconds


@pytest.fixture
def world(monkeypatch: pytest.MonkeyPatch) -> World:
    made = World()
    monkeypatch.setattr(subprocess, "run", made.run)
    monkeypatch.setattr(relay.time, "sleep", made.sleep)
    monkeypatch.setattr(model_rest.time, "time", lambda: made.now)
    monkeypatch.setattr(relay.time, "monotonic", lambda: made.now)
    monkeypatch.setattr(relay, "record_result", lambda *_a: None)
    return made


def _jobs(client, world: World, *, hours: float) -> None:
    """Three jobs that each ask every five minutes, whatever the others heard."""
    end = world.now + hours * 3600
    while world.now < end:
        for _ in range(3):
            with pytest.raises(codex_llm.CodexUnavailableError):
                client.complete("prompt")
        world.now += 300


def test_a_limit_one_job_hears_stops_them_all_for_a_while(tmp_path: Path, world: World, monkeypatch) -> None:
    client = relay_client(tmp_path, monkeypatch)
    world.answer = subprocess.CompletedProcess([], runner.LIMITED, "", "")

    _jobs(client, world, hours=6)
    assert len(world.calls) <= 20  # 72 rounds of three jobs with two calls each were 432

    world.answer = GOOD
    world.now += 3601
    assert client.complete("prompt") == "ok"
    assert model_rest.resting(tmp_path) == "" and not (tmp_path / ".config/autophagy/model-rest.json").exists()


def test_a_refused_login_is_not_retried_and_is_tried_hourly(tmp_path: Path, world: World, monkeypatch) -> None:
    client = relay_client(tmp_path, monkeypatch)
    world.answer = subprocess.CompletedProcess([], runner.REFUSED, "", "")

    _jobs(client, world, hours=5)
    assert len(world.calls) == 5
    world.answer = GOOD  # logged in again
    world.now += 3601
    assert client.complete("prompt") == "ok"


@pytest.mark.parametrize(("code", "says", "asks"), [
    (runner.LIMITED, "사용 한도", "할 일은 없어요"), (runner.REFUSED, "로그인을 거절", "다시 로그인하면"),
    (255, "연결되지 않아", "할 일은 없어요")])
def test_one_long_outage_is_told_once_to_the_lead_and_so_is_its_end(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int, says: str, asks: str) -> None:
    from automation import fault_inbox, owner_notice
    from automation.omo_relay import availability

    real = relay.record_result
    client = relay_client(tmp_path, monkeypatch)
    monkeypatch.setattr(relay, "record_result", real)  # the notice's own bookkeeping, not the stub
    lead, now, answer = [], [1_800_000_000.0], [subprocess.CompletedProcess([], code, "", "")]
    monkeypatch.setattr(subprocess, "run", lambda *_a, **_k: answer[0])
    monkeypatch.setattr(relay.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + seconds))
    monkeypatch.setattr(availability.time, "time", lambda: now[0])
    monkeypatch.setattr(owner_notice, "fault_channel", lambda: "1")
    monkeypatch.setattr(owner_notice, "send_notice", lambda *_a: pytest.fail("sent to a channel"))
    monkeypatch.setattr(fault_inbox, "notice", lambda _home, _source, text, _now: lead.append(text))

    for _ in range(40):  # ten hours of tries
        with pytest.raises(codex_llm.CodexUnavailableError):
            client.complete("prompt")
        now[0] += 900
    assert len(lead) == 1 and says in lead[0] and asks in lead[0]

    answer[0] = GOOD
    now[0] += 3601
    assert client.complete("prompt") == client.complete("prompt") == "ok"
    assert len(lead) == 2 and "다시 연결돼" in lead[1]


def test_an_outage_that_turns_into_a_refused_login_is_told_again(tmp_path: Path, monkeypatch) -> None:
    from automation.omo_relay import availability

    told, clock, works = [], [0.0], [True]
    monkeypatch.setattr(availability.time, "time", lambda: clock[0])
    monkeypatch.setattr(availability, "notify", lambda recovered, why="": told.append((recovered, why)) or works[0])
    def hear(why: str) -> None:
        availability.record_result(tmp_path, False, why)
        clock[0] += 1800

    for why in ("", "", "limit"):
        hear(why)
    assert told == [(False, "")]
    works[0] = False
    hear("refused")
    works[0] = True
    for why in ("refused", "refused", "limit"):
        hear(why)
    assert told[1:] == [(False, "refused")] * 2  # once more, since the first one did not go out
    availability.record_result(tmp_path, True)
    assert told[-1][0] is True


def test_a_refused_login_is_told_at_once(tmp_path: Path, monkeypatch) -> None:
    from automation.omo_relay import availability

    told = []
    monkeypatch.setattr(availability, "notify", lambda recovered, why="": told.append(why) or True)
    availability.record_result(tmp_path, False, "refused")
    availability.record_result(tmp_path, False, "refused")
    assert told == ["refused"]


def test_a_limit_does_not_shorten_the_rest_of_a_refused_login(tmp_path: Path, world: World) -> None:
    model_rest.note(tmp_path, "refused")
    model_rest.note(tmp_path, "limit")
    world.now += 3000
    assert "refused the login" in model_rest.resting(tmp_path)


def test_a_no_another_job_heard_meanwhile_stops_the_retry(tmp_path: Path, world: World, monkeypatch) -> None:
    client = relay_client(tmp_path, monkeypatch)
    world.answer = subprocess.CompletedProcess([], 75, "", "")
    monkeypatch.setattr(relay.time, "sleep", lambda _s: model_rest.note(tmp_path, "refused"))
    with pytest.raises(codex_llm.CodexUnavailableError, match="refused"):
        client.complete("prompt")
    assert len(world.calls) == 1


@pytest.mark.parametrize("answer", [
    subprocess.CompletedProcess([], 75, "", "busy"), subprocess.CompletedProcess([], 255, "", "connect failed"),
    subprocess.CompletedProcess([], 255, "", "Unauthorized access is prohibited.\nConnection closed")])
def test_a_busy_relay_or_a_broken_line_sets_no_rest(tmp_path: Path, world: World, monkeypatch, answer) -> None:
    client = relay_client(tmp_path, monkeypatch)
    world.answer = answer

    for job in range(1, 4):
        with pytest.raises(codex_llm.CodexUnavailableError):
            client.complete("prompt")
        assert len(world.calls) >= 2 * job  # the next job asks too
    assert model_rest.resting(tmp_path) == ""


@pytest.mark.parametrize("code", [1, 2])
def test_an_ssh_banner_is_not_the_model_company(tmp_path: Path, world: World, monkeypatch, code: int) -> None:
    client = relay_client(tmp_path, monkeypatch)
    world.answer = subprocess.CompletedProcess([], code, "", "Unauthorized access is prohibited. HTTP 429")
    with pytest.raises(codex_llm.CodexUnavailableError):
        client.complete("prompt")
    assert model_rest.resting(tmp_path) == ""


def test_calls_skipped_by_a_rest_are_no_sign_of_an_outage(tmp_path: Path, world: World, monkeypatch) -> None:
    client = relay_client(tmp_path, monkeypatch)
    noted: list[bool] = []
    monkeypatch.setattr(relay, "record_result", lambda _home, success, _why="": noted.append(success))
    world.answer = subprocess.CompletedProcess([], runner.LIMITED, "", "")
    for _ in range(5):
        with pytest.raises(codex_llm.CodexUnavailableError):
            client.complete("prompt")
    assert noted == [False]


def test_a_refusal_the_fallback_got_over_is_not_what_ended_the_direct_call(tmp_path: Path, world: World) -> None:
    client = codex_llm.CodexClient(binary="hermes", home=str(tmp_path))
    world.answer = subprocess.CompletedProcess([], 1, "", "main model: 401 Unauthorized\nhermes -z: agent failed: timed out\n")
    with pytest.raises(codex_llm.CodexUnavailableError):
        client.complete("prompt")
    assert model_rest.resting(tmp_path) == ""


def test_the_direct_route_shares_the_same_rest(tmp_path: Path, world: World) -> None:
    client = codex_llm.CodexClient(binary="hermes", home=str(tmp_path))
    world.answer = subprocess.CompletedProcess([], 1, "", "You have hit your usage limit")

    for _ in range(4):
        with pytest.raises(codex_llm.CodexUnavailableError):
            client.complete("prompt")
    assert len(world.calls) == 1


def test_a_mail_that_talks_about_limits_is_not_the_company_saying_no(tmp_path: Path, monkeypatch) -> None:
    prompt = {"type": "message_end", "message": {"role": "user", "content": "HTTP 401 unauthorized, 429, usage limit"}}
    failed = {"type": "message_end", "message": {"role": "assistant", "stopReason": "error", "errorMessage": "socket closed"}}
    out = "\n".join(map(json.dumps, (prompt, failed)))
    monkeypatch.setattr(runner, "complete", lambda *_a, **_k: subprocess.CompletedProcess([], 1, out, ""))

    assert runner.run(io.BytesIO(b"prompt"), io.StringIO(), tmp_path) == 1


def test_a_limit_the_company_got_over_is_not_what_ended_the_call(tmp_path: Path, monkeypatch) -> None:
    out = "\n".join(json.dumps({"type": "message_end", "message": {"role": "assistant", "errorMessage": said}})
                    for said in ("429 rate limit", "socket closed", ""))
    monkeypatch.setattr(runner, "complete", lambda *_a, **_k: subprocess.CompletedProcess([], 1, out, "HTTP 429, retrying"))

    assert runner.run(io.BytesIO(b"prompt"), io.StringIO(), tmp_path) == 1


def test_only_the_last_line_of_the_programs_log_counts(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(runner, "complete", lambda *_a, **_k: subprocess.CompletedProcess(
        [], 1, "", "HTTP 429, retrying\nsocket closed\n"))
    assert runner.run(io.BytesIO(b"prompt"), io.StringIO(), tmp_path) == 1


def test_a_rest_that_cannot_be_written_still_says_why(tmp_path: Path, world: World, monkeypatch) -> None:
    client = relay_client(tmp_path, monkeypatch)
    monkeypatch.setattr(model_rest, "note", lambda *_a: None)
    world.answer = subprocess.CompletedProcess([], runner.REFUSED, "", "")
    with pytest.raises(codex_llm.CodexUnavailableError, match="refused"):
        client.complete("prompt")


@pytest.mark.parametrize(("text", "kind"), [
    ("HTTP 429", "limit"), ("Rate limit reached", "limit"), ("You've hit your usage limit.", "limit"),
    ("usage_limit_reached", "limit"),
    ("401 Unauthorized", "refused"), ("Your account has been deactivated", "refused"), ("invalid_grant", "refused"),
    ("timed out", None), ("", None), ("port 14290 closed", None),
])
def test_what_counts_as_a_no(text: str, kind: str | None) -> None:
    assert model_rest.kind_of(text) == kind


def test_the_real_launcher_runs_from_anywhere_without_the_repository(tmp_path: Path) -> None:
    launcher = Path(__file__).resolve().parents[2] / "automation/omo_relay/omo-relay"
    env = {**unit_node.env(), "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"}

    ready = subprocess.run([launcher], input="", capture_output=True, text=True, cwd=tmp_path, env=env, check=False)
    assert (ready.returncode, ready.stdout) == (0, '{"ready":true}\n'), ready.stderr

    omo = tmp_path / "omo"  # a made-up omo that hears a limit
    omo.write_text("#!/bin/sh\ncat >/dev/null\necho 'HTTP 429 Too Many Requests' >&2\nexit 1\n", encoding="utf-8")
    omo.chmod(0o755)
    env["PATH"] = f"{tmp_path}:/usr/bin:/bin"
    limited = subprocess.run([launcher], input="hi", capture_output=True, text=True, cwd=tmp_path, env=env, check=False)
    assert limited.returncode == runner.LIMITED, limited.stderr


def test_jobs_under_way_at_the_same_limit_do_not_lengthen_the_rest(tmp_path: Path, world: World) -> None:
    for _ in range(3):
        model_rest.note(tmp_path, "limit")
    world.now += 601
    assert model_rest.resting(tmp_path) == ""


@pytest.mark.parametrize("content", [
    "", "[]", "{}", '{"until": "soon"}', '{"until": Infinity, "count": 1}', '{"until": NaN, "count": 1}',
    '{"until": 1, "kind": "limit", "count": -10}', '{"until": true, "kind": "limit", "count": 1}', '{"until": SOON, "count": 1, "kind": null}', '{"until": SOON, "kind": "limit", "count": null}', '{"until": SOON, "count": 1.5}',
    '{"until": 9e9, "count": 1}', '{"until": 1' + "0" * 400 + ', "count": 1}'])
def test_a_broken_file_never_stops_the_jobs(tmp_path: Path, content: str) -> None:
    path = tmp_path / ".config/autophagy/model-rest.json"
    path.parent.mkdir(parents=True)
    path.write_text(content.replace("SOON", str(time.time() + 600)), encoding="utf-8")
    assert model_rest.resting(tmp_path) == ""
    model_rest.note(tmp_path, "limit")
    assert "reported a limit" in model_rest.resting(tmp_path)
