"""The agent loop."""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import hashlib
import json
import time
from collections.abc import AsyncGenerator, AsyncIterator, Callable, Coroutine, Sequence
from typing import Any, Literal, TypeVar

from dalal.core.context import SUMMARY_REQUEST, Session, clip_results
from dalal.core.events import (
    AgentEvent,
    Compacted,
    Error,
    FinishReason,
    Notice,
    SecurityAlert,
    TextDelta,
    ToolFinished,
    ToolRequested,
    ToolStarted,
    TurnFinished,
    TurnStarted,
    UsageUpdated,
)
from dalal.core.guard import Guard, withhold
from dalal.core.messages import Message, ToolCallBlock, ToolResultBlock, Usage
from dalal.core.permissions import Mode, PermissionPolicy, Verdict
from dalal.core.ports import (
    Approver,
    Decision,
    Finding,
    Provider,
    ProviderCompleted,
    ProviderError,
    ProviderEvent,
    ProviderRefused,
    ProviderTextDelta,
    Risk,
    StopReason,
    ToolInputError,
    ToolRequest,
    ToolResult,
    ToolSource,
    ToolSpec,
)

T = TypeVar("T")
_Outcome = Literal["allowed", "denied", "warned"]

CANCELLED_RESULT = "Cancelled by the user before it finished. It may have partly run."
_LEFT_OUT = "The suspicious text was taken out of this chat, so it can go on."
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
        guard: Guard | None = None,
    ) -> None:
        self.provider = provider
        self.guard = guard or Guard(enabled=False)
        self.policy = policy
        self.context_window = context_window
        self._sources = tuple(tools)
        self._approver = approver
        self.system = redact(system)
        self.max_turns = max_turns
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
                session.use_prefix(_digest(self.system, specs))
                may_compact = True
                for _ in range(self.max_turns):
                    if may_compact and session.needs_compaction(self.context_window):
                        try:
                            for note in await self._compact(session, specs, continuing=True):
                                yield note
                        except ProviderError:
                            may_compact = False  # the request may still fit, so go on
                    reply: Message | None = None
                    try:
                        async with contextlib.aclosing(self._reply(session, specs)) as events:
                            async for event in events:
                                if isinstance(event, Message):
                                    reply = event
                                else:
                                    yield event
                    except ProviderRefused as exc:
                        # Without this, the text would stay in the chat and block every request.
                        if not session.replace_results(withhold):
                            raise
                        if session.messages[-1].role != "user":
                            raise ProviderError(f"{exc} {_LEFT_OUT}") from exc
                        yield Notice(message=self._redact(f"{exc} {_LEFT_OUT}"))
                        continue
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
                    yield Error(message=f"Stopped after {self.max_turns} steps in one turn.")
            except _Cancelled:
                reason = FinishReason.CANCELLED
            except ProviderError as exc:
                yield Error(message=self._redact(str(exc)))
                reason = FinishReason.ERROR
            yield TurnFinished(reason=reason)
        finally:
            self._running = False
            self.guard.end_turn()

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
                session.use_prefix(_digest(self.system, specs))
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
        stream = self.provider.stream(self.system, request, specs, allow_tools=False)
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
                    if spec.listed:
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
            self.system,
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
                if completed.stop_reason is StopReason.REFUSAL and not seen:
                    raise ProviderRefused(text + detail)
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
        news = ""
        alerts: list[AgentEvent] = []
        try:
            for call in calls:
                current, started = call, None
                yield ToolRequested(call_id=call.id, name=call.name, args=call.args)
                approved = await self._prepare(call, owners, news, alerts)
                for alert in alerts:
                    yield alert
                alerts.clear()
                if isinstance(approved, ToolRequest):
                    yield ToolStarted(call_id=call.id, name=call.name)
                    started = time.monotonic()
                    result = await self._interruptible(self._execute(approved, owners[call.name]))
                else:
                    result = approved
                if result.is_news:
                    news = call.name
                duration = time.monotonic() - started if started is not None else 0.0
                content = self._redact(result.content)
                if isinstance(approved, ToolRequest) and not result.is_trusted:
                    content, finding, problem = await self._interruptible(
                        self.guard.look_at_result(approved.tool, content)
                    )
                    if finding is not None:
                        alerts.append(self._alert(approved, finding, "result", "warned"))
                    if problem:
                        alerts.append(Notice(message=self._redact(problem)))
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
                for alert in alerts:
                    yield alert
                alerts.clear()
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
        self,
        call: ToolCallBlock,
        owners: dict[str, ToolSource],
        news: str,
        alerts: list[AgentEvent],
    ) -> ToolRequest | ToolResult:
        """Return the request if it may run, or the result to give the model instead.

        `news` names an earlier call of this reply whose result the model has not seen yet.
        """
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

        if news and check.risk is not Risk.READ:
            return ToolResult(
                f"Not run: you wrote this before you had the result of {news}. Read that result, "
                "then call this again with what it says.",
                is_error=True,
            )
        request = ToolRequest(call_id=call.id, name=call.name, args=call.args, check=check)
        finding = self.guard.look_at_call(request)
        if finding is not None and (check.always_ask or self.policy.mode is not Mode.ADMIN):
            request = dataclasses.replace(request, finding=finding)
        verdict = self.policy.evaluate(request)
        if verdict is Verdict.ASK:
            decision = await self._interruptible(self._approver.approve(request))
            if decision is Decision.NO:
                verdict = Verdict.DENY
            else:
                verdict = Verdict.ALLOW
                if decision is Decision.ALWAYS_SESSION:
                    self.policy.remember(request)
                elif decision is Decision.EVERYTHING:
                    self.policy.everything = True
        allowed = verdict is Verdict.ALLOW
        if finding is not None:
            outcome: _Outcome = "warned"
            if request.finding is not None:
                outcome = "allowed" if allowed else "denied"
            alerts.append(self._alert(request, finding, "call", outcome))
        if not allowed and request.finding is not None:
            return ToolResult(
                f"Not run. The security check stopped this call ({request.finding.id}): it "
                f"{request.finding.reason}. Nobody allowed it. Do not try to reach the same result "
                "another way. Tell the user what you wanted to do and why.",
                is_error=True,
            )
        if not allowed:
            return ToolResult("The user declined this tool call.", is_error=True)
        return request

    def _alert(
        self,
        request: ToolRequest,
        finding: Finding,
        place: Literal["call", "result"],
        outcome: _Outcome,
    ) -> SecurityAlert:
        return SecurityAlert(
            finding_id=finding.id,
            call_id=request.call_id,
            tool=request.tool,
            place=place,
            confidence=finding.confidence,
            reason=finding.reason,
            evidence=self._redact(finding.evidence),
            outcome=outcome,
        )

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
