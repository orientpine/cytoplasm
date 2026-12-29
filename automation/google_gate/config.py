"""Render the fork's node-only Google listener without reading credentials."""
from __future__ import annotations

import argparse
import json
import re
from pathlib import Path
from typing import Final, NewType

from automation.doctor.guides import GWS_SCOPES
from automation.google_gate.token_client import GateError

Uid = NewType("Uid", int)
DiscordId = NewType("DiscordId", str)
Email = NewType("Email", str)
JOBS_SCOPES: Final = tuple(GWS_SCOPES.split(","))
DEFAULT_SCOPES: Final = (
    "openid", "https://www.googleapis.com/auth/userinfo.email",
    *(f"https://www.googleapis.com/auth/{name}" for name in (
        "calendar", "drive", "documents", "tasks", "gmail.readonly",
    )),
)

SINGLE_PORTS: Final = (3128, 3129, 3130)  # connect, google, discord
DORI_NAME: Final = "도리"
MAIL_GRANT: Final = "mail-send"
MAIL_SCOPE: Final = "https://www.googleapis.com/auth/gmail.send"


def uid(text: str) -> Uid:
    if not re.fullmatch(r"[0-9]+", text) or not 0 < int(text) < 2**32 - 1:
        raise GateError("uid-invalid")
    return Uid(int(text))


def discord_id(text: str) -> DiscordId:
    if not re.fullmatch(r"[0-9]{17,20}", text):
        raise GateError("id-invalid")
    return DiscordId(text)


def email(text: str) -> Email:
    if len(text) > 254 or not re.fullmatch(
        r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+(?:\.[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+)*"
        r"@(?:[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?\.)+"
        r"[A-Za-z]{2,63}", text,
    ):
        raise GateError("email-invalid")
    return Email(text)


def absolute_path(text: str) -> str:
    if not Path(text).is_absolute() or any(ord(c) < 32 for c in text):
        raise GateError("path-invalid")
    return text


def add_arguments(parser: argparse.ArgumentParser, required: bool = True) -> None:
    for role in ("relay", "agent", "operator"):
        parser.add_argument(f"--{role}-uid", type=uid, required=required)
    for name in ("owner-id", "owner-guild", "approval-channel"):
        parser.add_argument(f"--{name}", type=discord_id, required=required)
    parser.add_argument("--owner-email", type=email, action="extend", nargs="+", required=required)
    parser.add_argument("--bot-token-file", type=absolute_path, required=required)
    parser.add_argument("--state", type=absolute_path, default="/var/lib/dori-gate")
    parser.add_argument("--dori-name")
    for name in ("dir", "remote", "key", "prefix"):
        parser.add_argument(f"--vault-{name}")


def _common(args: argparse.Namespace) -> dict[str, object]:
    return {
        "state": args.state, "dori_name": args.dori_name or DORI_NAME,
        "listen": {"connect": None, "google": 3129, "discord": None},
        "proc_tcp_paths": ["/proc/net/tcp", "/proc/net/tcp6"],
        "owner_id": args.owner_id, "owner_guild": args.owner_guild,
        "owner_emails": args.owner_email,
        "owner_proof": {"token_file": args.bot_token_file, "max_age_hours": 24},
        "approval": {"channel_id": args.approval_channel, "poll_seconds": 20},
        "limits": {"deletes_per_hour": 10, "writes_per_owner_message": 30},
        "google_scopes": DEFAULT_SCOPES,
        "connect_allow": [], "discord_api_base": "https://discord.com/api/v10",
        "tokeninfo_url": "https://oauth2.googleapis.com/tokeninfo",
    }


def render_single(args: argparse.Namespace, dori_uid: int, connect_allow: list[str] | None = None) -> str:
    """One host, one Dori: root administers, no account gets a token, and mail goes only from a card.

    `connect_allow` is given with the firewall: the Dori then reaches the web and Discord through the gate's ports."""
    data = {
        **_common(args), "clients": [dori_uid], "admins": [0],
        "mail_send": {"grant": MAIL_GRANT}, "grants": {MAIL_GRANT: {"scopes": [MAIL_SCOPE]}},
    }
    if connect_allow is not None:
        connect, google, discord = SINGLE_PORTS
        data.update(listen={"connect": connect, "google": google, "discord": discord}, connect_allow=connect_allow)
        # Cards here are pressed as reactions; the gate needs no Discord session of its own to watch buttons.
        data["owner_proof"] = {"token_file": args.bot_token_file, "max_age_hours": 24, "card_answers": False}
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"


def render(args: argparse.Namespace) -> str:
    if len({args.relay_uid, args.agent_uid, args.operator_uid}) != 3:
        raise GateError("uids-must-differ")
    vault = (args.vault_dir, args.vault_remote, args.vault_key, args.vault_prefix)
    if any(vault) and not all(vault):
        raise GateError("vault-incomplete")
    data = {
        **_common(args), "clients": [args.relay_uid], "admins": [args.operator_uid],
        "token_clients": [args.agent_uid],
        "grants": {"jobs": {"scopes": JOBS_SCOPES, "token_file": "jobs-token.json"}},
    }
    if all(vault):
        absolute_path(args.vault_dir)
        absolute_path(args.vault_key)
        if (not args.vault_remote or any(c.isspace() for c in args.vault_remote)
                or args.vault_remote.startswith("-") or not args.vault_prefix
                or Path(args.vault_prefix).is_absolute() or ".." in Path(args.vault_prefix).parts):
            raise GateError("vault-invalid")
        data["vault"] = {"dir": args.vault_dir, "remote": args.vault_remote,
                         "ssh_key": args.vault_key, "allowed_prefix": args.vault_prefix}
    return json.dumps(data, ensure_ascii=False, indent=2) + "\n"
