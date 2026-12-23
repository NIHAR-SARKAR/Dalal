"""The agent loop."""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine, Sequence
from typing import Any, TypeVar

from dalal.core.context import SUMMARY_REQUEST, Session, clip_results
from dalal.core.events import (
    AgentEvent,
    Compacted,
    Error,
    FinishReason,
    TextDelta,
    ToolFinished,
    ToolRequested,
    ToolStarted,
    TurnFinished,
    TurnStarted,
    UsageUpdated,
)
from dalal.core.messages import Message, ToolCallBlock, ToolResultBlock, Usage
from dalal.core.permissions import Mode, PermissionPolicy, Verdict
from dalal.core.ports import (
    Approver,
    Decision,
    Provider,
    ProviderCompleted,
    ProviderError,
    ProviderEvent,
    ProviderTextDelta,
    StopReason,
    ToolInputError,
    ToolRequest,
    ToolResult,
    ToolSource,
    ToolSpec,
)

T = TypeVar("T")

CANCELLED_RESULT = "Cancelled by the user before it finished. It may have partly run."
NOT_RUN_RESULT = "Not run: the user cancelled the turn."

_STOP_MESSAGES = {
    StopReason.MAX_TOKENS: "The reply was cut off at the output limit. "
    "No tool calls from it were run. Raise max_tokens or ask for a smaller step.",
    StopReason.CONTEXT_FULL: "The conversation no longer fits the model's context window. "
    "Use /compact to shorten it, or /clear to start again.",
    StopReason.REFUSAL: "The model declined to answer this request.",
    StopReason.OTHER: "The model stopped unexpectedly. No tool calls from this reply were run.",
}


class _Cancelled(Exception):
    """The user cancelled the turn."""


class Agent:
    def __init__(
        self,
        provider: Provider,
        tools: Sequence[ToolSource],
        approver: Approver,
        policy: PermissionPolicy,
        *,
        system: str,
        max_turns: int = 40,
        context_window: int | None = None,
        redact: Callable[[str], str] = lambda text: text,
    ) -> None:
        self.provider = provider
        self.policy = policy
        self.context_window = context_window
        self._sources = tuple(tools)
        self._approver = approver
        self._system = redact(system)
        self._max_turns = max_turns
        self._redact = redact
        self._cancel = asyncio.Event()
        self._running = False

    def cancel(self) -> None:
        """Stop the current turn. `run` then ends with TurnFinished(cancelled)."""
        if self._running:
            self._cancel.set()

    async def run(self, session: Session, user_input: str) -> AsyncGenerator[AgentEvent, None]:
        """Run one user turn. History is valid afterwards, however the turn ends."""
        if self._running:
            raise RuntimeError("a turn is already running")
        self._running = True
        self._cancel.clear()
        try:
            yield TurnStarted(user_input=user_input)
            session.messages.append(Message.user(user_input))
            session.last_request = user_input
            reason = FinishReason.MAX_TURNS
            try:
                specs, owners = await self._interruptible(self._collect_tools())
                session.use_prefix(_digest(self._system, specs))
                may_compact = True
                for _ in range(self._max_turns):
                    if may_compact and session.needs_compaction(self.context_window):
                        try:
                            for note in await self._compact(session, specs, continuing=True):
                                yield note
                        except ProviderError:
                            may_compact = False  # the request may still fit, so go on
                    reply: Message | None = None
                    async with contextlib.aclosing(self._reply(session, specs)) as events:
                        async for event in events:
                            if isinstance(event, Message):
                                reply = event
                            else:
                                yield event
                    if reply is None:
                        reason = FinishReason.ERROR
                        break
                    if not reply.tool_calls:
                        reason = FinishReason.COMPLETED
                        break
                    async with contextlib.aclosing(
                        self._run_tools(session, reply, owners)
                    ) as tool_events:
                        async for tool_event in tool_events:
                            yield tool_event
                else:
                    yield Error(message=f"Stopped after {self._max_turns} steps in one turn.")
            except _Cancelled:
                reason = FinishReason.CANCELLED
            except ProviderError as exc:
                yield Error(message=self._redact(str(exc)))
                reason = FinishReason.ERROR
            yield TurnFinished(reason=reason)
        finally:
            self._running = False

    async def compact(self, session: Session) -> AsyncGenerator[AgentEvent, None]:
        """Replace the history with a summary. It is unchanged if that fails."""
        if self._running:
            raise RuntimeError("a turn is already running")
        self._running = True
        self._cancel.clear()
        try:
            reason = FinishReason.COMPLETED
            try:
                specs, _ = await self._interruptible(self._collect_tools())
                session.use_prefix(_digest(self._system, specs))
                for event in await self._compact(session, specs, continuing=False):
                    yield event
            except _Cancelled:
                reason = FinishReason.CANCELLED
            except ProviderError as exc:
                yield Error(message=self._redact(str(exc)))
                reason = FinishReason.ERROR
            yield TurnFinished(reason=reason)
        finally:
            self._running = False

    async def _compact(
        self, session: Session, specs: list[ToolSpec], *, continuing: bool
    ) -> list[AgentEvent]:
        try:
            summary, usage = await self._interruptible(self._summarise(session.messages, specs))
        except ProviderError:
            # Most likely the history is already too long, so try a shorter copy.
            shorter = clip_results(session.messages)
            summary, usage = await self._interruptible(self._summarise(shorter, specs))
        session.replace_with_summary(summary, continuing=continuing)
        session.total_usage = session.total_usage + usage
        return [
            Compacted(summary=summary),
            UsageUpdated(last=session.last_usage, total=session.total_usage),
        ]

    async def _summarise(self, messages: list[Message], specs: list[ToolSpec]) -> tuple[str, Usage]:
        request = [*messages, Message.user(SUMMARY_REQUEST)]
        stream = self.provider.stream(self._system, request, specs, allow_tools=False)
        completed: ProviderCompleted | None = None
        try:
            async for event in stream:
                if isinstance(event, ProviderCompleted):
                    completed = event
        finally:
            await _close(stream)
        text = completed.message.text.strip() if completed is not None else ""
        if completed is None or completed.stop_reason is not StopReason.END or not text:
            raise ProviderError("The model could not summarise the conversation.")
        return self._redact(text), completed.usage

    async def _collect_tools(self) -> tuple[list[ToolSpec], dict[str, ToolSource]]:
        specs: list[ToolSpec] = []
        owners: dict[str, ToolSource] = {}
        for source in self._sources:
            for spec in await source.list_tools():
                if spec.name not in owners:
                    owners[spec.name] = source
                    specs.append(spec)
        return specs, owners

    async def _reply(
        self, session: Session, specs: list[ToolSpec]
    ) -> AsyncGenerator[AgentEvent | Message, None]:
        """Stream one model reply, then yield the finished message if it is usable.

        The full message is stored only when it completed normally. Otherwise only the
        text the user saw is kept: partial tool calls or provider state are not valid
        to send back.
        """
        seen: list[str] = []
        stored = False
        stream = self.provider.stream(
            self._system,
            list(session.messages),
            specs,
            allow_tools=self.policy.mode is not Mode.CHAT,
        )
        try:
            completed: ProviderCompleted | None = None
            while (event := await self._interruptible(_next(stream))) is not None:
                if isinstance(event, ProviderTextDelta):
                    seen.append(event.text)
                    yield TextDelta(text=event.text)
                else:
                    completed = event
            if completed is None:
                raise ProviderError("The model's reply ended early. Try again.")

            session.last_usage = completed.usage
            session.total_usage = session.total_usage + completed.usage
            yield UsageUpdated(last=completed.usage, total=session.total_usage)
            if completed.stop_reason in (StopReason.END, StopReason.TOOL_USE):
                stored = True
                # A reply with tool calls is stored by _run_tools, together with the
                # results, so history never holds a call without its result.
                if completed.message.blocks and not completed.message.tool_calls:
                    session.messages.append(completed.message)
                yield completed.message
            else:
                text = _STOP_MESSAGES[completed.stop_reason]
                detail = f" ({completed.detail})" if completed.detail else ""
                yield Error(message=self._redact(text + detail))
        finally:
            text = "".join(seen)
            if not stored and text.strip():
                session.messages.append(Message.assistant(text.rstrip()))
            await _close(stream)

    async def _run_tools(
        self,
        session: Session,
        reply: Message,
        owners: dict[str, ToolSource],
    ) -> AsyncGenerator[AgentEvent, None]:
        """Run the reply's calls in order, then store it with one result per call."""
        calls = reply.tool_calls
        results: dict[str, ToolResultBlock] = {}
        current: ToolCallBlock | None = None
        started: float | None = None
        try:
            for call in calls:
                current, started = call, None
                yield ToolRequested(call_id=call.id, name=call.name, args=call.args)
                approved = await self._prepare(call, owners)
                if isinstance(approved, ToolRequest):
                    yield ToolStarted(call_id=call.id, name=call.name)
                    started = time.monotonic()
                    result = await self._interruptible(self._execute(approved, owners[call.name]))
                else:
                    result = approved
                duration = time.monotonic() - started if started is not None else 0.0
                content = self._redact(result.content)
                results[call.id] = ToolResultBlock(
                    call_id=call.id, content=content, is_error=result.is_error
                )
                current = None
                yield ToolFinished(
                    call_id=call.id,
                    name=call.name,
                    content=content,
                    is_error=result.is_error,
                    duration=duration,
                )
        except _Cancelled:
            if current is not None:
                yield ToolFinished(
                    call_id=current.id,
                    name=current.name,
                    content=NOT_RUN_RESULT if started is None else CANCELLED_RESULT,
                    is_error=True,
                    duration=time.monotonic() - started if started is not None else 0.0,
                )
            raise
        finally:
            for call in calls:
                if call.id not in results:
                    ran = current is not None and call.id == current.id and started is not None
                    results[call.id] = ToolResultBlock(
                        call_id=call.id,
                        content=CANCELLED_RESULT if ran else NOT_RUN_RESULT,
                        is_error=True,
                    )
            session.messages += [
                reply,
                Message(role="user", blocks=tuple(results[call.id] for call in calls)),
            ]

    async def _prepare(
        self, call: ToolCallBlock, owners: dict[str, ToolSource]
    ) -> ToolRequest | ToolResult:
        """Return the request if it may run, or the result to give the model instead."""
        source = owners.get(call.name)
        if source is None:
            known = ", ".join(sorted(owners))
            return ToolResult(f"Unknown tool: {call.name}. Available: {known}", is_error=True)
        if call.invalid_json is not None:
            return ToolResult(
                "The arguments were not a valid JSON object, so the tool was not run.",
                is_error=True,
            )
        if self.policy.mode is Mode.CHAT:
            return ToolResult("Tools are turned off in chat mode.", is_error=True)
        try:
            check = await self._interruptible(source.check(call.name, call.args))
        except ToolInputError as exc:
            return ToolResult(f"Not run: {exc}", is_error=True)
        except (OSError, ValueError, RuntimeError) as exc:
            return ToolResult(f"Not run: {type(exc).__name__}: {exc}", is_error=True)

        request = ToolRequest(call_id=call.id, name=call.name, args=call.args, check=check)
        verdict = self.policy.evaluate(request)
        if verdict is Verdict.ASK:
            decision = await self._interruptible(self._approver.approve(request))
            if decision is Decision.NO:
                verdict = Verdict.DENY
            else:
                verdict = Verdict.ALLOW
                if decision is Decision.ALWAYS_SESSION:
                    self.policy.remember(request)
        if verdict is not Verdict.ALLOW:
            return ToolResult("The user declined this tool call.", is_error=True)
        return request

    async def _execute(self, request: ToolRequest, source: ToolSource) -> ToolResult:
        try:
            return await source.call(
                request.name, request.args, allowed_paths=request.check.outside_paths
            )
        except ToolInputError as exc:
            return ToolResult(str(exc), is_error=True)
        except Exception as exc:  # a broken tool must not end the conversation
            return ToolResult(f"The tool failed: {type(exc).__name__}: {exc}", is_error=True)

    async def _interruptible(self, work: Coroutine[Any, Any, T]) -> T:
        """Await `work`, but abandon it and raise _Cancelled when `cancel` is called."""
        if self._cancel.is_set():
            work.close()
            raise _Cancelled
        task = asyncio.ensure_future(work)
        cancel = asyncio.ensure_future(self._cancel.wait())
        try:
            await asyncio.wait({task, cancel}, return_when=asyncio.FIRST_COMPLETED)
            if self._cancel.is_set():
                raise _Cancelled
            return task.result()
        finally:
            cancel.cancel()
            if not task.done():
                task.cancel()
            # Let the work clean up (kill processes, close connections) before moving on.
            await asyncio.gather(task, cancel, return_exceptions=True)


def _digest(system: str, specs: list[ToolSpec]) -> str:
    tools = [[s.name, s.description, s.input_schema] for s in specs]
    return hashlib.sha256(json.dumps([system, tools], sort_keys=True).encode()).hexdigest()


async def _close(stream: AsyncIterator[ProviderEvent]) -> None:
    close = getattr(stream, "aclose", None)
    if close is not None:
        with contextlib.suppress(Exception):
            await close()


async def _next(stream: AsyncIterator[ProviderEvent]) -> ProviderEvent | None:
    return await anext(stream, None)
