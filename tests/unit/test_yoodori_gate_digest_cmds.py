"""YooDori gate `digest-handled <reply key>` and `digest-items [--run N]` (2026-12-11, lead).

New file like test_yoodori_gate_card_withdraw.py: test_yoodori_gate.py pins the original argv byte
for byte. digest-handled is the one digest write the gate allows: a reply key and nothing else, the
actor fixed to 짱돌, run with the card environment because it edits the digest card in Discord.
"""
from __future__ import annotations

import pytest

from automation.yoodori_gate import yoodori_read_gate as gate

PY = "/usr/bin/python3"
TRIAGE = "/srv/autophagy-skills/live/mail/scripts/triage_cli.py"


def test_digest_handled_runs_only_that_subcommand_as_zzangdori() -> None:
    name, argv, cwd = gate.build(["digest-handled", "1211-1900-2"])
    assert (name, argv, cwd) == (
        "digest-handled", [PY, TRIAGE, "digest-handled", "--key", "1211-1900-2", "--by", "짱돌"], gate.RELEASE)


@pytest.mark.parametrize("words", [
    ["digest-handled"],
    ["digest-handled", "not-a-key"],
    ["digest-handled", "1211-1900-2", "--by", "someone"],
    ["digest-handled", "--key", "1211-1900-2"],
    ["digest-handled", "1211-1900-2", "1211-1900-3"],
])
def test_digest_handled_takes_one_reply_key_and_nothing_else(words: list[str]) -> None:
    with pytest.raises(gate.Refused, match="digest-handled needs one digest reply key"):
        gate.build(words)


def test_digest_handled_runs_with_the_card_environment() -> None:
    assert "digest-handled" in gate.CARD_ENV_COMMANDS


@pytest.mark.parametrize(("words", "tail"), [
    (["digest-items"], []),
    (["digest-items", "--run", "222"], ["--run", "222"]),
])
def test_digest_items_reads_the_ledger(words: list[str], tail: list[str]) -> None:
    name, argv, cwd = gate.build(words)
    assert (name, argv, cwd) == ("digest-items", [PY, TRIAGE, "digest-items", *tail], gate.HOME)


@pytest.mark.parametrize("words", [
    ["digest-items", "--run"],
    ["digest-items", "--run", "x"],
    ["digest-items", "--all"],
])
def test_digest_items_takes_only_a_run_number(words: list[str]) -> None:
    with pytest.raises(gate.Refused, match="digest-items takes only"):
        gate.build(words)


def test_usage_names_both_commands() -> None:
    assert "digest-handled <reply key>" in gate.USAGE and "digest-items [--run <n>]" in gate.USAGE
