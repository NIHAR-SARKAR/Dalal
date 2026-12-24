"""/admin: everything may run, and the user is asked at most once about each tool."""

from __future__ import annotations

from typing import TYPE_CHECKING

from dalal.core.permissions import MODE_HELP, Mode
from dalal.storage.config import merge, read_config
from dalal.tools.shell import Shell

if TYPE_CHECKING:
    from dalal.cli.repl import Repl

ADMIN_WARNING = (
    "Admin mode: tools can change anything your account can. Dalal still asks before each command. "
    "/admin off ends it."
)
OPTIONS = {
    "on": "for this chat",
    "off": "back to your usual mode",
    "list": "tools that are never asked about",
    "forget": "ask again: about one tool, or about all of them",
}


async def admin(repl: Repl, rest: str) -> None:
    word, _, name = rest.partition(" ")
    name = name.strip()
    is_on = repl.agent.policy.mode is Mode.ADMIN
    if word == "off":
        if not is_on:
            repl.setup.note("Admin mode is not on.")
            return
        mode = merge(read_config(repl.setup.config_path)).mode
        await repl.use({"mode": str(mode)})
        repl.setup.note(f"{mode}: {MODE_HELP[mode]}.", "primary", repl.glyphs.tick)
    elif word == "forget":
        if name and name not in repl.admin_tools.names():
            repl.setup.note(f"{name} is not in the list. /admin list shows it.", "warning")
            return
        repl.admin_tools.forget(name or None)
        repl.agent.policy.revoke(name or None)
        what = f"about {name}" if name else "about every tool"
        repl.setup.note(f"Admin mode asks again {what}.", "primary", repl.glyphs.tick)
    elif word == "list" or (not word and is_on):
        tools = ", ".join(name for name in repl.admin_tools.names() if name != Shell.name)
        repl.setup.note(f"Never asked about: {tools}" if tools else "No tool is on Always yet.")
        if repl.agent.policy.everything:
            repl.setup.note("Nothing is asked until Dalal closes.", "warning")
        repl.setup.note("Commands (shell) are always asked about, each one.")
        repl.setup.note("/admin off ends it, /admin forget [tool] asks again.")
    elif word in {"", "on"}:
        await turn_on(repl)
    else:
        repl.setup.note(f"There are: {', '.join(f'/admin {o}' for o in OPTIONS)}.", "warning")


async def turn_on(repl: Repl) -> None:
    await repl.use({"mode": str(Mode.ADMIN)})
    repl.setup.note(ADMIN_WARNING, "warning")
