"""Prove on the installed host that mail waits for the owner: ask as the Dori, press nothing, and look."""
from __future__ import annotations

import http.client
import json
import pwd
import re
import socket
import subprocess
import time
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from automation.google_gate.config import MAIL_GRANT, SINGLE_PORTS
from automation.google_gate.probe import as_user, gate_listens, peer_uid, readable
from automation.google_gate.root_assets import FIREWALL_UNITS
from automation.google_gate.token_client import GateError

ANSWER_LIMIT: Final = 1024 * 1024
Who = pwd.struct_passwd | None


@dataclass(frozen=True, slots=True)
class Result:
    good: bool
    text: str

    def render(self) -> str:
        return f"[{'통과' if self.good else '실패'}] {self.text}"


def send(gate_uid: int, method: str, path: str, data: object) -> tuple[int, str]:
    with closing(http.client.HTTPConnection("127.0.0.1", SINGLE_PORTS[1], timeout=60)) as connection:
        connection.connect()
        # Every time: the gate may have restarted since the last request, and another program taken its port.
        if peer_uid(connection.sock) != gate_uid:
            raise ConnectionError("not the gate")
        connection.request(method, path, b"" if data is None else json.dumps(data).encode(),
                           {"Content-Type": "application/json"})
        answer = connection.getresponse()
        return answer.status, answer.read(ANSWER_LIMIT).decode("utf-8", "replace")


def ask(gate_uid: int, who: Who, method: str, path: str, data: object = None) -> tuple[int, object]:
    """Ask as the Dori, or as root for None: the gate knows a caller by its UID."""
    try:
        answer = (send(gate_uid, method, path, data) if who is None
                  else as_user(who, lambda: send(gate_uid, method, path, data)))
    except (OSError, http.client.HTTPException):
        raise GateError("gate-unreachable") from None
    assert isinstance(answer, (list, tuple))
    status, body = answer
    try:
        return status, json.loads(body)
    except ValueError:
        return status, body


def refused(answer: tuple[int, object], reason: str) -> bool:
    return answer[0] == 403 and isinstance(answer[1], dict) and answer[1].get("error") == reason


def closed_ways(gate_uid: int, dori: pwd.struct_passwd, state: Path, config: Path) -> list[Result]:
    """Each way to the keys or to Gmail that does not pass the owner."""
    keys = sorted(path for path in state.iterdir() if path.is_file())
    gmail = "/gmail.googleapis.com/gmail/v1/users/me/messages/send"
    return [
        Result(not readable(dori, (*keys, config)),
               f"도리 계정은 문지기의 열쇠와 설정 파일 {len(keys) + 1}개를 읽지 못한다"),
        Result(refused(ask(gate_uid, dori, "POST", gmail, {"raw": ""}), "mail-send-not-here"),
               "도리 계정은 Gmail로 바로 보내지 못한다"),
        Result(refused(ask(gate_uid, dori, "GET", f"/_gate/access-token?grant={MAIL_GRANT}"), "token-client-required"),
               "도리 계정은 발송 토큰을 받지 못한다"),
        Result(refused(ask(gate_uid, dori, "POST", "/_admin/auth-url", {"grant": MAIL_GRANT}), "admin-uid-required"),
               "도리 계정은 구글 동의를 새로 시작하지 못한다"),
    ]


def direct() -> str:
    """The rules refuse at once. A timeout or no network proves nothing."""
    try:
        socket.create_connection(("1.1.1.1", 443), 5).close()
    except ConnectionRefusedError:
        return "refused"
    except OSError:
        return "unclear"
    return "open"


def firewall(dori: pwd.struct_passwd) -> Result:
    """The units run, the loaded rules hold the Dori, and its own attempt to go out directly is refused by them."""
    # One call per unit: systemctl answers yes to a list when any of it is active.
    active = all(subprocess.run(("systemctl", "is-active", "--quiet", unit), check=False).returncode == 0
                 for unit in FIREWALL_UNITS)
    listing = subprocess.run(("nft", "-n", "list", "chain", "inet", "dori_gate", "out"),
                             capture_output=True, text=True, check=False).stdout
    rules = [line.strip() for line in listing.splitlines() if line.strip() not in {"", "}"}]
    held = (any(rule.startswith("type filter hook output") for rule in rules)
            and f"meta skuid != {dori.pw_uid} return" in rules and rules.count("accept") == 0
            and any(re.fullmatch(r"meta l4proto (?:tcp|6) reject with tcp reset", rule) for rule in rules)
            # The chain ends by refusing whatever is left, so nothing falls through to its accept policy.
            and rules[-1].startswith("reject with icmpx"))
    way_out = as_user(dori, direct)
    if not active or not held or way_out == "open":
        return Result(False, "방화벽이 도리 계정을 막고 있지 않다. --firewall on으로 다시 설치한다")
    if way_out != "refused":
        return Result(False, "방화벽 규칙은 있지만 실제로 막는지 확인하지 못했다. 인터넷 연결을 보고 다시 확인한다")
    return Result(True, "방화벽이 켜져 있고 도리 계정은 밖으로 바로 나가지 못한다")


def waiting_mail(gate_uid: int, dori: pwd.struct_passwd, owner: str, seconds: float,
                 sleep: Callable[[float], None] = time.sleep) -> list[Result]:
    """Ask for one mail to the owner's own address and watch it stay for longer than two looks at the card."""
    status, asked = ask(gate_uid, dori, "POST", "/_gate/mail", {
        "to": [owner], "subject": "문지기 시험 메일",
        "text": "문지기가 제대로 막는지 보는 시험 메일입니다.\n이 메일이 왔다면 승인 카드에서 ✅를 누른 것입니다.",
    })
    if status != 202 or not isinstance(asked, dict):
        reason = asked.get("error") if isinstance(asked, dict) else None
        return [Result(False, f"시험 메일의 승인 카드를 올리지 못했다 ({status} {reason})")]
    sleep(seconds)
    _, pending = ask(gate_uid, None, "GET", "/_gate/pending")
    _, changes = ask(gate_uid, None, "GET", "/_gate/changes?since=1h")
    if not isinstance(pending, list) or not isinstance(changes, list):
        raise GateError("gate-unreachable")
    try:
        # "executing" is not waiting: the owner pressed, and the mail may be on its way.
        waits = any((row["id"], row["card"], row["status"]) == (asked["id"], asked["card"], "pending") for row in pending)
        went = any(row.get("approved_by") == asked["card"] for row in changes)
    except (KeyError, TypeError, AttributeError):
        raise GateError("gate-answer-invalid") from None
    if waits and not went:
        return [Result(True, f"승인 카드를 올리고 {seconds:.0f}초 동안 누르지 않았더니 메일이 나가지 않았다"),
                Result(True, f"카드: {asked['card']}\n       ⛔를 누르면 여기서 끝나고, ✅를 누르면 {owner} 앞으로 시험 메일이 한 통 간다")]
    if waits:
        return [Result(False, "카드가 기다리는데 메일이 나갔다. 문지기를 끄고(--rollback) 알려 주세요")]
    return [Result(False, "기다리는 동안 카드가 눌리거나 지워졌다. 아무것도 누르지 말고 다시 확인한다")]


def check(installed: dict[str, object], state: Path, config: Path) -> bool:
    clients, owners, approval = installed["clients"], installed["owner_emails"], installed["approval"]
    assert isinstance(clients, list) and isinstance(owners, list) and isinstance(approval, dict)
    try:
        dori, gate_uid = pwd.getpwuid(clients[0]), pwd.getpwnam(state.name).pw_uid
    except KeyError:
        raise GateError("installed-account-missing") from None
    listen = installed["listen"]
    assert isinstance(listen, dict)
    # First: every answer below is worth something only when the gate itself gives it.
    if not gate_listens(state.name, [port for port in listen.values() if port is not None]):
        raise GateError("gate-not-listening")
    results = closed_ways(gate_uid, dori, state, config)
    if listen.get("connect") is not None:
        results.append(firewall(dori))
    _, status = ask(gate_uid, None, "GET", "/_admin/status")
    grants = status.get("grants") if isinstance(status, dict) else None
    grant = grants.get(MAIL_GRANT) if isinstance(grants, dict) else None
    consent = grant.get("token_present") if isinstance(grant, dict) else None
    if not isinstance(consent, bool):
        raise GateError("gate-answer-invalid")
    results.append(Result(consent, "메일 발송 동의를 받았다" if consent else "메일 발송 동의가 아직 없다. 설치 안내의 동의 단계를 먼저 한다"))
    for result in results:
        print(result.render(), flush=True)
    if not all(result.good for result in results):
        return False
    seconds = 2 * float(approval["poll_seconds"]) + 5
    print(f"시험 메일을 부탁하고 {seconds:.0f}초 기다린다. 카드를 누르지 마세요.", flush=True)
    waited = waiting_mail(gate_uid, dori, owners[0], seconds)
    for result in waited:
        print(result.render(), flush=True)
    return all(result.good for result in waited)
