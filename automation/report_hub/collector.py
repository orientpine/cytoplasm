"""Report hub collector: poll #agents-log through the hub bot and load SQLite.

Runs as the ops account. On every start it re-fetches Discord history after the
persisted watermark (full history on first run), so restarts backfill any
messages missed while the collector was down. Non-conformant messages are
never written to the main table; they are appended to a quarantine JSONL log.

A bot that Discord refuses (401, 403) stops reading: one line in the log, one on the
dashboard, and one try an hour until it is let in again. A restart, which a new token
needs anyway, tries at once.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import logging
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Final

from automation.report_hub.classify import AcceptedReport, classify_message
from automation.report_hub.registry import PeerRegistry, load_registry
from automation.report_hub.store import ReportRow, ReportStore, utc_now_iso

DISCORD_API: Final = "https://discord.com/api/v10"
USER_AGENT: Final = "DiscordBot (https://github.com/orientpine/autophagy-agents, 0)"
PAGE_LIMIT: Final = 100
REFUSED_WAIT_SECONDS: Final = 3600.0
#: Failures in a row before the wait grows, and how long it may get.
FAILURES_BEFORE_WAIT: Final = 3
LONGEST_WAIT_SECONDS: Final = 300.0
_NO_CHANNEL: Final = "보고 채널을 찾지 못해 새 보고를 읽지 않고 있어요. 채널 이름을 되돌리면 한 시간 안에 이어서 읽고, 설정을 고쳤으면 수집 서비스를 다시 시작해야 해요."
_REFUSED: Final = {
    401: "디스코드가 보고 모음 봇의 토큰을 거절해 새 보고를 읽지 않고 있어요. 토큰을 바꾸고 수집 서비스를 다시 시작하면 바로 이어서 읽어요.",
    403: "디스코드가 보고 모음 봇에게 채널을 보여 주지 않아 새 보고를 읽지 않고 있어요. 봇 권한을 고치면 한 시간 안에 이어서 읽어요.",
}

logger = logging.getLogger("report_hub.collector")


class CollectorConfigError(RuntimeError):
    """The environment does not provide a usable collector configuration."""


def _require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise CollectorConfigError(f"missing required environment variable {name}")
    return value


class DiscordReader:
    """Minimal authenticated read-only Discord REST client for the hub bot."""

    def __init__(self, token: str) -> None:
        self._headers = {
            "Authorization": f"Bot {token}",
            "User-Agent": USER_AGENT,
        }

    def _get(self, path: str) -> Any:
        request = urllib.request.Request(f"{DISCORD_API}{path}", headers=self._headers)
        while True:
            try:
                with urllib.request.urlopen(request, timeout=30) as response:  # noqa: S310
                    return json.loads(response.read().decode("utf-8"))
            except urllib.error.HTTPError as error:
                if error.code != 429:
                    raise
                retry_after = error.headers.get("Retry-After")
                time.sleep(float(retry_after) if retry_after else 1.0)
            except urllib.error.URLError:
                raise
            except (OSError, http.client.HTTPException, ValueError) as error:  # broke off while the answer was read
                raise urllib.error.URLError(error) from error

    def resolve_channel_id(self, guild_id: str, channel_name: str) -> str:
        channels = self._get(f"/guilds/{guild_id}/channels")
        for channel in channels:
            if channel.get("name") == channel_name:
                return str(channel["id"])
        raise CollectorConfigError(f"channel #{channel_name} not found in guild")

    def messages_after(self, channel_id: str, after: str | None) -> list[dict[str, Any]]:
        """One ascending page of up to PAGE_LIMIT messages newer than `after`."""
        anchor = after if after is not None else "0"
        page = self._get(f"/channels/{channel_id}/messages?after={anchor}&limit={PAGE_LIMIT}")
        return sorted(page, key=lambda message: int(message["id"]))


def _quarantine(log_path: Path, message: dict[str, Any], reason: str) -> None:
    content = str(message.get("content", ""))
    record = {
        "quarantined_at": utc_now_iso(),
        "message_id": str(message["id"]),
        "author_id": str(message["author"]["id"]),
        "author_name": str(message["author"].get("username", "")),
        "reason": reason,
        "content_sha256": hashlib.sha256(content.encode("utf-8")).hexdigest(),
        "content_excerpt": content[:120],
    }
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _ingest_message(
    store: ReportStore,
    registry: PeerRegistry,
    quarantine_log: Path,
    channel_id: str,
    message: dict[str, Any],
) -> str:
    """Classify one Discord message and persist the outcome. Returns the verdict."""
    author = message["author"]
    outcome = classify_message(
        content=str(message.get("content", "")),
        author_bot_user_id=str(author["id"]),
        registry=registry,
    )
    if isinstance(outcome, AcceptedReport):
        report = outcome.report
        store.upsert_report(
            ReportRow(
                message_id=str(message["id"]),
                channel_id=channel_id,
                author_id=str(author["id"]),
                author_name=str(author.get("username", "")),
                agent_id=report.agent_id,
                task_id=report.task_id,
                status=report.status.value,
                summary=report.summary,
                links=report.links,
                report_timestamp=report.timestamp.isoformat(),
                discord_timestamp=str(message.get("timestamp", "")),
                registered=outcome.registered,
                registration_note=outcome.registration_note,
                collected_at=utc_now_iso(),
            )
        )
        return outcome.registration_note
    _quarantine(quarantine_log, message, outcome.reason)
    return "quarantined"


def collect_new_messages(
    reader: DiscordReader,
    store: ReportStore,
    registry: PeerRegistry,
    quarantine_log: Path,
    channel_id: str,
) -> int:
    """Drain every message newer than the watermark; advance it per page."""
    processed = 0
    while True:
        page = reader.messages_after(channel_id, store.watermark())
        if not page:
            return processed
        for message in page:
            verdict = _ingest_message(store, registry, quarantine_log, channel_id, message)
            logger.info("message %s -> %s", message["id"], verdict)
            processed += 1
        store.set_watermark(str(page[-1]["id"]))
        if len(page) < PAGE_LIMIT:
            return processed


class Poller:
    """Reads the channel again and again; ``tick`` returns how long to wait before the next one."""

    def __init__(
        self, reader: DiscordReader, store: ReportStore, registry: PeerRegistry, quarantine_log: Path,
        *, guild_id: str, channel_name: str, poll_seconds: float,
    ) -> None:
        self._reader, self._store, self._registry, self._quarantine_log = reader, store, registry, quarantine_log
        self._guild_id, self._channel_name, self._poll_seconds = guild_id, channel_name, poll_seconds
        self._channel_id = ""
        self._failures = 0
        self._stopped: str | None = None  # why it stopped, "" while it reads; not known before the first answer

    def tick(self) -> float:
        try:
            if not self._channel_id:
                self._channel_id = self._reader.resolve_channel_id(self._guild_id, self._channel_name)
                logger.info("collector online; polling #%s every %.0fs", self._channel_name, self._poll_seconds)
            collect_new_messages(self._reader, self._store, self._registry, self._quarantine_log, self._channel_id)
        except CollectorConfigError as error:
            return self._stop(_NO_CHANNEL, error)
        except urllib.error.URLError as error:
            code = error.code if isinstance(error, urllib.error.HTTPError) else 0
            if code in _REFUSED:
                return self._stop(_REFUSED[code], error)
            if code == 404:  # deleted, perhaps made again under the same name: look it up at the next try
                self._channel_id = ""
                return self._stop(_NO_CHANNEL, error)
            self._failures += 1
            wait = self._poll_seconds
            if self._failures >= FAILURES_BEFORE_WAIT:
                steps = min(self._failures - FAILURES_BEFORE_WAIT + 1, 10)
                wait = max(wait, min(wait * 2 ** steps, LONGEST_WAIT_SECONDS))
            logger.warning("discord fetch failed, retrying in %.0fs: %s", wait, error)
            return wait
        if self._stopped != "":  # after a stop, and once at the start: an earlier run may have left its reason
            logger.info("reading")
            self._store.set_stopped("")
        self._failures, self._stopped = 0, ""
        return self._poll_seconds

    def _stop(self, reason: str, error: Exception) -> float:
        if self._stopped != reason:
            logger.error("reading stopped, one try an hour from now on: %s (%s)", reason, error)
            self._store.set_stopped(reason)
        self._stopped = reason
        return REFUSED_WAIT_SECONDS


def main() -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    token = _require_env("DISCORD_BOT_TOKEN")
    guild_id = _require_env("REPORT_HUB_GUILD_ID")
    channel_name = os.environ.get("REPORT_HUB_CHANNEL_NAME", "agents-log")
    database_path = Path(_require_env("REPORT_HUB_DB"))
    quarantine_log = Path(_require_env("REPORT_HUB_QUARANTINE_LOG"))
    peers_file = Path(_require_env("REPORT_HUB_PEERS_FILE"))
    poll_seconds = float(os.environ.get("REPORT_HUB_POLL_SECONDS", "10"))

    registry = load_registry(peers_file)
    store = ReportStore(database_path)
    poller = Poller(DiscordReader(token), store, registry, quarantine_log,
                    guild_id=guild_id, channel_name=channel_name, poll_seconds=poll_seconds)
    while True:
        time.sleep(poller.tick())


if __name__ == "__main__":
    sys.exit(main())
