"""`/configure` and `dalal configure`: every setting, in tabs.

The user changes what they like, and it is saved together when they leave. Rows that need more
than a switch ask their questions as before, and come back here.
"""

from __future__ import annotations

import functools
from collections.abc import Awaitable, Callable, Mapping
from pathlib import Path
from typing import Any

from dalal.browser.driver import BrowserError
from dalal.browser.tools import BrowserTools
from dalal.cli.commands.about import edit_details, edit_memory, edit_rules, edit_tone
from dalal.cli.commands.browser import (
    ask_search_page,
    ask_sign_ins,
    prepare,
    search_site,
    show_window,
    turn_web,
)
from dalal.cli.commands.configure import (
    AUTO_WARNING,
    TOKENS,
    TOOLS,
    active_profile,
    choose_model,
    saved_models,
)
from dalal.cli.commands.connectors import ACTIVE, connectors_tab, use_connector
from dalal.cli.commands.costs import prompt_tokens, tokens, tool_costs
from dalal.cli.commands.research import ask_defaults, saved_plan
from dalal.cli.commands.security import LEVELS, confirm_off, save_security
from dalal.cli.commands.servers import (
    add_server,
    history_note,
    manage_servers,
    own_servers,
    remove_server,
    switch_servers,
    where_from,
)
from dalal.cli.commands.services import service_name
from dalal.cli.commands.setup import Setup
from dalal.cli.panel import OFF, ON, SWITCH, Group, Meter, Panel, Row, Tab
from dalal.cli.prompts import Cancelled, Choice
from dalal.cli.theme import Palette, pick_palette
from dalal.connect.models import ConnectError
from dalal.core.permissions import MODE_HELP, Mode
from dalal.mcp.lookup import size
from dalal.mcp.manager import on_demand
from dalal.storage.about import MEMORY, RULES, SOUL, USER, About, AboutError, one_line
from dalal.storage.config import (
    ConfigError,
    ToolName,
    read_browser,
    read_config,
    read_profiles,
    read_security,
    save_user_config,
)
from dalal.storage.secrets import SecretStoreError

SETS: Mapping[str, tuple[str, Mapping[str, tuple[ToolName, ...]]]] = {
    "Files": (
        "Read, write, change and search files",
        {
            "Search in files": ("search",),
            "Change files": ("edit_file",),
            "Read files": ("read_file",),
            "Create files": ("write_file",),
            "List folders": ("list_dir",),
        },
    ),
    "Commands": ("", {"Commands": ("shell",)}),
    "Web": (
        "Search the web, read pages and use them",
        {
            "Search the web": ("web_search",),
            "Read pages": ("web_open",),
            "Click and type": ("web_look", "web_act"),
        },
    ),
    "Tasks, research": (
        "For when you ask in words. The commands, such as /research, always work",
        {
            "Plan tasks": ("scheduler",),
            "Remember": ("remember",),
            "Research": ("research",),
        },
    ),
}
"""The built-in tools as people think of them."""
_TOOL, _SERVER = "tool:", "server:"
_LEVEL = "tokens"
"""The row in the tab Chat that the bar in the tab Tools depends on."""
_STEPS = (20, 40, 60, 100)
_COLOURS = {
    "auto": "Guessed from the terminal",
    "dark": "For a dark background",
    "light": "For a light background",
}
_NEED_BROWSER = {"web_open", "web_look"}

Step = Callable[[Setup], Awaitable[object]]


async def configure(
    setup: Setup, about: About | None = None, web: BrowserTools | None = None
) -> None:
    """Show the settings until the user leaves. Esc in a question comes back here."""
    if setup.chat is None:
        setup.heading("DALAL SETUP")
        setup.note(f"Your settings are in {setup.config_path}")
    screen = _Screen(setup, about, web)
    panel = Panel(*await screen.tabs())
    while True:
        try:
            row = await setup.prompts.browse(
                panel,
                palette=functools.partial(_palette, setup, panel),
                moves=lambda: panel.values.get("animations") != OFF,
            )
        except Cancelled:  # Ctrl+C, not Esc
            if panel.changes():
                setup.note("Nothing was changed.")
            return
        try:
            if row is not None:
                await screen.steps[row.key](setup)
            elif not (changes := panel.changes()) or await screen.save(changes):
                return
        except Cancelled:
            pass
        except (ConfigError, SecretStoreError, AboutError, BrowserError, ConnectError) as exc:
            setup.note(str(exc), "error", setup.glyphs.cross)
        panel.show(*await screen.tabs())


def _palette(setup: Setup, panel: Panel) -> Palette:
    """The colours that are chosen now, to see them before they are saved."""
    name = panel.values.get("theme", "")
    return setup.palette if name == panel.saved.get("theme") else pick_palette(name, setup.env)


class _Screen:
    """What the tabs say, what their rows ask, and how changes are saved."""

    def __init__(self, setup: Setup, about: About | None, web: BrowserTools | None) -> None:
        self._setup, self._about, self._web = setup, about, web
        self.steps: dict[str, Step] = {
            "model": choose_model,
            "saved": saved_models,
            "servers": _add_or_remove,
            "research": _research,
        }
        if web is not None:
            for key, ask in {
                "search": ask_search_page,
                "sign-ins": ask_sign_ins,
                "browser": prepare,
            }.items():
                self.steps[key] = functools.partial(ask, tools=web)
        if about is not None:
            for name, edit in {
                "details": edit_details,
                "memory": edit_memory,
                "tone": edit_tone,
                "rules": edit_rules,
            }.items():
                self.steps[name] = functools.partial(edit, about=about)

    # --- what the tabs say ---

    async def tabs(self) -> tuple[list[Tab], Meter]:
        servers = await self._servers()
        tools, meter = await self._tools(servers)
        connectors, steps = connectors_tab(self._setup)
        self.steps |= steps
        tabs = [self._model(), tools, self._chat(), connectors]
        if self._about is not None:
            tabs.append(_you(self._about))
        return tabs, meter

    def _model(self) -> Tab:
        setup, current = self._setup, self._setup.current()
        used = [
            Row(
                "model",
                "Model and provider",
                f"{current.model} on {service_name(current)}" if current.provider else "none yet",
                "Choose a service, enter its key and pick a model",
            )
        ]
        if profiles := read_profiles(setup.config_path):
            active = active_profile(profiles, current)
            now = f"{active}, {len(profiles)} saved" if active else f"{len(profiles)} saved"
            used.append(Row("saved", "Saved models", now, "Switch to one, or forget one"))
        steps = sorted({*_STEPS, current.max_turns})
        keys = {
            "keyring": "In the keyring of your system. Without one, Dalal asks first",
            "file": f"Not encrypted, in {setup.key_file.path}",
        }
        limits = (
            Row(
                "max_turns",
                "Steps in one turn",
                str(current.max_turns),
                "How often the model may use tools before it has to stop",
                {str(n): "" for n in steps},
            ),
            Row(
                "keys", "Where keys are kept", "file" if setup.keys_in_file else "keyring", "", keys
            ),
        )
        return Tab("Model", (Group("In use", tuple(used)), Group("Limits and keys", limits)))

    async def _tools(self, servers: tuple[Row, ...]) -> tuple[Tab, Meter]:
        setup, web, chat = self._setup, self._web, self._setup.chat
        current = setup.current()
        costs = await tool_costs(Path.cwd(), web)
        off = set[str](current.disabled_tools)
        if web is not None and not web.on:
            off |= {name for name in TOOLS if name.startswith("web_")}

        def tool(label: str, names: tuple[ToolName, ...]) -> Row:
            hint = "; ".join(f"{name}: {TOOLS[name]}" for name in names)
            if names == ("shell",):
                hint += ". You are asked before every command"
            elif web is not None and names[0] in _NEED_BROWSER and not web.browser.available:
                hint += ". It needs the browser part, see below"
            cost = {
                level: sum(costs.each.get(name, {}).get(level, 0) for name in names)
                for level in TOKENS
            }
            state = OFF if off & set(names) else ON
            return Row(_TOOL + "+".join(names), label, state, hint, SWITCH, costs=cost)

        built_in: list[Row] = []
        for label, (hint, parts) in SETS.items():
            inside = tuple(tool(name, names) for name, names in parts.items())
            alone = len(inside) == 1
            built_in.append(inside[0] if alone else Row(label, label, "", hint, inside=inside))
        groups = [
            Group("Built-in tools", tuple(built_in)),
            Group("MCP servers", servers),
        ]
        if web is not None:
            groups.append(Group("Browser", self._browser(web)))
        tab = Tab("Tools", tuple(groups))

        if chat is None:
            return tab, Meter(tab.name, _LEVEL, costs.rest + prompt_tokens(self._about))
        rows = [r for row in (*built_in, *servers) for r in (row.inside or (row,))]
        known = sum(row.costs.get(current.tokens, 0) for row in rows if row.value == ON)
        rest = max(0, tokens(await chat.size_of_request()) - known)
        used = chat.used
        note = f"This chat so far: {_short(used.sent_tokens)} in, {_short(used.output_tokens)} out"
        return tab, Meter(tab.name, _LEVEL, rest, note)

    async def _servers(self) -> tuple[Row, ...]:
        """The user's own, and in a chat also those of the project."""
        setup, chat = self._setup, self._setup.chat
        raw, own = own_servers(setup)
        running = {s.name: s for s in chat.mcp.statuses()} if chat is not None else {}
        rows = []
        for name in dict.fromkeys([*own, *(chat.mcp.known if chat is not None else ()), *running]):
            on = own[name].enabled if chat is None else name in running
            says = [where_from(raw[name]) if name in own else "from this project, for this chat"]
            cost = {}
            if chat is not None and (status := running.get(name)) is not None:
                if status.error is not None:
                    says.insert(0, f"failed: {status.error.splitlines()[0]}")
                elif status.tools:
                    tools = await chat.mcp.tools_of(name)
                    says.insert(0, f"{len(tools)} tools")
                    listed = name in chat.mcp.known and on_demand(chat.mcp.known[name], tools)
                    names = sum(len(t.name.partition("__")[2]) + 2 for t in tools)
                    cost = dict.fromkeys(TOKENS, tokens(names if listed else size(tools)))
                else:
                    says.insert(0, "starting" if chat.mcp.starting else "no tools")
            rows.append(
                Row(_SERVER + name, name, ON if on else OFF, ", ".join(says), SWITCH, costs=cost)
            )
        more = "Add or remove" if own else "Add one"
        return *rows, Row("servers", more, "", "Give the model more tools, by address or command")

    def _browser(self, web: BrowserTools) -> tuple[Row, ...]:
        saved = read_browser(self._setup.config_path)
        page = search_site(saved.search_url) if saved.search_url else "DuckDuckGo"
        kept = "kept" if web.browser.sign_ins.exists() else "none"
        rows = [
            Row(
                "window",
                "Show the window",
                ON if saved.visible else OFF,
                "See what Dalal does in the browser, and take over. Tasks never show it",
                SWITCH,
            ),
            Row("search", "Search page", page, "Where web_search looks. It can be your own"),
            Row("sign-ins", "Sign-ins", kept, "Sign in to a website for Dalal, or forget them"),
        ]
        if not web.browser.available:
            hint = "Needed to read and use web pages, not for searching. Asks before it loads"
            rows.insert(0, Row("browser", "Get the browser", "missing", hint))
        return tuple(rows)

    def _chat(self) -> Tab:
        setup, current = self._setup, self._setup.current()
        modes = {
            str(m): f"{m} mode: {text}" for m, text in MODE_HELP.items() if m is not Mode.ADMIN
        }
        if current.mode is Mode.ADMIN:  # it is left here, but never entered
            modes = {str(Mode.ADMIN): f"admin mode: {MODE_HELP[Mode.ADMIN]}"} | modes
        security = read_security(setup.config_path)
        level = _level(security.threshold) if security.enabled else OFF
        looks = "Looks for attacks in commands and in what tools return"
        levels = {name.lower(): f"{looks}: {hint}" for name, hint in LEVELS.values()}
        if level not in {*levels, OFF}:
            levels = {level: f"{looks}, at a level of your own"} | levels
        levels[OFF] = "Attacks are not looked for. What asks for permission stays the same"
        amounts = {name: f"{name}: {text}" for name, text in TOKENS.items()}
        return Tab(
            "Chat",
            (
                Group(
                    "Safety",
                    (
                        Row("mode", "When to ask first", str(current.mode), "", modes),
                        Row("security", "Check for attacks", level, "", levels),
                    ),
                ),
                Group("Tokens", (Row(_LEVEL, "Token use", current.tokens, "", amounts),)),
                Group(
                    "Look",
                    (
                        Row("theme", "Colours", current.theme, "", _COLOURS),
                        Row(
                            "animations",
                            "Animations",
                            ON if current.animations else OFF,
                            "Off is calmer, and better over a slow connection",
                            SWITCH,
                        ),
                    ),
                ),
                Group(
                    "Research",
                    (
                        Row(
                            "research",
                            "New research",
                            _plan(setup),
                            "Rounds, length and format that /research starts with",
                        ),
                    ),
                ),
            ),
        )

    # --- saving ---

    async def save(self, changes: Mapping[str, str]) -> bool:
        """Save what was changed. Raises Cancelled if the user wants to go back to it."""
        setup, chat = self._setup, self._setup.chat
        if changes.get("security") == OFF and not await confirm_off(setup.prompts):
            raise Cancelled
        settings, words = self._settings(changes)
        servers = {
            key.removeprefix(_SERVER): value == ON
            for key, value in changes.items()
            if key.startswith(_SERVER)
        }
        always = True
        if chat is not None and (settings or servers):
            states = [f"{name} {ON if on else OFF}" for name, on in servers.items()]
            answer = await setup.prompts.select(
                "Use it for",
                [
                    Choice("chat", "This chat only"),
                    Choice("all", "This chat and new ones"),
                    Choice("none", "Nothing", "forget these changes"),
                ],
                help="\n  ".join(filter(None, [_sentence([*words, *states]), history_note(chat)])),
            )
            if answer == "none":
                setup.note("Nothing was changed.")
                return True
            always = answer == "all"

        web_tools = {k: v for k, v in changes.items() if k.startswith(f"{_TOOL}web_")}
        if self._web is not None and not self._web.on and ON in web_tools.values():
            await turn_web(setup, self._web, True)
        if settings.get("mode") == Mode.AUTO:
            setup.note(AUTO_WARNING, "warning")
        if settings:
            await setup.save(settings, _sentence(words), always=always)
        if servers:
            await self._switch(servers, always)
        if "security" in changes:
            self._save_security(changes["security"])
        if ACTIVE in changes:
            use_connector(setup, changes[ACTIVE])
        if "window" in changes and self._web is not None:
            await show_window(setup, self._web, changes["window"] == ON)
        if "keys" in changes:
            self._keep_keys(changes["keys"])
        return True

    def _settings(self, changes: Mapping[str, str]) -> tuple[dict[str, Any], list[str]]:
        """The settings of a chat that change, and what to call that."""
        settings: dict[str, Any] = {}
        words: list[str] = []
        for key, value in changes.items():
            if key == "mode":
                settings[key], text = value, f"{value} mode"
            elif key == "theme":
                settings[key], text = value, f"{value} colours"
            elif key == _LEVEL:
                settings[key], text = value, f"{value} token use"
            elif key == "max_turns":
                settings[key], text = int(value), f"{value} steps in one turn"
            elif key == "animations":
                settings[key], text = value == ON, f"animations {value}"
            else:
                continue
            words.append(text)
        states = {
            name: value
            for key, value in changes.items()
            if key.startswith(_TOOL)
            for name in key.removeprefix(_TOOL).split("+")
        }
        if states:
            settings["disabled_tools"] = self._turned_off(states) or None
            for state in (OFF, ON):
                if names := [name for name, value in states.items() if value == state]:
                    words.append(f"{', '.join(names)} {state}")
        return settings, words

    def _turned_off(self, states: Mapping[str, str]) -> list[str]:
        off = set[str](self._setup.current().disabled_tools)
        web = {name for name in TOOLS if name.startswith("web_")}
        if self._web is not None and not self._web.on and ON in (states.get(n) for n in web):
            off |= web  # they were off together with the browser, which is turned on now
        off |= {name for name, state in states.items() if state == OFF}
        off -= {name for name, state in states.items() if state == ON}
        return [name for name in TOOLS if name in off]

    async def _switch(self, servers: Mapping[str, bool], always: bool) -> None:
        setup, chat = self._setup, self._setup.chat
        own = own_servers(setup)[1]
        running = {s.name for s in chat.mcp.statuses()} if chat is not None else set[str]()
        mine = {name: on for name, on in servers.items() if name in own}
        others = {name: on for name, on in servers.items() if name not in own}
        if mine:
            await switch_servers(setup, mine, running, always=always)
        if others:
            await switch_servers(setup, others, running, always=False)

    def _save_security(self, level: str) -> None:
        if level == OFF:
            save_security(self._setup, {"enabled": False})
            return
        chosen = next((value for value, (name, _) in LEVELS.items() if name.lower() == level), None)
        # Without one, it is the user's own number, which stays.
        save_security(self._setup, {"enabled": True} | ({"threshold": chosen} if chosen else {}))

    def _keep_keys(self, place: str) -> None:
        setup = self._setup
        save_user_config(setup.config_path, {"key_storage": "file" if place == "file" else None})
        text = "New keys go in the keyring of your system"
        if place == "file":
            text = "New keys go in the file. Those in the keyring stay there and are not used"
        setup.note(f"{text}, from the next start.", "primary", setup.glyphs.tick)


def _you(about: About) -> Tab:
    known, facts = about.details(), about.facts()

    def words(name: str) -> str:
        return one_line(about.text(name)) or "not set"

    return Tab(
        "You",
        (
            Group(
                "What Dalal knows",
                (
                    Row(
                        "details",
                        "Details",
                        f"{len(known)} saved" if known else "none",
                        f"Name, email, city and so on, in {about.path(USER)}",
                    ),
                    Row(
                        "memory",
                        "Memory",
                        f"{len(facts)} remembered" if facts else "empty",
                        f"What it remembers for all later chats, in {about.path(MEMORY)}",
                    ),
                ),
            ),
            Group(
                "How it behaves",
                (
                    Row("tone", "Tone", words(SOUL), f"How it talks, in {about.path(SOUL)}"),
                    Row(
                        "rules",
                        "Rules",
                        words(RULES),
                        f"What it always does, in {about.path(RULES)}",
                    ),
                ),
            ),
        ),
    )


async def _add_or_remove(setup: Setup) -> None:
    raw = read_config(setup.config_path).get("extensions") or {}
    steps: list[Choice[Step]] = [
        Choice(add_server, "Add an MCP server", "by address, or by command")
    ]
    if raw:
        steps.append(Choice(remove_server, "Remove an MCP server"))
    if setup.chat is not None and (raw or setup.chat.mcp.known):
        steps.append(Choice(manage_servers, "Look at one", "restart it, or see its tools"))
    step = steps[0].value if len(steps) == 1 else await setup.prompts.select("MCP servers", steps)
    await step(setup)


async def _research(setup: Setup) -> None:
    text = await ask_defaults(setup.prompts, setup.config_path)
    setup.note(text, "primary", setup.glyphs.tick)


def _plan(setup: Setup) -> str:
    plan = saved_plan(setup.config_path)
    return f"{plan.rounds} round{'' if plan.rounds == 1 else 's'}, {plan.words:,} words"


def _level(threshold: float) -> str:
    return LEVELS[threshold][0].lower() if threshold in LEVELS else f"from {threshold:.0%}"


def _sentence(words: list[str]) -> str:
    text = ", ".join(words)
    return text[:1].upper() + text[1:]


def _short(number: int) -> str:
    """3,360, but 1.2M for what would be too long for a small window."""
    if number >= 1_000_000:
        return f"{number / 1_000_000:.1f}M"
    return f"{number / 1_000:.0f}k" if number >= 100_000 else f"{number:,}"
