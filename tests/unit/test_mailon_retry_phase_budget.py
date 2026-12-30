"""The sync's retry phase gives a failed attachment time to arrive, within the run's deadline.

2026-12-09: the webmail sent three 1-1.3 MB attachments of one mail at about 14 KB/s. The
sync stopped each at its 90 s budget, and the retry phase of the next runs used the same 90 s,
so they failed again the same way. A retried file now streams for up to
RETRY_LARGE_DOWNLOAD_BUDGET_S, never past the deadline the sync passes, and the files that do
not fit the time left wait for the next run without spending an attempt. A separate file from
test_mailon_large_file_links.py because it pins the run's retry phase, not the link kinds.
"""
from __future__ import annotations

import http.server
import sys
import threading
import time
import types
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
for name in ("pyotp", "dotenv", "bs4"):
    if name not in sys.modules:
        try:
            __import__(name)
        except ImportError:
            stub = types.ModuleType(name)
            stub.TOTP = stub.load_dotenv = stub.BeautifulSoup = object  # type: ignore[attr-defined]
            sys.modules[name] = stub
sys.path.insert(0, str(ROOT / "skills/mail/vendor"))

from mailon import main as mailon_main  # noqa: E402
from mailon import scraper as scraper_mod  # noqa: E402
from mailon.state import StateDB  # noqa: E402

SLOW_BODY = bytes(range(256)) * 256  # 64 KiB


class _SlowHandler(http.server.BaseHTTPRequestHandler):
    """Sends the whole file in 16 pieces 0.1 s apart (1.6 s), like the slow webmail."""
    requests = 0

    def do_GET(self):  # noqa: N802
        _SlowHandler.requests += 1
        self.send_response(200)
        self.send_header("Content-Length", str(len(SLOW_BODY)))
        self.end_headers()
        piece = len(SLOW_BODY) // 16
        for start in range(0, len(SLOW_BODY), piece):
            self.wfile.write(SLOW_BODY[start:start + piece])
            self.wfile.flush()
            time.sleep(0.1)

    def log_message(self, *args):
        pass


class _StallHandler(http.server.BaseHTTPRequestHandler):
    """Sends 1 KiB of a 10 MiB file, then nothing until released."""
    release = threading.Event()

    def do_GET(self):  # noqa: N802
        self.send_response(200)
        self.send_header("Content-Length", str(10 * 1024 * 1024))
        self.end_headers()
        self.wfile.write(b"x" * 1024)
        self.wfile.flush()
        _StallHandler.release.wait(30)

    def log_message(self, *args):
        pass


def _serve(handler, monkeypatch):
    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    # A large-file link is fetched without the browser, so no fake browser is needed.
    monkeypatch.setattr(scraper_mod, "LARGE_FILE_HOSTS", frozenset({"127.0.0.1"}))
    return httpd, f"http://127.0.0.1:{httpd.server_address[1]}/bigfileDownload/x/c.hwpx"


@pytest.fixture
def slow(monkeypatch):
    _SlowHandler.requests = 0
    httpd, url = _serve(_SlowHandler, monkeypatch)
    yield url
    httpd.shutdown()


@pytest.fixture
def stalled(monkeypatch):
    _StallHandler.release.clear()
    httpd, url = _serve(_StallHandler, monkeypatch)
    yield url
    _StallHandler.release.set()
    httpd.shutdown()


def _scraper(tmp_path, sync_budget_s):
    """A sync scraper: ``sync_budget_s`` stands in for the sync's 90 s."""
    s = object.__new__(scraper_mod.InboxScraper)
    s.attachments_dir = tmp_path / "att"
    s.large_download_budget_s = sync_budget_s
    return s


def _failed_row(tmp_path, href):
    """One attachment that failed an hour ago, so its retry wait (30 min) is over."""
    db = StateDB(tmp_path / "state.db")
    db.record_attachment("9900001", filename="c.hwpx", href=href, status="fail",
                         error_msg="large download still unfinished after 90s")
    with db._conn() as c:
        c.execute("UPDATE attachments SET last_attempt = last_attempt - 3600")
        c.commit()
    return db


def test_a_slow_file_the_sync_budget_cuts_is_saved_by_the_retry_phase(tmp_path, slow):
    # Given: a 1.6 s download and a sync budget of 0.5 s (the 90 s of a ~14 KB/s day).
    db = _failed_row(tmp_path, slow)
    s = _scraper(tmp_path, 0.5)

    # When: the retry phase runs with plenty of the run's time left.
    result = s.retry_failed_attachments(db, deadline=time.monotonic() + 300)

    # Then: the whole file is saved and recorded ok, and the scraper's own budget is back to
    # the sync's for whatever the run does next.
    assert result == (1, 0)
    assert db.attachment_record("9900001", "c.hwpx")["status"] == "ok"
    assert (tmp_path / "att" / "9900001" / "c.hwpx").read_bytes() == SLOW_BODY
    assert (s.large_download_budget_s, s.download_deadline) == (0.5, None)


def test_without_a_deadline_the_retry_keeps_the_sync_budget(tmp_path, slow):
    # Given / When: the same file, retried the old way (no deadline passed).
    db = _failed_row(tmp_path, slow)
    result = _scraper(tmp_path, 0.5).retry_failed_attachments(db)

    # Then: it stops at the sync's budget again and stays 'fail' (what 2026-12-09 saw).
    assert result == (0, 1)
    record = db.attachment_record("9900001", "c.hwpx")
    assert (record["status"], record["attempts"]) == ("fail", 2)


def test_a_retry_phase_out_of_time_leaves_the_file_for_the_next_run(tmp_path, slow):
    # Given: less than RETRY_MIN_START_S left before the run's retry deadline.
    db = _failed_row(tmp_path, slow)
    left_s = scraper_mod.RETRY_MIN_START_S - 1

    # When
    result = _scraper(tmp_path, 0.5).retry_failed_attachments(
        db, deadline=time.monotonic() + left_s)

    # Then: nothing is fetched, and the row keeps its attempt count and failure for later.
    assert result == (0, 0)
    assert _SlowHandler.requests == 0
    record = db.attachment_record("9900001", "c.hwpx")
    assert (record["status"], record["attempts"]) == ("fail", 1)


def test_a_retried_download_ends_at_the_phase_deadline_not_its_own_budget(
        tmp_path, stalled, monkeypatch):
    # Given: a server that stops after 1 KiB, a 600 s per-file budget, and 1.5 s left in the
    # phase (the start threshold lowered so the file is still started).
    monkeypatch.setattr(scraper_mod, "RETRY_MIN_START_S", 0.5)
    monkeypatch.setattr(scraper_mod, "BUDGETED_READ_TIMEOUT_S", 0.5)
    db = _failed_row(tmp_path, stalled)
    started = time.monotonic()

    # When
    result = _scraper(tmp_path, 0.5).retry_failed_attachments(db, deadline=started + 1.5)

    # Then: the phase deadline cuts it within seconds, it stays 'fail', and no partial file
    # is left on disk.
    assert result == (0, 1)
    assert time.monotonic() - started < 10
    assert db.attachment_record("9900001", "c.hwpx")["status"] == "fail"
    assert not list((tmp_path / "att" / "9900001").glob("*"))


def test_the_sync_passes_the_retry_phase_deadline_from_the_run_start(tmp_path, monkeypatch):
    # Given: a sync whose pass only records the deadline it was given.
    seen: list[float] = []

    def sync_once(_browser, _cfg, _db, _folders, _args, _since, _counted, *, retry_until):
        seen.append(retry_until)
        return 0, 0

    class _Db:
        def __init__(self, _path) -> None:
            pass

        def start_run(self) -> int:
            return 1

        def finish_run(self, *_a, **_k) -> None:
            pass

        def attachment_stats(self) -> dict:
            return {"ok": 0, "fail": 0}

    monkeypatch.setattr(mailon_main, "load_config", lambda: SimpleNamespace(
        logs_dir=tmp_path / "logs", state_db_path=tmp_path / "state.db"))
    monkeypatch.setattr(mailon_main, "_setup_logging", lambda *_a, **_k: None)
    monkeypatch.setattr(mailon_main, "StateDB", _Db)
    monkeypatch.setattr(mailon_main, "_make_browser", lambda _cfg: SimpleNamespace(close=lambda: None))
    monkeypatch.setattr(mailon_main, "_sync_once", sync_once)
    monkeypatch.delenv("MAILON_SYNC_RETRY_PHASE_END_S", raising=False)
    args = SimpleNamespace(folders="inbox", limit=1, full_scan=False, since_days=None)

    # When
    before = time.monotonic()
    assert mailon_main.cmd_sync(args) == 0
    after = time.monotonic()

    # Then: the retry phase ends SYNC_RETRY_PHASE_END_S after the run started, inside the wrapper's 900 s.
    end_s = mailon_main.SYNC_RETRY_PHASE_END_S
    assert before + end_s <= seen[0] <= after + end_s
    assert end_s < 900
