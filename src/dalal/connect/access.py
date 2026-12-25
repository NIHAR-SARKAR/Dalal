"""Decides who may do what. Whoever is not listed may do nothing."""

from __future__ import annotations

import time
from collections import deque
from collections.abc import Callable

from dalal.connect.config import STRICTNESS, ConnectSettings, Scope
from dalal.connect.models import Address, InboundMessage
from dalal.core.permissions import Mode

ANSWERS = frozenset({"help", "cancel", "approve", "reject"})
"""Commands that nobody needs a right for: they only stop things, or answer Dalal."""
_WATCHED = 5_000


class Access:
    def __init__(self, settings: ConnectSettings) -> None:
        self.settings = settings

    def problem(self, message: InboundMessage) -> str | None:
        """Why this message is not accepted. None if it is."""
        if not self.settings.enabled or not self.settings.channel(message.channel).enabled:
            return "this chat app is turned off"
        if not self.knows(message.address):
            return "the user is not allowed"
        channel = self.settings.channel(message.channel)
        place = str(message.metadata.get("guild_id", ""))
        if message.is_group and not channel.allows_group(message.chat_id, place):
            return "the group is not allowed"
        return None

    def knows(self, who: Address) -> bool:
        """Compares ids only. Names can be changed by anybody."""
        return bool(who.user_id) and who.user_id in self.settings.channel(who.channel).allowed_users

    def is_owner(self, who: Address) -> bool:
        channel = self.settings.channel(who.channel)
        return self.knows(who) and who.user_id == (channel.owner or channel.allowed_users[0])

    def most(self, who: Address) -> Mode:
        """The least strict mode that this user may work in."""
        channel = self.settings.channel(who.channel)
        usual = channel.permission_mode or self.settings.defaults.permission_mode
        return channel.user_modes.get(who.user_id, usual)

    def mode(self, who: Address, wanted: str) -> Mode:
        """What the user chose, but never less strict than allowed."""
        most = self.most(who)
        if wanted not in STRICTNESS:
            return most
        return min(Mode(wanted), most, key=STRICTNESS.index)

    def may_use(self, who: Address, command: str) -> bool:
        listed = self.settings.channel(who.channel).user_commands.get(who.user_id)
        return listed is None or command in listed or command in ANSWERS

    def scope(self, channel: str) -> Scope:
        return self.settings.channel(channel).session_scope or self.settings.defaults.session_scope


def talk_key(who: Address, scope: Scope) -> str:
    """Whoever has the same key shares a conversation. The parts cannot run into each other."""
    parts = {
        "user": (who.user_id,),
        "chat": (who.chat_id,),
        "thread": (who.chat_id, who.thread_id),
        "user_chat": (who.chat_id, who.thread_id, who.user_id),
    }[scope]
    return "\x1f".join((who.channel, who.account_id, scope, *parts))


class RateLimit:
    """So many in so many seconds, for each key."""

    def __init__(
        self, count: int, seconds: float = 60, clock: Callable[[], float] = time.monotonic
    ) -> None:
        self.count = count
        self._seconds, self._clock = seconds, clock
        self._times: dict[object, deque[float]] = {}

    def allows(self, key: object) -> bool:
        now = self._clock()
        if key not in self._times and len(self._times) >= _WATCHED:
            self._times = {
                k: times for k, times in self._times.items() if times[-1] > now - self._seconds
            }
            if len(self._times) >= _WATCHED:
                return False  # a flood of strangers must not fill the memory
        times = self._times.setdefault(key, deque())
        while times and times[0] <= now - self._seconds:
            times.popleft()
        if len(times) >= self.count:
            return False
        times.append(now)
        return True
