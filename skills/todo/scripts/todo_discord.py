"""Discord calls of the todo approval producer and watcher, over the shared approval transport (it waits out a 429)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import TypeAlias
from urllib.parse import quote


JsonValue: TypeAlias = None | bool | int | float | str | list["JsonValue"] | dict[str, "JsonValue"]


class TodoDiscordError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class TodoDiscordTransport:
    token: str

    def api(
        self,
        method: str,
        path: str,
        payload: dict[str, JsonValue] | None = None,
    ) -> JsonValue:
        from automation.interop.reaction_approval import DiscordTransport

        try:
            return DiscordTransport(self.token, "").api(method, path, payload)
        except ValueError as error:
            raise TodoDiscordError("Discord response is not JSON") from error

    def post_message(self, channel_id: str, content: str) -> str:
        payload = _json_object(
            self.api("POST", f"/channels/{channel_id}/messages", {"content": content})
        )
        return _required_string(payload, "id")

    def add_reaction(self, channel_id: str, message_id: str, emoji: str) -> None:
        encoded = quote(emoji, safe="")
        self.api("PUT", f"/channels/{channel_id}/messages/{message_id}/reactions/{encoded}/@me")

    def fetch_channel(self, channel_id: str) -> JsonValue:
        return self.api("GET", f"/channels/{channel_id}")

    def get_message(self, channel_id: str, message_id: str) -> str | None:
        payload = _json_object(self.api("GET", f"/channels/{channel_id}/messages/{message_id}"))
        return _required_string(payload, "content")

    def get_reaction_users(
        self,
        channel_id: str,
        message_id: str,
        emoji: str,
    ) -> tuple[tuple[str, bool], ...]:
        encoded = quote(emoji, safe="")
        payload = self.api(
            "GET",
            f"/channels/{channel_id}/messages/{message_id}/reactions/{encoded}",
        )
        if not isinstance(payload, list):
            raise TodoDiscordError("Discord reaction response is not a list")
        users: list[tuple[str, bool]] = []
        for value in payload:
            user = _json_object(value)
            is_bot = user.get("bot", False)
            if not isinstance(is_bot, bool):
                raise TodoDiscordError("Discord reaction bot flag is invalid")
            users.append((_required_string(user, "id"), is_bot))
        return tuple(users)

    def delete_message(self, channel_id: str, message_id: str) -> None:
        self.api("DELETE", f"/channels/{channel_id}/messages/{message_id}")


def _json_object(value: JsonValue) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise TodoDiscordError("Discord response is not an object")
    return value


def _required_string(payload: dict[str, JsonValue], key: str) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value:
        raise TodoDiscordError(f"Discord response omitted {key}")
    return value
