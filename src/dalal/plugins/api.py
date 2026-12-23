"""The interface plugins are written against."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Protocol, TypeVar

from dalal.core.events import AgentEvent
from dalal.core.ports import Risk
from dalal.providers import ModelProvider

EventT = TypeVar("EventT", bound=AgentEvent)
EventT_contra = TypeVar("EventT_contra", bound=AgentEvent, contravariant=True)


class PluginError(Exception):
    """Something a plugin registered that cannot be used."""


class CommandContext(Protocol):
    """All that a plugin's slash command sees of the chat."""

    @property
    def folder(self) -> Path:
        """The working folder."""
        ...

    def print(self, text: str) -> None: ...

    async def send(self, message: str) -> None:
        """Send a message to the model as if the user had typed it, and show the reply."""
        ...


CommandHandler = Callable[[CommandContext, str], Awaitable[None]]
"""Gets the context and the text after the command name."""


class EventHandler(Protocol[EventT_contra]):
    def __call__(self, event: EventT_contra, /) -> Awaitable[None] | None: ...


class ProviderFactory(Protocol):
    def __call__(
        self, *, model: str, api_key: str | None, base_url: str, max_tokens: int | None = None
    ) -> ModelProvider: ...


class PluginApi(Protocol):
    """Passed to the plugin's `register(api)`."""

    def add_tool(
        self,
        function: Callable[..., Any],
        *,
        name: str | None = None,
        description: str | None = None,
        risk: Risk = Risk.EXECUTE,
    ) -> None:
        """Offer a plain or async function to the model.

        Arguments come from the type hints and the description from the docstring. The user is
        asked before each call unless `risk` is Risk.READ, so use that only for functions that
        change nothing. A plain function runs in a thread, which cancelling cannot stop.
        """
        ...

    def add_command(self, name: str, help: str, handler: CommandHandler) -> None:
        """Add the slash command /name to the chat."""
        ...

    def add_provider(
        self,
        name: str,
        factory: ProviderFactory,
        *,
        default_base_url: str,
        key_env: str | None = None,
    ) -> None:
        """Add a value for the `provider` setting. `key_env` names the usual key variable."""
        ...

    def on(self, event: type[EventT], handler: EventHandler[EventT]) -> None:
        """Watch events of one type from `dalal.plugins.events`. They cannot be changed."""
        ...
