from __future__ import annotations

from pathlib import Path

import pytest

from dalal.core.permissions import Mode, PermissionPolicy, Verdict
from dalal.core.ports import Preview, Risk, ToolCheck, ToolRequest

A, Q, D = Verdict.ALLOW, Verdict.ASK, Verdict.DENY


def request(risk: Risk, *, key: str = "k", outside: bool = False) -> ToolRequest:
    paths = frozenset({Path("/elsewhere")}) if outside else frozenset[Path]()
    return ToolRequest("1", "t", {}, ToolCheck(risk, Preview("t"), key, paths))


@pytest.mark.parametrize(
    ("mode", "read", "write", "execute", "outside"),
    [
        (Mode.AUTO, A, A, A, Q),
        (Mode.APPROVE, Q, Q, Q, Q),
        (Mode.SMART, A, Q, Q, Q),
        (Mode.CHAT, D, D, D, D),
        (Mode.ADMIN, A, Q, Q, Q),
    ],
)
def test_mode_table(
    mode: Mode, read: Verdict, write: Verdict, execute: Verdict, outside: Verdict
) -> None:
    policy = PermissionPolicy(mode)
    assert policy.evaluate(request(Risk.READ)) is read
    assert policy.evaluate(request(Risk.WRITE)) is write
    assert policy.evaluate(request(Risk.EXECUTE)) is execute
    for risk in Risk:
        assert policy.evaluate(request(risk, outside=True)) is outside


def test_remember_covers_only_the_same_key() -> None:
    policy = PermissionPolicy()
    policy.remember(request(Risk.EXECUTE, key="shell:ls"))
    assert policy.evaluate(request(Risk.EXECUTE, key="shell:ls")) is A
    assert policy.evaluate(request(Risk.EXECUTE, key="shell:rm")) is Q
    policy.mode = Mode.CHAT
    assert policy.evaluate(request(Risk.EXECUTE, key="shell:ls")) is D


def test_outside_paths_are_never_remembered() -> None:
    policy = PermissionPolicy()
    policy.remember(request(Risk.WRITE, outside=True))
    assert policy.evaluate(request(Risk.WRITE, outside=True)) is Q
    assert policy.evaluate(request(Risk.WRITE)) is Q


def test_forget_all() -> None:
    policy = PermissionPolicy()
    policy.remember(request(Risk.WRITE))
    policy.forget_all()
    assert policy.evaluate(request(Risk.WRITE)) is Q


def test_admin_always_covers_the_whole_tool_everywhere() -> None:
    policy = PermissionPolicy(Mode.ADMIN, always=lambda tool: tool == "chai__scan")
    assert policy.evaluate(request(Risk.EXECUTE, key="chai__scan")) is A
    assert policy.evaluate(request(Risk.EXECUTE, key="shell:ls")) is Q
    policy.remember(request(Risk.EXECUTE, key="shell:ls"))
    assert policy.evaluate(request(Risk.EXECUTE, key="shell:rm", outside=True)) is A
    assert policy.evaluate(request(Risk.WRITE, key="write_file", outside=True)) is Q
    policy.forget_all()  # a new chat
    assert policy.evaluate(request(Risk.EXECUTE, key="shell:ls")) is A

    policy.mode = Mode.SMART  # nothing of this is left outside admin mode
    assert policy.evaluate(request(Risk.EXECUTE, key="shell:ls")) is Q
    assert policy.evaluate(request(Risk.EXECUTE, key="chai__scan")) is Q
    policy.mode = Mode.ADMIN
    policy.revoke("shell")
    assert policy.evaluate(request(Risk.EXECUTE, key="shell:ls")) is Q


def test_everything_ends_with_admin_mode() -> None:
    policy = PermissionPolicy(Mode.ADMIN)
    policy.everything = True
    assert policy.evaluate(request(Risk.EXECUTE, outside=True)) is A
    policy.mode = Mode.AUTO
    assert policy.evaluate(request(Risk.EXECUTE, outside=True)) is Q
    policy.mode = Mode.ADMIN
    policy.revoke()
    assert policy.evaluate(request(Risk.EXECUTE)) is Q
