"""Read pinned fork assets and stage a node variant without nft units."""
from __future__ import annotations

import ast
import ipaddress
import json
import os
import pwd
import re
import stat
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from automation.dori_pin import load_pin
from automation.google_gate.token_client import GateError

FORK_DIR: Final = Path("skills/dori-mode/setups/egress-gate")
PYTHON_FILES: Final = ("gate.py", "gatectl.py")
UNITS: Final = ("dori-gate.service",)
FIREWALL_UNITS: Final = ("dori-gate-nft-early.service", "dori-gate-nft.service")
FIREWALL_RULES: Final = ("dori-gate-strict.nft", "dori-gate-full.nft")
FIREWALL_TEMPLATE: Final = Path("nft/dori-gate.nft.in")
FIREWALL_EXAMPLE: Final = "config.example.json"
# The extras dropped the daily summary; an older install still has its timer and code.
RETIRED_UNITS: Final = ("dori-gate-summary.timer", "dori-gate-summary.service")
RETIRED_FILES: Final = ("summary.py",)
# A pinned gate older than forward mode and job grants would ignore `grants`, `token_clients` and null ports.
GATE_FEATURES: Final = (b"google_forward", b"token_clients", b"/_gate/access-token")
MAIL_FEATURES: Final = (b"/_gate/mail", b"mail-grant-stays-in-gate")


@dataclass(frozen=True, slots=True)
class Layout:
    """Where the gate lives on a host. Every step gets it as an argument and none has a default, so only the command
    itself (root_block.main) names a real host's folders and a test cannot reach them by leaving something out."""

    units: Path
    code: Path
    config: Path
    state: Path  # the folder that holds each account's state folder

    @property
    def settings(self) -> Path:
        return self.config / "config.json"

    @property
    def record(self) -> Path:
        """Written before the first change, so a stopped install can go on and --delete-keys removes only what it made."""
        return self.config / "one-host-install"

    @property
    def firewall_unit(self) -> Path:
        return self.units / FIREWALL_UNITS[1]


def command(argv: tuple[str, ...]) -> bytes:
    result = subprocess.run(argv, capture_output=True, check=False)
    if result.returncode:
        reason = (result.stderr.decode("utf-8", "replace").strip().splitlines() or ["no reason given"])[-1]
        raise GateError(f"command-failed ({' '.join(argv[:3])}: {reason[:300]})")
    return result.stdout


def root_only(path: Path) -> bool:
    """Whether only root can change this tree: everything in it and every folder above it is root's and closed to others.

    A guard against an honest mistake, not proof: code in a tree somebody else can change could skip this check. What
    proves the source is its release signature, checked in a new root-owned folder before anything there runs."""

    def closed(entry: Path) -> bool:
        status = entry.lstat()
        if stat.S_ISLNK(status.st_mode):  # what it points to is looked at only inside this tree
            return status.st_uid == 0 and entry.resolve().is_relative_to(path)
        return status.st_uid == 0 and not status.st_mode & 0o022

    inside = (Path(folder) / name for folder, folders, files in os.walk(path) for name in (*folders, *files))
    return path == path.resolve() and all(map(closed, (path, *path.parents))) and all(map(closed, inside))


def username(text: str) -> str:
    if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,30}", text):
        raise GateError("username-invalid")
    return text


def install_file(source: Path, target: Path, owner: str) -> None:
    command(("install", "-m", "0600", "-o", owner, "-g", owner, str(source), str(target)))


def account(name: str, home: Path, uid: int | None) -> None:
    try:
        entry = pwd.getpwnam(name)
    except KeyError:
        args = ("--uid", str(uid)) if uid is not None else ()
        command(("useradd", "--system", "--user-group", "--home-dir", str(home),
                 "--shell", "/usr/sbin/nologin", *args, name))
        return
    if (entry.pw_dir != str(home) or entry.pw_shell != "/usr/sbin/nologin"
            or uid is not None and entry.pw_uid != uid or entry.pw_uid == 0):
        raise GateError("account-differs")


def retire(layout: Layout) -> None:
    old = [unit for unit in RETIRED_UNITS if (layout.units / unit).exists()]
    for unit in old:
        command(("systemctl", "disable", "--now", unit))
        (layout.units / unit).unlink()
    if old:
        command(("systemctl", "daemon-reload"))
    for name in RETIRED_FILES:
        (layout.code / name).unlink(missing_ok=True)


def place_gate(layout: Layout, gate_user: str, staging: Path, bot_token: Path | None, client_secret: Path | None) -> None:
    """The gate's account, code, unit, config and keys. Code and config are root's; only the keys are the gate's.
    A key given as None is one an earlier install already placed."""
    state = layout.state / gate_user
    account(gate_user, state, None)
    command(("install", "-d", "-m", "0700", "-o", gate_user, "-g", gate_user, str(state)))
    command(("install", "-d", "-m", "0755", str(layout.code)))
    command(("install", "-d", "-m", "0750", "-o", "root", "-g", gate_user, str(layout.config)))
    retire(layout)
    for name in PYTHON_FILES:
        command(("install", "-m", "0755", str(staging / name), str(layout.code / name)))
    for name in UNITS:
        command(("install", "-m", "0644", str(staging / name), str(layout.units / name)))
    for source, name in ((bot_token, "owner-bot-token"), (client_secret, "client_secret.json")):
        if source is not None:
            install_file(source, state / name, gate_user)
    command(("install", "-m", "0640", "-o", "root", "-g", gate_user, str(staging / "config.json"),
             str(layout.settings)))


def start_gate() -> None:
    command(("systemctl", "daemon-reload"))
    command(("systemctl", "enable", *UNITS))
    # A running gate keeps its old code and config until it restarts.
    command(("systemctl", "restart", *UNITS))


def pinned_assets(checkout: Path, destination: Path, features: tuple[bytes, ...] = GATE_FEATURES) -> None:
    # the gate's files are in the extras layer (skills/dori-mode/setups/egress-gate), as they were in the fork
    pin = load_pin().extras
    head = command(("git", "-C", str(checkout), "rev-parse", "HEAD")).decode().strip()
    if head != pin.commit:
        raise GateError("extras-pin-mismatch")
    for name in (*PYTHON_FILES, *UNITS):
        relative = FORK_DIR / (Path("systemd") / name if name in UNITS else Path(name))
        # Read the pinned object, not dirty/untracked working-tree bytes.
        content = command(("git", "-C", str(checkout), "show", f"{pin.commit}:{relative}"))
        if name in PYTHON_FILES:
            try:
                ast.parse(content, filename=name)
            except (SyntaxError, ValueError):
                raise GateError("fork-python-invalid") from None
        if name == "gate.py" and not all(feature in content for feature in features):
            raise GateError("fork-gate-too-old")
        (destination / name).write_bytes(content)


def firewall_assets(checkout: Path, destination: Path, uid: int, ports: tuple[int, ...]) -> list[str]:
    """Render the pinned firewall for one Dori UID, without the node SSH line; return the names its CONNECT port allows."""

    def pinned(name: str) -> str:
        return command(("git", "-C", str(checkout), "show", f"{load_pin().extras.commit}:{FORK_DIR / name}")).decode()

    rules = "\n".join(line for line in pinned(str(FIREWALL_TEMPLATE)).splitlines() if "@NODE_IP@" not in line) + "\n"
    rules = rules.replace("@UID@", str(uid)).replace("@PORTS@", ", ".join(map(str, ports)))
    own_sockets = f'socket cgroupv2 level 2 "user.slice/user-{uid}.slice" accept'
    for name, line in zip(FIREWALL_RULES, ("# strict: no own-slice sockets", own_sockets), strict=True):
        text = rules.replace("@SELF_LO@", line)
        if re.search(r"@[A-Z_]+@", text) or f"meta skuid != {uid} return" not in text:
            raise GateError("firewall-layout")
        (destination / name).write_text(text, encoding="utf-8")
    # The full form names the Dori's user slice, which nft looks up and which does not exist before its user manager
    # runs. The strict form is the same file without that one line; the full one is checked when its unit loads it.
    command(("nft", "-c", "-f", str(destination / FIREWALL_RULES[0])))
    for name in FIREWALL_UNITS:
        text = pinned(f"systemd/{name}").replace("@UID@", str(uid))
        if re.search(r"@[A-Z_]+@", text):
            raise GateError("firewall-layout")
        (destination / name).write_text(text, encoding="utf-8")
    allowed = json.loads(pinned(FIREWALL_EXAMPLE))["connect_allow"]
    if not isinstance(allowed, list) or "*" in allowed or not all(isinstance(name, str) for name in allowed):
        raise GateError("firewall-layout")
    return allowed


def start_firewall(layout: Layout, staging: Path, dori_user: str, uid: int) -> None:
    for name in FIREWALL_RULES:
        command(("install", "-m", "0644", str(staging / name), str(layout.config / name)))
    for name in FIREWALL_UNITS:
        command(("install", "-m", "0644", str(staging / name), str(layout.units / name)))
    # The full form is bound to the Dori's user slice as it is when the rules load. The slice lives as long as the user
    # manager, so that one has to run first: a slice made anew later would not match, and the Dori's own programs could
    # not reach each other.
    command(("loginctl", "enable-linger", dori_user))
    command(("systemctl", "start", f"user@{uid}.service"))
    command(("systemctl", "daemon-reload"))
    command(("systemctl", "enable", *FIREWALL_UNITS))
    command(("systemctl", "restart", *FIREWALL_UNITS))


def stop_firewall(layout: Layout) -> bool:
    """Take the firewall away; whether there was one."""
    units = [unit for unit in FIREWALL_UNITS if (layout.units / unit).exists()]
    if not units:
        return False
    command(("systemctl", "disable", "--now", *units))
    # Declaring the table first makes the delete succeed whether or not it was loaded.
    command(("nft", "add table inet dori_gate; delete table inet dori_gate"))
    for unit in units:
        (layout.units / unit).unlink()
    for name in FIREWALL_RULES:
        (layout.config / name).unlink(missing_ok=True)
    command(("systemctl", "daemon-reload"))
    return True


def authorized_key(path: Path, pc_ip: str) -> str:
    try:
        ip = str(ipaddress.ip_address(pc_ip))
        pieces = path.read_text(encoding="ascii").strip().split()
    except (ValueError, OSError):
        raise GateError("relay-key-invalid") from None
    if len(pieces) < 2 or not pieces[0].startswith(("ssh-", "ecdsa-")):
        raise GateError("relay-key-invalid")
    command(("ssh-keygen", "-l", "-f", str(path)))
    # Discard comments and refuse multi-line or pre-existing options.
    if len(path.read_text(encoding="ascii").strip().splitlines()) != 1:
        raise GateError("relay-key-invalid")
    return (
        f'restrict,port-forwarding,permitopen="127.0.0.1:3129",'
        f'command="/usr/bin/false",from="{ip}" {pieces[0]} {pieces[1]}\n'
    )


def node_units(staging: Path, gate_user: str, writable: tuple[Path, ...]) -> None:
    for name in UNITS:
        path = staging / name
        text = path.read_text(encoding="utf-8")
        if "nft" in text.lower():
            raise GateError("nft-unit-refused")
        if name.endswith(".service"):
            if "User=dori-gate\n" not in text or "Group=dori-gate\n" not in text:
                raise GateError("fork-unit-layout")
            text = text.replace("User=dori-gate\n", f"User={gate_user}\n")
            text = text.replace("Group=dori-gate\n", f"Group={gate_user}\n")
            paths = " ".join('"' + str(p).replace("\\", "\\\\").replace('"', '\\"').replace("%", "%%") + '"'
                             for p in writable)
            text = text.replace("StateDirectory=dori-gate\n", f"ReadWritePaths={paths}\n")
            if "/opt/dori-gate/" not in text or "--config /etc/dori-gate/config.json" not in text:
                raise GateError("fork-unit-layout")
        path.write_text(text, encoding="utf-8")
