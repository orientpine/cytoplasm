"""The owner's own recent Discord message as the basis for an action taken without a card.

One implementation for the YooDori gate's owner-command jobs and the cardless release (owner
2026-11-02 Q447), and for the card-approved dashboard todo the gate also takes as the owner's basis. The gate's
jobs also take the owner's tap on a question card (owner 2026-11-06 17:04 KST), and so does the release, from another
Dori bot's card (owner 2026-11-12 #soodori "봇 카드 버튼 답도 받게 해.").
It imports nothing from automation at module level, so the deploy gate can stage it alone and the gate's standalone libexec copy can import it lazily.
"""
from __future__ import annotations

import json
import re
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from urllib.parse import quote

if TYPE_CHECKING:
    from automation.owner_kakao import Attest, KakaoReference, KakaoRelay

DISCORD_EPOCH_MS = 1420070400000
ORIGIN_MAX_AGE_S = 24 * 3600
# The owner's tap on a question card (dori ask) as his message for the YooDori gate's jobs (owner 2026-11-06 17:04 KST
# "카드 버튼 답을 노드가 근거로 받게 바꿔.", Q523 2026-11-07 for the egress gate): the same rule as the fork's dori-gate
# (orientpine/omo-dori-mode-experimental#370). The fork folds a tapped card into one text,
# "✅ **Q<n>** <question>\n→ **<answer>**\n-# <by> · <when>", <by> being its words.byButton.
# Only Q<n>: the egress gate's QG<n> is what keeps a /_gate/ask card from ever matching these looser groups.
CARD_ANSWER = re.compile(r"(?:✅|\[[^\]\n]+\]) \*\*Q[1-9][0-9]*\*\* (?P<question>(?s:.+?))\n→ \*\*(?P<answer>(?s:.+?))\*\*\n"
                         r"-# (?P<by>[^\n·]+?) · [^\n]+")
CARD_ANSWER_WORDS = frozenset({"button", "버튼"})
# The dori-gate's own question card (/_gate/ask) folds without a by-line, "✅ **QG<n>** <question>\n→ **<i>. <answer>**",
# and the gate folds it only for the owner's own button press: dori-gate ``answer_ask`` (fork egress gate gate.py,
# orientpine/omo-dori-mode-experimental#612) answers a component interaction with the UPDATE_MESSAGE fold only when the
# interaction's member is the configured owner, on its own ask card in an allowed channel, never twice; anyone else
# gets an ephemeral refusal. Nothing in this repo can re-check that, so the fold is read only from a bot listed in the
# interop config's ``card_bot_ids`` (owner 2026-12-09 "카드 답도 받게 해야지 지금까지 그래왔어"). It carries no
# option meaning, so it never authorizes a release by itself (a release card needs the gate's signed receipt,
# ``release_command.gate_receipt``), only the node gate's jobs.
# Its question id is the gate's own QG<n> (/_gate/ask, ASK_QID in the fork's gate.py) or, from older asks, Q<n>.
GATE_QUESTION_ID = r"QG?[1-9][0-9]*"
GATE_CARD_ANSWER = re.compile(
    rf"✅ \*\*{GATE_QUESTION_ID}\*\* (?P<question>(?:(?!\n→ \*\*)[\s\S])+?)\n→ \*\*(?P<answer>[1-9][0-9]*\. [^\n]+?)\*\*")
# A Discord message link in a lead Dori's post: the owner's request it acts on (one hop, never a chain).
MESSAGE_LINK = re.compile(r"https://(?:(?:ptb|canary)\.)?discord(?:app)?\.com/channels/(?:@me|[0-9]{17,20})/"
                          r"(?P<channel>[0-9]{17,20})/(?P<message>[0-9]{17,20})(?![0-9A-Za-z])")
COMPONENTS_V2 = 1 << 15
CARD_TEXT_MAX = 4000  # Discord's card text limit; longer text is no card and is never matched


class OriginRefused(Exception):
    pass


@dataclass(frozen=True, slots=True)
class Origin:
    channel_id: str
    message_id: str
    link: str
    kakao: tuple[KakaoReference, ...] = ()
    sent_at: float | None = None


Fetch = Callable[[str, str], dict]


def _discord_get(path: str, token: str) -> dict:
    request = urllib.request.Request(
        f"https://discord.com/api/v10{path}",
        headers={"Authorization": f"Bot {token}", "User-Agent": "yoodori-gate (cytoplasm)"},
    )
    with urllib.request.urlopen(request, timeout=10) as response:
        value = json.loads(response.read().decode("utf-8"))
    if not isinstance(value, dict):
        raise ValueError("unexpected Discord response")
    return value


def verify_owner_origin(
    channel_id: str, message_id: str, owner_id: str, token: str, *,
    now: float | None = None, fetch: Fetch = _discord_get, card_answers: bool = False, any_card_bot: bool = False,
    card_bots: frozenset[str] = frozenset(), lead_bots: frozenset[str] = frozenset(),
    kakao_relay: KakaoRelay | None = None, attest: Attest | None = None,
) -> Origin:
    """The origin must be the owner's own (non-bot) message from the last 24 hours.

    With ``card_answers`` (the YooDori gate's jobs, not the release) the owner's tap on a question card counts too:
    see ``_card_answered``. Its 24 hours run from the card's posting (the message id's time), which no later edit of
    the bot's own message can move, as on the egress gate (fork #370). With ``any_card_bot`` (the release) the card may
    be any bot's own post, not only this node bot's: the release card is asked by the Dori that cuts the release.
    ``card_bots`` (with ``card_answers``) are bots whose cards count like this node bot's and may also carry the
    dori-gate's by-line-less fold (the ZzangDori bot, the dori-gate bot). ``lead_bots`` are lead Dori bots whose own
    post may link exactly one owner request; that message is checked as the origin and its link returned.
    ``kakao_relay`` opts YooDori into authenticated watcher attestations for an OkDori relay; release callers
    never pass it. Only reference coordinates and their oldest timestamp are returned, never Kakao text.
    """
    if not token:
        raise OriginRefused("origin check needs the node Discord credential")
    moment = now if now is not None else time.time()
    sent = ((int(message_id) >> 22) + DISCORD_EPOCH_MS) / 1000
    if not card_answers and moment - sent > ORIGIN_MAX_AGE_S:
        raise OriginRefused("origin message is older than 24 hours; ask the owner again")
    try:
        message = fetch(f"/channels/{channel_id}/messages/{message_id}", token)
        channel = fetch(f"/channels/{channel_id}", token)
    except (OSError, ValueError, urllib.error.URLError):
        raise OriginRefused("origin message could not be read; nothing was run") from None
    author = message.get("author")
    kakao: tuple[KakaoReference, ...] = ()
    if (isinstance(author, dict) and str(author.get("id")) == owner_id
            and not author.get("bot") and str(message.get("id")) == message_id):
        when = sent
    elif card_answers and _card_answered(message, channel_id, message_id, token, fetch, any_bot=any_card_bot,
                                         trusted=card_bots):
        when = sent
    elif (isinstance(author, dict) and str(author.get("id")) in lead_bots
          and (kakao_relay is None or str(author.get("id")) != kakao_relay.bot_id)):
        # The kakao relay bot is never read as a lead, so its attestation is always checked (review of #294).
        # A lead Dori's own post linking the owner's request (owner 2026-12-09 "불필요한 제약 걸지마"): the linked
        # message is checked as the origin itself, by every rule here, with no second hop.
        return _linked_origin(message, channel_id, message_id, owner_id, token, now=moment, fetch=fetch,
                              card_answers=card_answers, card_bots=card_bots)
    elif kakao_relay is not None:
        from automation.owner_kakao import KakaoRefused, socket_attestation, verify_references

        if (not isinstance(author, dict) or str(author.get("id")) != kakao_relay.bot_id
                or author.get("bot") is not True or message.get("webhook_id")
                or str(message.get("id")) != message_id or str(message.get("channel_id")) != channel_id
                or not isinstance(message.get("content"), str)):
            raise OriginRefused("kakao relay refused: not the configured bot's own post")
        if not 0 <= moment - sent <= ORIGIN_MAX_AGE_S:
            raise OriginRefused("kakao relay refused: post outside 24 hours")
        _place(channel_id, message_id, channel, "origin")
        try:
            kakao = verify_references(kakao_relay, message["content"], now=moment,
                                      max_age=ORIGIN_MAX_AGE_S, attest=attest or socket_attestation)
        except KakaoRefused as error:
            raise OriginRefused(str(error)) from None
        when = min(sent, *(record["sent_at"] for record in kakao))
    else:
        raise OriginRefused("origin message is not the owner's own message")
    if not 0 <= moment - when <= ORIGIN_MAX_AGE_S:
        raise OriginRefused("origin message is older than 24 hours; ask the owner again")
    return Origin(channel_id, message_id, _place(channel_id, message_id, channel, "origin"),
                  kakao, when if kakao else None)


def _linked_origin(message: dict, channel_id: str, message_id: str, owner_id: str, token: str, *, now: float,
                   fetch: Fetch, card_answers: bool, card_bots: frozenset[str]) -> Origin:
    """The owner's request a lead Dori's own post links to, checked as the origin itself (one hop)."""
    content = message.get("content")
    author = message.get("author")
    if (str(message.get("id")) != message_id or str(message.get("channel_id")) != channel_id
            or message.get("webhook_id") or not isinstance(author, dict) or author.get("bot") is not True
            or not isinstance(content, str)):
        raise OriginRefused("lead link refused: not the lead bot's own post")
    targets = {(found["channel"], found["message"]) for found in MESSAGE_LINK.finditer(content)}
    if len(targets) != 1:
        raise OriginRefused("lead link refused: the lead's post must link exactly one owner message")
    target_channel, target_message = targets.pop()
    return verify_owner_origin(target_channel, target_message, owner_id, token, now=now, fetch=fetch,
                               card_answers=card_answers, card_bots=card_bots)


def card_text(message: dict) -> str | None:
    """The one text of a components-v2 card that is one container holding one text, else None."""
    outer = message.get("components")
    inner = (outer[0].get("components") if isinstance(outer, list) and len(outer) == 1 and isinstance(outer[0], dict)
             and outer[0].get("type") == 17 else None)
    if (not isinstance(message.get("flags"), int) or not message["flags"] & COMPONENTS_V2
            or not isinstance(inner, list) or len(inner) != 1 or not isinstance(inner[0], dict)
            or inner[0].get("type") != 10):
        return None
    return str(inner[0].get("content", ""))


def card_answer(content: str, *, gate_fold: bool = False) -> tuple[str, str] | None:
    """(question, answer) of a card the owner's tap folded: the fork's button by-line, or (``gate_fold``) the
    dori-gate's one-line fold; None for anything else (an open card, a typed answer, an empty answer, an over-long
    text, a second answer line)."""
    if len(content) > CARD_TEXT_MAX:
        return None
    answered = CARD_ANSWER.fullmatch(content)
    if answered is not None and answered["by"].casefold() not in CARD_ANSWER_WORDS:
        return None
    if answered is None and gate_fold:
        answered = GATE_CARD_ANSWER.fullmatch(content)
    if answered is None or not answered["answer"].strip():
        return None
    return answered["question"], answered["answer"]


def bot_ids(config: Path, key: str) -> frozenset[str]:
    """A list of Discord bot ids in an interop config; missing or malformed is none (opt-in)."""
    try:
        value = json.loads(config.read_text(encoding="utf-8")).get(key)
    except (OSError, ValueError, AttributeError):
        return frozenset()
    if not isinstance(value, list) or not all(isinstance(v, str) and _DIGITS.fullmatch(v) for v in value):
        return frozenset()
    return frozenset(value)


def _card_answered(message: dict, channel_id: str, message_id: str, token: str, fetch: Fetch, *,
                   any_bot: bool = False, trusted: frozenset[str] = frozenset()) -> bool:
    """Whether the message at these coordinates is a question card the owner's tap folded into a button answer.

    The message must be this node bot's own post (``/users/@me``; the node's notice bot is YooDori's, which posts
    the cards), not a webhook, a components-v2 card that is one container holding one text, folded by an edit into
    the answered form with a non-empty answer and a button word as its by-line (a reply or a typed answer is not a
    tap). Discord does not say who tapped: the fork answers only the owner's tap, and the egress gate in front of
    YooDori refuses any hand-made answered card (card-answer-forged) but the tap's own UPDATE_MESSAGE callback.
    With ``any_bot`` the card may be another bot's: no egress gate stands in front of that bot, so the fold is trusted
    as far as Discord shows it (a bot's own non-webhook post, folded by its edit), not past what its token could write.
    A bot in ``trusted`` counts like this node's own bot and may carry the dori-gate's fold (``card_answer``).
    """
    author = message.get("author")
    content = card_text(message)
    if (str(message.get("id")) != message_id or str(message.get("channel_id")) != channel_id
            or message.get("webhook_id") or not isinstance(author, dict) or author.get("bot") is not True
            or content is None):
        return False
    listed = str(author.get("id")) in trusted
    # The edit only shows the card was folded; its time is not the clock (any later edit would move it).
    if card_answer(content, gate_fold=listed) is None or _epoch(message.get("edited_timestamp")) is None:
        return False
    if any_bot or listed:
        return True
    try:
        me = fetch("/users/@me", token)
    except (OSError, ValueError, urllib.error.URLError):
        raise OriginRefused("origin message could not be read; nothing was run") from None
    return isinstance(me, dict) and str(author.get("id")) == str(me.get("id"))


def _epoch(value: object) -> float | None:
    """An ISO timestamp with its zone as epoch seconds; None for a missing, malformed or zoneless one."""
    if not value:
        return None
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return None if stamp.tzinfo is None else stamp.timestamp()


def _place(channel_id: str, message_id: str, channel: dict, what: str) -> str:
    """The message's link in its server (or the DM), or a refusal when it cannot be placed."""
    guild = channel.get("guild_id")
    from automation.interop.owner_message import discord_link

    if channel.get("type") == 1 and not guild:
        link = discord_link(space="dm", channel_id=channel_id, message_id=message_id)
    elif isinstance(guild, str) and guild.isdigit():
        link = discord_link(space="guild", guild_id=guild, channel_id=channel_id, message_id=message_id)
    else:
        raise OriginRefused(f"{what} channel could not be placed")
    if not link.url:
        raise OriginRefused(f"{what} message link could not be built")
    return link.url


# A dashboard todo the owner approved by its card is his basis too (owner 2026-11-03 06:09 KST Q2 "고친다: 카드 승인
# 할 일도 근거로 받음 (따로 PR, 추천)", after Q454/Q455: a card-approved todo goes at once, one the board took in
# without a card asks first). Same strength as the egress gate's X-Dori-Owner-Todo: the dashboard is asked on every
# use, nothing is cached.
TODO_OPEN_STATUSES = ("열림", "진행")
_DIGITS = re.compile(r"[0-9]{1,20}")


@dataclass(frozen=True, slots=True)
class TodoBasis:
    todo_id: str
    source_kind: str
    source_id: str
    channel_id: str
    message_id: str
    link: str


Ask = Callable[[str, str], object]
FetchAny = Callable[[str, str], object]


def _approved_age(value: object, now: float) -> float | None:
    try:
        stamp = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return None if stamp.tzinfo is None else now - stamp.timestamp()


def _owner_reacted(users: object, owner_id: str) -> bool:
    if not isinstance(users, list):
        raise ValueError("unexpected reaction list")
    return any(isinstance(user, dict) and str(user.get("id")) == owner_id and not user.get("bot") for user in users)


def verify_owner_todo(
    todo_id: str, owner_id: str, token: str, *, ask: Ask, fetch: FetchAny, now: float | None = None,
) -> TodoBasis:
    """The todo must have come in through the owner's ✅ on its card and still be open.

    ``ask(method, path)`` reads the dashboard's gate API (``/api/todos/<id>``): the todo id must match,
    ``auto_applied`` must be exactly false with the card's channel and message, status 열림/진행, an approval
    time with zone that is not in the future, and a source to bind the use to. There is no 24-hour window: the
    todo is the owner's basis while it is open, until it is finished, held or deleted (owner 2026-11-03 10:53
    KST). Then the card itself is read on Discord: it must be this node bot's own message, the owner's own account (not a bot) reacted ✅ and not ⛔. Nothing is recorded here;
    the caller checks its target against the source and then calls ``record_todo_use``.
    """
    if not token:
        raise OriginRefused("todo check needs the node Discord credential")
    try:
        data = ask("GET", f"/api/todos/{quote(todo_id, safe='')}")
    except (OSError, ValueError, urllib.error.URLError):
        raise OriginRefused("the dashboard could not be asked about the todo; nothing was run") from None
    if not isinstance(data, dict) or data.get("todo_id") != todo_id:
        raise OriginRefused("no such todo on the dashboard")
    card = data.get("card")
    channel_id = str(card.get("channel_id", "")) if isinstance(card, dict) else ""
    message_id = str(card.get("message_id", "")) if isinstance(card, dict) else ""
    if data.get("auto_applied") is not False or not _DIGITS.fullmatch(channel_id) or not _DIGITS.fullmatch(message_id):
        raise OriginRefused("the todo was not approved on the owner's card; ask the owner")
    if data.get("status") not in TODO_OPEN_STATUSES:
        raise OriginRefused("the todo is not open (done or on hold)")
    age = _approved_age(data.get("approved_at"), now if now is not None else time.time())
    if age is None or age < 0:
        raise OriginRefused("the todo's card approval time is unreadable or in the future; ask the owner")
    source = data.get("source")
    kind = str(source.get("kind", "")) if isinstance(source, dict) else ""
    source_id = str(source.get("id", "")) if isinstance(source, dict) else ""
    if not kind or not source_id:
        raise OriginRefused("the todo names no source to read")
    card_path = f"/channels/{channel_id}/messages/{message_id}"
    try:
        me = fetch("/users/@me", token)
        message = fetch(card_path, token)
        channel = fetch(f"/channels/{channel_id}", token)
        approved = _owner_reacted(fetch(f"{card_path}/reactions/{quote('✅')}?limit=100", token), owner_id)
        cancelled = _owner_reacted(fetch(f"{card_path}/reactions/{quote('⛔')}?limit=100", token), owner_id)
    except (OSError, ValueError, urllib.error.URLError):
        raise OriginRefused("the todo's card could not be read; nothing was run") from None
    author = message.get("author") if isinstance(message, dict) else None
    if (not isinstance(me, dict) or not isinstance(author, dict) or not author.get("bot")
            or str(author.get("id")) != str(me.get("id")) or str(message.get("id")) != message_id):
        raise OriginRefused("the todo's card is not this node's own card")
    if cancelled or not approved:
        raise OriginRefused("the owner's ✅ (without ⛔) is not on the todo's card")
    if not isinstance(channel, dict):
        raise OriginRefused("todo card channel could not be placed")
    return TodoBasis(todo_id, kind, source_id, channel_id, message_id, _place(channel_id, message_id, channel, "todo card"))


def record_todo_use(todo_id: str, *, ask: Ask) -> int:
    """Record one use on the dashboard (``POST /api/todos/<id>/use``); a failure refuses the action."""
    try:
        data = ask("POST", f"/api/todos/{quote(todo_id, safe='')}/use")
    except (OSError, ValueError, urllib.error.URLError):
        raise OriginRefused("the todo's use could not be recorded on the dashboard; nothing was run") from None
    uses = data.get("uses") if isinstance(data, dict) else None
    if not isinstance(data, dict) or data.get("todo_id") != todo_id or not isinstance(uses, int) or uses < 1:
        raise OriginRefused("the todo's use could not be recorded on the dashboard; nothing was run")
    return uses
