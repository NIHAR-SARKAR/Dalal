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
