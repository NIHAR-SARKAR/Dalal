"""Questions about tool calls that wait for a person in a chat app.

The agent holds the call. An answer only says yes or no to it, so nothing that comes from the app
can change what runs.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import secrets
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from dalal.connect.audit import AuditLog
from dalal.connect.models import Address
from dalal.core.ports import ToolRequest
from dalal.core.text import safe_text

GONE = "There is no such question any more. It was answered, it ran out, or it was not for you."


def question(request: ToolRequest) -> str:
    """Everything that a person needs to judge the call, with hidden characters made visible."""
    preview = request.check.preview
    args = json.dumps(request.args, ensure_ascii=False, indent=1)
    lines = [f"Dalal wants to: {preview.title}", preview.body or args]
    if request.check.outside_paths:
        paths = ", ".join(sorted(map(str, request.check.outside_paths)))
        lines.append(f"This is outside the working folder: {paths}")
    if request.finding is not None:
        lines.append(
            f"Warning, {request.finding.id}: this call {request.finding.reason}. "
            "If you did not expect that, reject it."
        )
    return safe_text("\n\n".join(lines))


@dataclass
class Pending:
    who: Address
    key: str
    """The conversation it belongs to."""
    tool: str
    digest: str
    """Identifies the exact call in the log."""
    expires: float
    id: str = field(default_factory=lambda: secrets.token_hex(4))
    answer: asyncio.Future[bool] = field(
        default_factory=lambda: asyncio.get_running_loop().create_future()
    )


class Approvals:
    def __init__(self, audit: AuditLog, clock: Callable[[], float] = time.monotonic) -> None:
        self._audit, self._clock = audit, clock
        self._pending: dict[str, Pending] = {}

    def add(self, who: Address, key: str, request: ToolRequest, seconds: float) -> Pending:
        exact = json.dumps([request.name, request.args], sort_keys=True, ensure_ascii=False)
        digest = hashlib.sha256(exact.encode("utf-8", errors="replace")).hexdigest()[:16]
        pending = Pending(who, key, request.tool, digest, self._clock() + seconds)
        self._pending[pending.id] = pending
        self._log("approval asked", pending)
        return pending

    async def wait(self, pending: Pending) -> bool:
        """False too if nobody answered in time."""
        try:
            async with asyncio.timeout(max(0, pending.expires - self._clock())):
                return await pending.answer
        except TimeoutError:
            self._log("approval expired", pending)
            return False
        finally:
            self._pending.pop(pending.id, None)

    def decide(self, id: str, who: Address, key: str, *, yes: bool) -> str | None:
        """Answer a question. Returns what is wrong, or None."""
        pending = self._pending.get(id)
        mine = pending is not None and pending.who == who and pending.key == key
        if pending is None or not mine or pending.answer.done():
            self._audit.add("approval refused", who, id=id)
            return GONE
        if self._clock() >= pending.expires:
            return GONE
        self._log("approved" if yes else "rejected", pending)
        pending.answer.set_result(yes)
        return None

    def of(self, key: str) -> list[Pending]:
        return [p for p in self._pending.values() if p.key == key]

    def _log(self, what: str, pending: Pending) -> None:
        self._audit.add(what, pending.who, id=pending.id, tool=pending.tool, call=pending.digest)
