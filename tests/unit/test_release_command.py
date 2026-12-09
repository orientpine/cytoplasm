"""A release starts from the owner's own Discord message, not from a ✅ card.

Owner 2026-11-02 21:35 KST (voice, Q447): "릴리즈도 승인 필요 없을 것 같아. 내라고 하면 네가
해서 릴리즈하고 배포까지 하는 걸로 하자." These cases drive the real node half
(`release_approval command` → `decision` → `release-authorize`) against a fake Discord: the
owner's message must be his own non-bot message in the release server, at most a day old,
naming a release or a deploy (a voice message through its receiver transcript), and used
for one HEAD only. Anything else records nothing, so nothing can be tagged or deployed.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import http.server
import json
import subprocess
import threading
import time
from pathlib import Path

import pytest

import automation.release_command as release_command
import automation.skill_gate as skill_gate
from automation import release_approval
from automation.release_spec import ReleaseSpec

_OWNER = "1500000000000000004"
_GUILD = "1500000000000000001"
_APPROVALS = "1500000000000000003"
_THREAD = "1500000000000000002"
_DIGEST = "d" * 64
_EPOCH_MS = 1420070400000
_AUDIO = b"OggS voice bytes"
_CARD_BOT = "1500000000000000005"


def _snowflake(seconds_ago: float) -> str:
    return str((int((time.time() - seconds_ago) * 1000) - _EPOCH_MS) << 22)


def _spec(head: str = "a" * 40) -> ReleaseSpec:
    return ReleaseSpec(
        version="v1.2.3", head_sha=head, release_nonce="b" * 32,
        surface_digests=(("skill:meeting", _DIGEST),), patch_notes="- meeting skill",
    )


class FakeDiscord:
    def __init__(self, message: dict[str, object], *, guild: str = _GUILD) -> None:
        self.message = message
        self.guild = guild
        self.fail = False
        self.posts: list[str] = []

    def __call__(self, method: str, path: str, payload: dict[str, object] | None = None) -> object:
        del payload
        if method != "GET":
            self.posts.append(path)
            return {"id": "1"}
        if self.fail:
            raise OSError("discord unreachable")
        if path == f"/channels/{_APPROVALS}":
            return {"id": _APPROVALS, "type": 0, "guild_id": _GUILD, "name": "yoodori"}
        if path == f"/channels/{_THREAD}":
            return {"id": _THREAD, "type": 11, "guild_id": self.guild}
        if path == f"/channels/{_THREAD}/messages/{self.message['id']}":
            return dict(self.message)
        raise OSError(f"unexpected path {path}")


def _gate(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, discord: FakeDiscord, *, key: str | None = None) -> Path:
    gate_dir = tmp_path / "skill-gate"
    (gate_dir / "pending").mkdir(parents=True)
    interop = tmp_path / "config.json"
    _ = interop.write_text(
        json.dumps({"owner_id": _OWNER, "deploy_approvals_channel_id": _APPROVALS, "card_bot_ids": [_CARD_BOT],
                    "gate_receipt_public_key": _keys(tmp_path)[1] if key is None else key}),
        encoding="utf-8",
    )
    monkeypatch.setattr(skill_gate, "GATE_DIR", gate_dir)
    monkeypatch.setattr(skill_gate, "INTEROP_CONFIG", interop)
    monkeypatch.setattr(skill_gate, "APPROVAL_LOG", gate_dir / "approvals.jsonl")
    monkeypatch.setenv("DISCORD_BOT_TOKEN", "DUMMY-release-command")
    monkeypatch.setattr(skill_gate, "_api", discord)
    monkeypatch.setattr(release_command, "_download", lambda url: _AUDIO)
    return gate_dir


def _message(content: str, *, seconds_ago: float = 60, author: str = _OWNER, bot: bool = False,
             voice: bool = False) -> dict[str, object]:
    message: dict[str, object] = {
        "id": _snowflake(seconds_ago), "content": content,
        "author": {"id": author, "bot": bot},
    }
    if voice:
        message |= {"flags": 1 << 13, "attachments": [{
            "url": "https://cdn.example.invalid/voice-message.ogg",
            "filename": "voice-message.ogg", "content_type": "audio/ogg",
        }]}
    return message


_QUESTION = "사이토플라즘 v1.4 낼까? 들어갈 것: #293"
_GATE_BOT = "1500000000000000006"


def _keys(tmp_path: Path, name: str = "gate") -> tuple[Path, str]:
    """An Ed25519 key pair as the gate holds it: (private PEM path, public PEM text), made by the verifying binary."""
    unsupported = release_command.openssl_ed25519_error()
    if unsupported:
        pytest.fail(f"release card receipts need OpenSSL 3 at {release_command.OPENSSL}: {unsupported}")
    private = tmp_path / f"{name}-receipt-key.pem"
    if not private.exists():
        _ = subprocess.run([release_command.OPENSSL, "genpkey", "-algorithm", "ed25519", "-out", str(private)],
                           check=True, capture_output=True)
    public = subprocess.run([release_command.OPENSSL, "pkey", "-in", str(private), "-pubout"], check=True,
                            capture_output=True, text=True)
    return private, public.stdout


def _release_card(*, seconds_ago: float = 60, author: str = _CARD_BOT, bot: bool = True, webhook: bool = False,
                  answer: str = "1. 응, 지금") -> dict[str, object]:
    """A release-ask card the gate posted (/_gate/ask with meanings) and folded on the owner's press."""
    message: dict[str, object] = {
        "id": _snowflake(seconds_ago), "channel_id": _THREAD, "content": "", "flags": 1 << 15,
        "author": {"id": author, "bot": bot}, "edited_timestamp": "2026-12-09T15:04:50.320000+00:00",
        "components": [{"type": 17, "components": [
            {"type": 10, "content": f"✅ **QG12** [release-ask] {_QUESTION}\n→ **{answer}**"}]}],
    }
    if webhook:
        message["webhook_id"] = author
    return message


def _receipt(message: dict[str, object], tmp_path: Path, *, key: str = "gate", pressed_ago: float = 30,
             **fields: object) -> dict[str, str]:
    """The gate's signed receipt (GET /_gate/ask-receipt, fork #619) of the owner's go press on ``message``."""
    data: dict[str, object] = dict(v=1, kind="dori-gate/release-ask", card=str(message["id"]), channel=_THREAD, guild=_GUILD,
                                   qid="QG12", index=0, meaning="go", presser=_OWNER, interaction=_snowflake(pressed_ago),
                                   app=_CARD_BOT, ts="2026-12-09T15:04:50+00:00") | fields
    text = json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    source = tmp_path / "receipt-to-sign"
    _ = source.write_text(text, encoding="ascii")
    signed = subprocess.run([release_command.OPENSSL, "pkeyutl", "-sign", "-rawin", "-inkey", str(_keys(tmp_path, key)[0]),
                             "-in", str(source)], check=True, capture_output=True).stdout
    return {"receipt": text, "signature": base64.b64encode(signed).decode()}


def _plan(tmp_path: Path, message: dict[str, object], *, guild: str = _GUILD,
          transcript: str | None = None, head: str = "a" * 40, receipt: dict[str, str] | None = None) -> str:
    spec = _spec(head)
    payload: dict[str, object] = {
        "version": spec.version, "head": spec.head_sha,
        "surface_digests": [list(row) for row in spec.surface_digests],
        "patch_notes": spec.patch_notes,
        "owner_command_url": f"https://discord.com/channels/{guild}/{_THREAD}/{message['id']}",
    }
    if transcript is not None:
        payload["owner_command_transcript"] = transcript
    if receipt is not None:
        payload["owner_command_card_receipt"] = receipt
    path = tmp_path / f"plan-{head[:4]}.json"
    _ = path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return str(path)


def _command(plan: str) -> int:
    return release_approval.cmd_command(argparse.Namespace(plan_file=plan))


def _record(gate_dir: Path) -> dict[str, str]:
    return json.loads((gate_dir / "pending/release.json").read_text(encoding="utf-8"))


def _decision(head: str = "a" * 40) -> int:
    return release_approval.cmd_decision(argparse.Namespace(
        head=head, notify_stale=False, completion_candidate=False, tagged="",
    ))


def _authorize(digest: str = _DIGEST, head: str = "a" * 40) -> int:
    return skill_gate.cmd_release_authorize(argparse.Namespace(
        skill=None, surface="skill:meeting", hash=digest, head=head, peer_attest_mode="",
    ))


def test_an_owner_text_command_records_the_release_and_authorizes_its_surfaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    discord = FakeDiscord(_message("이번 거 릴리스 해줘"))
    gate_dir = _gate(tmp_path, monkeypatch, discord)

    assert _command(_plan(tmp_path, discord.message)) == 0

    record = _record(gate_dir)
    assert record["approval_basis"] == "owner-command"
    assert record["owner_command_kind"] == "text"
    assert record["owner_command_text_sha256"] == hashlib.sha256("이번 거 릴리스 해줘".encode()).hexdigest()
    assert record["owner_command_url"].endswith(f"/{_GUILD}/{_THREAD}/{discord.message['id']}")
    assert record["action_hash"] == _spec().action_hash()
    assert discord.posts == []  # no card, no thread
    assert _decision() == 0
    assert _authorize() == 0
    assert _authorize(digest="e" * 64) == 4


def test_an_owner_voice_command_passes_through_its_transcript_and_keeps_both_digests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    words = "그리고 릴리즈도 승인 필요 없을 것 같아. 내라고 하면 네가 해서 릴리즈하고 배포까지 하는 걸로 하자."
    discord = FakeDiscord(_message("", voice=True))
    gate_dir = _gate(tmp_path, monkeypatch, discord)

    assert _command(_plan(tmp_path, discord.message, transcript=words)) == 0

    record = _record(gate_dir)
    assert record["owner_command_kind"] == "voice"
    assert record["owner_command_audio_sha256"] == hashlib.sha256(_AUDIO).hexdigest()
    assert record["owner_command_transcript_sha256"] == hashlib.sha256(words.encode()).hexdigest()
    assert _decision() == 0


@pytest.mark.parametrize(
    ("message", "transcript", "guild"),
    [
        pytest.param(_message("릴리스 해줘", author="1" * 18), None, _GUILD, id="not-the-owner"),
        pytest.param(_message("릴리스 해줘", bot=True), None, _GUILD, id="bot-message"),
        pytest.param(_message("릴리스 해줘", seconds_ago=25 * 3600), None, _GUILD, id="older-than-a-day"),
        pytest.param(_message("그거 내"), None, _GUILD, id="no-release-word"),
        pytest.param(_message("", voice=True), None, _GUILD, id="voice-without-transcript"),
        pytest.param(_message("", voice=True), "그거 내", _GUILD, id="voice-transcript-without-release-word"),
        pytest.param(_message("릴리스 해줘"), None, "9" * 19, id="another-server"),
    ],
)
def test_a_message_that_cannot_command_a_release_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
    message: dict[str, object], transcript: str | None, guild: str,
) -> None:
    discord = FakeDiscord(message, guild=guild)
    gate_dir = _gate(tmp_path, monkeypatch, discord)

    assert _command(_plan(tmp_path, message, guild=guild, transcript=transcript)) == 4

    assert not (gate_dir / "pending/release.json").exists()
    assert discord.posts == []
    assert _authorize() == 2


def test_the_owners_go_press_on_a_release_ask_card_records_the_release_and_authorizes_its_surfaces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 2026-12-09 lead decision (owner 1580244717478740070): no visible message proves the press, the gate's receipt does.
    discord = FakeDiscord(_release_card())
    gate_dir = _gate(tmp_path, monkeypatch, discord)
    receipt = _receipt(discord.message, tmp_path)

    assert _command(_plan(tmp_path, discord.message, receipt=receipt)) == 0

    record = _record(gate_dir)
    text = f"✅ **QG12** [release-ask] {_QUESTION}\n→ **1. 응, 지금**"
    assert record["owner_command_kind"] == "card"
    assert record["owner_command_url"].endswith(f"/{_GUILD}/{_THREAD}/{discord.message['id']}")
    assert record["owner_command_card_sha256"] == hashlib.sha256(text.encode()).hexdigest()
    assert record["owner_command_card_bot_id"] == _CARD_BOT
    assert (record["owner_command_card_receipt"], record["owner_command_card_receipt_signature"]) == (
        receipt["receipt"], receipt["signature"])
    assert (record["owner_command_card_option"], record["owner_command_card_meaning"]) == ("1", "go")
    assert "owner_command_card_proof_message_id" not in record
    assert discord.posts == []
    assert _decision() == 0
    assert _authorize() == 0


@pytest.mark.parametrize(
    ("card", "fields", "key"),
    [
        pytest.param({}, {"meaning": "later", "index": 1}, "gate", id="later-pick"),
        pytest.param({}, {"meaning": "no", "index": 2}, "gate", id="no-pick"),
        pytest.param({}, {"presser": "1" * 18}, "gate", id="pressed-by-someone-else"),
        pytest.param({}, {"card": "1" * 19}, "gate", id="receipt-for-another-card"),
        pytest.param({}, {"channel": "1" * 19}, "gate", id="receipt-in-another-channel"),
        pytest.param({}, {"guild": "1" * 19}, "gate", id="receipt-in-another-server"),
        pytest.param({}, {"app": "1" * 19}, "gate", id="receipt-from-another-bot"),
        pytest.param({}, {"kind": "dori-gate/ask"}, "gate", id="not-a-release-ask-receipt"),
        pytest.param({}, {"v": 2}, "gate", id="unknown-receipt-version"),
        pytest.param({}, {"extra": "1"}, "gate", id="receipt-with-another-field"),
        pytest.param({}, {"index": True}, "gate", id="index-not-a-number"),
        pytest.param({}, {"interaction": _snowflake(120)}, "gate", id="press-before-the-card"),
        pytest.param({}, {}, "other", id="signed-by-another-key"),
        pytest.param({"author": _GATE_BOT}, {"app": _GATE_BOT}, "gate", id="card-of-an-unlisted-bot"),
        pytest.param({"webhook": True}, {}, "gate", id="webhook-card"),
        pytest.param({"seconds_ago": 25 * 3600}, {"interaction": _snowflake(25 * 3600 - 10)}, "gate",
                     id="card-older-than-a-day"),
    ],
)
def test_a_card_without_the_gates_receipt_of_the_owners_go_press_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, card: dict[str, object], fields: dict[str, object], key: str,
) -> None:
    message = _release_card(**card)
    gate_dir = _gate(tmp_path, monkeypatch, FakeDiscord(message))

    assert _command(_plan(tmp_path, message, receipt=_receipt(message, tmp_path, key=key, **fields))) == 4

    assert not (gate_dir / "pending/release.json").exists()
    assert _authorize() == 2


@pytest.mark.parametrize("change", ["none", "meaning-edited", "signature-cut", "not-json", "no-key"])
def test_a_missing_or_tampered_receipt_records_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    message = _release_card()
    gate_dir = _gate(tmp_path, monkeypatch, FakeDiscord(message), key="" if change == "no-key" else None)
    receipt: dict[str, str] | None = _receipt(message, tmp_path, meaning="later", index=1)
    assert receipt is not None
    if change == "none":
        receipt = None
    elif change == "meaning-edited":  # signed as later, sent as go
        receipt["receipt"] = receipt["receipt"].replace('"later"', '"go"').replace('"index":1', '"index":0')
    elif change == "signature-cut":
        receipt["signature"] = receipt["signature"][:40]
    elif change == "not-json":
        receipt = {"receipt": "go", "signature": receipt["signature"]}
    else:
        receipt = _receipt(message, tmp_path)

    assert _command(_plan(tmp_path, message, receipt=receipt)) == 4

    assert not (gate_dir / "pending/release.json").exists()


def test_one_release_head_takes_one_release_ask_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = _release_card(seconds_ago=90)
    discord = FakeDiscord(first)
    gate_dir = _gate(tmp_path, monkeypatch, discord)
    assert _command(_plan(tmp_path, first, receipt=_receipt(first, tmp_path))) == 0
    assert _command(_plan(tmp_path, first, receipt=_receipt(first, tmp_path))) == 0  # the same card resumes

    second = _release_card(seconds_ago=60)
    discord.message = second
    assert _command(_plan(tmp_path, second, receipt=_receipt(second, tmp_path))) == 4

    assert _record(gate_dir)["message_id"] == first["id"]  # the first card's record was not superseded
    discord.message = first
    assert _authorize() == 0


def test_a_reused_card_leaves_the_new_head_free_for_a_fresh_card(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # Review of #298 @d5967c71: a refused run must not lock the HEAD against every later card.
    used = _release_card(seconds_ago=90)
    discord = FakeDiscord(used)
    gate_dir = _gate(tmp_path, monkeypatch, discord)
    assert _command(_plan(tmp_path, used, receipt=_receipt(used, tmp_path))) == 0

    assert _command(_plan(tmp_path, used, head="b" * 40, receipt=_receipt(used, tmp_path))) == 4
    assert not (gate_dir / "release-commands/card-heads" / ("b" * 40)).exists()
    assert _record(gate_dir)["head_sha"] == "a" * 40  # the refusal retired nothing

    fresh = _release_card(seconds_ago=30)
    discord.message = fresh
    assert _command(_plan(tmp_path, fresh, head="b" * 40, receipt=_receipt(fresh, tmp_path))) == 0
    assert (gate_dir / "release-commands/card-heads" / ("b" * 40)).read_text(encoding="utf-8").strip() == fresh["id"]


def test_a_run_that_dies_before_the_record_leaves_no_card_claim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    first = _release_card(seconds_ago=90)
    discord = FakeDiscord(first)
    gate_dir = _gate(tmp_path, monkeypatch, discord)

    def die(path: Path, record: object) -> None:
        raise OSError("disk full")
    with monkeypatch.context() as patch:
        patch.setattr(release_command, "write_record", die)
        with pytest.raises(OSError, match="disk full"):
            _ = _command(_plan(tmp_path, first, receipt=_receipt(first, tmp_path)))
    assert not (gate_dir / "release-commands/card-heads").exists()
    assert not (gate_dir / "pending/release.json").exists()

    fresh = _release_card(seconds_ago=30)
    discord.message = fresh
    assert _command(_plan(tmp_path, fresh, receipt=_receipt(fresh, tmp_path))) == 0
    assert _authorize() == 0


def test_openssl_without_ed25519_rawin_is_named_not_guessed(monkeypatch: pytest.MonkeyPatch) -> None:
    assert release_command.openssl_ed25519_error() == ""
    monkeypatch.setattr(release_command, "OPENSSL", "/nonexistent/openssl")
    assert "/nonexistent/openssl could not run" in release_command.openssl_ed25519_error()
    assert not release_command.signature_valid(b"x", b"y" * 64, "-----BEGIN PUBLIC KEY-----\nAA==\n-----END PUBLIC KEY-----\n")


@pytest.mark.parametrize(("probe", "status"), [(None, "PASS"), ("", "PASS"), ("no -rawin", "FAIL")])
def test_doctor_judges_whether_card_receipts_can_be_checked(probe: str | None, status: str) -> None:
    from automation.doctor.capabilities import CAPABILITIES

    judge = next(capability.judge for capability in CAPABILITIES if capability.key == "release-card-receipt")
    facts = type("F", (), {"release_receipt_openssl": probe})()
    verdict = judge(facts)
    assert (verdict.status.name, (probe or "") in verdict.detail) == (status, True)


def test_a_gate_fold_answer_is_one_line() -> None:
    from automation.owner_origin import card_answer

    assert card_answer("✅ **Q37** v1.4 릴리스 낼까?\n→ **1. 응**", gate_fold=True) == ("v1.4 릴리스 낼까?", "1. 응")
    assert card_answer("✅ **Q37** v1.4 릴리스 낼까?\n→ **1. 응\n→ **2. 아니**", gate_fold=True) is None


@pytest.mark.parametrize("config", [None, '{"card_bot_ids": "1561048071851213013"}', '{"card_bot_ids": ["15610x"]}',
                                    '{"card_bot_ids": [1561048071851213013]}', "[1, 2]", "not json"],
                         ids=["missing-file", "not-a-list", "non-digit-id", "number-not-string", "top-level-list", "garbage"])
def test_a_missing_or_malformed_card_bot_list_is_empty(tmp_path: Path, config: str | None) -> None:
    from automation.owner_origin import bot_ids

    path = tmp_path / "config.json"
    if config is not None:
        _ = path.write_text(config, encoding="utf-8")
    assert bot_ids(path, "card_bot_ids") == frozenset()


@pytest.mark.parametrize("change", ["card-edited", "receipt-edited", "receipt-of-another-press",
                                    "receipt-of-another-server", "key-changed", "head-claim-gone"])
def test_a_card_record_that_no_longer_verifies_is_not_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str,
) -> None:
    discord = FakeDiscord(_release_card())
    gate_dir = _gate(tmp_path, monkeypatch, discord)
    assert _command(_plan(tmp_path, discord.message, receipt=_receipt(discord.message, tmp_path))) == 0
    assert _authorize() == 0

    if change == "card-edited":
        discord.message = _release_card(answer="1. 응, v9도") | {"id": discord.message["id"]}
    elif change == "receipt-edited":
        record = _record(gate_dir)
        record["owner_command_card_receipt"] = record["owner_command_card_receipt"].replace(_OWNER, "1" * 19)
        _ = (gate_dir / "pending/release.json").write_text(json.dumps(record), encoding="utf-8")
    elif change == "receipt-of-another-press":  # signed by the gate, but someone else's later press
        record = _record(gate_dir)
        other = _receipt(discord.message, tmp_path, presser="1" * 19, meaning="later", index=1)
        record["owner_command_card_receipt"], record["owner_command_card_receipt_signature"] = (
            other["receipt"], other["signature"])
        _ = (gate_dir / "pending/release.json").write_text(json.dumps(record), encoding="utf-8")
    elif change == "receipt-of-another-server":  # signed by the gate for the same card id in another server
        record = _record(gate_dir)
        other = _receipt(discord.message, tmp_path, guild="1" * 19)
        record["owner_command_card_receipt"], record["owner_command_card_receipt_signature"] = (
            other["receipt"], other["signature"])
        _ = (gate_dir / "pending/release.json").write_text(json.dumps(record), encoding="utf-8")
    elif change == "key-changed":
        config = json.loads(skill_gate.INTEROP_CONFIG.read_text(encoding="utf-8"))
        config["gate_receipt_public_key"] = _keys(tmp_path, "other")[1]
        _ = skill_gate.INTEROP_CONFIG.write_text(json.dumps(config), encoding="utf-8")
    else:
        (gate_dir / "release-commands/card-heads" / ("a" * 40)).unlink()

    assert _authorize() == 1
    assert _decision() == 7


def test_attach_carries_the_gates_receipt_only_when_the_gate_has_one(tmp_path: Path) -> None:
    answers = {"/_gate/ask-receipt?message=1500000000000000010": (200, {"receipt": "{}", "signature": "c2ln"}),
               "/_gate/ask-receipt?message=1500000000000000011": (404, {"error": "receipt-unknown"}),
               "/_gate/ask-receipt?message=1500000000000000012": (403, {"error": "receipt-client-required"})}
    asked: list[str] = []

    class Gate(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server's name
            asked.append(self.path)
            status, body = answers.get(self.path, (500, {}))
            self.send_response(status)
            self.end_headers()
            _ = self.wfile.write(json.dumps(body).encode())

        def log_message(self, *_: object) -> None:
            return

    server = http.server.HTTPServer(("127.0.0.1", 0), Gate)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        carried = {}
        for message in ("1500000000000000010", "1500000000000000011", "1500000000000000012"):
            plan = tmp_path / f"plan-{message}.json"
            _ = plan.write_text("{}", encoding="utf-8")
            url = f"https://discord.com/channels/{_GUILD}/{_THREAD}/{message}"
            assert release_command.main(["attach", "--plan-file", str(plan), "--url", url, "--gate-receipt-url", base]) == 0
            carried[message] = json.loads(plan.read_text(encoding="utf-8")).get("owner_command_card_receipt")
        plan = tmp_path / "plan-no-gate.json"
        _ = plan.write_text("{}", encoding="utf-8")
        url = f"https://discord.com/channels/{_GUILD}/{_THREAD}/1500000000000000010"
        assert release_command.main(["attach", "--plan-file", str(plan), "--url", url]) == 0
    finally:
        server.shutdown()
        thread.join()
    assert carried == {"1500000000000000010": {"receipt": "{}", "signature": "c2ln"},
                       "1500000000000000011": None, "1500000000000000012": None}
    assert "owner_command_card_receipt" not in json.loads(plan.read_text(encoding="utf-8"))
    assert len(asked) == 3  # no URL, no question to the gate


def test_one_owner_message_cannot_release_a_second_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    discord = FakeDiscord(_message("배포해"))
    gate_dir = _gate(tmp_path, monkeypatch, discord)
    assert _command(_plan(tmp_path, discord.message)) == 0
    (gate_dir / "pending/release.json").unlink()  # the first release was retired

    assert _command(_plan(tmp_path, discord.message, head="f" * 40)) == 4

    assert not (gate_dir / "pending/release.json").exists()


def test_rerunning_the_same_command_resumes_the_same_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    discord = FakeDiscord(_message("deploy please"))
    gate_dir = _gate(tmp_path, monkeypatch, discord)
    plan = _plan(tmp_path, discord.message)
    assert _command(plan) == 0
    before = (gate_dir / "pending/release.json").read_bytes()

    assert _command(plan) == 0

    assert (gate_dir / "pending/release.json").read_bytes() == before


def test_an_unreadable_owner_message_later_is_not_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    discord = FakeDiscord(_message("릴리즈 고"))
    _ = _gate(tmp_path, monkeypatch, discord)
    assert _command(_plan(tmp_path, discord.message)) == 0

    discord.fail = True

    assert _authorize() == 1
    assert _decision() == 7


def test_a_record_whose_message_no_longer_reads_as_the_owners_is_not_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    discord = FakeDiscord(_message("릴리스 해줘"))
    _ = _gate(tmp_path, monkeypatch, discord)
    assert _command(_plan(tmp_path, discord.message)) == 0

    discord.message = {**discord.message, "author": {"id": "1" * 18, "bot": False}}

    assert _authorize() == 1
    assert _decision() == 7


def test_a_tampered_record_is_not_an_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    discord = FakeDiscord(_message("릴리스"))
    gate_dir = _gate(tmp_path, monkeypatch, discord)
    assert _command(_plan(tmp_path, discord.message)) == 0
    record = _record(gate_dir)
    record["surface_digests"] = json.dumps([["skill:meeting", "e" * 64]])
    _ = (gate_dir / "pending/release.json").write_text(json.dumps(record), encoding="utf-8")

    assert _authorize(digest="e" * 64) == 1
