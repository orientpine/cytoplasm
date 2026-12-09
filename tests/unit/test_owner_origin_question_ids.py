"""Question ids on folded cards: the fork's Q<n> and the egress gate's own QG<n> (/_gate/ask).

The gate asks with QG<n> ids, so a folded gate card read only Q<n> never counted as the owner's basis for the node
gate's jobs. Kept apart from test_release_command.py, which pins the release path.
"""
from __future__ import annotations

import time

import pytest

from automation.owner_origin import OriginRefused, card_answer, verify_owner_origin

_OWNER = "1500000000000000004"
_GUILD = "1500000000000000001"
_CHANNEL = "1500000000000000002"
_GATE_BOT = "1500000000000000006"
_EPOCH_MS = 1420070400000


def _snowflake(seconds_ago: float) -> str:
    return str((int((time.time() - seconds_ago) * 1000) - _EPOCH_MS) << 22)


@pytest.mark.parametrize("qid", ["Q12", "QG12", "QG1", "Q1"])
def test_a_gate_fold_reads_both_question_id_forms(qid: str) -> None:
    assert card_answer(f"✅ **{qid}** 회의록 올릴까?\n→ **1. 응**", gate_fold=True) == ("회의록 올릴까?", "1. 응")


@pytest.mark.parametrize("qid", ["QG", "Q", "Q12x", "GQ12", "G12", "12", "QG012", "Q0", "qg12", "QGG12", "Q 12"])
def test_a_malformed_question_id_is_no_answer(qid: str) -> None:
    assert card_answer(f"✅ **{qid}** 회의록 올릴까?\n→ **1. 응**", gate_fold=True) is None
    assert card_answer(f"✅ **{qid}** 회의록 올릴까?\n→ **응**\n-# 버튼 · 12. 9. 23:01") is None


@pytest.mark.parametrize("qid", ["Q12", "QG12"])
def test_a_fork_button_fold_reads_both_question_id_forms(qid: str) -> None:
    assert card_answer(f"✅ **{qid}** 회의록 올릴까?\n→ **응**\n-# 버튼 · 12. 9. 23:01") == ("회의록 올릴까?", "응")


def _gate_card(qid: str) -> dict[str, object]:
    """A gate card (/_gate/ask) the gate folded on the owner's press, as Discord returns it."""
    return {
        "id": _snowflake(60), "channel_id": _CHANNEL, "content": "", "flags": 1 << 15,
        "author": {"id": _GATE_BOT, "bot": True}, "edited_timestamp": "2026-12-09T15:04:50.320000+00:00",
        "components": [{"type": 17, "components": [{"type": 10, "content": f"✅ **{qid}** 회의록 올릴까?\n→ **1. 응**"}]}],
    }


def _verify(card: dict[str, object]) -> str:
    def fetch(path: str, _token: str) -> dict:
        if path == f"/channels/{_CHANNEL}/messages/{card['id']}":
            return dict(card)
        if path == f"/channels/{_CHANNEL}":
            return {"id": _CHANNEL, "type": 11, "guild_id": _GUILD}
        raise OSError(f"unexpected path {path}")

    return verify_owner_origin(_CHANNEL, str(card["id"]), _OWNER, "DUMMY-token", fetch=fetch, card_answers=True,
                               card_bots=frozenset({_GATE_BOT})).link


@pytest.mark.parametrize("qid", ["QG12", "Q12"])
def test_a_folded_gate_card_of_a_listed_bot_is_the_owners_basis(qid: str) -> None:
    card = _gate_card(qid)
    assert _verify(card).endswith(f"/{_GUILD}/{_CHANNEL}/{card['id']}")


@pytest.mark.parametrize("qid", ["QG", "Q12x", "GQ12", "G12"])
def test_a_gate_card_with_a_malformed_question_id_is_refused(qid: str) -> None:
    with pytest.raises(OriginRefused):
        _ = _verify(_gate_card(qid))
