"""An example plugin: one tool and one slash command."""

from __future__ import annotations

from typing import Annotated

from pydantic import Field

from dalal.plugins import CommandContext, PluginApi, Risk


def count_words(text: Annotated[str, Field(description="The text to count")]) -> str:
    """Count the words in a text."""
    return f"{len(text.split())} words"


async def hello(context: CommandContext, rest: str) -> None:
    if rest:
        await context.send(f"Say hello to {rest} in one short sentence.")
    else:
        context.print(f"Hello from {context.folder.name}! Try /hello NAME.")


def register(api: PluginApi) -> None:
    # Counting changes nothing, so the user need not be asked each time.
    api.add_tool(count_words, risk=Risk.READ)
    api.add_command("hello", "Greet somebody: /hello [name]", hello)
