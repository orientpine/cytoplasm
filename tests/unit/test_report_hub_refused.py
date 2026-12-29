"""The report hub collector stops at a refusal, says so once and starts again by itself (2026-12-29 audit D8)."""
from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from automation.report_hub import collector
from automation.report_hub.dashboard import render_page
from automation.report_hub.registry import PeerRegistry
from automation.report_hub.store import ReportQuery, ReportStore

NO_ANSWER, BROKEN_OFF = 1, 2


class Answers(list):
    """The status of the next answers, and the one channel's name."""

    channel: list[str]


@pytest.fixture
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """A fake Discord whose answer is ``code[0]``, a poller on it, the paths it was asked, and the dashboard page."""
    code, asked, channel = Answers([200]), [], ["agents-log"]
    code.channel = channel

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 — http.server's name
            asked.append(self.path)
            if code[0] == BROKEN_OFF:
                self.wfile.write(b"HTTP/1.1 200 OK\r\nContent-Length: 99\r\n\r\n[")
                return
            if code[0] == NO_ANSWER:
                return
            body = json.dumps([{"id": "9", "name": channel[0]}] if "/guilds/" in self.path else []).encode()
            self.send_response(code[0])
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *_args: object) -> None:
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    monkeypatch.setattr(collector, "DISCORD_API", f"http://127.0.0.1:{server.server_port}")
    store = ReportStore(tmp_path / "hub.db")

    def poller() -> collector.Poller:
        return collector.Poller(collector.DiscordReader("made-up"), store, PeerRegistry(peers=()), tmp_path / "q.jsonl",
                                guild_id="1", channel_name="agents-log", poll_seconds=10.0)

    yield code, asked, poller, lambda: render_page(ReportQuery(tmp_path / "hub.db"), "", "")
    server.shutdown()
    server.server_close()
    store.close()


def test_a_working_collector_keeps_its_pace(hub) -> None:
    _code, asked, poller, page = hub
    running = poller()

    assert [running.tick() for _ in range(4)] == [10.0] * 4
    assert len(asked) == 5  # the channel's id once, then its messages
    assert "stopped" not in page().partition("<body>")[2]


@pytest.mark.parametrize("refusal", [401, 403])
def test_a_refusal_is_told_once_and_ends_by_itself(hub, refusal, caplog) -> None:
    code, asked, poller, page = hub
    running = poller()
    running.tick()
    code[0] = refusal
    asked.clear()

    with caplog.at_level(logging.INFO):
        assert [running.tick() for _ in range(3)] == [3600.0] * 3  # was: every 10 seconds, for ever
    assert len(asked) == 3
    assert [record.levelname for record in caplog.records] == ["ERROR"]
    assert collector._REFUSED[refusal] in page()

    code[0] = 200
    assert running.tick() == 10.0
    assert collector._REFUSED[refusal] not in page()


def test_a_refusal_at_the_start_does_not_end_the_service(hub) -> None:
    code, asked, poller, page = hub
    code[0] = 401

    assert poller().tick() == 3600.0  # it used to raise, and systemd started it again every 5 seconds
    assert "토큰을 거절해" in page() and len(asked) == 1
    code[0] = 200
    assert poller().tick() == 10.0  # a restart with a good token
    assert "토큰을 거절해" not in page()


def test_the_reason_shown_is_the_present_one(hub) -> None:
    code, _asked, poller, page = hub
    running = poller()
    for refusal in (403, 401):
        code[0] = refusal
        running.tick()
        assert collector._REFUSED[refusal] in page()


def test_a_channel_that_is_gone_stops_the_reads_and_is_found_again(hub) -> None:
    _code, asked, poller, page = hub
    hub[0].channel[0] = "renamed"
    running = poller()

    assert [running.tick(), running.tick()] == [3600.0] * 2 and len(asked) == 2
    assert collector._NO_CHANNEL in page()
    hub[0].channel[0] = "agents-log"
    assert running.tick() == 10.0 and collector._NO_CHANNEL not in page()


def test_a_channel_deleted_while_it_is_read_is_looked_up_again(hub) -> None:
    code, asked, poller, page = hub
    running = poller()
    running.tick()
    code[0] = 404
    assert running.tick() == 3600.0 and collector._NO_CHANNEL in page()

    code[0] = 200
    asked.clear()
    assert running.tick() == 10.0
    assert "/guilds/" in asked[0]  # found by its name


def test_a_very_long_outage_ends_like_a_short_one(hub) -> None:
    code, _asked, poller, _page = hub
    running = poller()
    running._failures, code[0] = 5000, 503
    assert running.tick() == 300.0


@pytest.mark.parametrize("trouble", [503, NO_ANSWER, BROKEN_OFF])
def test_a_discord_that_is_down_is_asked_less_often_until_it_answers(hub, trouble) -> None:
    code, _asked, poller, _page = hub
    running = poller()
    code[0] = trouble

    assert [running.tick() for _ in range(8)] == [10.0, 10.0, 20.0, 40.0, 80.0, 160.0, 300.0, 300.0]
    code[0] = 200
    assert [running.tick(), running.tick()] == [10.0, 10.0]
