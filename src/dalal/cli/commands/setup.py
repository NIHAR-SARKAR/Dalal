"""What every step of the setup works with, in `dalal configure` and inside a chat."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, Protocol

from rich.console import Console, RenderableType
from rich.text import Text

from dalal.cli.animations import busy
from dalal.cli.effects import reveal
from dalal.cli.prompts import Choice, Prompts, show_heading
from dalal.cli.render import safe_text
from dalal.cli.theme import Glyphs, Palette
from dalal.core.messages import Usage
from dalal.core.ports import ToolSpec
from dalal.mcp.manager import ServerStatus
from dalal.providers import ModelProvider
from dalal.storage.config import (
    SecuritySettings,
    ServerConfig,
    Settings,
    merge,
    read_config,
    save_user_config,
)
from dalal.storage.keyfile import NAME, KeyFile
from dalal.storage.secrets import SecretStore

MakeProvider = Callable[..., ModelProvider]


class Servers(Protocol):
    """The MCP servers of a chat, which start in the background."""

    known: dict[str, ServerConfig]

    @property
    def starting(self) -> int: ...
    async def wait(self) -> None: ...
    def statuses(self) -> list[ServerStatus]: ...
    async def tools_of(self, name: str) -> list[ToolSpec]: ...
    def set_details(self, name: str, when: Literal["always", "on_demand"]) -> None: ...


class Chat(Protocol):
    """The open chat, when setup runs inside one. Changes made here apply to it at once."""

    @property
    def settings(self) -> Settings: ...
    @property
    def palette(self) -> Palette: ...
    @property
    def mcp(self) -> Servers: ...
    @property
    def has_history(self) -> bool: ...
    @property
    def used(self) -> Usage:
        """The tokens of this chat so far."""
        ...

    def remark(self, text: str) -> None:
        """Tell the model something with the next message."""
        ...

    async def use(self, changes: Mapping[str, Any]) -> None:
        """Change settings. Raises ConfigError, and then changes nothing."""
        ...

    async def size_of_request(self) -> int:
        """About how many characters go with every message before it says anything."""
        ...

    def use_security(self, saved: SecuritySettings) -> None:
        """Make the security check follow the settings at once."""
        ...

    def forget_reasoning(self) -> None:
        """For a new key: what the model keeps to itself is tied to the account."""
        ...

    async def start_server(self, name: str, config: ServerConfig) -> ServerStatus: ...
    async def stop_server(self, name: str, *, forget: bool = False) -> None: ...


@dataclass
class Setup:
    console: Console
    palette: Palette
    glyphs: Glyphs
    prompts: Prompts
    animate: bool
    config_path: Path
    env: Mapping[str, str]
    store: SecretStore
    make_provider: MakeProvider
    chat: Chat | None = None
    layers: Sequence[tuple[str, Mapping[str, Any]]] = ()
    """Settings that win over the user's own, such as the project's, each with a name."""

    @property
    def key_file(self) -> KeyFile:
        """For keys where the system has no keyring."""
        return KeyFile(self.config_path.with_name(NAME))

    @property
    def keys_in_file(self) -> bool:
        """The user wants the file even where there is a keyring."""
        return read_config(self.config_path).get("key_storage") == "file"

    def heading(self, title: str) -> None:
        show_heading(self.console, self.palette, self.glyphs, title, animate=self.animate)

    def note(self, text: str, style: str = "muted", glyph: str | None = None) -> None:
        line = Text("  ")
        line.append(f"{glyph or self.glyphs.dot} ", style)
        line.append(safe_text(text, strip_colours=True), style)
        self.show(line, style)

    def show(self, what: RenderableType, style: str = "") -> None:
        """Print something with the effect of this console. Warnings have their own colour."""
        tint = {"warning": self.palette.warning, "error": self.palette.error}.get(style)
        reveal(self.console, what, self.palette, self.glyphs, animate=self.animate, tint=tint)

    def busy(self, label: str) -> contextlib.AbstractContextManager[None]:
        return busy(self.console, self.palette, self.glyphs, label, animate=self.animate)

    def current(self) -> Settings:
        """What is in use now: the chat's settings, or else the saved ones."""
        return self.chat.settings if self.chat else merge(read_config(self.config_path))

    async def ask_scope(self, help: str = "") -> bool:
        """Whether a change is also for new chats. Outside a chat it always is."""
        if self.chat is None:
            return True
        choices = [Choice(False, "This chat only"), Choice(True, "This chat and new ones")]
        return await self.prompts.select("Use it for", choices, help=help)

    async def save(
        self, changes: Mapping[str, Any], what: str, *, always: bool | None = None
    ) -> None:
        """Change settings. In a chat they apply at once, and the user says for how long.

        `always` is the answer if the user was asked already.
        """
        if always is None:
            always = await self.ask_scope()
        if self.chat is not None:
            await self.chat.use(changes)
            self.palette = self.chat.palette
        if always:
            save_user_config(self.config_path, changes)
        if self.chat is None:
            message = f"Saved. {what}."
        else:
            message = f"{what}, {'here and in new chats' if always else 'for this chat'}."
        self.note(message, "primary", self.glyphs.tick)
        if always:
            self._warn_overridden(changes)

    def _warn_overridden(self, changes: Mapping[str, Any]) -> None:
        for name, layer in self.layers:
            keys = [
                k
                for k, v in changes.items()
                if layer.get(k) is not None and str(layer[k]) != str(v)
            ]
            if keys:
                self.note(
                    f"{name} also sets {' and '.join(keys)}, and that wins in new chats here.",
                    "warning",
                )

    @property
    def project_servers(self) -> set[str]:
        """Names defined by the project, which win over the user's own."""
        return {name for _, layer in self.layers for name in layer.get("extensions") or {}}
