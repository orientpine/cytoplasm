"""Existing configs stop scanning dead Hermes and Discord sources, retaining other documents.

2026-12-10: the old team guild is unused and no live bot of the node is a member, so an
existing config with only ``discord.enabled`` must stop reading Discord (no token read,
no request, no doctor warning) while already indexed team documents and cursors stay.
"""
import json
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from automation.doctor import scheduled
from automation.rag_ingest import statefile
from automation.rag_ingest.config import load_config
from automation.rag_ingest.pipeline import collect_documents, run_pipeline
from automation.rag_ingest.sources import discord_team
from tests.unit.test_rag_ingest_config import write_config


def test_existing_config_disables_only_legacy_inputs(tmp_path):
    path = write_config(tmp_path)
    raw = json.loads(path.read_text())
    raw["hermes_db"] = str(tmp_path / "state.db")
    raw["discord"] = {"enabled": True, "guild_id": "guild"}
    path.write_text(json.dumps(raw))
    config = load_config(path)  # no DISCORD_BOT_TOKEN in secrets: reading it would raise
    assert config.hermes_db is None
    assert config.discord is None
    assert config.discord_token == ""
    assert config.wiki_dir == tmp_path / "wiki"


def test_legacy_inputs_can_be_explicitly_reenabled(tmp_path):
    path = write_config(tmp_path)
    raw = json.loads(path.read_text())
    raw.update({"hermes_db": str(tmp_path / "state.db"), "index_hermes_conversations": True,
                "discord": {"enabled": True, "guild_id": "guild", "index_team": True,
                            "index_agents_log": True}})
    path.write_text(json.dumps(raw))
    secrets = tmp_path / "secrets"
    secrets.write_text(secrets.read_text() + "DISCORD_BOT_TOKEN=test-token\n")
    config = load_config(path)
    assert config.hermes_db == tmp_path / "state.db"
    assert config.discord.team_channel == "team"
    assert config.discord.agents_log_channel == "agents-log"


def test_agents_log_alone_keeps_team_off(tmp_path):
    path = write_config(tmp_path)
    raw = json.loads(path.read_text())
    raw["discord"] = {"enabled": True, "guild_id": "guild", "index_agents_log": True}
    path.write_text(json.dumps(raw))
    secrets = tmp_path / "secrets"
    secrets.write_text(secrets.read_text() + "DISCORD_BOT_TOKEN=test-token\n")
    config = load_config(path)
    assert config.discord.team_channel == ""
    assert config.discord.agents_log_channel == "agents-log"


class _Client:
    def load_memory(self, *_a: Any) -> dict[str, Any]:
        return {}

    def delete_memory(self, *_a: Any) -> dict[str, Any]:
        raise AssertionError("indexed documents must stay")


def test_existing_discord_config_goes_quiet_and_keeps_indexed_team_chat(tmp_path, monkeypatch):
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    path = write_config(tmp_path)
    raw = json.loads(path.read_text())
    raw["discord"] = {"enabled": True, "guild_id": "guild", "team_channel": "team",
                      "agents_log_channel": "agents-log", "token_env": "DISCORD_BOT_TOKEN"}
    (home / ".hermes/rag-ingest").mkdir(parents=True)
    config_path = home / ".hermes/rag-ingest/config.json"
    config_path.write_text(json.dumps(raw))
    for name in ("wiki", "notes/meetings"):
        (tmp_path / name).mkdir(parents=True, exist_ok=True)
    config = load_config(config_path)
    state = statefile.load_state(config.state_path)
    statefile.record_document(state, "team:1-2", "fp", ["point"], "2026-09-03T00:00:00Z")
    statefile.apply_cursor_updates(state, {"discord:team": "2"})
    statefile.save_state(config.state_path, state)
    config.health_path.write_text(json.dumps(
        {"skipped": {"discord": {"streak": 6, "since": "x", "reason": "HTTP 404"}}}))

    def no_request(*_a):
        raise AssertionError("a disabled Discord source makes no request")

    monkeypatch.setattr(discord_team, "_request", no_request)
    pending, _ = run_pipeline(config, {"wiki", "notes", "meetings", "discord"}, client=_Client())

    assert pending == 0
    assert json.loads(config.health_path.read_text())["skipped"] == {}
    kept = statefile.load_state(config.state_path)
    assert "team:1-2" in kept["documents"]
    assert kept["cursors"] == {"discord:team": "2"}
    checks = scheduled.observe(home, tmp_path, lambda *_a: (0, ""),
                               datetime(2026, 12, 10, 3, tzinfo=timezone.utc))
    assert [check.name for check in checks if check.name.startswith("rag-ingest-")] == []


def test_disabled_agents_log_is_neither_resolved_nor_fetched(tmp_path, monkeypatch):
    from tests.unit.test_rag_ingest_discord_identity import _config

    config = _config(tmp_path)
    config = replace(config, discord=replace(config.discord, agents_log_channel=""))
    requests = []

    def request(path, _token, _log):
        requests.append(path)
        if path.startswith("/guilds/"):
            return [{"id": "team-id", "name": "team"}]
        if path == "/users/@me":
            return {"id": "self"}
        return []

    monkeypatch.setattr(discord_team, "_request", request)
    state = {"sources": {"old-conversation": {"point_ids": ["point"]}}}
    docs, present = collect_documents(config, state, set(), {"discord"}, [], [], {})
    assert docs == []
    assert present == {}
    assert any("/channels/team-id/messages" in path for path in requests)
    assert state["sources"]["old-conversation"]["point_ids"] == ["point"]


def test_disabled_team_is_neither_resolved_nor_fetched(tmp_path, monkeypatch):
    from tests.unit.test_rag_ingest_discord_identity import _config

    config = _config(tmp_path)
    config = replace(config, discord=replace(config.discord, team_channel=""))
    requests = []

    def request(path, _token, _log):
        requests.append(path)
        if path.startswith("/guilds/"):
            return [{"id": "log-id", "name": "agents-log"}, {"id": "team-id", "name": "team"}]
        if path == "/users/@me":
            return {"id": "self"}
        return []

    monkeypatch.setattr(discord_team, "_request", request)
    log_lines, skipped = [], {}
    docs, _ = collect_documents(config, {}, set(), {"discord"}, [], log_lines, skipped)
    assert docs == []
    assert any("/channels/log-id/messages" in path for path in requests)
    assert not any("team-id" in path for path in requests)
    assert (log_lines, skipped) == ([], {})
