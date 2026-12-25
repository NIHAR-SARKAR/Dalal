"""What each chat app has to be able to do."""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from dalal.connect.config import LABELS, ChannelSettings
from dalal.connect.models import Capability, InboundMessage, OutboundMessage, UnsupportedError

if TYPE_CHECKING:
    import httpx2

    from dalal.connect.webhooks import Webhooks


def _client() -> httpx2.AsyncClient:
    import httpx2  # loads slowly

    return httpx2.AsyncClient(timeout=30)


@dataclass
class Context:
    """What an adapter gets from the gateway."""

    settings: ChannelSettings
    secrets: Mapping[str, str]
    deliver: Callable[[InboundMessage], Awaitable[None]]
    """Takes a message over. Returns at once: the work goes on in the background."""
    web: Webhooks | None = None
    max_bytes: int = 20_000_000
    commands: Mapping[str, str] = field(default_factory=dict)
    """Names and help, for apps that list commands."""
    report: Callable[[str], None] = lambda problem: None
    """Writes a problem to the log."""
    client: Callable[[], httpx2.AsyncClient] = _client


class BaseChannelAdapter(ABC):
    name: ClassVar[str]
    text_limit: ClassVar[int] = 4000
    max_parts: ClassVar[int] = 15
    """Longer answers are cut, and longer approvals are refused."""
    edit_seconds: ClassVar[float] = 2.5
    """How often a message may be changed while an answer is written."""
    typing_seconds: ClassVar[float] = 4.5
    tells_progress: ClassVar[bool] = True
    """Whether "still working" may be sent as a message of its own."""

    def __init__(self, context: Context) -> None:
        self.context = context
        self.account_id = ""

    @property
    @abstractmethod
    def capabilities(self) -> frozenset[Capability]: ...

    def can(self, capability: Capability) -> bool:
        return capability in self.capabilities

    def unsupported(self, capability: Capability) -> UnsupportedError:
        return UnsupportedError(LABELS.get(self.name, self.name), capability)

    @staticmethod
    def size(text: str) -> int:
        """How much of `text_limit` a text takes."""
        return len(text)

    @abstractmethod
    async def probe(self) -> str:
        """Check the credentials without listening. Says which account they belong to."""

    @abstractmethod
    async def connect(self) -> None:
        """Returns when messages can come in. Raises SetupError if trying again is no use."""

    @abstractmethod
    async def disconnect(self) -> None:
        """Can be called in any state."""

    @abstractmethod
    async def send_message(self, message: OutboundMessage) -> str:
        """Send one message that fits. Returns its id, if the app has one."""

    async def send_typing(self, chat_id: str, thread_id: str = "") -> None:
        raise self.unsupported(Capability.TYPING)

    async def edit_message(self, chat_id: str, message_id: str, message: OutboundMessage) -> None:
        raise self.unsupported(Capability.MESSAGE_EDIT)

    async def send_file(self, message: OutboundMessage, path: Path) -> None:
        raise self.unsupported(Capability.FILE)

    @abstractmethod
    async def handle_incoming(self, payload: Any) -> None:
        """Turn what the app sent into an InboundMessage, and deliver it."""

    @abstractmethod
    async def health_check(self) -> bool: ...
