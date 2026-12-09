"""The deployed rag_ingest copy imports the release root's notice_bot exactly as the cron tick does.

The deployer ships only ``automation/rag_ingest`` to ``~/.hermes/rag_ingest_runtime/rag_ingest``;
``load_config`` now imports ``automation.notice_bot``, which lives only in the release root. The
watcher script puts that root on ``sys.path`` before the runtime copy. This drives the real watcher
file for its path setup (not its ``__main__`` tick, which would reach the network) in a child with a
fresh interpreter, so a packaging gap fails here instead of on every production tick. A new file
because the watcher subprocess test pins the flock contract with a stub package.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import unit_node

_REPO = Path(__file__).resolve().parents[2]
_WATCH = _REPO / "automation/rag_ingest/cron/rag_ingest_watch.py"
_CHILD = """
import json, runpy, sys
from pathlib import Path
runpy.run_path(sys.argv[1], run_name="rag_ingest_watch")
from rag_ingest.config import load_config
import automation.notice_bot, rag_ingest
config = load_config(Path(sys.argv[2]))
print(json.dumps({"package": rag_ingest.__file__, "sender": automation.notice_bot.__file__,
                  "token": config.discord_token}))
"""


def test_the_deployed_copy_reads_with_the_release_root_sender(tmp_path: Path) -> None:
    home = tmp_path / "home"
    runtime = home / ".hermes/rag_ingest_runtime/rag_ingest"
    shutil.copytree(_REPO / "automation/rag_ingest", runtime,
                    ignore=shutil.ignore_patterns("cron", "__pycache__"))
    sender = home / ".hermes/notice-bot.json"
    sender.write_text(json.dumps({"token": "synthetic sender", "channel_id": "444444444444444444"}))
    sender.chmod(0o600)
    secrets = tmp_path / "secrets"
    secrets.write_text("RAG_MCP_API_KEY=k\nDISCORD_BOT_TOKEN=synthetic retired\n")
    config = tmp_path / "config.json"
    config.write_text(json.dumps({
        "mcp_base_url": "http://rag.example.invalid:8765", "secrets_file": str(secrets),
        "api_key_env": "RAG_MCP_API_KEY", "state_dir": str(tmp_path / "state"),
        "wiki_dir": str(tmp_path / "w"), "notes_dir": str(tmp_path / "n"),
        "meetings_dir": str(tmp_path / "n/m"), "perspective": {"agent_id": "agent"},
        "discord": {"enabled": True, "guild_id": "1", "index_team": True},
    }))

    child = subprocess.run(
        (sys.executable, "-c", _CHILD, str(_WATCH), str(config)),
        env={**unit_node.env(), "PATH": os.environ["PATH"], "HOME": str(home),
             "AUTOPHAGY_REPO_ROOT": str(_REPO)},
        cwd=tmp_path, capture_output=True, text=True, timeout=60, check=False,
    )

    assert child.returncode == 0, child.stderr
    seen = json.loads(child.stdout)
    assert Path(seen["package"]).is_relative_to(runtime)
    assert Path(seen["sender"]) == _REPO / "automation/notice_bot.py"
    assert seen["token"] == "synthetic sender"
