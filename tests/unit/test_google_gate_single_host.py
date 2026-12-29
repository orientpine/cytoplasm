"""One-host install: what it renders, what it finds on the host, and what it refuses before any write."""
from __future__ import annotations

import argparse
import base64
import json
import os
import pwd as accounts
import socket
import sys
import time
from collections.abc import Sequence
from pathlib import Path

import pytest
from google_gate_helpers import git_repo

from automation.dori_pin import PinError
from automation.google_gate import check, config, preflight, probe, root_assets, root_block, single_host
from automation.google_gate.preflight import Level
from automation.google_gate.root_assets import Layout
from automation.google_gate.token_client import GateError
from test_google_gate import render, render_args

ME = accounts.getpwuid(os.getuid())


def account(name: str, home: Path) -> accounts.struct_passwd:
    """This test's own account under another name and home; made here so that no account line stands in the file."""
    fields = list(ME)
    fields[0], fields[5] = name, str(home)
    return accounts.struct_passwd(fields)


LISTING = "User dori may run the following commands on host:\n"


def token(bot: str) -> str:
    return base64.b64encode(bot.encode()).decode().rstrip("=") + ".synthetic.value"


def args(**changed: object) -> argparse.Namespace:
    values: dict[str, object] = dict(
        dori_user=ME.pw_name, gate_user="dori-gate", state="/var/lib/dori-gate", dori_name=None, apply=True,
        accept_risk=False, delete_keys=False, firewall=None, fork_checkout=None, client_secret_file=None, bot_token_file=None,
        owner_id="12345678901234567", owner_guild="22345678901234567", owner_email=["owner@example.org"],
        approval_channel="32345678901234567", vault_dir=None, vault_remote=None, vault_key=None, vault_prefix=None)
    return argparse.Namespace(**{**values, **changed})


@pytest.fixture
def host(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A host whose root, gate paths and Dori home are all under tmp_path; placing or fetching anything fails the test."""
    home = tmp_path / "home"
    (home / ".dori").mkdir(parents=True)
    (home / ".dori/dori.env").write_text(f"DORI_DISCORD_TOKEN='{token('1' * 18)}'\n")
    (tmp_path / "bot").write_text(token("2" * 18))
    (tmp_path / "client.json").write_text('{"installed": {}}')
    entry = account(ME.pw_name, home)

    def refuse(*_args: object) -> None:
        raise AssertionError("wrote or fetched before the checks passed")

    monkeypatch.setattr(os, "geteuid", lambda: 0)

    def known(name: str) -> accounts.struct_passwd:
        if name == ME.pw_name:
            return entry
        raise KeyError(name)

    monkeypatch.setattr(accounts, "getpwnam", known)
    monkeypatch.setattr(single_host, "root_only", lambda _path: True)
    monkeypatch.setattr(preflight, "inspect", lambda *_args: [])
    for name in ("fetch_at", "place_gate", "start_gate"):
        monkeypatch.setattr(single_host, name, refuse)
    return tmp_path


def put(path: Path, text: str) -> None:
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)


def where(host: Path) -> Layout:
    return Layout(units=host / "units", code=host / "code", config=host / "etc", state=host / "var")


def refusal(host: Path, values: argparse.Namespace) -> str:
    values.state = str(host / "var" / values.gate_user)
    with pytest.raises(GateError) as caught:
        single_host.install(where(host), values)
    return caught.value.code


def test_single_host_config_sends_mail_only_from_a_card() -> None:
    data = json.loads(config.render_single(args(bot_token_file="/var/lib/dori-gate/owner-bot-token"), 1001))
    assert (data["clients"], data["admins"], data["listen"]) == (
        [1001], [0], {"connect": None, "google": 3129, "discord": None})
    assert data["mail_send"]["grant"] in data["grants"]
    assert data["grants"] == {"mail-send": {"scopes": ["https://www.googleapis.com/auth/gmail.send"]}}
    assert "token_clients" not in data
    assert not any("gmail.send" in scope for scope in data["google_scopes"])


def test_node_config_whose_jobs_send_mail_has_no_second_mail_path() -> None:
    # The node's jobs grant already sends through cytoplasm's own mail card; the gate's mail must stay off there.
    data = json.loads(render(render_args()).stdout)
    assert "mail_send" not in data and set(data["grants"]) == {"jobs"}


@pytest.mark.parametrize(("rules", "level"), [
    ("    (ALL : ALL) ALL\n", Level.NOTE),
    ("    (ALL : ALL) NOPASSWD: ALL\n", Level.DANGER),
    ("    (root) NOPASSWD: /usr/bin/true, ALL\n", Level.DANGER),
    ("    (ALL : ALL) ALL\n    (root) NOPASSWD: /usr/bin/apt\n", Level.DANGER),
    ("    (root) /usr/bin/one, /usr/bin/two,\n        NOPASSWD: /usr/bin/apt\n", Level.DANGER),  # a wrapped rule
    ("", Level.DANGER),  # a listing without a readable rule is unknown, not safe
])
def test_sudo_listing_is_judged_by_what_needs_no_password(rules: str, level: Level) -> None:
    assert preflight.sudo_finding(LISTING + rules).level is level


def test_defaults_without_authentication_are_a_danger() -> None:
    assert preflight.sudo_finding("    !authenticate\n" + LISTING + "    (ALL) ALL\n").level is Level.DANGER


def test_host_check_explains_each_way_around_the_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / ".config/gws").mkdir(parents=True)
    for name in ("credentials.enc", "credentials.json"):
        (tmp_path / ".config/gws" / name).write_text("x")
    (tmp_path / ".config/rclone").mkdir()
    (tmp_path / ".config/rclone/rclone.conf").write_text("x")
    monkeypatch.setattr(accounts, "getpwnam", lambda _name: account("dori", tmp_path))
    monkeypatch.setattr(os, "getgrouplist", lambda _name, _gid: [7])
    monkeypatch.setattr(preflight.grp, "getgrgid", lambda _gid: argparse.Namespace(gr_name="docker"))

    found = preflight.inspect("dori", [Path("/srv/bot-token")], "dori",
                              lambda _argv: (0, LISTING + "    (ALL) NOPASSWD: ALL\n"), lambda _entry, paths: list(paths))
    dangers = "\n".join(f.what for f in found if f.level is Level.DANGER)
    assert all(word in dangers for word in ("sudo", "docker", "/srv/bot-token", ".config/gws/credentials.enc", ".config/gws/credentials.json", "도리 계정에서 설치"))
    assert any("rclone" in f.what for f in found if f.level is Level.NOTE)
    assert all(f.why for f in found if f.level is not Level.GOOD)


def test_install_refuses_the_doris_own_bot(host: Path) -> None:
    (host / "bot").write_text(token("1" * 18))
    assert refusal(host, args(bot_token_file=str(host / "bot"), client_secret_file=host / "client.json")) == "gate-bot-must-differ"


def test_install_stops_on_a_danger_unless_the_owner_accepts_it(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    values = args(bot_token_file=str(host / "bot"), client_secret_file=host / "client.json")
    monkeypatch.setattr(preflight, "inspect", lambda *_args: [preflight.Finding(Level.DANGER, "x", "y")])
    assert refusal(host, values) == "host-not-safe"
    values = args(bot_token_file=str(host / "bot"), client_secret_file=host / "client.json", accept_risk=True,
                  state=str(host / "var/dori-gate"))
    with pytest.raises(AssertionError, match="before the checks passed"):
        single_host.install(where(host), values)


@pytest.mark.parametrize(("setup", "code"), [
    ({"root_only": lambda _path: False}, "source-not-root-owned"),
    ({"installed": {"admins": [1001], "clients": [1002]}}, "other-gate-installed"),
    ({"installed": {"admins": [0], "mail_send": {}, "clients": [4242]}}, "other-dori-installed"),
    ({"installed": {"admins": [0], "mail_send": {}, "clients": [ME.pw_uid], "state": "/var/lib/other-gate"}},
     "gate-user-differs"),
    ({"account": True}, "gate-account-in-use"),
])
def test_install_leaves_another_gate_and_an_open_source_tree_alone(
    host: Path, monkeypatch: pytest.MonkeyPatch, setup: dict[str, object], code: str,
) -> None:
    if "root_only" in setup:
        monkeypatch.setattr(single_host, "root_only", setup["root_only"])
    if "account" in setup:
        entry = accounts.getpwnam(ME.pw_name)
        monkeypatch.setattr(accounts, "getpwnam", lambda _name: entry)
    if "installed" in setup:
        put(host / "etc/config.json", json.dumps(setup["installed"]))
    assert refusal(host, args(bot_token_file=str(host / "bot"), client_secret_file=host / "client.json")) == code


def test_delete_keys_never_touches_another_kind_of_gate(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put(host / "etc/config.json", json.dumps({"admins": [1001], "clients": [1002]}))
    monkeypatch.setattr(single_host, "command", lambda _argv: pytest.fail("ran a command"))
    with pytest.raises(GateError, match="other-gate-installed"):
        single_host.rollback(where(host), args(delete_keys=True))


NFT = """# loaded for uid @UID@; @NODE_IP@ is the node
table inet dori_gate {
	set gate_ports { type inet_service; elements = { @PORTS@ } }
	chain out {
		meta skuid != @UID@ return
		ip daddr @NODE_IP@ tcp dport 22 accept
		reject with icmpx admin-prohibited
	}
	chain yd_lo {
		@SELF_LO@
	}
}
"""


def firewall(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow: list[str], template: str = NFT) -> list[str]:
    checkout, commit = git_repo(tmp_path / "extras", {
        str(root_assets.FORK_DIR / "nft/dori-gate.nft.in"): template,
        str(root_assets.FORK_DIR / "config.example.json"): json.dumps({"connect_allow": allow}),
        **{str(root_assets.FORK_DIR / "systemd" / unit): "After=user@@UID@.service\n" for unit in root_assets.FIREWALL_UNITS},
    })
    layer = argparse.Namespace(commit=commit)
    monkeypatch.setattr(root_assets, "load_pin", lambda: argparse.Namespace(extras=layer))
    real = root_assets.command

    def command(argv: tuple[str, ...]) -> bytes:
        if argv[0] != "nft":
            return real(argv)
        # What nft does before the Dori's user manager has run (seen on a new host, 2026-12-29).
        if "user.slice" in Path(argv[-1]).read_text():
            raise GateError("command-failed (nft)")
        return b""

    monkeypatch.setattr(root_assets, "command", command)
    return root_assets.firewall_assets(checkout, tmp_path, 1001, config.SINGLE_PORTS)


def test_firewall_lets_one_uid_reach_only_the_gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    allowed = firewall(tmp_path, monkeypatch, ["api.example.org"])
    strict, full = ((tmp_path / name).read_text() for name in root_assets.FIREWALL_RULES)
    for text in (strict, full):
        assert "meta skuid != 1001 return" in text and "elements = { 3128, 3129, 3130 }" in text
        assert "dport 22" not in text and "@" not in text
    assert "user-1001.slice" in full and "user-1001.slice" not in strict
    assert (tmp_path / root_assets.FIREWALL_UNITS[1]).read_text() == "After=user@1001.service\n"
    data = json.loads(config.render_single(args(bot_token_file="/var/lib/dori-gate/owner-bot-token"), 1001, allowed))
    assert data["listen"] == {"connect": 3128, "google": 3129, "discord": 3130}
    assert data["connect_allow"] == ["api.example.org"]


@pytest.mark.parametrize(("allow", "template"), [(["*"], NFT), (["api.example.org"], NFT.replace("!= @UID@", "!= 0")),
                                                (["api.example.org"], NFT + "# @NEW_RULE@\n")])
def test_firewall_refuses_a_pinned_layout_it_does_not_know(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, allow: list[str], template: str,
) -> None:
    with pytest.raises(GateError, match="firewall-layout"):
        firewall(tmp_path, monkeypatch, allow, template)


CARD = "https://discord.com/channels/1/2/3"


@pytest.mark.parametrize(("answer", "pending", "changes", "good"), [
    ((202, {"id": "a", "card": CARD}), [{"id": "a", "card": CARD, "status": "pending"}], [], True),
    ((202, {"id": "a", "card": CARD}), [{"id": "a", "card": CARD, "status": "executing"}], [], False),
    ((202, {"id": "a", "card": CARD}), [{"id": "a", "card": CARD, "status": "pending"}], [{"approved_by": CARD}], False),
    ((202, {"id": "a", "card": CARD}), [], [{"approved_by": CARD}], False),
    ((202, {"id": "a", "card": CARD}), [], [], False),
    ((403, {"error": "mail-send-off"}), [], [], False),
])
def test_check_passes_only_when_the_unpressed_mail_still_waits(
    monkeypatch: pytest.MonkeyPatch, answer: tuple[int, object], pending: object, changes: object, good: bool,
) -> None:
    asked: list[tuple[object, str]] = []

    def ask(_gate: int, who: object, _method: str, path: str, _data: object = None) -> tuple[int, object]:
        asked.append((who, path))
        return {"/_gate/mail": answer, "/_gate/pending": (200, pending)}.get(path, (200, changes))

    monkeypatch.setattr(check, "ask", ask)
    slept: list[float] = []
    results = check.waiting_mail(0, ME, "owner@example.org", 45, slept.append)
    assert all(result.good for result in results) is good
    assert asked[0] == (ME, "/_gate/mail")
    assert slept == ([45] if answer[0] == 202 else [])


def test_check_fails_when_the_dori_can_read_a_key_or_a_refusal_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    (tmp_path / "mail-send-token.json").write_text("{}")
    monkeypatch.setattr(check, "readable", lambda _entry, paths: [p for p in paths if p.name == "mail-send-token.json"])
    monkeypatch.setattr(check, "ask", lambda *_args: (200, {}))
    assert not any(result.good for result in check.closed_ways(0, ME, tmp_path, tmp_path / "config.json"))


def test_delete_keys_refuses_a_command_line_that_names_another_gate(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put(host / "etc/one-host-install", "other-gate\n")
    monkeypatch.setattr(single_host, "command", lambda _argv: pytest.fail("ran a command"))
    monkeypatch.setattr(single_host.shutil, "rmtree", lambda _path: pytest.fail("deleted a folder"))
    with pytest.raises(GateError, match="gate-user-differs"):
        single_host.rollback(where(host), args(delete_keys=True))


@pytest.fixture
def ran(host: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What an install or rollback does, by name, on a host where every step works."""
    done: list[str] = []

    def step(name: str, answer: object = None) -> None:
        monkeypatch.setattr(single_host, name, lambda *_args, **_options: done.append(name) or answer)

    for name in ("fetch_at", "pinned_assets", "node_units", "start_gate", "start_firewall", "retire"):
        step(name)
    step("firewall_assets", ["api.example.org"])
    step("stop_firewall", False)
    monkeypatch.setattr(single_host, "gate_listens", lambda *_args: True)
    monkeypatch.setattr(single_host.shutil, "which", lambda _name: "/usr/sbin/nft")

    def command(argv: tuple[str, ...]) -> None:
        done.append(" ".join(argv[:3]))
        if argv[:2] == ("install", "-d"):
            Path(argv[-1]).mkdir()

    monkeypatch.setattr(single_host, "command", command)

    def place(_layout: Layout, _user: str, staging: Path, *_keys: object) -> None:
        done.append("place_gate")
        put(host / "etc/config.json", (staging / "config.json").read_text())

    monkeypatch.setattr(single_host, "place_gate", place)
    return done


def first_install(host: Path, **changed: object) -> None:
    single_host.install(where(host), args(bot_token_file=str(host / "bot"), client_secret_file=host / "client.json",
                             state=str(host / "var/dori-gate"), **changed))
    (host / "var/dori-gate").mkdir(parents=True)
    for name in ("owner-bot-token", "client_secret.json", "mail-send-token.json"):
        (host / "var/dori-gate" / name).write_text((host / "bot").read_text())


def test_an_update_keeps_the_first_values_and_the_firewall(host: Path, ran: list[str],
                                                           capsys: pytest.CaptureFixture[str]) -> None:
    first_install(host, dori_name="하나", firewall="on")
    first = json.loads((host / "etc/config.json").read_text())
    assert ran[-2:] == ["start_gate", "start_firewall"] and first["listen"]["connect"] == 3128
    put(host / "units/dori-gate-nft.service", "")
    single_host.install(where(host), args(state=str(host / "var/dori-gate"), owner_id=None, owner_guild=None, owner_email=None,
                             approval_channel=None))
    assert json.loads((host / "etc/config.json").read_text()) == first
    assert "동의는 그대로" in capsys.readouterr().out


def test_turning_the_firewall_off_says_what_to_undo(host: Path, ran: list[str], monkeypatch: pytest.MonkeyPatch,
                                                    capsys: pytest.CaptureFixture[str]) -> None:
    first_install(host, firewall="on")
    monkeypatch.setattr(single_host, "stop_firewall", lambda _layout: True)
    capsys.readouterr()
    single_host.install(where(host), args(state=str(host / "var/dori-gate"), firewall="off"))
    assert "HTTPS_PROXY" in capsys.readouterr().out
    assert json.loads((host / "etc/config.json").read_text())["listen"]["connect"] is None
    single_host.rollback(where(host), args())
    assert "HTTPS_PROXY" in capsys.readouterr().out


def test_a_port_held_by_another_program_stops_the_install_before_the_consent(
    host: Path, ran: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(single_host, "gate_listens", lambda *_args: False)
    with pytest.raises(GateError, match="gate-not-listening"):
        first_install(host)
    assert "auth-url" not in capsys.readouterr().out


def test_a_retry_without_a_consent_still_explains_the_consent(host: Path, ran: list[str],
                                                              capsys: pytest.CaptureFixture[str]) -> None:
    first_install(host)
    (host / "var/dori-gate/mail-send-token.json").unlink()
    capsys.readouterr()
    single_host.install(where(host), args(state=str(host / "var/dori-gate")))
    assert "auth-url" in capsys.readouterr().out


@pytest.mark.parametrize("folder", ["code", "etc", "var/dori-gate"])
def test_a_first_install_never_adopts_a_folder_it_would_later_delete(host: Path, folder: str) -> None:
    (host / folder).mkdir(parents=True)
    (host / folder / "theirs").write_text("")
    assert refusal(host, args(bot_token_file=str(host / "bot"), client_secret_file=host / "client.json")) == "gate-account-in-use"


@pytest.mark.parametrize("stopped_half_way", [False, True])
def test_delete_keys_removes_what_was_placed_also_after_a_stopped_install(
    host: Path, ran: list[str], stopped_half_way: bool,
) -> None:
    first_install(host)
    (host / "units").mkdir()
    (host / "code").mkdir()
    if stopped_half_way:
        (host / "etc/config.json").unlink()
    else:
        (host / "units/dori-gate.service").write_text("")
    single_host.rollback(where(host), args(delete_keys=True))
    assert not any((host / name).exists() for name in ("var/dori-gate", "code", "etc", "units/dori-gate.service"))
    assert ("systemctl disable --now" in ran) is not stopped_half_way


@pytest.mark.parametrize("kind", ["link", "pipe", "folder"])
def test_root_reads_only_a_plain_settings_file_of_the_dori(tmp_path: Path, kind: str) -> None:
    path = tmp_path / ".dori/dori.env"
    path.parent.mkdir()
    if kind == "link":
        (tmp_path / "other").write_text(f"DORI_DISCORD_TOKEN={token('1' * 18)}\n")
        path.symlink_to(tmp_path / "other")
    elif kind == "pipe":
        os.mkfifo(path)
    else:
        path.mkdir()
    assert preflight.dori_bot(tmp_path) is None


def test_unknown_sudo_rights_are_a_danger_and_no_sudo_is_not() -> None:
    refusal_text = "User dori is not allowed to run sudo on host.\n"
    for answer, level in (((1, ""), Level.DANGER), ((1, refusal_text), Level.GOOD), ((0, refusal_text), Level.GOOD), ((preflight.NOT_INSTALLED, ""), Level.GOOD)):
        found = preflight.inspect(ME.pw_name, [], None, lambda _argv, answer=answer: answer, lambda _entry, _paths: [])
        assert found[0].level is level


def test_root_does_not_follow_the_doris_folder_elsewhere(tmp_path: Path) -> None:
    (tmp_path / "other").mkdir()
    (tmp_path / "other/dori.env").write_text(f"DORI_DISCORD_TOKEN={token('1' * 18)}\n")
    (tmp_path / ".dori").symlink_to(tmp_path / "other")
    assert preflight.dori_bot(tmp_path) is None


def test_a_probe_that_was_killed_is_a_failure_not_an_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("setgroups", "setgid", "setuid"):  # an ordinary user can only stay itself
        monkeypatch.setattr(probe.os, name, lambda _value: None)
    parent = os.getpid()
    assert probe.as_user(ME, lambda: [os.getpid() != parent]) == [True]
    with pytest.raises(GateError, match="probe-failed"):
        probe.as_user(ME, lambda: os.kill(os.getpid(), 9))
    with pytest.raises(GateError, match="probe-failed"):
        probe.as_user(ME, lambda: time.sleep(60), seconds=0.2)


def test_a_probe_error_other_than_a_refusal_fails_the_check(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(probe, "as_user", lambda _entry, act: act())
    (tmp_path / "open").write_text("")
    (tmp_path / "shut").write_text("")
    (tmp_path / "shut").chmod(0)
    assert probe.readable(ME, [tmp_path / "open", tmp_path / "shut"]) == [tmp_path / "open"]
    with pytest.raises(OSError):
        probe.readable(ME, [tmp_path / "missing"])


def test_a_request_goes_only_to_the_gates_end_of_its_own_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    first = socket.create_server(("127.0.0.1", 0))
    with first, socket.create_connection(first.getsockname()) as connection:
        assert probe.peer_uid(connection, 0.1) is None  # nobody has taken it yet
        taken, _ = first.accept()
        with taken:
            first.close()  # another program may listen on the port from here on
            assert probe.peer_uid(connection) == ME.pw_uid
    with socket.create_server(("127.0.0.1", 0)) as server:
        monkeypatch.setattr(check, "SINGLE_PORTS", (0, server.getsockname()[1], 0))
        monkeypatch.setattr(check, "peer_uid", lambda _connection: ME.pw_uid)
        with pytest.raises(GateError, match="gate-unreachable"):
            check.ask(ME.pw_uid + 1, None, "GET", "/_gate/pending")
        server.setblocking(False)
        taken, _ = server.accept()
        with taken:
            assert taken.recv(100) == b""  # not one byte was sent


def test_only_the_gates_own_listener_counts(monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
        assert probe.listener_uid(port) == ME.pw_uid
        monkeypatch.setattr(accounts, "getpwnam", lambda _name: ME)
        assert probe.gate_listens("gate", [port])
        monkeypatch.setattr(accounts, "getpwnam", lambda _name: argparse.Namespace(pw_uid=ME.pw_uid + 1))
        assert not probe.gate_listens("gate", [port])
    assert probe.listener_uid(port) is None


def test_a_tree_with_one_open_file_is_not_roots_alone(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (tmp_path / "code").mkdir(mode=0o755)
    (tmp_path / "code/a.py").write_text("")
    (tmp_path / "code/a.py").chmod(0o644)
    real = Path.lstat

    def as_root(path: Path) -> os.stat_result:
        found = list(real(path))
        found[4] = 0
        if not path.is_relative_to(tmp_path / "code"):
            found[0] &= ~0o022
        return os.stat_result(found)

    monkeypatch.setattr(Path, "lstat", as_root)
    (tmp_path / "code/near").symlink_to("a.py")
    assert root_assets.root_only(tmp_path / "code")
    (tmp_path / "code/far").symlink_to(tmp_path)
    assert not root_assets.root_only(tmp_path / "code")
    (tmp_path / "code/far").unlink()
    (tmp_path / "code/a.py").chmod(0o666)
    assert not root_assets.root_only(tmp_path / "code")


def test_a_stopped_install_goes_on(host: Path) -> None:
    # Its account exists by now, and the record says that install made it: only the fetch is left to stop this one.
    put(host / "etc/one-host-install", "dori-gate\n")
    with pytest.raises(AssertionError, match="before the checks passed"):
        single_host.install(where(host), args(bot_token_file=str(host / "bot"), client_secret_file=host / "client.json",
                                 state=str(host / "var/dori-gate")))
    # Another account cannot take over what the stopped install began.
    other = args(gate_user="other-gate", bot_token_file=str(host / "bot"), client_secret_file=host / "client.json")
    assert refusal(host, other) == "gate-user-differs"
    assert (host / "etc/one-host-install").read_text() == "dori-gate\n"


@pytest.mark.parametrize(("record", "code"), [("other-gate\n", "gate-user-differs"), (None, "install-record-missing")])
def test_an_update_never_takes_over_a_record_of_another_account(host: Path, record: str | None, code: str) -> None:
    put(host / "etc/config.json", json.dumps({
        "admins": [0], "mail_send": {}, "clients": [ME.pw_uid], "state": str(host / "var/dori-gate"),
        "owner_id": "1", "owner_guild": "2", "owner_emails": ["owner@example.org"], "approval": {"channel_id": "3"}, "dori_name": "도리"}))
    if record is not None:
        put(host / "etc/one-host-install", record)
    assert refusal(host, args(bot_token_file=str(host / "bot"), client_secret_file=host / "client.json")) == code
    assert not (host / "etc/one-host-install").exists() or (host / "etc/one-host-install").read_text() == record


RULES = """table inet dori_gate {
	chain out {
		type filter hook output priority 0; policy accept;
		meta skuid != %d return
		meta l4proto 6 reject with tcp reset
		reject with icmpx admin-prohibited
	}
}""" % ME.pw_uid


@pytest.mark.parametrize(("stopped", "rules", "way_out", "good"), [
    ("", RULES, "refused", True),
    ("dori-gate-nft.service", RULES, "refused", False),
    ("dori-gate-nft-early.service", RULES, "refused", False),
    ("", RULES.replace("		reject with icmpx admin-prohibited\n", ""), "refused", False),
    ("", RULES.replace("reject with tcp", "accept # tcp"), "refused", False),
    ("", "", "refused", False),
    ("", RULES, "open", False),
    ("", RULES, "unclear", False),  # a timeout or no network is not a refusal
])
def test_the_firewall_check_needs_units_rules_and_a_refusal(
    monkeypatch: pytest.MonkeyPatch, stopped: str, rules: str, way_out: str, good: bool,
) -> None:
    def run(argv: Sequence[str], **_options: object) -> argparse.Namespace:
        # Like systemctl: a call that names several units succeeds when any of them is active.
        idle = argv[0] == "systemctl" and all(unit == stopped for unit in argv[3:])
        return argparse.Namespace(returncode=int(idle), stdout=rules)

    monkeypatch.setattr(check.subprocess, "run", run)
    monkeypatch.setattr(check, "as_user", lambda _entry, _act: way_out)
    assert check.firewall(ME).good is good


def test_a_running_program_keeps_a_group_its_account_lost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(preflight, "group_name", {7: "docker", 8: "games"}.__getitem__)
    for pid, uid, gid, groups in (("10", 1001, 8, "7"), ("11", 1002, 8, "7"), ("12", 1004, 7, "")):
        (tmp_path / pid).mkdir()
        (tmp_path / pid / "status").write_text(f"Name:\tx\nUid:\t{uid}\t{uid}\t{uid}\t{uid}\nGid:\t{gid}\t{gid}\t{gid}\t{gid}\nGroups:\t{groups} \n")
    assert preflight.running_groups(1001, tmp_path) == {"docker", "games"}
    assert preflight.running_groups(1004, tmp_path) == {"docker"}  # as its main group
    assert preflight.running_groups(1003, tmp_path) == set()


@pytest.fixture
def commands(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The root commands the shared steps run, in order, with every path they touch directly under tmp_path."""
    ran: list[str] = []
    monkeypatch.setattr(root_assets, "account", lambda name, _home, _uid: ran.append(f"account {name}"))
    monkeypatch.setattr(root_assets, "command", lambda argv: ran.append(" ".join(argv)))
    return ran


def test_the_gate_reads_its_config_but_only_root_changes_it(commands: list[str], tmp_path: Path) -> None:
    root_assets.place_gate(where(tmp_path), "dori-gate", tmp_path, tmp_path / "bot", None)
    assert any(line.startswith("install -m 0640 -o root -g dori-gate") and line.endswith(str(tmp_path / "etc/config.json"))
               for line in commands)
    assert not any("client_secret" in line for line in commands)  # an update keeps the one that is there
    root_assets.start_gate()
    assert commands[-1] == "systemctl restart dori-gate.service"


def test_an_old_summary_timer_is_retired(commands: list[str], tmp_path: Path) -> None:
    timer = tmp_path / "units/dori-gate-summary.timer"
    put(timer, "")
    put(tmp_path / "code/summary.py", "")
    root_assets.retire(where(tmp_path))
    assert commands == ["systemctl disable --now dori-gate-summary.timer", "systemctl daemon-reload"]
    assert not timer.exists() and not (tmp_path / "code/summary.py").exists()


def test_the_firewall_starts_after_the_user_manager_and_leaves_no_unit_behind(commands: list[str], tmp_path: Path) -> None:
    assert root_assets.stop_firewall(where(tmp_path)) is False and commands == []
    root_assets.start_firewall(where(tmp_path), tmp_path, "dori", 1001)
    assert commands.index("systemctl start user@1001.service") < len(commands) - 1
    assert commands[-1].startswith("systemctl restart dori-gate-nft-early.service")
    for unit in root_assets.FIREWALL_UNITS:
        put(tmp_path / "units" / unit, "")
    assert root_assets.stop_firewall(where(tmp_path)) is True
    assert not any((tmp_path / "units" / unit).exists() for unit in root_assets.FIREWALL_UNITS)


def test_node_mode_never_writes_over_a_one_host_gate(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    put(host / "etc/one-host-install", "dori-gate\n")
    monkeypatch.setattr(root_block, "account", lambda *_args: pytest.fail("changed an account"))
    with pytest.raises(GateError, match="one-host-gate-installed"):
        root_block.apply(where(host), args(relay_user="relay"), host)


def test_rolling_a_node_back_leaves_a_firewall_this_install_did_not_make(host: Path, ran: list[str]) -> None:
    single_host.rollback(where(host), args())
    assert "stop_firewall" not in ran
    put(host / "etc/one-host-install", "dori-gate\n")
    single_host.rollback(where(host), args())
    assert "stop_firewall" in ran


def test_a_failed_download_says_so(monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    def fail(*_args: object) -> None:
        raise PinError("DORI-PIN-FETCH-FAIL: git fetch failed")

    monkeypatch.setattr(single_host, "install", fail)
    monkeypatch.setattr(sys, "argv", ["root_block", "--dry-run", "--dori-user", ME.pw_name])
    assert root_block.main() == 2
    assert "DORI-PIN-FETCH-FAIL" in capsys.readouterr().err


def test_an_install_that_stopped_before_its_record_can_go_on(host: Path, ran: list[str]) -> None:
    (host / "etc").mkdir()
    ran.clear()
    single_host.own_account(where(host), "dori-gate", installed_before=False)


def test_an_update_after_a_rollback_says_the_firewall_is_off(host: Path, ran: list[str],
                                                             capsys: pytest.CaptureFixture[str]) -> None:
    first_install(host, firewall="on")  # its unit is not there any more, as after --rollback
    capsys.readouterr()
    single_host.install(where(host), args(state=str(host / "var/dori-gate")))
    assert "--firewall on" in capsys.readouterr().out


def test_a_check_whose_account_is_gone_refuses(host: Path) -> None:
    installed = {"clients": [ME.pw_uid], "owner_emails": ["owner@example.org"], "approval": {}, "listen": {"google": 3129}}
    with pytest.raises(GateError, match="installed-account-missing"):
        check.check(installed, host / "var/never-an-account", host / "etc/config.json")


def test_a_key_file_may_be_named_from_the_current_folder(host: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(host)
    assert single_host.secret_file(Path("client.json"), host / "placed") == host / "client.json"


def test_an_answer_of_another_shape_is_a_refusal_not_a_crash(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = iter([(202, {"id": "a", "card": CARD}), (200, [{"id": "a"}]), (200, [])])
    monkeypatch.setattr(check, "ask", lambda *_args: next(answers))
    with pytest.raises(GateError, match="gate-answer-invalid"):
        check.waiting_mail(0, ME, "owner@example.org", 0, lambda _seconds: None)


@pytest.mark.parametrize(("options", "code"), [
    (["--apply", "--firewall", "on"], "option-only-for-one-host-install"),
    (["--dry-run", "--accept-risk"], "option-only-for-one-host-install"),
    (["--rollback", "--dori-user", "dori", "--firewall", "off"], "option-only-for-one-host-install"),
    (["--check", "--firewall", "on"], "option-only-for-one-host-install"),
    (["--apply", "--dori-user", "dori", "--delete-keys"], "option-needs-rollback"),
])
def test_an_option_that_would_be_dropped_is_refused(
    options: list[str], code: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    for step in ("install", "check", "rollback"):
        monkeypatch.setattr(single_host, step, lambda *_args: pytest.fail("ran without the option"))
    monkeypatch.setattr(sys, "argv", ["root_block", *options])
    assert root_block.main() == 2
    assert code in capsys.readouterr().err


@pytest.mark.parametrize("status", ["text", [], {}, {"grants": None}, {"grants": []}, {"grants": {"mail-send": None}},
                                    {"grants": {"mail-send": {}}}, {"grants": {"mail-send": {"token_present": "false"}}}])
def test_a_status_answer_of_another_shape_is_a_refusal_not_a_crash(
    host: Path, monkeypatch: pytest.MonkeyPatch, status: object,
) -> None:
    installed = {"clients": [ME.pw_uid], "owner_emails": ["owner@example.org"], "approval": {"poll_seconds": 1},
                 "listen": {"google": 3129}}
    monkeypatch.setattr(accounts, "getpwnam", lambda _name: ME)
    monkeypatch.setattr(check, "gate_listens", lambda *_args: True)
    monkeypatch.setattr(check, "closed_ways", lambda *_args: [])
    monkeypatch.setattr(check, "ask", lambda *_args: (200, status))
    with pytest.raises(GateError, match="gate-answer-invalid"):
        check.check(installed, host / "var/dori-gate", host / "etc/config.json")


@pytest.mark.parametrize(("options", "step"), [
    (["--apply", "--dori-user", "dori", "--firewall", "on"], "install"),
    (["--dry-run", "--dori-user", "dori", "--accept-risk"], "install"),
    (["--rollback", "--delete-keys"], "rollback"),
    (["--rollback"], "rollback"),
    (["--check"], "check"),
])
def test_an_option_in_its_place_gets_through(options: list[str], step: str, monkeypatch: pytest.MonkeyPatch) -> None:
    ran: list[str] = []
    for name in ("install", "check", "rollback"):
        monkeypatch.setattr(single_host, name, lambda *_args, name=name: ran.append(name))
    monkeypatch.setattr(os, "geteuid", lambda: 0)
    monkeypatch.setattr(sys, "argv", ["root_block", *options])
    assert root_block.main() == 0 and ran == [step]
