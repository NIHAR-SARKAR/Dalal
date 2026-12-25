"""`dalal run`: one request, no questions."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence

from rich.console import Console

from dalal.cli.mentions import NOTE
from dalal.cli.render import alert_text, describe_call, safe_text
from dalal.cli.startup import Runtime, warn
from dalal.core import events as ev
from dalal.core.agent import Agent
from dalal.core.context import Session
from dalal.core.permissions import PermissionPolicy
from dalal.core.ports import Approver, Decision, ToolRequest, ToolSource
from dalal.storage.secrets import server_account
from dalal.storage.sessions import SessionError


class DenyAll:
    """Nobody is there to ask, so anything that needs approval is refused."""

    async def approve(self, request: ToolRequest) -> Decision:
        return Decision.NO


async def run_once(
    runtime: Runtime,
    text: str,
    *,
    as_json: bool,
    write: Callable[[str], None],
    console: Console,
    session: Session | None = None,
    tools: Sequence[ToolSource] | None = None,
    approver: Approver | None = None,
    policy: PermissionPolicy | None = None,
) -> bool:
    """Run one turn. The answer goes to `write`, progress to `console`."""
    provider = runtime.make_provider(runtime.settings)
    agent = Agent(
        provider,
        runtime.tools if tools is None else tools,
        approver or DenyAll(),
        policy or PermissionPolicy(runtime.settings.mode, attended=False),
        system=runtime.system,
        max_turns=runtime.settings.max_turns,
        context_window=runtime.settings.context_window,
        redact=runtime.redact,
        guard=runtime.guard,
    )
    session = session or Session()
    session.use_server(server_account(runtime.settings))
    reason = ev.FinishReason.ERROR
    labels: dict[str, str] = {}
    open_line = False
    try:
        async with contextlib.aclosing(agent.run(session, text)) as events:
            async for event in events:
                if isinstance(event, ev.TurnFinished):
                    reason = event.reason
                if isinstance(event, ev.SecurityAlert):
                    runtime.security_log.add(event)
                for problem in await runtime.plugins.publish(event):
                    warn(console, problem)
                if as_json:
                    if isinstance(event, ev.TurnStarted):  # without what Dalal added
                        asked = event.user_input.partition(f"\n\n{NOTE}")[0]
                        event = event.model_copy(update={"user_input": asked})
                    write(event.model_dump_json() + "\n")
                    continue
                match event:
                    case ev.TextDelta():
                        write(safe_text(event.text))
                        open_line = not event.text.endswith("\n")
                    case ev.ToolRequested():
                        if open_line:
                            write("\n")
                            open_line = False
                        labels[event.call_id] = describe_call(event.name, event.args)
                    case ev.ToolFinished():
                        state = "failed" if event.is_error else "ok"
                        console.print(
                            f"{state}: {labels.get(event.call_id, event.name)}",
                            style="warning" if event.is_error else "muted",
                            markup=False,
                        )
                        if event.is_error:
                            warn(console, event.content.strip()[-500:])
                    case ev.SecurityAlert():
                        warn(console, f"{event.outcome}: {alert_text(event)}")
                    case ev.Notice():
                        warn(console, event.message)
                    case ev.Error():
                        console.print(safe_text(event.message), style="error", markup=False)
        if open_line:
            write("\n")
    finally:
        try:
            runtime.save(session, runtime.settings.provider or "", provider.model)
        except SessionError as exc:
            warn(console, str(exc))
        await provider.aclose()
    return reason is ev.FinishReason.COMPLETED
