"""Frozen v6 release cards keep the switch wording they were posted with; the 2026-12-09 rename is v7+ only."""
from __future__ import annotations

import hashlib
from dataclasses import replace

from automation import auto_write_policy, notice_bot
from automation.release_spec import DORI_SURFACE_PREFIX, YOODORI_CHANNEL_PREFIX
from tests.unit.test_gateway_retirement_release import _spec

_DIGEST = hashlib.sha256(b"x").hexdigest()
_RENAMED_SURFACES = (
    (notice_bot.SURFACE, _DIGEST),
    (f"{notice_bot.FAULT_PREFIX}123456789012345678", _DIGEST),
    (f"{DORI_SURFACE_PREFIX}123456789012345678", _DIGEST),
    (f"{YOODORI_CHANNEL_PREFIX}987654321098765432", _DIGEST),
    (f"{auto_write_policy.SURFACE_PREFIX}yoodori", _DIGEST),
    (f"{auto_write_policy.SURFACE_PREFIX}yoodori-memory", _DIGEST),
)


def _card(version: int) -> str:
    base = _spec()
    return replace(base, render_version=version, surface_digests=(*base.surface_digests, *_RENAMED_SURFACES)).render()


def test_a_v6_card_with_every_renamed_switch_renders_the_bytes_main_rendered_before_the_rename() -> None:
    # Digest captured from the unchanged 92b24c1 renderer with this fixture.
    assert hashlib.sha256(_card(6).encode()).hexdigest() == "ea01645d0af2f6eadf3c87ec4a738a72a2f0a3acc7303c0b9ecdab64d852cd73"


def test_a_new_card_names_no_retired_dori() -> None:
    card = _card(7)
    assert "유돌" not in card and "짱돌" in card
