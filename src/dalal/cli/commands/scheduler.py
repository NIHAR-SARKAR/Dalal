"""`/scheduler` and `dalal scheduler`: add, see, change and remove scheduled tasks."""

from __future__ import annotations

import re
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from rich.console import Console, RenderableType
from rich.text import Text

from dalal.cli.animations import play
from dalal.cli.prompts import Cancelled, Choice, Prompts, confirm, show_heading
from dalal.cli.render import safe_text
from dalal.cli.schedule_view import (
    SAVED_SECONDS,
    SECONDS,
    board,
    card,
    result_panel,
    saved_line,
    state_text,
    tool_label,
)
from dalal.cli.theme import Glyphs, Palette
from dalal.core.ports import ToolSpec
from dalal.scheduler.permission import ALL
from dalal.scheduler.runner import Runner
from dalal.scheduler.store import MAX_NAME, ScheduleError, Task
from dalal.scheduler.tool import SchedulerArgs
from dalal.scheduler.when import Missing, Plan, countdown, describe, moment_text, read_when

OPTIONS = {
    "viewall": "See every task and the next 24 hours",
    "active": "See the tasks that are on, or turn one on: active [name]",
    "inactive": "See the tasks that are off, or turn one off: inactive [name]",
    "add": "Plan a task: add every day at 9 summarise my mail",
    "update": "Change a task: update [name]",
    "delete": "Remove a task: delete [name]",
    "run": "Run a task now: run [name]",
    "log": "See what a task said: log [name]",
}
_ALIASES = {
    **{"view": "viewall", "list": "viewall", "all": "viewall", "ls": "viewall"},
    **{"on": "active", "off": "inactive", "new": "add", "edit": "update"},
    **{"remove": "delete", "results": "log"},
}
_READING = ("read_file", "list_dir", "search")
_FILLERS = {"a", "an", "the", "to", "me", "my", "and", "of", "for", "in", "on", "is", "please"}
_TOOL_HINTS = {
    "read_file": "read files in the folder",
    "list_dir": "list the folder",
    "search": "search files in the folder",
    "write_file": "create and replace files, without asking",
    "edit_file": "change files, without asking",
    "shell": "run any command, without asking",
}


@dataclass
class ToolList:
    """What a task can be given."""

    single: list[ToolSpec] = field(default_factory=list)
    """Built-in and plugin tools."""
    servers: dict[str, list[str]] = field(default_factory=dict)
    """MCP servers and the names of their tools, which are unknown while a server is not running."""

    def knows(self, name: str) -> bool:
        server, _, tool = name.partition("__")
        if tool and server in self.servers:
            return tool == "*" or not self.servers[server] or name in self.servers[server]
        return any(spec.name == name for spec in self.single)


class Planner:
    def __init__(
        self,
        console: Console,
        prompts: Prompts,
        runner: Runner,
        folder: Path,
        *,
        look: Callable[[], tuple[Palette, Glyphs]],
        tools: Callable[[], Awaitable[ToolList]],
        animate: bool,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self._console = console
        self._prompts = prompts
        self._runner = runner
        self._store = runner.store
        self._folder = folder
        self._look = look
        self._tools = tools
        self._animate = animate
        self._clock = clock

    # --- commands ---

    async def command(self, text: str) -> None:
        """What was typed after /scheduler."""
        word, _, rest = text.partition(" ")
        rest = rest.strip()
        option = _ALIASES.get(word.lower(), word.lower())
        if not text:
            await self.menu()
        elif option == "viewall":
            await self.view()
        elif option in {"active", "inactive"}:
            if rest:
                await self.switch(self._store.find(rest), option == "active")
            else:
                await self.view(active=option == "active")
        elif option == "add":
            await self.add(rest)
        elif option in OPTIONS:
            await self._act(option, self._store.find(rest) if rest else await self._pick(option))
        elif read_when(text, self._clock()).phrase:
            await self.add(text)  # /scheduler every day at 9 ...
        else:
            known = ", ".join(OPTIONS)
            raise ScheduleError(f"I did not understand {word}. There are: {known}.")

    async def menu(self) -> None:
        palette, glyphs = self._look()
        show_heading(self._console, palette, glyphs, "SCHEDULER")
        await self._show_board(self._store.list())
        while True:
            tasks = self._store.list()
            choices = [Choice("add", "Add a task", "at a time, on a date or every so often", "a")]
            if tasks:
                choices += [
                    Choice("viewall", "View all", OPTIONS["viewall"], "v"),
                    Choice("update", "Update a task", "time, request, tools or name", "u"),
                    Choice("switch", "Turn one on or off", key="t"),
                    Choice("run", "Run one now", key="r"),
                    Choice("log", "See what a task said", key="s"),
                    Choice("delete", "Delete a task", key="d"),
                ]
            choices.append(Choice("close", "Close", key="c"))
            option = await self._prompts.select("Scheduler", choices)
            if option == "close":
                return
            try:
                if option == "add":
                    await self.add("")
                elif option == "viewall":
                    await self._show_board(tasks)
                else:
                    await self._act(option, await self._pick(option))
            except Cancelled:
                continue  # back to the menu
            except ScheduleError as exc:
                self._say(str(exc), "error")

    async def _act(self, option: str, task: Task) -> None:
        if option == "update":
            await self._edit(task, new=False)
        elif option == "switch":
            await self.switch(task, not task.active)
        elif option == "run":
            self.run_now(task)
        elif option == "log":
            self.log(task)
        else:
            await self.delete(task)

    async def view(self, *, active: bool | None = None) -> None:
        tasks = [t for t in self._store.list() if active is None or t.active is active]
        palette, glyphs = self._look()
        title = "SCHEDULER" if active is None else "ACTIVE" if active else "INACTIVE"
        show_heading(self._console, palette, glyphs, title)
        await self._show_board(tasks, "" if active is None else "active" if active else "inactive")

    async def _show_board(self, tasks: Sequence[Task], kind: str = "") -> None:
        if not tasks:
            what = f"No {kind} tasks." if kind else "Nothing is scheduled yet."
            self._say(f"{what} Try: /scheduler add every day at 9 summarise the news")
            return
        palette, glyphs = self._look()
        latest, now = self._store.latest(), self._clock()

        def frame(done: float) -> RenderableType:
            return board(
                *(palette, glyphs, tasks, latest, now),
                width=self._console.width,
                done=done,
                elapsed=done * SECONDS,
            )

        await self._play(frame, SECONDS)

    # --- adding and changing ---

    async def add(self, text: str) -> None:
        """From one line of ordinary words. Asks for what is not in it."""
        found = read_when(text, self._clock())
        if found.problem:
            self._say(found.problem, "warning")
        request = found.rest or await self._ask_request("")
        plan = found.plan or await self._ask_plan(found.phrase, found.missing)
        tools = await self._ask_tools(await self._suggest(request), request)
        await self._edit(self._new_task(request, plan, tools), new=True)

    async def handle(self, args: SchedulerArgs) -> str:
        """What the model understood. Returns what to tell it."""
        try:
            return await self._handle(args)
        except Cancelled:
            return "The user cancelled. Nothing was changed."
        except ScheduleError as exc:
            return f"Not done: {exc}"

    async def _handle(self, args: SchedulerArgs) -> str:
        if args.action == "list":
            now, latest = self._clock(), self._store.latest()
            rows = [
                f"{t.name}: {describe(t.plan)}, {state_text(t, latest.get(t.id), now)}. {t.request}"
                for t in self._store.list()
            ]
            return "\n".join(rows) or "Nothing is scheduled."
        if args.action == "add":
            return await self._draft(args)
        task = self._store.find(args.task) if args.task else await self._pick(args.action)
        if args.action == "delete":
            deleted = await self.delete(task)
            return f"{task.name} was deleted." if deleted else "The user kept it."
        if args.action in {"on", "off"}:
            on = args.action == "on"
            if on and not task.active and not await confirm(self._prompts, f"Turn on {task.name}?"):
                return "The user left it off."
            return await self.switch(task, on)
        changes: dict[str, object] = {}
        if args.request:
            changes["request"] = args.request
        if args.when:
            changes["plan"] = await self._plan_from(args.when)
        if args.tools:
            changes["tools"] = tuple(await self._known(args.tools))
        return await self._edit(task.model_copy(update=changes), new=False, stray=True)

    async def _draft(self, args: SchedulerArgs) -> str:
        found = read_when(args.request, self._clock()) if not args.when else None
        request = (found.rest if found and found.plan else args.request).strip()
        if not request:
            request = await self._ask_request("")
        plan = (found and found.plan) or await self._plan_from(args.when)
        tools = await self._known(args.tools) if args.tools else await self._suggest(request)
        task = self._new_task(request, plan, tools, args.task)
        return await self._edit(task, new=True, stray=True)

    async def _plan_from(self, words: str) -> Plan:
        found = read_when(words, self._clock())
        if found.problem:
            self._say(found.problem, "warning")
        return found.plan or await self._ask_plan(found.phrase, found.missing)

    async def _edit(self, task: Task, *, new: bool, stray: bool = False) -> str:
        """Show the task until it is saved. With `stray`, a stray Enter saves nothing."""
        while True:
            now = self._clock()
            palette, glyphs = self._look()
            self._console.print()
            self._console.print(card(palette, glyphs, task, now, problems=await self._doubts(task)))
            answer = await self._prompts.select(
                "Schedule it?" if new else "Save the changes?",
                [
                    Choice("save", "Yes, save it", key="y"),
                    Choice("time", "Change when", describe(task.plan), "w"),
                    Choice("request", "Change what it does", key="d"),
                    Choice("tools", "Change its tools", key="t"),
                    Choice("name", "Change its name", task.name, "n"),
                    Choice("cancel", "Cancel", "nothing is saved", "c"),
                ],
                default="cancel" if stray else "save",
            )
            try:
                if answer == "cancel":
                    self._say("Nothing was saved.")
                    return "The user cancelled. Nothing was saved."
                if answer == "save":
                    return await self._save(task, new=new)
                task = task.model_copy(update=await self._change(answer, task))
            except Cancelled:
                continue  # back to the task
            except ScheduleError as exc:
                self._say(str(exc), "error")

    async def _change(self, what: str, task: Task) -> dict[str, object]:
        if what == "time":
            return {"plan": await self._ask_plan("", "when")}
        if what == "request":
            return {"request": await self._ask_request(task.request)}
        if what == "tools":
            return {"tools": tuple(await self._ask_tools(task.tools, task.request))}
        return {
            "name": await self._prompts.text(
                "Name",
                default=task.name,
                check=lambda answer: self._store.name_problem(answer, task.id),
            )
        }

    async def _save(self, task: Task, *, new: bool) -> str:
        now = self._clock()
        saved = self._store.save(task.model_copy(update={"active": True}), now)
        if saved.next_run is None:
            self._store.remove(task.id) if new else None
            raise ScheduleError("That time has passed. Choose another one.")
        first = f"{moment_text(saved.next_run)}, in {countdown(saved.next_run - now)}"
        text = f"{saved.name} is {'scheduled' if new else 'updated'}. Next: {first}"
        palette, glyphs = self._look()
        await self._play(
            lambda done: saved_line(palette, glyphs, text, done, self._console.width), SAVED_SECONDS
        )
        if new:
            self._say("It runs while a Dalal chat is open, or `dalal scheduler run`.")
        return f"{text}. It runs only while Dalal is open."

    async def switch(self, task: Task, on: bool) -> str:
        if on and task.finished(self._clock()):
            self._say(f"{task.name} ran once and its time has passed. Choose a new time.")
            plan = await self._ask_plan("", "when")
            return await self._save(task.model_copy(update={"plan": plan}), new=False)
        saved = self._store.save(task.model_copy(update={"active": on}), self._clock())
        text = f"{saved.name} is {'on' if on else 'off'}."
        if saved.next_run is not None:
            text += f" Next: {moment_text(saved.next_run)}"
        self._say(text, "primary")
        return text

    async def delete(self, task: Task) -> bool:
        question = f"Delete {task.name}, and what it said so far?"
        if not await confirm(self._prompts, question, default=False):
            return False
        self._store.remove(task.id)
        self._say(f"{task.name} was deleted.", "primary")
        return True

    def run_now(self, task: Task) -> None:
        if self._runner.start(task):
            self._say(f"{task.name} runs now. You can go on, its answer appears here.")
        else:
            self._say(f"{task.name} is running already.", "warning")

    def log(self, task: Task, count: int = 3) -> None:
        palette, glyphs = self._look()
        runs = [r for r in self._store.runs(task.id) if r.status != "running"][:count]
        if not runs:
            self._say(f"{task.name} has not run yet.")
        for run in reversed(runs):
            self._console.print(Text(f"\n  {moment_text(run.started)}", "muted"))
            if run.status == "missed":
                self._say("Missed: no Dalal was open.", "warning")
            else:
                self._console.print(result_panel(palette, glyphs, task, run))

    async def offer_missed(self) -> None:
        """At the start: tasks whose time passed while nothing was there to run them."""
        missed = self._runner.due_long_ago()
        if not missed:
            return
        choices = [
            Choice(t.id, t.name, f"was due {moment_text(t.next_run)}") for t in missed if t.next_run
        ]
        try:
            chosen = await self._prompts.select_many(
                "Missed while Dalal was closed. Run now?",
                choices,
                help="Space marks a task. The others are skipped until their next time.",
            )
        except Cancelled:
            chosen = []
        for task in missed:
            self._runner.skip(task)
            if task.id in chosen:
                self._runner.start(task)

    # --- questions ---

    async def _ask_request(self, current: str) -> str:
        return await self._prompts.text(
            "What should it do?",
            help="Write it as you would in a chat: summarise my unread mail",
            default=current,
            check=lambda answer: None if answer else "Say what to do.",
        )

    async def _ask_plan(self, phrase: str, missing: Missing | None) -> Plan:
        """Ask only for the part that is missing."""
        if missing == "time" and phrase:
            return await self._complete(f"{phrase} at {{}}", "At what time?", "9:00, 6pm or noon")
        if missing == "weekday" and phrase:
            day = await self._prompts.select("On which day?", _weekdays())
            return await self._complete(f"every {day} at {{}}" if _is_weekly(phrase)
                                        else f"{phrase} on {day} at {{}}",
                                        "At what time?", "9:00, 6pm or noon")  # fmt: skip
        if missing == "month day" and phrase:
            return await self._monthly()
        kind = await self._prompts.select(
            "When?",
            [
                Choice("once", "Once", "at a time, today or on a date", "o"),
                Choice("day", "Every day", key="d"),
                Choice("week", "On certain days of the week", key="w"),
                Choice("month", "Every month", key="m"),
                Choice("gap", "Every few minutes or hours", key="e"),
                Choice("words", "In my own words", "every weekday at 9 and 17:30", "i"),
            ],
        )
        if kind == "once":
            return await self._once()
        if kind == "day":
            return await self._complete("every day at {}", "At what time?", "9:00, 6pm or noon")
        if kind == "week":
            days = await self._prompts.select_many(
                "On which days?", _weekdays(), help="Space marks a day."
            )
            if not days:
                raise Cancelled
            return await self._complete(
                f"every {', '.join(days)} at {{}}", "At what time?", "9:00, 6pm or noon"
            )
        if kind == "month":
            return await self._monthly()
        if kind == "gap":
            return await self._complete("every {}", "How often?", "15 minutes, or 2 hours")
        return await self._complete("{}", "When?", "every weekday at 9 and 17:30")

    async def _once(self) -> Plan:
        today = datetime.fromtimestamp(self._clock()).date()
        days = [
            Choice(f"{today:%Y-%m-%d}", "Today"),
            Choice(f"{today + timedelta(days=1):%Y-%m-%d}", "Tomorrow"),
        ]
        days += [
            Choice(f"{day:%Y-%m-%d}", f"{day:%a} {day.day} {day:%b}")
            for day in (today + timedelta(days=n) for n in range(2, 31))
        ]
        day = await self._prompts.select(
            "On which date?", days, search=True, other=str, help="Or type one, such as 2027-03-31."
        )
        return await self._complete(f"on {day} at {{}}", "At what time?", "9:00, 6pm or noon")

    async def _monthly(self) -> Plan:
        def problem(answer: str) -> str | None:
            fits = answer == "last" or (answer.isdigit() and 1 <= int(answer) <= 31)
            return None if fits else "A number from 1 to 31, or last."

        day = await self._prompts.text("On which day of the month?", default="1", check=problem)
        phrase = "every month on the last day" if day == "last" else f"every month on the {day}"
        return await self._complete(f"{phrase} at {{}}", "At what time?", "9:00, 6pm or noon")

    async def _complete(self, pattern: str, title: str, example: str) -> Plan:
        """Ask until the words make a plan."""

        def read(answer: str) -> tuple[Plan | None, str]:
            if pattern.endswith("at {}"):
                answer = re.sub(r"^at\s+", "", answer, flags=re.I)  # they answered "at 9"
            found = read_when(pattern.format(answer), self._clock())
            if found.rest and pattern != "{}":
                return None, f"Try: {example}"
            return found.plan, found.problem or f"Try: {example}"

        answer = await self._prompts.text(
            title,
            placeholder=example,
            check=lambda answer: None if read(answer)[0] else read(answer)[1],
        )
        plan, problem = read(answer)
        if plan is None:
            raise ScheduleError(problem)  # its time passed while it was being typed
        return plan

    async def _ask_tools(self, chosen: Sequence[str], request: str) -> list[str]:
        known = await self._tools()
        choices = [
            Choice(s.name, s.name, _TOOL_HINTS.get(s.name) or " ".join(s.description.split())[:60])
            for s in known.single
        ]
        for server, names in known.servers.items():
            count = f"{len(names)} tools" if names else "MCP server"
            choices.append(Choice(f"{server}{ALL}", f"{server}: all tools", count))
            if names:
                choices.append(Choice(f"{server}?", f"{server}: only some", "choose them next"))
        partly = {
            f"{name.partition('__')[0]}?" for name in chosen if "__" in name and ALL not in name
        }
        picked = await self._prompts.select_many(
            "Which tools may it use?",
            choices,
            help="They run without asking you. All others are refused. Space marks a tool.",
            chosen=[*chosen, *partly],
        )
        tools = [p for p in picked if not p.endswith("?")]
        for server in (p[:-1] for p in picked if p.endswith("?")):
            if f"{server}{ALL}" in tools:
                continue
            names = known.servers[server]
            tools += await self._prompts.select_many(
                f"Which tools of {server}?",
                [Choice(name, name.partition("__")[2]) for name in names],
                chosen=[name for name in names if name in chosen],
            )
        return tools

    # --- helpers ---

    def _new_task(self, request: str, plan: Plan, tools: Sequence[str], name: str = "") -> Task:
        name = self._free_name(name or request)
        now = self._clock()
        return Task(
            name=name,
            request=request,
            plan=plan,
            tools=tuple(tools),
            folder=str(self._folder),
            created=now,
        )

    def _free_name(self, text: str) -> str:
        # Of a path only the last part, so that a name says more than a drive and a folder.
        words = re.findall(r"\w+", re.sub(r"\S*[\\/](?=\w)", "", text))
        useful = [w for w in words if w.lower() not in _FILLERS] or words or ["task"]
        base = "-".join(useful[:3]).lower()[: MAX_NAME - 4].strip("-_") or "task"
        name, number = base, 2
        while self._store.name_problem(name):
            name, number = f"{base}-{number}", number + 1
        return name

    async def _suggest(self, request: str) -> list[str]:
        """Reading, and the MCP servers that the request names."""
        known = await self._tools()
        words = {w.lower() for w in re.findall(r"[\w-]+", request)}
        return [
            *(name for name in _READING if known.knows(name)),
            *(f"{server}{ALL}" for server in known.servers if server.lower() in words),
        ]

    async def _known(self, tools: Sequence[str]) -> list[str]:
        """The model may name a server without the ending, or a tool that does not exist."""
        known = await self._tools()
        full = [f"{t}{ALL}" if t in known.servers else t for t in tools]
        return [t for t in dict.fromkeys(full) if known.knows(t)]

    async def _doubts(self, task: Task) -> list[str]:
        known = await self._tools()
        gone = [tool_label(t) for t in task.tools if not known.knows(t)]
        doubts = [f"Not available here now: {', '.join(gone)}"] if gone else []
        if task.folder != str(self._folder):
            doubts.append("It works in another folder than this one.")
        return doubts

    async def _pick(self, option: str) -> Task:
        tasks = self._store.list()
        if not tasks:
            raise ScheduleError("Nothing is scheduled yet. Use /scheduler add.")
        latest, now = self._store.latest(), self._clock()
        choices = [
            Choice(t, t.name, f"{describe(t.plan)}, {state_text(t, latest.get(t.id), now)}")
            for t in tasks
        ]
        return await self._prompts.select(f"Which task? ({option})", choices, search=True)

    def _say(self, text: str, style: str = "muted") -> None:
        _, glyphs = self._look()
        mark = glyphs.tick if style == "primary" else glyphs.dot
        self._console.print(Text(f"  {mark} {safe_text(text)}", style))

    async def _play(self, frame: Callable[[float], RenderableType], seconds: float) -> None:
        if self._animate:
            await play(self._console, frame, seconds)
        else:
            self._console.print(frame(1.0))


def _weekdays() -> list[Choice[str]]:
    names = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
    return [Choice(name.lower(), name) for name in names]


def _is_weekly(phrase: str) -> bool:
    return phrase.lower() in {"weekly", "every week", "each week"}
