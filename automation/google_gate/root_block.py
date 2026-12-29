"""Owner root action, deliberately absent from release and deployment hooks."""
from __future__ import annotations

import argparse
import os
import pwd
import subprocess
import sys
import tempfile
from pathlib import Path

from automation.dori_pin import PinError
from automation.google_gate import config, single_host
from automation.google_gate.root_assets import (
    Layout, account, authorized_key, command, install_file, node_units, pinned_assets, place_gate, start_gate, username,
)
from automation.google_gate.token_client import GateError


#: The only place that names a real host's folders.
LIVE = Layout(units=Path("/etc/systemd/system"), code=Path("/opt/dori-gate"), config=Path("/etc/dori-gate"),
              state=Path("/var/lib"))


def apply(layout: Layout, args: argparse.Namespace, staging: Path) -> None:
    if layout.record.exists():
        raise GateError("one-host-gate-installed")
    relay_home = layout.state / args.relay_user
    account(args.relay_user, relay_home, args.relay_uid)
    for directory in (relay_home, relay_home / ".ssh"):
        command(("install", "-d", "-m", "0700", "-o", args.relay_user, "-g", args.relay_user, str(directory)))
    place_gate(layout, args.gate_user, staging, Path(args.bot_token_file), args.client_secret_file)
    if args.vault_dir:
        command(("chown", "-R", f"{args.gate_user}:{args.gate_user}", args.vault_dir))
        os.chmod(args.vault_dir, 0o700)
        install_file(Path(args.vault_key), layout.state / args.gate_user / "vault-key", args.gate_user)
    keys = relay_home / ".ssh/authorized_keys"
    line = (staging / "authorized_keys").read_text(encoding="ascii")
    existing = keys.read_text(encoding="ascii") if keys.exists() else ""
    if line.strip() not in existing.splitlines():
        # Refuse a second unrestricted copy of the same key.
        material = line.split()[-1]
        if any(material in row.split() for row in existing.splitlines()):
            raise GateError("relay-key-already-present")
        with keys.open("a", encoding="ascii") as stream:
            stream.write(("\n" if existing and not existing.endswith("\n") else "") + line)
    os.chmod(keys, 0o600)
    relay = pwd.getpwnam(args.relay_user)
    os.chown(keys, relay.pw_uid, relay.pw_gid)
    start_gate()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true")
    modes.add_argument("--apply", action="store_true")
    modes.add_argument("--rollback", action="store_true")
    modes.add_argument("--check", action="store_true", help="one-host install: prove that mail waits for the owner")
    config.add_arguments(parser, required=False)
    parser.add_argument("--extras-checkout", "--fork-checkout", dest="fork_checkout", type=Path,
                        help="the dori-extras checkout on the pinned extras commit (~/.dori/extras); --fork-checkout is its former name")
    parser.add_argument("--client-secret-file", type=Path)
    parser.add_argument("--relay-key-file", type=Path)
    parser.add_argument("--pc-ip")
    single_host.add_arguments(parser)
    parser.add_argument("--gate-user", type=username, default="dori-gate")
    parser.add_argument("--relay-user", type=username, default="dori-gate-relay")
    try:
        args = parser.parse_args()
        # Said, not dropped: an owner who asked for the firewall must not read an OK that left it out.
        installs_one_host = args.dori_user and not (args.rollback or args.check)
        if (args.firewall or args.accept_risk) and not installs_one_host:
            raise GateError("option-only-for-one-host-install")
        if args.delete_keys and not args.rollback:
            raise GateError("option-needs-rollback")
        if (args.apply or args.rollback) and os.geteuid() != 0:
            raise GateError("root-required")
        if args.rollback:
            single_host.rollback(LIVE, args)
            print("GOOGLE_GATE_ROLLBACK_OK")
            return 0
        if args.check:
            single_host.check(LIVE, args)
            print("GOOGLE_GATE_CHECK_OK")
            return 0
        if args.dori_user:
            single_host.install(LIVE, args)
            print("GOOGLE_GATE_INSTALL_OK" if args.apply else "GOOGLE_GATE_DRYRUN_OK")
            return 0
        for key in ("fork_checkout", "client_secret_file", "relay_key_file", "pc_ip",
                    "relay_uid", "agent_uid", "operator_uid", "owner_id", "owner_guild",
                    "owner_email", "approval_channel", "bot_token_file"):
            if getattr(args, key) is None:
                raise GateError("arguments-required")
        if args.gate_user == args.relay_user:
            raise GateError("users-must-differ")
        secret_paths = [Path(args.bot_token_file), args.client_secret_file]
        if args.vault_key:
            secret_paths.append(Path(args.vault_key))
        for path in secret_paths:
            if not path.is_file() or path.stat().st_size == 0:
                raise GateError("secret-file-required")
        for path in (args.state, args.vault_dir, args.vault_key):
            if path is not None and any(c.isspace() for c in path):
                raise GateError("path-invalid")
        state = Path(args.state)
        if state.parent != Path("/var/lib") or state.name != args.gate_user:
            raise GateError("state-must-be-gate-home")
        writable = (state,)
        if args.vault_dir:
            directory = Path(args.vault_dir)
            if (len(directory.parts) < 3 or directory.parts[1] in {"home", "root"}
                    or directory in state.parents):
                raise GateError("vault-directory-invalid")
            writable = (*writable, directory)
        if any(path != path.resolve() for path in writable):
            raise GateError("directory-must-be-canonical")
        values = vars(args).copy()
        values["bot_token_file"] = str(Path(args.state) / "owner-bot-token")
        if args.vault_key:
            values["vault_key"] = str(Path(args.state) / "vault-key")
        rendered = config.render(argparse.Namespace(**values))
        if args.vault_dir:
            try:
                git = ("git", "-c", "safe.directory=*", "--git-dir", args.vault_dir)
                if (not (Path(args.vault_dir) / "HEAD").is_file()
                        or command((*git, "rev-parse", "--is-bare-repository")).strip() != b"true"
                        or command((*git, "remote", "get-url", "origin")).decode().strip() != args.vault_remote):
                    raise GateError("vault-clone-required")
            except (OSError, GateError):
                raise GateError("vault-clone-required") from None
        line = authorized_key(args.relay_key_file, args.pc_ip)
        with tempfile.TemporaryDirectory(prefix="google-gate-") as temporary:
            staging = Path(temporary)
            os.chmod(staging, 0o700)
            pinned_assets(args.fork_checkout, staging)
            node_units(staging, args.gate_user, writable)
            (staging / "config.json").write_text(rendered, encoding="utf-8")
            (staging / "authorized_keys").write_text(line, encoding="ascii")
            if args.apply:
                apply(LIVE, args, staging)
        print("GOOGLE_GATE_INSTALL_OK" if args.apply else "GOOGLE_GATE_DRYRUN_OK")
        return 0
    except GateError as error:
        print(f"GOOGLE-GATE-ROOT-REFUSED {error.code}", file=sys.stderr)
    except PinError as error:  # a wrong pin, and also a download that did not work: its own words say which
        print(f"GOOGLE-GATE-ROOT-REFUSED pin-invalid ({error})", file=sys.stderr)
    except (OSError, ValueError, subprocess.SubprocessError):
        print("GOOGLE-GATE-ROOT-REFUSED filesystem-or-command", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
