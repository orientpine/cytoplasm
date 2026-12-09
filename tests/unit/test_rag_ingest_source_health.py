"""The Discord source reads with the node's live sender, and a skipped source is never silent.

2026-12-09: the Discord source still read the retired agent bot's credential from the
secrets file. Every 10-minute tick logged ``WARN discord source skipped this run: HTTP
Error 401`` and exited 0, so the job stayed green and doctor said nothing while team chat
went unindexed for weeks. A new file because the existing rag_ingest test files pin other
contracts (config shape, pipeline delivery, peer-report identity).
"""
from __future__ import annotations

import dataclasses
import io
import json
import urllib.error
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest

from automation.doctor import scheduled
from automation.install.checks import Status
from automation.rag_ingest import pipeline, statefile
from automation.rag_ingest.config import DiscordSourceConfig, IngestConfig, ObsidianSourceConfig, load_config
from automation.rag_ingest.pipeline import run_pipeline
from automation.rag_ingest.sources import discord_team
from automation.rag_ingest.sources.obsidian import ObsidianSyncError

LIVE = "synthetic live sender credential"
RETIRED = "synthetic retired agent credential"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=timezone.utc)


def _install_sender(home: Path) -> None:
    path = home / ".hermes/notice-bot.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"token": LIVE, "channel_id": "444444444444444444"}))
    path.chmod(0o600)


def _config_file(tmp_path: Path) -> Path:
    secrets = tmp_path / "secrets"
    secrets.write_text(f"RAG_MCP_API_KEY=k\nDISCORD_BOT_TOKEN={RETIRED}\n", encoding="utf-8")
    path = tmp_path / "config.json"
    path.write_text(json.dumps({
        "mcp_base_url": "http://rag.example.invalid:8765", "secrets_file": str(secrets),
        "api_key_env": "RAG_MCP_API_KEY", "state_dir": str(tmp_path / "state"),
        "wiki_dir": str(tmp_path / "wiki"), "notes_dir": str(tmp_path / "notes"),
        "meetings_dir": str(tmp_path / "notes/meetings"), "perspective": {"agent_id": "agent"},
        "discord": {"enabled": True, "guild_id": "1", "team_channel": "team", "index_team": True},
    }), encoding="utf-8")
    return path


def test_discord_source_reads_with_the_installed_node_sender(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    _install_sender(tmp_path)
    assert load_config(_config_file(tmp_path)).discord_token == LIVE


def test_without_an_installed_sender_the_secrets_file_still_serves(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    assert load_config(_config_file(tmp_path)).discord_token == RETIRED


def _ingest_config(tmp_path: Path, token: str = RETIRED) -> IngestConfig:
    for name in ("wiki", "notes/meetings"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    return IngestConfig(
        mcp_base_url="http://fake:8765", api_key="k", state_dir=tmp_path / "state",
        wiki_dir=tmp_path / "wiki", notes_dir=tmp_path / "notes",
        meetings_dir=tmp_path / "notes/meetings", hermes_db=None, perspective={"agent_id": "agent"},
        discord=DiscordSourceConfig(True, "1", "team", "", "DISCORD_BOT_TOKEN"), discord_token=token,
    )


class _Client:
    def load_memory(self, *_a: Any) -> dict[str, Any]:
        return {}

    def delete_memory(self, *_a: Any) -> dict[str, Any]:
        return {}


def _discord(monkeypatch, *, status: int, me: str = "900") -> list[str]:
    seen: list[str] = []

    def fake_urlopen(request, timeout: float):  # noqa: ARG001
        url = request.full_url
        seen.append(url)
        if status != 200:
            raise urllib.error.HTTPError(url, status, "Unauthorized", {}, None)  # type: ignore[arg-type]
        if url.endswith("/channels"):
            body: Any = [{"id": "10", "name": "team"}]
        elif url.endswith("/users/@me"):
            body = {"id": me}
        else:
            body = [{"id": "20", "content": "hello", "author": {"username": "member"}}]
        return io.BytesIO(json.dumps(body).encode())

    monkeypatch.setattr(discord_team.urllib.request, "urlopen", fake_urlopen)
    return seen


def _health(config: IngestConfig) -> dict[str, Any]:
    return json.loads((config.state_dir / "source-health.json").read_text())["skipped"]


@pytest.mark.parametrize("status", [401, 404])  # retired credential; sender not in the guild yet
def test_each_skipped_tick_counts_and_a_read_clears_it(tmp_path: Path, monkeypatch, status: int) -> None:
    config = _ingest_config(tmp_path)
    _discord(monkeypatch, status=status)
    for _ in range(2):
        run_pipeline(config, {"discord"}, client=_Client())  # type: ignore[arg-type]
    row = _health(config)["discord"]
    assert (row["streak"], row["reason"]) == (2, f"HTTP {status}")

    _discord(monkeypatch, status=200)
    run_pipeline(config, {"discord"}, client=_Client())  # type: ignore[arg-type]
    assert _health(config) == {}


def test_a_run_that_does_not_try_discord_keeps_its_count(tmp_path: Path, monkeypatch) -> None:
    config = _ingest_config(tmp_path)
    _discord(monkeypatch, status=401)
    run_pipeline(config, {"discord"}, client=_Client())  # type: ignore[arg-type]
    run_pipeline(config, {"wiki"}, client=_Client())  # type: ignore[arg-type]
    assert _health(config)["discord"]["streak"] == 1


def test_a_source_turned_off_drops_its_old_count(tmp_path: Path, monkeypatch) -> None:
    config = _ingest_config(tmp_path)
    _discord(monkeypatch, status=401)
    run_pipeline(config, {"discord"}, client=_Client())  # type: ignore[arg-type]
    run_pipeline(dataclasses.replace(config, discord=None), {"wiki"}, client=_Client())  # type: ignore[arg-type]
    assert _health(config) == {}


@pytest.mark.parametrize("stored", [{"skipped": None}, [], {"skipped": {"discord": {"streak": "x"}}}])
def test_a_damaged_count_file_starts_over(tmp_path: Path, monkeypatch, stored: Any) -> None:
    config = _ingest_config(tmp_path)
    config.state_dir.mkdir()
    config.health_path.write_text(json.dumps(stored))
    _discord(monkeypatch, status=401)
    run_pipeline(config, {"discord"}, client=_Client())  # type: ignore[arg-type]
    assert _health(config)["discord"]["streak"] == 1


@pytest.mark.parametrize(("healthy", "expected"), [(False, {"obsidian"}), (True, set())])
def test_an_obsidian_mirror_counts_only_when_none_is_usable(
    tmp_path: Path, monkeypatch, healthy: bool, expected: set[str]
) -> None:
    def fail_sync(_config: Any) -> None:
        raise ObsidianSyncError("remote unreachable")

    monkeypatch.setattr(pipeline, "sync_mirror", fail_sync)
    monkeypatch.setattr(pipeline, "mirror_is_healthy", lambda _path: healthy)
    monkeypatch.setattr(pipeline, "scan_obsidian", lambda *_a: ([], set()))
    obsidian = ObsidianSourceConfig(True, "https://example.invalid/vault.git", tmp_path / "m", tmp_path / "k")
    config = dataclasses.replace(_ingest_config(tmp_path), discord=None, obsidian=obsidian)
    run_pipeline(config, {"obsidian"}, client=_Client())  # type: ignore[arg-type]
    assert set(_health(config)) == expected


def test_a_new_sender_refreshes_the_cached_self_identity(tmp_path: Path, monkeypatch) -> None:
    config = _ingest_config(tmp_path, LIVE)
    state = statefile.empty_state()
    state["discord_self_id"] = "111"  # cached under the retired credential
    statefile.save_state(config.state_path, state)
    seen = _discord(monkeypatch, status=200, me="900")
    run_pipeline(config, {"discord"}, client=_Client())  # type: ignore[arg-type]
    assert any(url.endswith("/users/@me") for url in seen)
    assert statefile.load_state(config.state_path)["discord_self_id"] == "900"


def _write_health(home: Path, streak: int) -> None:
    path = home / ".hermes/rag-ingest/source-health.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"skipped": {"discord": {"streak": streak, "reason": "HTTP 401"}}}))


@pytest.mark.parametrize(("streak", "status"), [(1, Status.WARN), (5, Status.WARN), (6, Status.FAIL)])
def test_doctor_tells_a_skipped_rag_source(tmp_path: Path, streak: int, status: Status) -> None:
    _write_health(tmp_path, streak)
    checks = [c for c in scheduled.observe(tmp_path, tmp_path, lambda *_a: (0, ""), NOW)
              if c.name.startswith("rag-ingest")]
    assert [(c.name, c.status) for c in checks] == [("rag-ingest-discord", status)]
    assert "HTTP 401" in checks[0].detail


def test_doctor_reads_the_count_where_the_config_keeps_its_state(tmp_path: Path) -> None:
    elsewhere = tmp_path / "state-elsewhere"
    elsewhere.mkdir()
    (elsewhere / "source-health.json").write_text(
        json.dumps({"skipped": {"discord": {"streak": 6, "reason": "HTTP 404"}}}))
    config = tmp_path / ".hermes/rag-ingest/config.json"
    config.parent.mkdir(parents=True)
    config.write_text(json.dumps({"state_dir": str(elsewhere)}))
    checks = [(c.name, c.status) for c in scheduled.observe(tmp_path, tmp_path, lambda *_a: (0, ""), NOW)
              if c.name.startswith("rag-ingest")]
    assert checks == [("rag-ingest-discord", Status.FAIL)]


def test_doctor_is_quiet_when_every_source_reads(tmp_path: Path) -> None:
    path = tmp_path / ".hermes/rag-ingest/source-health.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"skipped": {}}))
    assert not [c for c in scheduled.observe(tmp_path, tmp_path, lambda *_a: (0, ""), NOW)
                if c.name.startswith("rag-ingest")]
