"""Look at one Linux host before the gate goes in: what would let the Dori account around it, and why that matters."""
from __future__ import annotations

import base64
import binascii
import grp
import os
import pwd
import re
import stat
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Final

from automation.google_gate.probe import readable

Run = Callable[[Sequence[str]], tuple[int, str]]
NOT_INSTALLED: Final = 127
ENV_LIMIT: Final = 64 * 1024


class Level(Enum):
    GOOD = "좋음"
    NOTE = "주의"
    DANGER = "위험"


@dataclass(frozen=True, slots=True)
class Finding:
    level: Level
    what: str
    why: str = ""

    def render(self) -> str:
        return f"[{self.level.value}] {self.what}" + (f"\n       {self.why}" if self.why else "")


#: Groups whose members can become root or read any disk without a password.
ROOT_GROUPS: Final = {
    "docker": "docker 그룹은 암호 없이 관리자 권한을 얻을 수 있다. 그러면 문지기 폴더의 열쇠도 읽는다.",
    "lxd": "lxd 그룹은 컨테이너를 거쳐 관리자 권한을 얻을 수 있다.",
    "incus-admin": "incus-admin 그룹은 컨테이너를 거쳐 관리자 권한을 얻을 수 있다.",
    "libvirt": "libvirt 그룹은 가상 머신에 이 컴퓨터의 디스크를 붙여 열쇠를 읽을 수 있다.",
    "disk": "disk 그룹은 디스크를 통째로 읽을 수 있어 폴더 권한이 소용없다.",
    "root": "root 그룹은 관리자 파일 일부를 읽거나 고칠 수 있다.",
    "shadow": "shadow 그룹은 암호 저장 파일을 읽을 수 있다.",
}
#: Logins that can send mail with no card, then logins that reach other Google data.
MAIL_LOGINS: Final = (
    ".config/gws/credentials.enc", ".config/gws/credentials.json", ".config/gogcli", ".gmail-mcp", ".config/himalaya",
    ".config/msmtp", ".msmtprc", ".config/google-workspace-mcp",
)
DATA_LOGINS: Final = (
    ".config/gcloud/credentials.db", ".config/gcloud/application_default_credentials.json", ".config/rclone/rclone.conf",
)


def run(argv: Sequence[str]) -> tuple[int, str]:
    try:
        result = subprocess.run(argv, capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL,
                                env={"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LC_ALL": "C"})
    except FileNotFoundError:
        return NOT_INSTALLED, ""
    return result.returncode, result.stdout


def sudo_finding(listing: str) -> Finding:
    """Read `sudo -l -U <user>`: a rule that needs no password makes the Dori the administrator."""
    if "is not allowed to run sudo" in listing:
        return Finding(Level.GOOD, "도리 계정은 sudo를 쓸 수 없다")
    rules: list[str] = []
    for line in listing.splitlines():
        if re.match(r"\s+\(.*\)\s", line):
            rules.append(line.strip())
        elif rules and line.startswith("        "):  # sudo breaks a long rule into deeper lines
            rules[-1] += " " + line.strip()
    open_rules = [rule for rule in rules if "NOPASSWD:" in rule]
    if "!authenticate" in listing or any(
        re.search(r"(?:^|[\s,:])ALL\s*(?:,|$)", rule.split("NOPASSWD:", 1)[1]) for rule in open_rules
    ):
        return Finding(Level.DANGER, "도리 계정이 암호 없이 sudo를 쓸 수 있다",
                       "도리가 언제든 관리자가 되어 열쇠를 읽고 카드 없이 메일을 보낼 수 있다. 그러면 문지기가 소용없다.")
    if open_rules:
        return Finding(Level.DANGER, f"도리 계정이 암호 없이 관리자로 돌릴 수 있는 명령이 {len(open_rules)}줄 있다",
                       "그 명령 하나로도 관리자가 될 수 있다. 'sudo -l -U <도리 계정>'으로 보고 필요 없는 줄을 지운다.")
    if rules:
        return Finding(Level.NOTE, "도리 계정이 암호를 치면 sudo를 쓸 수 있다",
                       "도리 계정에서 sudo 암호를 치면 도리가 가로챌 수 있다. 관리자 일은 다른 계정에서 한다.")
    return Finding(Level.DANGER, "도리 계정의 sudo 권한을 확인하지 못했다",
                   "확인하지 못한 것을 안전하다고 볼 수 없다. 'sudo -l -U <도리 계정>'으로 원인을 본다.")


def bot_id(token: str) -> str | None:
    """A Discord bot token starts with its bot's id in base64."""
    head = token.strip().split(".", 1)[0]
    try:
        value = base64.b64decode(head + "=" * (-len(head) % 4), validate=True).decode("ascii")
    except (binascii.Error, ValueError):
        return None
    return value if value.isdigit() else None


def dori_bot(home: Path) -> str | None:
    """The bot the Dori speaks as. Root reads a file the Dori owns: no link, no pipe, and no more than a settings file."""
    try:
        folder = os.open(home / ".dori", os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            handle = os.open("dori.env", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=folder)
        finally:
            os.close(folder)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(handle).st_mode):
            return None
        text = os.read(handle, ENV_LIMIT).decode("utf-8", "replace")
    finally:
        os.close(handle)
    token = None
    for line in text.splitlines():
        name, _, value = line.strip().removeprefix("export ").partition("=")
        if name.strip() == "DORI_DISCORD_TOKEN":
            token = value.strip().strip("'\"")  # the last one counts, as when the file is loaded
    return None if token is None else bot_id(token)


def group_name(gid: int) -> str:
    try:
        return grp.getgrgid(gid).gr_name
    except KeyError:
        return str(gid)


def running_groups(uid: int, proc: Path = Path("/proc")) -> set[str]:
    """Groups held by the account's running programs: taking it out of a group does not reach those."""
    held: set[str] = set()
    for status in proc.glob("[0-9]*/status"):
        try:
            fields = dict(line.split(":", 1) for line in status.read_text(encoding="utf-8", errors="replace").splitlines() if ":" in line)
        except OSError:
            continue  # it ended meanwhile
        if str(uid) in fields.get("Uid", "").split():
            gids = fields.get("Gid", "").split() + fields.get("Groups", "").split()
            held.update(group_name(int(gid)) for gid in gids)
    return held


def inspect(user: str, secrets: Sequence[Path], administrator: str | None, runner: Run = run,
            opens: Callable[[pwd.struct_passwd, Sequence[Path]], list[Path]] = readable) -> list[Finding]:
    """Every check for one Dori account; run as root, which alone can see all of it."""
    entry = pwd.getpwnam(user)
    home = Path(entry.pw_dir)
    code, listing = runner(("sudo", "-n", "-l", "-U", user))
    if code == NOT_INSTALLED:
        found = [Finding(Level.GOOD, "이 컴퓨터에는 sudo가 없다")]
    else:  # a listing it cannot read, or an empty one after an error, is a danger there
        found = [sudo_finding(listing)]
    found.extend(Finding(Level.DANGER, f"도리 계정이 {path} 파일을 읽을 수 있다",
                         "여기 든 열쇠를 이미 읽었을 수 있다. 새로 발급해 관리자만 읽는 폴더에 둔다.")
                 for path in opens(entry, secrets))
    names = {group_name(gid) for gid in os.getgrouplist(user, entry.pw_gid)}
    risky = sorted(names & ROOT_GROUPS.keys())
    found.extend(Finding(Level.DANGER, f"도리 계정이 {name} 그룹에 있다", ROOT_GROUPS[name]) for name in risky)
    still = sorted((running_groups(entry.pw_uid) & ROOT_GROUPS.keys()) - names)
    found.extend(Finding(Level.DANGER, f"지금 도는 도리 계정의 프로그램이 {name} 그룹의 권한을 갖고 있다",
                         "그룹에서 빼도 켜져 있던 프로그램에는 남는다. 컴퓨터를 다시 시작한다.") for name in still)
    if not risky and not still:
        found.append(Finding(Level.GOOD, "도리 계정은 관리자로 이어지는 그룹에 없다"))
    if administrator == user:
        found.append(Finding(Level.DANGER, "지금 도리 계정에서 설치하고 있다",
                             "도리가 이 계정의 명령과 암호를 바꿔치기할 수 있다. 다른 관리자 계정에서 설치한다."))
    left = [name for name in MAIL_LOGINS if (home / name).exists()]
    found.extend(Finding(Level.DANGER, f"도리 계정에 메일을 보낼 수 있는 옛 로그인이 있다: ~/{name}",
                         "이 로그인으로는 카드 없이 메일이 나간다. 그 도구에서 로그아웃하고 파일을 지운다.") for name in left)
    data = [name for name in DATA_LOGINS if (home / name).exists()]
    found.extend(Finding(Level.NOTE, f"도리 계정에 다른 구글 로그인이 있다: ~/{name}",
                         "문지기를 거치지 않고 구글 자료를 읽거나 바꿀 수 있다. 쓰지 않으면 로그아웃한다.") for name in data)
    if not left and not data:
        found.append(Finding(Level.GOOD, "도리 계정에 알려진 구글 로그인이 남아 있지 않다"))
    return found
