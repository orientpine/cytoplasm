"""The todo and coordination approval watches wait as long as Discord's 429 asks (2026-12-29 audit D7b)."""
from __future__ import annotations

import json
import sys
import threading
import time
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError

import pytest

_REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(_REPO / "skills" / "todo" / "scripts"), str(_REPO / "skills" / "coordination" / "scripts")]

import coordinate_io  # noqa: E402
import coordination_discord  # noqa: E402
import todo_approval  # noqa: E402
import todo_discord  # noqa: E402

from automation.interop import reaction_approval  # noqa: E402

WAIT = 0.05
NO_JSON = 0  # an answer of 200 that is not JSON


def _todo(path: str) -> object:
    return todo_discord.TodoDiscordTransport("made-up").api("GET", path)


def _coordination(path: str) -> object:
    return coordinate_io.api("GET", path)


@pytest.fixture
def discord(monkeypatch: pytest.MonkeyPatch):
    """A fake Discord: ``answers`` are the next status codes, ``asked`` the time of each request."""
    asked: list[float] = []
    answers: list[int] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 — http.server's name
            asked.append(time.monotonic())
            code = answers.pop(0)
            body = json.dumps({"id": "1"} if code == 200 else {"message": "refused"}).encode()
            if code == NO_JSON:
                code, body = 200, b"<html>"
            self.send_response(code)
            if code == 429:
                self.send_header("Retry-After", str(WAIT))
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setattr(reaction_approval, "HTTPSConnection",
                        lambda _host, timeout: HTTPConnection("127.0.0.1", server.server_port, timeout=timeout))
    monkeypatch.setattr(coordinate_io, "discord_bot_token", lambda: "made-up")
    yield asked, answers
    server.shutdown()
    server.server_close()


@pytest.mark.parametrize("call", [_todo, _coordination])
def test_a_rate_limit_is_waited_out_and_the_answer_arrives(discord, call) -> None:
    asked, answers = discord
    answers += [429, 429, 200]

    assert call("/channels/1") == {"id": "1"}
    assert [later - before >= WAIT for before, later in zip(asked, asked[1:], strict=False)] == [True, True]


@pytest.mark.parametrize("call", [_todo, _coordination])
def test_a_limit_that_does_not_lift_ends_the_tick_after_three_tries(discord, call) -> None:
    asked, answers = discord
    answers += [429] * 9

    with pytest.raises(HTTPError) as refused:
        call("/channels/1")
    assert refused.value.code == 429 and len(asked) == 3


@pytest.mark.parametrize("call", [_todo, _coordination])
def test_another_refusal_is_not_repeated(discord, call) -> None:
    asked, answers = discord
    answers += [401, 200]

    with pytest.raises(HTTPError):
        call("/channels/1")
    assert len(asked) == 1


@pytest.mark.parametrize(("call", "expected"), [
    (_todo, todo_approval._TRANSPORT_ERRORS), (_coordination, coordination_discord._TRANSPORT_ERRORS)])
def test_an_answer_that_is_no_json_is_an_error_the_approval_code_expects(discord, call, expected) -> None:
    _asked, answers = discord
    answers += [NO_JSON]

    with pytest.raises(expected):
        call("/channels/1")
