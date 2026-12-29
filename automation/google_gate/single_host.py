"""One Linux host with one Dori: its account asks, the gate account holds the keys, and mail goes only from a card."""
from __future__ import annotations

import argparse
import json
import os
import pwd
import shutil
import tempfile
from pathlib import Path
from typing import Final

from automation.dori_pin import REPO_ROOT, fetch_at, load_pin
from automation.google_gate import check as gate_check
from automation.google_gate import config, preflight
from automation.google_gate.probe import gate_listens
from automation.google_gate.root_assets import (
    GATE_FEATURES, MAIL_FEATURES, UNITS, Layout, command, firewall_assets, node_units, pinned_assets, place_gate,
    retire, root_only, start_firewall, start_gate, stop_firewall, username,
)
from automation.google_gate.token_client import GateError

GATECTL: Final = "sudo python3 -I /opt/dori-gate/gatectl.py"
NEXT: Final = f"""
설치했다. 이제 구글 동의를 받는다. 관리자 계정에서 한다.
  1. {GATECTL} auth-url --grant {config.MAIL_GRANT}
     나온 url 주소를 브라우저에서 열고 동의한다. 마지막에 "연결할 수 없음" 화면이 나오면 맞다.
  2. {GATECTL} auth-finish --grant {config.MAIL_GRANT}
     그 화면의 주소 전체를 복사해 붙여 넣고 Enter를 누른다.
  3. 넘긴 열쇠 파일 두 개(봇 토큰, 구글 클라이언트)를 지운다. 문지기 폴더에 사본이 있다.
  4. 확인한다: sudo sh docs/guide/google-gate-root-block.sh --check
"""
ENV_LINES: Final = """
  HTTP_PROXY=http://127.0.0.1:3128
  HTTPS_PROXY=http://127.0.0.1:3128
  NO_PROXY=127.0.0.1,localhost
  DORI_DISCORD_API=http://127.0.0.1:3130/api/v10
"""
FIREWALL_OFF: Final = f"""
방화벽을 껐다. 도리 계정의 ~/.dori/dori.env에서 방화벽을 켤 때 넣은 네 줄을 지우고 컴퓨터를 다시 시작한다.
그대로 두면 도리가 디스코드와 모델에 닿지 못한다.{ENV_LINES}
로그인하지 않아도 도리 계정의 프로그램이 도는 설정(linger)은 남겨 둔다. 도리도 이 설정을 쓰기 때문이다.
"""
FIREWALL_NEXT: Final = f"""
방화벽을 켰다. 도리 계정의 새 연결은 이제 문지기를 거쳐야만 밖으로 나간다. 도리 계정의 ~/.dori/dori.env에 네 줄을
더하고 컴퓨터를 다시 시작한다. 이미 이어져 있던 연결은 그래야 끊긴다. 넣기 전에는 도리가 디스코드와 모델에 닿지 못한다.{ENV_LINES}"""


def add_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--dori-user", type=username, help="install for one Dori on this host, under this account")
    parser.add_argument("--accept-risk", action="store_true", help="install although the host check found a danger")
    parser.add_argument("--firewall", choices=("on", "off"),
                        help="let the Dori account out only through the gate; an update without it keeps what is there")
    parser.add_argument("--delete-keys", action="store_true", help="with --rollback: also remove the keys and the account")


def installed(layout: Layout) -> dict[str, object] | None:
    """The config of an install this module made; None when there is no gate. Another kind of gate is refused."""
    try:
        data = json.loads(layout.settings.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        raise GateError("installed-config-unreadable") from None
    if not isinstance(data, dict) or data.get("admins") != [0] or "mail_send" not in data:
        raise GateError("other-gate-installed")
    return data


def same_gate(layout: Layout, args: argparse.Namespace, saved: dict[str, object]) -> Path:
    """The installed gate's own folder; a command line that names another gate account is refused."""
    state = Path(str(saved["state"]))
    if state != layout.state / args.gate_user:
        raise GateError("gate-user-differs")
    return state


def own_account(layout: Layout, gate_user: str, installed_before: bool) -> None:
    """Whether the gate account and folder are free or this module's own, by the record it wrote before its first change.

    A record that names another account is refused, for an update too, and never written over: --delete-keys trusts it."""
    if layout.record.exists():
        if layout.record.read_text(encoding="ascii").strip() != gate_user:
            raise GateError("gate-user-differs")
        return
    if installed_before:
        raise GateError("install-record-missing")
    try:
        pwd.getpwnam(gate_user)
    except KeyError:
        # --delete-keys removes these folders whole, so none of them may hold somebody else's files. An empty config
        # folder is what an install leaves that stopped just before it wrote its record.
        kept = layout.config.exists() and any(layout.config.iterdir())
        if not kept and not any(path.exists() for path in (layout.state / gate_user, layout.code)):
            return
    raise GateError("gate-account-in-use")


def record_install(layout: Layout, gate_user: str) -> None:
    if not layout.record.exists():
        command(("install", "-d", "-m", "0755", "-o", "root", "-g", "root", str(layout.config)))
        layout.record.write_text(gate_user + "\n", encoding="ascii")


def keep_installed_values(args: argparse.Namespace, saved: dict[str, object]) -> None:
    """An update names only the Dori account; what the owner gave at the first install stays."""
    approval = saved["approval"]
    assert isinstance(approval, dict)
    for name, value in (("owner_id", saved["owner_id"]), ("owner_guild", saved["owner_guild"]),
                        ("owner_email", saved["owner_emails"]), ("approval_channel", approval["channel_id"]),
                        ("dori_name", saved["dori_name"])):
        if getattr(args, name) is None:
            setattr(args, name, value)


def secret_file(path: Path | None, placed: Path) -> Path | None:
    if path is None:
        if placed.is_file():
            return None
        raise GateError("arguments-required")
    path = path.absolute()  # the readable check runs from another folder
    if not path.is_file() or path.stat().st_size == 0:
        raise GateError("secret-file-required")
    # An account that could change the file could put its own bot or Google client in the gate.
    if not root_only(path):
        raise GateError("secret-file-not-root-owned")
    return path


def separate_bot(token: Path, home: Path) -> list[preflight.Finding]:
    """The card must come from a bot the Dori cannot speak as, or the Dori could reword a card while the owner reads it."""
    gate_bot = preflight.bot_id(token.read_text(encoding="utf-8", errors="replace"))
    if gate_bot is None:
        raise GateError("bot-token-invalid")
    dori_bot = preflight.dori_bot(home)
    if gate_bot == dori_bot:
        raise GateError("gate-bot-must-differ")
    if dori_bot is None:
        return [preflight.Finding(preflight.Level.DANGER, "도리 봇의 토큰을 찾지 못해 두 봇이 다른지 확인하지 못했다",
                                  "같은 봇이면 도리가 카드 글을 바꿀 수 있다. 도리 설치를 마쳤는지, ~/.dori/dori.env가 있는지 본다.")]
    return [preflight.Finding(preflight.Level.GOOD, "문지기 봇과 도리 봇이 서로 다르다")]


def trusted_run() -> None:
    if os.geteuid() != 0:
        raise GateError("root-required")
    # Root runs this code: an account that could edit it would not need the gate's keys.
    if not root_only(REPO_ROOT):
        raise GateError("source-not-root-owned")


def install(layout: Layout, args: argparse.Namespace) -> None:
    trusted_run()
    if args.fork_checkout is not None and not root_only(args.fork_checkout.absolute()):
        raise GateError("source-not-root-owned")
    try:
        dori = pwd.getpwnam(args.dori_user)
    except KeyError:
        raise GateError("dori-user-unknown") from None
    if dori.pw_uid == 0 or args.dori_user == args.gate_user:
        raise GateError("dori-user-invalid")
    state = Path(args.state)
    if state != layout.state / args.gate_user:
        raise GateError("state-must-be-gate-home")
    if any((args.vault_dir, args.vault_remote, args.vault_key, args.vault_prefix)):
        raise GateError("vault-needs-node-mode")
    saved = installed(layout)
    if saved is not None:
        if saved["clients"] != [dori.pw_uid]:
            raise GateError("other-dori-installed")
        same_gate(layout, args, saved)
        keep_installed_values(args, saved)
    own_account(layout, args.gate_user, saved is not None)
    if any(getattr(args, name) is None for name in ("owner_id", "owner_guild", "owner_email", "approval_channel")):
        raise GateError("arguments-required")
    bot_token = secret_file(Path(args.bot_token_file) if args.bot_token_file else None, state / "owner-bot-token")
    client_secret = secret_file(args.client_secret_file, state / "client_secret.json")
    findings = [
        *preflight.inspect(args.dori_user, [p for p in (bot_token, client_secret) if p], os.environ.get("SUDO_USER")),
        *separate_bot(bot_token or state / "owner-bot-token", Path(dori.pw_dir)),
    ]
    print("\n".join(finding.render() for finding in findings), flush=True)
    if args.apply and not args.accept_risk and any(f.level is preflight.Level.DANGER for f in findings):
        raise GateError("host-not-safe")
    args.bot_token_file = str(state / "owner-bot-token")
    firewall = args.firewall == "on" or args.firewall is None and layout.firewall_unit.exists()
    if firewall and shutil.which("nft") is None:
        raise GateError("nft-required")
    with tempfile.TemporaryDirectory(prefix="google-gate-") as temporary:
        staging = Path(temporary)
        checkout = args.fork_checkout
        if checkout is None:
            checkout = staging / "extras"
            fetch_at(load_pin().extras, checkout)
        pinned_assets(checkout, staging, GATE_FEATURES + MAIL_FEATURES)
        node_units(staging, args.gate_user, (state,))
        allowed = firewall_assets(checkout, staging, dori.pw_uid, config.SINGLE_PORTS) if firewall else None
        (staging / "config.json").write_text(config.render_single(args, dori.pw_uid, allowed), encoding="utf-8")
        if args.apply:
            record_install(layout, args.gate_user)
            place_gate(layout, args.gate_user, staging, bot_token, client_secret)
            start_gate()
            # Another program may have taken the port while the gate was down; it must not get the consent that follows.
            if not gate_listens(args.gate_user, config.SINGLE_PORTS if firewall else config.SINGLE_PORTS[1:2], 15):
                raise GateError("gate-not-listening")
            if firewall:
                start_firewall(layout, staging, args.dori_user, dori.pw_uid)
            elif stop_firewall(layout):
                print(FIREWALL_OFF)
            consented = (state / f"{config.MAIL_GRANT}-token.json").exists()
            print(NEXT if not consented else "\n업데이트했다. 열쇠와 동의는 그대로다.")
            had = saved["listen"] if saved is not None else None
            if not firewall and args.firewall is None and isinstance(had, dict) and had.get("connect") is not None:
                print("방화벽은 꺼져 있다. 다시 켜려면 같은 명령에 --firewall on을 붙인다.")
            if firewall and (saved is None or args.firewall):
                print(FIREWALL_NEXT)


def check(layout: Layout, args: argparse.Namespace) -> None:
    trusted_run()
    saved = installed(layout)
    if saved is None:
        raise GateError("no-gate-installed")
    if not gate_check.check(saved, same_gate(layout, args, saved), layout.settings):
        raise GateError("check-failed")


def rollback(layout: Layout, args: argparse.Namespace) -> None:
    """Stop the gate and keep its keys; --delete-keys also removes everything this module's install placed."""
    if args.delete_keys:
        trusted_run()
        saved = installed(layout)  # refuses another kind of gate
        # The record says what to delete, not this command line; it is there also when an install stopped half way.
        if not layout.record.exists():
            raise GateError("no-gate-installed")
        own_account(layout, args.gate_user, saved is not None)
        if saved is not None:
            same_gate(layout, args, saved)
    # The firewall first: with the gate gone it would cut the Dori off entirely. Only the one this module installed: a
    # node may run the extras' own firewall under the same unit names, and that one is not ours to take away.
    if layout.record.exists() and stop_firewall(layout):
        print(FIREWALL_OFF)
    placed = [unit for unit in UNITS if (layout.units / unit).exists()]
    if placed:
        command(("systemctl", "disable", "--now", *placed))
    retire(layout)
    if not args.delete_keys:
        return
    for unit in placed:
        (layout.units / unit).unlink()
    command(("systemctl", "daemon-reload"))
    state = layout.state / args.gate_user
    try:
        if pwd.getpwnam(args.gate_user).pw_dir == str(state):
            command(("userdel", args.gate_user))
    except KeyError:
        pass  # an earlier run got this far
    for path in (state, layout.code):
        if path.exists():
            shutil.rmtree(path)
    # The record goes last, so a run that stops anywhere before can be repeated.
    for path in layout.config.iterdir():
        if path != layout.record:
            path.unlink()
    layout.record.unlink()
    layout.config.rmdir()
    print("이 컴퓨터의 열쇠를 지웠다. 구글 계정의 '서드 파티 앱' 화면에서 연결도 지운다: "
          "https://myaccount.google.com/connections")
